"""Os canais da Central como ENVIADORES plugáveis: a linha em `gs_central_canais` liga e desliga, o adaptador aqui manda.

O Renan, 10/12/2026: "canais como enviadores plugáveis em dados … por enquanto, só o TELEGRAM fica habilitado". Cada
adaptador responde duas perguntas:

* `destino(...)` — esta pessoa tem para onde mandar por este canal, agora? (`subcanal`, ou o MOTIVO de não ter: o
  envio fica `sem_canal`, visível na tela; nunca se finge entrega);
* `enviar(...)` — manda e diz o resultado: `aceita` (com o id que o canal devolveu), `erro_transitorio` (tenta de
  novo), `erro_permanente`, `incerta` (PODE ter saído: não se repete) ou `barrada_trava`.

`idempotente` diz se repetir com a MESMA chave é seguro (o gateway do WhatsApp guarda a chave e devolve o da primeira).
Telegram, e-mail e push não têm essa garantia: a tentativa que o processo deixou pela metade vira `incerto`.

Segredos: o token do bot do Telegram (`GS_TELEGRAM_BOT_TOKEN`, do cofre) e a senha do e-mail (`GS_SMTP_SENHA`, do cofre,
item `email-sistema-gestao.solar`) chegam como variável do Coolify. Nenhum vai a log, a tela ou a erro gravado: o
endereço do Telegram leva o token no caminho, e o filtro `_SemToken` o tira das linhas do logger do httpx.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.central import CentralCanal, CentralTelegram
from app.models.user import User

log = logging.getLogger("gs.central.canais")

#: Os canais que existem, com o estado em que NASCEM (a migração `b7c9d1e3f5a7` grava os mesmos). Ligar e desligar
#: depois é dado (adm-gs); isto só preenche o que falta numa base vazia (a suíte, um ambiente novo).
PADRAO = (
    ("telegram", "Telegram", True, None, 1),
    ("whatsapp", "WhatsApp (Meta)", False,
     "Desligado até o Renan ligar. Fora da janela de 24 h precisa de modelo aprovado na Meta (nenhum criado).", 2),
    ("email", "E-mail", False,
     "Desligado até o Renan ligar: falta a caixa sistema@gestao.solar (Mailcow) nas variáveis GS_SMTP_* da API.", 3),
    ("sms", "SMS", False, "Indisponível: não há provedor de SMS contratado.", 4),
    ("push", "Aplicativo (push)", False, "Desligado até o Renan ligar.", 5),
)
#: O que cada subcanal é, na tela.
ROTULO = {"telegram": "Telegram", "whatsapp_texto": "WhatsApp", "whatsapp_modelo": "WhatsApp (modelo da Meta)",
          "push": "Aplicativo", "email": "E-mail", "sms": "SMS", "conversa": "WhatsApp, na conversa"}
TELEGRAM_MAX = 4096
CODIGO_VALE = timedelta(minutes=30)
TRAVA_LEITURA = timedelta(minutes=2)


@dataclass
class Saida:
    resultado: str
    erro: str | None = None
    ref: str | None = None
    notificacao_id: int | None = None


# ── o catálogo (dado) ───────────────────────────────────────────────────────


def todos(db: Session) -> dict[str, CentralCanal]:
    """Os canais por chave, na ordem. Preenche o que faltar (base vazia), sem mexer no que existe."""
    linhas = {c.chave: c for c in db.scalars(select(CentralCanal)).all()}
    faltam = [p for p in PADRAO if p[0] not in linhas]
    if faltam:
        for chave, nome, hab, motivo, ordem in faltam:
            db.add(CentralCanal(chave=chave, nome=nome, habilitado=hab, motivo=motivo, ordem=ordem))
        db.commit()
        linhas = {c.chave: c for c in db.scalars(select(CentralCanal)).all()}
    return dict(sorted(linhas.items(), key=lambda kv: kv[1].ordem))


def habilitado(db: Session, chave: str) -> CentralCanal | None:
    c = todos(db).get(chave)
    return c if c is not None and c.habilitado else None


# ── Telegram ────────────────────────────────────────────────────────────────


class _SemToken(logging.Filter):
    """Tira o token do bot das linhas do httpx ("HTTP Request: POST https://…/bot<token>/sendMessage")."""

    def filter(self, record: logging.LogRecord) -> bool:
        token = get_settings().gs_telegram_bot_token
        if token:
            try:
                msg = record.getMessage()
            except Exception:                              # noqa: BLE001
                return True
            if token in msg:
                record.msg, record.args = msg.replace(token, "<token>"), ()
        return True


for _nome in ("httpx", "httpcore"):
    if not any(isinstance(f, _SemToken) for f in logging.getLogger(_nome).filters):
        logging.getLogger(_nome).addFilter(_SemToken())


def _tg_url(metodo: str) -> str:
    s = get_settings()
    return f"{s.gs_telegram_api_url.rstrip('/')}/bot{s.gs_telegram_bot_token}/{metodo}"


def _sem_token(texto: str) -> str:
    token = get_settings().gs_telegram_bot_token
    return texto.replace(token, "<token>") if token else texto


async def _tg(metodo: str, corpo: dict, timeout: float = 20) -> dict:
    """Uma chamada à Bot API. Levanta `httpx` como veio (quem chama classifica); a resposta é o JSON de lá."""
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(_tg_url(metodo), json=corpo)
    try:
        dados = r.json()
    except ValueError:
        dados = {"ok": False, "description": f"resposta sem JSON ({r.status_code})"}
    dados["_status"] = r.status_code
    return dados


_BOT_NOME: dict[str, str] = {}


async def nome_do_bot() -> str | None:
    """O @ do bot (sem o @), para o link `t.me/<bot>?start=…`: a variável, ou o `getMe` (guardado)."""
    s = get_settings()
    if s.gs_telegram_bot_nome:
        return s.gs_telegram_bot_nome.lstrip("@")
    if not s.gs_telegram_bot_token:
        return None
    if s.gs_telegram_bot_token not in _BOT_NOME:
        try:
            r = await _tg("getMe", {}, timeout=10)
        except httpx.HTTPError:
            return None
        if not r.get("ok") or not (r.get("result") or {}).get("username"):
            return None
        _BOT_NOME[s.gs_telegram_bot_token] = r["result"]["username"]
    return _BOT_NOME[s.gs_telegram_bot_token]


def _hash(codigo: str) -> str:
    return hashlib.sha256(codigo.encode()).hexdigest()


async def gerar_link(db: Session, alvo: User, por: User, agora: datetime | None = None) -> tuple[str, datetime]:
    """O link de uso único que liga o Telegram de `alvo`: `https://t.me/<bot>?start=<código>`. Vale 30 min; gerar de
    novo invalida o anterior. Só o hash fica no banco. Não faz commit."""
    agora = agora or datetime.now(UTC)
    bot = await nome_do_bot()
    if not bot:
        raise RuntimeError("O bot do Telegram não está configurado neste servidor (GS_TELEGRAM_BOT_TOKEN).")
    codigo = secrets.token_urlsafe(18).replace("-", "a").replace("_", "b")    # o `start` aceita [A-Za-z0-9_-]
    linha = db.get(CentralTelegram, alvo.id) or CentralTelegram(user_id=alvo.id)
    linha.codigo_hash, linha.codigo_expira_em, linha.codigo_por_id = _hash(codigo), agora + CODIGO_VALE, por.id
    db.add(linha)
    return f"https://t.me/{bot}?start={codigo}", agora + CODIGO_VALE


def desligar_telegram(db: Session, alvo: User) -> bool:
    linha = db.get(CentralTelegram, alvo.id)
    if linha is None or (linha.chat_id is None and linha.codigo_hash is None):
        return False
    linha.chat_id = linha.nome_no_telegram = linha.vinculado_em = None
    linha.codigo_hash = linha.codigo_expira_em = None
    return True


def telegram_de(db: Session, user_id: int) -> CentralTelegram | None:
    return db.get(CentralTelegram, user_id)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


async def ler_vinculos(db: Session, agora: datetime | None = None) -> int:
    """O `/start <código>` que as pessoas mandaram ao bot, por `getUpdates` (polling na volta de 1 min, sem webhook).
    O `offset` mora no banco (`gs_central_canais.cursor` do Telegram) e a leitura tem trava (`rodando_ate`): dois
    processos não leem a mesma fila. Grava o `chat_id` de quem abriu um link válido e responde a pessoa. Devolve
    quantos vínculos novos."""
    from app.services.central import auditoria

    agora = agora or datetime.now(UTC)
    if not get_settings().gs_telegram_bot_token:
        return 0
    todos(db)
    pegou = db.execute(update(CentralCanal)
                       .where(CentralCanal.chave == "telegram",
                              or_(CentralCanal.rodando_ate.is_(None), CentralCanal.rodando_ate < agora))
                       .values(rodando_ate=agora + TRAVA_LEITURA).returning(CentralCanal.chave)
                       .execution_options(synchronize_session=False)).scalars().all()
    db.commit()
    if not pegou:
        return 0
    canal = db.get(CentralCanal, "telegram")
    db.refresh(canal)
    respostas: list[tuple[str, str]] = []
    novos = 0
    try:
        corpo: dict[str, Any] = {"timeout": 0, "allowed_updates": ["message"]}
        if canal.cursor is not None:
            corpo["offset"] = canal.cursor + 1
        try:
            r = await _tg("getUpdates", corpo, timeout=15)
        except httpx.HTTPError as e:
            log.warning("central/telegram: getUpdates falhou (%s)", type(e).__name__)
            return 0
        if not r.get("ok"):
            log.warning("central/telegram: getUpdates recusado (%s)", _sem_token(str(r.get("description"))))
            return 0
        maior = canal.cursor
        for up in r.get("result") or []:
            uid = up.get("update_id")
            if isinstance(uid, int):
                maior = uid if maior is None else max(maior, uid)
            msg = up.get("message") or {}
            chat = msg.get("chat") or {}
            texto = str(msg.get("text") or "")
            if chat.get("type") != "private" or not texto.startswith("/start"):
                continue
            chat_id = str(chat.get("id"))
            codigo = texto[len("/start"):].strip()
            linha = (db.scalar(select(CentralTelegram).where(CentralTelegram.codigo_hash == _hash(codigo)))
                     if codigo else None)
            if linha is None or _utc(linha.codigo_expira_em) is None or _utc(linha.codigo_expira_em) < agora:
                respostas.append((chat_id, "Este link não vale mais (cada link vale 30 minutos, uma vez só). Peça "
                                           "outro na Central de notificações do Gestão Solar."))
                continue
            u = db.get(User, linha.user_id)
            de = msg.get("from") or {}
            linha.chat_id = chat_id
            linha.nome_no_telegram = " ".join(x for x in (de.get("first_name"), de.get("last_name")) if x) \
                + (f" (@{de['username']})" if de.get("username") else "")
            linha.vinculado_em = agora
            linha.codigo_hash = linha.codigo_expira_em = None
            if u is not None and u.empresa_id is not None:
                auditoria.registrar(db, empresa_id=u.empresa_id, acao="ligou_telegram", por=u, alvo_id=u.id,
                                    motivo=f"a pessoa abriu o link no Telegram ({linha.nome_no_telegram})")
            novos += 1
            respostas.append((chat_id, f"✅ Telegram ligado à conta {u.nome if u else '—'} "
                                       f"({u.apelido if u else '—'}) do Gestão Solar. Os avisos da Central chegam "
                                       "aqui."))
        canal.cursor = maior
        db.commit()
    finally:
        db.execute(update(CentralCanal).where(CentralCanal.chave == "telegram").values(rodando_ate=None)
                   .execution_options(synchronize_session=False))
        db.commit()
    for chat_id, texto in respostas:
        try:
            await _tg("sendMessage", {"chat_id": chat_id, "text": texto})
        except httpx.HTTPError:
            pass
    return novos


def _partes(texto: str, tamanho: int) -> list[str]:
    """Em pedaços pela QUEBRA DE LINHA (nunca no meio da palavra: o texto nunca é cortado, só dividido)."""
    if len(texto) <= tamanho:
        return [texto]
    partes, atual = [], ""
    for linha in texto.split("\n"):
        if len(linha) > tamanho:                           # uma linha gigante: divide entre as PALAVRAS, nunca nelas
            if atual:
                partes.append(atual)
                atual = ""
            pedaco = ""
            for palavra in linha.split(" "):
                if pedaco and len(pedaco) + 1 + len(palavra) > tamanho:
                    partes.append(pedaco)
                    pedaco = palavra
                else:
                    pedaco = f"{pedaco} {palavra}" if pedaco else palavra
            linha = pedaco
        if len(atual) + len(linha) + 1 > tamanho:
            partes.append(atual)
            atual = linha
        else:
            atual = f"{atual}\n{linha}" if atual else linha
    if atual:
        partes.append(atual)
    return partes


def _do_gateway(e) -> str:
    """O gateway fora, numa frase curta e inteira (sem o texto cru da exceção, que traz o endereço interno)."""
    st = getattr(e, "status", None)
    return f"o gateway do WhatsApp respondeu erro {st}" if st else "não consegui falar com o gateway do WhatsApp"


class Telegram:
    chave = "telegram"
    idempotente = False

    def destino(self, db: Session, user: User, versao, agora: datetime) -> tuple[str | None, str | None]:
        if not get_settings().gs_telegram_bot_token:
            return None, "o bot do Telegram não está configurado neste servidor (GS_TELEGRAM_BOT_TOKEN)"
        t = db.get(CentralTelegram, user.id)
        if t is None or not t.chat_id:
            return None, "a pessoa ainda não ligou o Telegram (Central › Destinatários › Ligar o Telegram)"
        return "telegram", None

    async def enviar(self, db: Session, envio, user: User, versao, subcanal: str, chave: str) -> Saida:
        t = db.get(CentralTelegram, user.id)
        ids: list[str] = []
        for i, parte in enumerate(_partes(envio.texto or "", TELEGRAM_MAX)):
            try:
                r = await _tg("sendMessage", {"chat_id": t.chat_id, "text": parte, "disable_web_page_preview": True})
            except httpx.ConnectError as e:
                # a conexão nem abriu: nada saiu
                return Saida("erro_transitorio" if not ids else "incerta",
                             f"o Telegram não respondeu ({type(e).__name__})"
                             + (f"; {i} parte(s) já saíram" if ids else ""), ",".join(ids) or None)
            except httpx.HTTPError as e:
                # saiu e não voltou: PODE ter chegado — o Telegram não tem chave de idempotência
                return Saida("incerta", f"o Telegram não confirmou ({type(e).__name__}): PODE ter saído",
                             ",".join(ids) or None)
            if r.get("ok") and (r.get("result") or {}).get("message_id") is not None:
                ids.append(str(r["result"]["message_id"]))
                continue
            st, desc = r.get("_status"), _sem_token(str(r.get("description") or "recusado"))
            transitorio = st == 429 or (isinstance(st, int) and st >= 500)
            if ids:
                return Saida("incerta", f"parte {i + 1} recusada pelo Telegram ({desc}); as anteriores saíram",
                             ",".join(ids))
            return Saida("erro_transitorio" if transitorio else "erro_permanente", f"Telegram: {desc}")
        return Saida("aceita", None, ",".join(ids))


# ── WhatsApp (pronto para plugar: a linha está desligada) ───────────────────


class WhatsApp:
    """Dentro da janela de 24 h, texto livre; fora, o modelo aprovado da Meta, se a versão tiver um (o nome é DADO);
    sem modelo, `adiado`: sai na próxima mensagem da pessoa ao bot, até o teto. Pendência: o modelo aprovado na Meta
    (nenhum criado, por decisão do Renan em 10/12/2026). Idempotente: o gateway guarda a chave."""
    chave = "whatsapp"
    idempotente = True

    def destino(self, db: Session, user: User, versao, agora: datetime) -> tuple[str | None, str | None]:
        from app.services import automacoes

        if not user.telefone:
            return None, "a pessoa não tem celular no Gestão Solar"
        if automacoes.na_janela(db, user, agora):
            return "whatsapp_texto", None
        if versao.modelo_meta:
            return "whatsapp_modelo", None
        return "adiado", None

    async def enviar(self, db: Session, envio, user: User, versao, subcanal: str, chave: str) -> Saida:
        from app.clients import whatsapp as gw
        from app.models.notificacao import NotificacaoEnviada
        from app.services import assistente
        from app.services.central import modelo_texto

        n = db.scalar(select(NotificacaoEnviada).where(NotificacaoEnviada.user_id == user.id,
                                                       NotificacaoEnviada.chave == f"central:{envio.id}"))
        if n is None:
            n = NotificacaoEnviada(user_id=user.id, tipo="central", chave=f"central:{envio.id}", canal="whatsapp",
                                   destino=user.telefone, status="pendente")
            db.add(n)
            db.commit()
        wamid = None
        try:
            if subcanal == "whatsapp_modelo":
                meta = versao.modelo_meta
                valores = (envio.leitura or {}).get("meta") or {}
                r = await gw.enviar_template(
                    telefone=user.telefone, template=meta["nome"], idioma=meta["idioma"],
                    parametros=[modelo_texto.render(p, valores).replace("\n", " · ") for p in meta["parametros"]],
                    origem=f"central:{envio.gatilho_id}", evento_em=envio.evento_em, idempotencia=chave)
                rs = [r]
            else:
                rs = []
                for i, parte in enumerate(_partes(envio.texto or "", 3900)):
                    rs.append(await gw.enviar_conteudo(telefone=user.telefone, tipo="text", texto=parte,
                                                       origem=f"central:{envio.gatilho_id}",
                                                       evento_em=envio.evento_em, idempotencia=f"{chave}:{i}"))
                    if not (rs[-1] or {}).get("ok"):
                        break
        except gw.GatewayIndisponivel as e:
            n.status, n.erro = "falhou", _do_gateway(e)
            db.commit()
            return Saida("erro_permanente" if e.status in (400, 422) else "erro_transitorio", _do_gateway(e),
                         notificacao_id=n.id)
        except Exception as e:                             # noqa: BLE001
            return Saida("erro_transitorio", f"whatsapp: {type(e).__name__}", notificacao_id=n.id)
        for r in rs:
            r = r or {}
            if r.get("barrada"):
                return Saida("barrada_trava", str(r.get("erro")), notificacao_id=n.id)
            if not r.get("ok"):
                if r.get("status") == "pendente":
                    return Saida("incerta", "o gateway tem esta mensagem pela metade: PODE ter saído",
                                 notificacao_id=n.id)
                n.status, n.erro = "falhou", str(r.get("erro") or "a Meta recusou")
                db.commit()
                return Saida("erro_permanente", f"a Meta recusou: {r.get('erro') or '—'}", notificacao_id=n.id)
            wamid = wamid or r.get("wamid")
        n.wamid, n.status = wamid, "enviada"
        db.commit()
        if subcanal == "whatsapp_texto":
            try:
                await assistente.aviso_na_conversa(db, user, f"[Central de notificações · {versao.nome}] "
                                                             f"{envio.texto}")
            except Exception:                              # noqa: BLE001 — o aviso saiu; a conversa é conforto
                db.rollback()
        return Saida("aceita", None, wamid, n.id)


# ── push do aplicativo (desligado) ──────────────────────────────────────────


class Push:
    chave = "push"
    idempotente = False

    def destino(self, db: Session, user: User, versao, agora: datetime) -> tuple[str | None, str | None]:
        from app.services import avisos

        return ("push", None) if avisos.tokens_do_usuario(db, user) else (
            None, "a pessoa não tem o aplicativo com aviso ligado")

    async def enviar(self, db: Session, envio, user: User, versao, subcanal: str, chave: str) -> Saida:
        from sqlalchemy import delete

        from app.models.permissao import Dispositivo
        from app.services import avisos, push

        texto = envio.texto or ""
        titulo, _, corpo = texto.partition("\n")
        try:
            r = await push.enviar(avisos.tokens_do_usuario(db, user), titulo, corpo.strip() or titulo,
                                  {"tipo": "central", "envio_id": envio.id}, evento_em=envio.evento_em)
        except Exception as e:                             # noqa: BLE001
            return Saida("incerta", f"push: {type(e).__name__} (PODE ter saído)")
        if r.barrada:
            return Saida("barrada_trava", f"trava de horário: {r.barrada}")
        if r.invalidos:
            db.execute(delete(Dispositivo).where(Dispositivo.token.in_(r.invalidos)))
            db.commit()
        if r.enviados:
            return Saida("aceita", None, f"{r.enviados} aparelho(s)")
        if r.erros:
            return Saida("erro_transitorio", "push: " + "; ".join(r.erros))
        return Saida("erro_permanente", "o aplicativo dessa pessoa não está mais registrado")


# ── e-mail (Mailcow, sistema@gestao.solar; desligado) ───────────────────────


class Email:
    """SMTP do Mailcow, caixa `sistema@gestao.solar`. A credencial vem do cofre (item `email-sistema-gestao.solar`) para
    as variáveis `GS_SMTP_HOST`, `GS_SMTP_PORTA`, `GS_SMTP_USUARIO`, `GS_SMTP_SENHA` e `GS_SMTP_REMETENTE` do Coolify."""
    chave = "email"
    idempotente = False

    def destino(self, db: Session, user: User, versao, agora: datetime) -> tuple[str | None, str | None]:
        s = get_settings()
        if not (s.gs_smtp_host and s.gs_smtp_remetente):
            return None, "o e-mail do sistema não está configurado neste servidor (GS_SMTP_*)"
        if not user.email:
            return None, "a pessoa não tem e-mail no Gestão Solar"
        return "email", None

    async def enviar(self, db: Session, envio, user: User, versao, subcanal: str, chave: str) -> Saida:
        texto = envio.texto or ""
        return await mandar_email(user.email, texto.split("\n", 1)[0] or versao.nome, texto, chave)


async def mandar_email(para: str | list[str], assunto: str, texto: str, chave: str, *, responder_para: str | None = None,
                       de_nome: str | None = None,
                       anexos: list[tuple[str, bytes, str | None]] | tuple = ()) -> Saida:
    """O envio pelo SMTP das `GS_SMTP_*` (Central, automações e o e-mail a pedido do bot). `chave` vira o Message-ID.
    `de_nome` troca só o NOME que aparece no remetente (o endereço é sempre o da caixa do sistema); `responder_para`
    é para onde vai a resposta; `anexos` são `(nome, bytes, tipo)`."""
    import smtplib
    from email.message import EmailMessage
    from email.utils import formataddr, formatdate, parseaddr

    s = get_settings()
    if not (s.gs_smtp_host and s.gs_smtp_remetente):
        return Saida("erro_permanente", "o e-mail do sistema não está configurado neste servidor (GS_SMTP_*)")
    m = EmailMessage()
    m["From"] = formataddr((de_nome, parseaddr(s.gs_smtp_remetente)[1])) if de_nome else s.gs_smtp_remetente
    m["To"], m["Subject"] = (para if isinstance(para, str) else ", ".join(para)), assunto
    if responder_para:
        m["Reply-To"] = responder_para
    m["Message-ID"] = f"<{chave.replace(':', '.')}@gestao.solar>"
    m["Date"] = formatdate(localtime=True)                 # sem data a mensagem pesa contra no filtro de spam
    m.set_content(texto)
    for nome, conteudo, tipo in anexos:
        principal, _, sub = (tipo or "application/octet-stream").split(";")[0].strip().partition("/")
        m.add_attachment(conteudo, maintype=principal or "application", subtype=sub or "octet-stream", filename=nome)

    def mandar() -> None:
        cls = smtplib.SMTP_SSL if s.gs_smtp_porta == 465 else smtplib.SMTP
        with cls(s.gs_smtp_host, s.gs_smtp_porta, timeout=20) as c:
            if cls is smtplib.SMTP:
                c.starttls()
            if s.gs_smtp_usuario:
                c.login(s.gs_smtp_usuario, s.gs_smtp_senha)
            c.send_message(m)

    try:
        await asyncio.to_thread(mandar)
    except (ConnectionRefusedError, smtplib.SMTPConnectError) as e:
        return Saida("erro_transitorio", f"e-mail: {type(e).__name__}")
    except smtplib.SMTPRecipientsRefused:
        return Saida("erro_permanente", "o servidor de e-mail recusou o endereço")
    except Exception as e:                             # noqa: BLE001 — no meio da conversa SMTP: pode ter saído
        return Saida("incerta", f"e-mail: {type(e).__name__} (PODE ter saído)")
    return Saida("aceita", None, m["Message-ID"])


# ── SMS (pronto para plugar: sem provedor) ──────────────────────────────────


class Sms:
    """Pendência: contratar um provedor de SMS. Até lá o adaptador diz isso e não manda nada."""
    chave = "sms"
    idempotente = False

    def destino(self, db: Session, user: User, versao, agora: datetime) -> tuple[str | None, str | None]:
        return None, "não há provedor de SMS contratado"

    async def enviar(self, db: Session, envio, user: User, versao, subcanal: str, chave: str) -> Saida:
        return Saida("erro_permanente", "não há provedor de SMS contratado")


ADAPTADORES = {a.chave: a for a in (Telegram(), WhatsApp(), Push(), Email(), Sms())}
assert set(ADAPTADORES) == {p[0] for p in PADRAO}
#: subcanal → o adaptador (a tentativa guarda o subcanal)
DO_SUBCANAL = {"telegram": "telegram", "whatsapp_texto": "whatsapp", "whatsapp_modelo": "whatsapp", "push": "push",
               "email": "email", "sms": "sms", "conversa": "whatsapp"}
