"""O minhaFatura manda a fatura do mês ao cliente pelo WhatsApp do bot do GS (13/12/2026).

Lá, alguém da equipe confere a fatura e toca em Enviar; o servidor do minhaFatura chama esta porta com a chave dele
(`X-Sistema: minhafatura` + `X-Chave-Interna`) e o apelido do GS de quem recebe. O celular é o da conta do GS: o
minhaFatura não escolhe número. A resposta é sempre `{enviado, motivo}` e nunca um "ok" sem prova: sem celular, fora da
janela de 24 h, o PDF que não baixou e a recusa do gateway voltam como `enviado: false`, com o porquê em português.

Fora da janela de 24 h a Meta só aceita modelo aprovado: o minhaFatura manda junto o `modelo` (um dos três de fatura,
aprovados em 14/12/2026) e, fora da janela, sai ele no lugar do texto. Sem `modelo`, só recebe quem está na janela.
"""

import asyncio
import logging
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients import whatsapp
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import _empresa_ativa
from app.models.user import Perfil, User
from app.services import acessos, automacoes, cadastro, clientes

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/interno/minhafatura", tags=["interno · minhaFatura"])

#: o teto do PDF que o GS baixa do minhaFatura para anexar (a Meta aceita documento de até 100 MB; a fatura tem ~1 MB)
TETO_PDF = 10 * 1024 * 1024
SEM_CONTA = "Esta pessoa não tem conta ativa no Gestão Solar com o minhaFatura liberado."
FORA_DA_JANELA = ("Fora da janela de 24 h do WhatsApp: a pessoa não escreveu ao bot do Gestão Solar nas últimas 24 "
                  "horas, e esta mensagem não tem modelo aprovado na Meta.")
#: os modelos de fatura aprovados na Meta, todos com cinco campos no corpo
MODELOS = ("gs_fatura_do_mes", "gs_fatura_lembrete", "gs_fatura_lembrete_2")


def _porta(request: Request) -> None:
    if acessos.repasse(request) != "minhafatura":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Chave inválida.")


class _Link(BaseModel):
    url: str = Field(max_length=400)
    titulo: str = Field(min_length=1, max_length=60)


class _Documento(BaseModel):
    url: str = Field(max_length=400)
    nome: str = Field(min_length=1, max_length=120)


class _Modelo(BaseModel):
    nome: str = Field(max_length=40)
    parametros: list[str] = Field(min_length=5, max_length=5)


#: o modelo da fatura do mês com a imagem no topo e o botão de link (pedido à Meta em 15/12/2026)
MODELO_2 = "gs_fatura_do_mes_2"
_MODELO_2 = {"de_novo_em": 0.0}


class _Envio(BaseModel):
    pessoa: str = Field(min_length=1, max_length=120)
    texto: str = Field(min_length=1, max_length=500)       # com o link, cabe na legenda do documento (1.024)
    link: _Link | None = None
    documento: _Documento | None = None
    #: o mesmo envio pedido de novo com a mesma chave não sai duas vezes (o gateway devolve o da primeira vez)
    chave: str | None = Field(None, min_length=1, max_length=80)
    #: o que sai FORA da janela de 24 h, no lugar do texto (sem o PDF: o link da fatura vai no último campo)
    modelo: _Modelo | None = None


class _Saida(BaseModel):
    enviado: bool
    motivo: str | None = None
    #: para o histórico de mensagens da fatura (15/12/2026): o número para onde foi (ou iria), como saiu e o id da
    #: mensagem no gateway, com que o minhaFatura acompanha «entregue / lida / falhou» (`GET /mensagens`)
    telefone: str | None = None
    como: str | None = None
    mensagem_id: int | None = None


def _do_minhafatura(url: str) -> str:
    """Só endereço https do próprio minhaFatura: o GS não busca nem divulga endereço de mais ninguém por esta porta."""
    u = urlsplit(url.strip())
    if u.scheme != "https" or u.netloc != urlsplit(get_settings().minhafatura_web_url).netloc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "O endereço tem de ser https e do minhaFatura.")
    return u.geturl()


