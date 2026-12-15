"""O minhaFatura manda a fatura do mês ao cliente pelo WhatsApp do bot do GS (13/12/2026).

Lá, alguém da equipe confere a fatura e toca em Enviar; o servidor do minhaFatura chama esta porta com a chave dele
(`X-Sistema: minhafatura` + `X-Chave-Interna`) e o apelido do GS de quem recebe. O celular é o da conta do GS: o
minhaFatura não escolhe número. A resposta é sempre `{enviado, motivo}` e nunca um "ok" sem prova: sem celular, fora da
janela de 24 h, o PDF que não baixou e a recusa do gateway voltam como `enviado: false`, com o porquê em português.

Fora da janela de 24 h a Meta só aceita modelo aprovado, e a conta ainda não tem modelo de FATURA (os aprovados falam
de usina e de manutenção): enquanto ele não existir, só recebe quem escreveu ao bot nas últimas 24 h.
"""

import logging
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
                  "horas, e ainda não há modelo de mensagem de fatura aprovado na Meta.")


def _porta(request: Request) -> None:
    if acessos.repasse(request) != "minhafatura":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Chave inválida.")


class _Link(BaseModel):
    url: str = Field(max_length=400)
    titulo: str = Field(min_length=1, max_length=60)


class _Documento(BaseModel):
    url: str = Field(max_length=400)
    nome: str = Field(min_length=1, max_length=120)


class _Envio(BaseModel):
    pessoa: str = Field(min_length=1, max_length=120)
    texto: str = Field(min_length=1, max_length=500)       # com o link, cabe na legenda do documento (1.024)
    link: _Link | None = None
    documento: _Documento | None = None
    #: o mesmo envio pedido de novo com a mesma chave não sai duas vezes (o gateway devolve o da primeira vez)
    chave: str | None = Field(None, min_length=1, max_length=80)


class _Saida(BaseModel):
    enviado: bool
    motivo: str | None = None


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
    if not automacoes.na_janela(db, user):
        return _Saida(enviado=False, motivo=FORA_DA_JANELA)
    telefone = user.telefone
    db.commit()                                             # solta a conexão enquanto o minhaFatura e o gateway respondem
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
    if not (r or {}).get("ok"):
        erro = str((r or {}).get("erro") or "sem resposta do gateway")[:200]
        return _Saida(enviado=False, motivo=f"O WhatsApp recusou a mensagem: {erro}")
    return _Saida(enviado=True)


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
