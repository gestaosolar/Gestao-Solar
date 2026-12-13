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
from app.models.user import User
from app.services import acessos, automacoes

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