async def _baixar(url: str) -> bytes | None:
    """O PDF da fatura, ou None (não respondeu, não é PDF, passou do teto). Sem seguir redirecionamento."""
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as c:
            r = await c.get(url)
    except httpx.HTTPError:
        return None
    ok = r.status_code == 200 and r.content[:5] == b"%PDF-" and len(r.content) <= TETO_PDF
    return r.content if ok else None


@router.post("/enviar", response_model=_Saida, dependencies=[Depends(_porta)])
async def enviar(b: _Envio, db: Session = Depends(get_db)) -> _Saida:
    link = _do_minhafatura(b.link.url) if b.link else None
    doc = _do_minhafatura(b.documento.url) if b.documento else None
    user = db.scalar(select(User).where(User.apelido == b.pessoa.strip().lower()))
    if user is None or not user.ativo or not user.entra_no_minhafatura:
        return _Saida(enviado=False, motivo=SEM_CONTA)
    try:
        _empresa_ativa(db, user)
    except HTTPException:
        return _Saida(enviado=False, motivo=SEM_CONTA)
    if not user.telefone:
        return _Saida(enviado=False, motivo="A pessoa não tem celular cadastrado no Gestão Solar.")
    parametros = None
    if b.modelo:
        if b.modelo.nome not in MODELOS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Modelo desconhecido.")
        # a Meta recusa campo vazio, com quebra de linha ou muito espaço; o link é sempre o último e é do minhaFatura
        parametros = [" ".join(p.split())[:200] for p in b.modelo.parametros]
        parametros[-1] = _do_minhafatura(parametros[-1])
        if not all(parametros):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "O modelo tem campo vazio.")
    na_janela = automacoes.na_janela(db, user)
    if not na_janela and not parametros:
        return _Saida(enviado=False, motivo=FORA_DA_JANELA)
    telefone = user.telefone
    db.commit()                                             # solta a conexão enquanto o minhaFatura e o gateway respondem
    if not na_janela:
        nome, r = b.modelo.nome, None
        try:
            # a fatura do mês sai primeiro pelo modelo com a imagem e o botão «Abrir a fatura» (gs_fatura_do_mes_2); enquanto
            # a Meta não o aprovar (ou se ela o pausar), ela o recusa na hora e sai o modelo só de texto, de sempre
            fim = parametros[-1].removeprefix(get_settings().minhafatura_web_url.rstrip("/") + "/f/")
            if nome == "gs_fatura_do_mes" and fim != parametros[-1] and time.monotonic() >= _MODELO_2["de_novo_em"]:
                r = await whatsapp.enviar_template(
                    telefone=telefone, template=MODELO_2, parametros=parametros[:-1], origem="minhafatura",
                    imagem=f"{get_settings().minhafatura_web_url.rstrip('/')}/img/economia.png", botao_url=fim,
                    evento_em=datetime.now(UTC), idempotencia=f"minhafatura:{b.chave}:2" if b.chave else None)
                if (r or {}).get("ok"):
                    nome = MODELO_2
                else:
                    log.warning("minhafatura: o modelo com imagem não saiu (%s); vai o de texto", str((r or {}).get("erro"))[:200])
                    _MODELO_2["de_novo_em"], r = time.monotonic() + 1800, None      # tenta de novo em meia hora
            if r is None:
                r = await whatsapp.enviar_template(
                    telefone=telefone, template=b.modelo.nome, parametros=parametros, origem="minhafatura",
                    evento_em=datetime.now(UTC), idempotencia=f"minhafatura:{b.chave}" if b.chave else None)
        except whatsapp.GatewayIndisponivel as exc:
            log.warning("minhafatura: o gateway não mandou o modelo a %s: %s", user.apelido, exc)
            return _Saida(enviado=False, motivo=f"O WhatsApp do Gestão Solar não mandou: {str(exc)[:200]}")
        ext = dict(telefone=telefone, como=f"modelo {nome}", mensagem_id=(r or {}).get("id"))
        if not (r or {}).get("ok"):
            erro = str((r or {}).get("erro") or "sem resposta do gateway")[:200]
            return _Saida(enviado=False, motivo=f"O WhatsApp recusou a mensagem: {erro}", **ext)
        # a Meta aceita o modelo e recusa DEPOIS (15/12/2026: 131042, forma de pagamento, chegou 1 s depois do "enviada"):
        # espera a recusa uns segundos antes de dizer que saiu
        for _ in range(4 if r.get("id") else 0):
            await asyncio.sleep(2)
            try:
                m = await whatsapp._req("GET", f"/interno/mensagens/{r['id']}")
            except whatsapp.GatewayIndisponivel:
                break
            if (m or {}).get("status") == "falhou":
                erro = f"({m.get('erro_codigo')}) {m.get('erro_detalhe') or ''}"[:200]
                return _Saida(enviado=False, motivo=f"O WhatsApp recusou a mensagem: {erro}", **ext)
            if (m or {}).get("status") in ("entregue", "lida"):
                break
        return _Saida(enviado=True, **ext)
    texto = b.texto.strip() + (f"\n\n{b.link.titulo}: {link}" if link else "")
    pdf = None
    if doc:
        pdf = await _baixar(doc)
        if pdf is None:
            return _Saida(enviado=False, motivo="Não consegui baixar o PDF da fatura no minhaFatura. Nada foi enviado.")
    try:
        # o evento é o toque em Enviar, agora (a trava de horário: aviso sem a hora do evento não sai)
        r = await whatsapp.enviar_conteudo(
            telefone=telefone, tipo="document" if pdf else "text", texto=texto, arquivo=pdf,
            filename=b.documento.nome if pdf else None, mime="application/pdf" if pdf else None,
            origem="minhafatura", evento_em=datetime.now(UTC),
            idempotencia=f"minhafatura:{b.chave}" if b.chave else None)
    except whatsapp.GatewayIndisponivel as exc:
        log.warning("minhafatura: o gateway não mandou a fatura de %s: %s", user.apelido, exc)
        return _Saida(enviado=False, motivo=f"O WhatsApp do Gestão Solar não mandou: {str(exc)[:200]}")
    ext = dict(telefone=telefone, como="PDF com a mensagem" if pdf else "mensagem de texto", mensagem_id=(r or {}).get("id"))
    if not (r or {}).get("ok"):
        erro = str((r or {}).get("erro") or "sem resposta do gateway")[:200]
        return _Saida(enviado=False, motivo=f"O WhatsApp recusou a mensagem: {erro}", **ext)
    return _Saida(enviado=True, **ext)


class _Estado(BaseModel):
    id: int
    status: str                      # enviada · entregue · lida · falhou (o que o WhatsApp devolveu por último)
    status_em: datetime | None = None
    erro: str | None = None
    wamid: str | None = None         # o identificador da mensagem no WhatsApp (a prova de que a Meta a aceitou)


@router.get("/mensagens", response_model=list[_Estado], dependencies=[Depends(_porta)])
async def estado_das_mensagens(ids: str) -> list[_Estado]:
    """O estado de agora das mensagens que o minhaFatura mandou por aqui (só as de origem dele). A que o gateway não
    devolve fica de fora: quem pergunta mostra o último estado que conhecia, nunca um inventado."""
    saida = []
    for i in [int(x) for x in ids.split(",") if x.strip().isdigit()][:50]:
        try:
            m = await whatsapp._req("GET", f"/interno/mensagens/{i}")
        except whatsapp.GatewayIndisponivel:
            continue
        if not m or m.get("direcao") != "saida":
            continue
        erro = f"({m.get('erro_codigo')}) {m.get('erro_detalhe') or ''}".strip()[:200] if m.get("status") == "falhou" else None
        saida.append(_Estado(id=i, status=m.get("status") or "", status_em=m.get("status_em"), erro=erro, wamid=m.get("wamid")))
    return saida


# ---------- aviso da operação à equipe do minhaFatura (15/12/2026) ----------
class _Aviso(BaseModel):
    pessoa: str = Field(min_length=1, max_length=120)      # o apelido do GS do gerente
    titulo: str = Field(min_length=1, max_length=80)
    texto: str = Field(min_length=1, max_length=500)
    link: _Link | None = None


class _AvisoSaida(BaseModel):
    push: int                # em quantos aparelhos do aplicativo o push saiu
    whatsapp: bool           # se a mensagem saiu pelo WhatsApp (só dentro da janela de 24 h)
    motivo: str | None = None


@router.post("/avisar", response_model=_AvisoSaida, dependencies=[Depends(_porta)])
async def avisar(b: _Aviso, db: Session = Depends(get_db)) -> _AvisoSaida:
    """«Comprovante para conferir», «conta da concessionária vencida»: o minhaFatura avisa o gerente pelo push do
    aplicativo do Gestão Solar (sempre que há aparelho) E pelo WhatsApp (quando ele está na janela). Diz o que saiu."""
    from app.models.permissao import Dispositivo
    from app.services import push

    link = _do_minhafatura(b.link.url) if b.link else None
    user = db.scalar(select(User).where(User.apelido == b.pessoa.strip().lower()))
    if user is None or not user.ativo or not user.entra_no_minhafatura:
        return _AvisoSaida(push=0, whatsapp=False, motivo=SEM_CONTA)
    tokens = list(db.scalars(select(Dispositivo.token).where(Dispositivo.user_id == user.id)))
    telefone, na_janela = user.telefone, bool(user.telefone) and automacoes.na_janela(db, user)
    db.commit()
    agora = datetime.now(UTC)
    saiu_push = 0
    if tokens:
        try:
            r = await push.enviar(tokens, b.titulo.strip(), b.texto.strip(), {"tipo": "minhafatura", "url": link}, evento_em=agora)
            saiu_push = r.enviados
            if r.invalidos:
                from sqlalchemy import delete
                db.execute(delete(Dispositivo).where(Dispositivo.token.in_(r.invalidos)))
                db.commit()
        except Exception:                                   # noqa: BLE001 — o push fora não impede o WhatsApp
            log.warning("minhafatura: o push do aviso a %s falhou", user.apelido, exc_info=True)
    saiu_zap = False
    if na_janela:
        try:
            r = await whatsapp.enviar_conteudo(telefone=telefone, tipo="text", origem="minhafatura", evento_em=agora,
                                               texto=f"*{b.titulo.strip()}*\n{b.texto.strip()}" + (f"\n\n{b.link.titulo}: {link}" if link else ""))
            saiu_zap = bool((r or {}).get("ok"))
        except whatsapp.GatewayIndisponivel as exc:
            log.warning("minhafatura: o gateway não mandou o aviso a %s: %s", user.apelido, exc)
    motivo = None if (saiu_push or saiu_zap) else ("sem aparelho com o aplicativo do Gestão Solar e fora da janela de 24 h do WhatsApp"
                                                    if not tokens else "o push não saiu e a pessoa está fora da janela de 24 h do WhatsApp")
    return _AvisoSaida(push=saiu_push, whatsapp=saiu_zap, motivo=motivo)


# ---------- o acesso criado pela ficha do minhaFatura (13/12/2026) ----------
class _Acesso(BaseModel):
    nome: str = Field(min_length=2, max_length=120)
    celular: str = Field(min_length=8, max_length=30)
    #: o apelido do GS de quem cadastrou lá (o gerente): a conta nova nasce na empresa dele
    por: str = Field(min_length=1, max_length=120)
    #: a ficha já tem conta: em vez de criar, o celular DESTA conta passa a ser o da ficha (só conta de cliente da empresa)
    apelido: str | None = Field(None, max_length=120)


class _AcessoSaida(BaseModel):
    apelido: str
    criada: bool            # False = o celular já era de uma conta desta empresa, que só ganhou o minhaFatura


def _apelido_de(db: Session, nome: str) -> str:
    """nome.sobrenome sem acento (o primeiro e o último nome), com número no fim se já existir."""
    import re
    import unicodedata
    limpo = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()
    partes = re.findall(r"[a-z0-9]+", limpo) or ["cliente"]
    base = ".".join(dict.fromkeys([partes[0], partes[-1]]))[:28]
    base = base if len(base) >= 3 else f"{base}.mf"
    for n in range(1, 200):
        apelido = base if n == 1 else f"{base}{n}"
        if db.scalar(select(User.id).where(User.apelido == apelido)) is None:
            return apelido
    raise HTTPException(status.HTTP_409_CONFLICT, "Não achei um login livre para este nome.")


@router.post("/acesso", response_model=_AcessoSaida, dependencies=[Depends(_porta)])
async def criar_acesso(b: _Acesso, db: Session = Depends(get_db)) -> _AcessoSaida:
    """A ficha do cliente (ou do vendedor) no minhaFatura cria a conta dele aqui: dono de usina da empresa de quem
    cadastrou, só com o minhaFatura liberado, a senha provisória padrão e a troca obrigatória no primeiro acesso."""
    import asyncio

    from app.core.security import gerar_hash_senha
    senha = get_settings().minhafatura_senha_provisoria
    if not senha:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "A senha provisória padrão não está configurada no Gestão Solar.")
    por = db.scalar(select(User).where(User.apelido == b.por.strip().lower()))
    if (por is None or not por.ativo or not por.entra_no_minhafatura or por.empresa_id is None
            or por.perfil != Perfil.GESTOR_EMPRESA):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Só o gerente da empresa, com o minhaFatura liberado, cria acesso.")
    if b.apelido:
        u = db.scalar(select(User).where(User.apelido == b.apelido.strip().lower(), User.ativo))
        if u is None or u.empresa_id != por.empresa_id or u.perfil != Perfil.CLIENTE:
            raise HTTPException(status.HTTP_409_CONFLICT, "A conta desta ficha não é de cliente desta empresa: o celular "
                                "dela se troca no Gestão Solar.")
        tel = cadastro.celular_livre(db, b.celular, u.id)      # 409 se o número já é de outra conta
        if tel and u.telefone != tel:
            antes, u.telefone = u.telefone, tel
            db.commit()
            acessos.registrar(db, None, acao="acesso", user=u, por=por, empresa_id=por.empresa_id,
                              motivo=f"celular trocado pela ficha do minhaFatura (final {(antes or '')[-4:]} → {tel[-4:]})")
        return _AcessoSaida(apelido=u.apelido, criada=False)
    try:
        tel = cadastro.celular_livre(db, b.celular, None)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_409_CONFLICT:
            raise
        # o celular já é de uma conta: da MESMA empresa, ela só ganha o minhaFatura; de outra, nada se diz dela
        from app.core.telefone import normalizar
        ja = db.scalar(select(User).where(User.telefone == normalizar(b.celular), User.ativo))
        if ja is None or ja.empresa_id != por.empresa_id:
            raise HTTPException(status.HTTP_409_CONFLICT, "Este celular já é de outra conta do Gestão Solar. Peça o "
                                "login dela e escreva na ficha.") from None
        if not ja.minhafatura_liberado:
            ja.minhafatura_liberado = True
            db.commit()
            acessos.registrar(db, None, acao="acesso", user=ja, por=por, empresa_id=por.empresa_id,
                              motivo="minhaFatura liberado (pela ficha do minhaFatura)")
        return _AcessoSaida(apelido=ja.apelido, criada=False)
    try:
        criado = clientes.criar(db, nome=b.nome, apelido=_apelido_de(db, b.nome), email=None, empresa=None,
                                criado_por=por, senha_pronta=(senha, await asyncio.to_thread(gerar_hash_senha, senha)))
    except clientes.RegraDeNegocio as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    u = criado.usuario
    u.empresa_id, u.telefone, u.minhafatura_liberado = por.empresa_id, tel, True
    u.bot_minhafatura = True       # o número dela fala com o bot sobre as faturas dela (o minhaFatura decide o que ela vê)
    cadastro.adotar_mensagens(db, u)
    db.commit()
    acessos.criada(db, u, por, "ficha do minhaFatura", extras=["minhaFatura liberado", "senha provisória padrão"],
                   empresa_id=por.empresa_id)
    return _AcessoSaida(apelido=u.apelido, criada=True)
