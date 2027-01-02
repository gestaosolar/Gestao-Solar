"""A caixa pessoal do WhatsApp pela porta dos sistemas (01/12/2026): o meuPlano (o help-desk) lê, publica, liga e
manda, SEMPRE em nome de quem está com a tela aberta e só da caixa DELA.

A prova é a da porta dos sistemas (`interno_sistemas.pessoa`: a chave do sistema e a pessoa com a sessão do passe),
com uma exigência a mais: aqui a sessão do passe (`X-Sessao-GS`) é obrigatória, sem a transição dos 60 dias. A caixa é
do `X-Usuario-GS`, e nenhuma rota aceita o id de outra pessoa: a mensagem que não é dela é 404, a mesma de "não
existe". Só o meuPlano entra (é o help-desk). Contrato no `docs/CONTRATO_SISTEMAS.md`.
"""
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1 import interno_sistemas as porta
from app.clients import whatsapp as gateway
from app.core.db import get_db
from app.models.user import User
from app.services import caixa_pessoal

router = APIRouter(prefix="/api/v1/interno/caixa", tags=["interno · caixa pessoal"])
_NAO = "Mensagem não encontrada."


def dona(request: Request, db: Session = Depends(get_db)) -> User:
    quem = porta.sistema(request)
    # Só o meuPlano (o help-desk): o meuGuarda, o meuWatt e o TermoVision não têm o que fazer com a caixa de ninguém.
    if quem != "meuplano" or not (request.headers.get("x-sessao-gs") or "").strip():
        raise HTTPException(status.HTTP_404_NOT_FOUND, porta._NAO)
    return porta.pessoa(db, request, quem, o_que="a própria caixa do WhatsApp")


def _do_gateway(exc: gateway.GatewayIndisponivel) -> HTTPException:
    if exc.status in (404, 409):
        return HTTPException(exc.status, str(exc))
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))


@router.get("/conversas")
async def conversas(db: Session = Depends(get_db), u: User = Depends(dona)) -> list[dict]:
    try:
        lista = await gateway.caixa_conversas(u.id)
    except gateway.GatewayIndisponivel as exc:
        raise _do_gateway(exc) from exc
    # Só as conversas dos contatos que ELA liberou existem (02/01/2027): as outras o gateway nem guarda.
    ligadas = caixa_pessoal.ligacoes(db, u.id)
    return [{**c, "ligacao": ({"assunto_id": a} if (a := ligadas.get(
        (c["phone_number_id"], c.get("contato") or c["wa_id"]))) else None)} for c in lista]


@router.get("/conversas/{phone_number_id}/{wa_id}/mensagens")
async def mensagens(phone_number_id: str, wa_id: str, antes: int | None = None, limite: int = 50,
                    u: User = Depends(dona)) -> list[dict]:
    try:
        return await gateway.caixa_mensagens(u.id, phone_number_id, wa_id, antes=antes, limite=limite)
    except gateway.GatewayIndisponivel as exc:
        raise _do_gateway(exc) from exc


class PublicarIn(BaseModel):
    mensagem_ids: list[int] = Field(min_length=1, max_length=500)
    assunto_id: str = Field(min_length=1, max_length=64)


@router.post("/publicar")
async def publicar(corpo: PublicarIn, u: User = Depends(dona)) -> list[dict]:
    """As mensagens escolhidas, inteiras, para o meuPlano gravar no assunto. Tudo ou nada: uma que não é dela = 404."""
    try:
        return await gateway.caixa_ler(u.id, corpo.mensagem_ids)
    except gateway.GatewayIndisponivel as exc:
        raise _do_gateway(exc) from exc


class LigarIn(BaseModel):
    phone_number_id: str = Field(min_length=1, max_length=40)
    wa_id: str = Field(min_length=1, max_length=32)
    assunto_id: str = Field(min_length=1, max_length=64)


@router.put("/ligacoes")
async def ligar(corpo: LigarIn, db: Session = Depends(get_db), u: User = Depends(dona)) -> list[dict]:
    """Ela manda a conversa de um contato para este assunto (libera o contato, se ainda não estava). Devolve o que o
    gateway já guardava da conversa; a de um contato recém-liberado volta vazia, e o que chegar vai pelo empurrão."""
    try:
        if await caixa_pessoal.ligar(db, u.id, corpo.phone_number_id, corpo.wa_id, corpo.assunto_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversa não encontrada.")
        return await gateway.caixa_mensagens(u.id, corpo.phone_number_id, corpo.wa_id, tudo=True)
    except gateway.GatewayIndisponivel as exc:
        if exc.status == 404:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversa não encontrada.") from exc
        raise _do_gateway(exc) from exc


@router.delete("/ligacoes/{phone_number_id}/{wa_id}", status_code=204)
async def desligar(phone_number_id: str, wa_id: str, db: Session = Depends(get_db), u: User = Depends(dona)) -> None:
    """Tira a liberação do contato: para de ir ao assunto e o gateway apaga o que guardava dele."""
    try:
        await caixa_pessoal.desligar(db, u.id, phone_number_id, wa_id)
    except gateway.GatewayIndisponivel as exc:
        if exc.status == 404:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversa não encontrada.") from exc
        raise _do_gateway(exc) from exc


class EnviarIn(BaseModel):
    phone_number_id: str = Field(min_length=1, max_length=40)
    wa_id: str = Field(min_length=1, max_length=32)
    texto: str = Field(min_length=1, max_length=4096)


@router.post("/enviar")
async def enviar(corpo: EnviarIn, u: User = Depends(dona)) -> dict:
    try:
        return await gateway.caixa_enviar(u.id, corpo.phone_number_id, corpo.wa_id, corpo.texto)
    except gateway.GatewayIndisponivel as exc:
        raise _do_gateway(exc) from exc


@router.get("/midia/{mensagem_id}")
async def midia(mensagem_id: int, u: User = Depends(dona)) -> Response:
    try:
        conteudo, tipo = await gateway.caixa_midia(u.id, mensagem_id)
    except gateway.GatewayIndisponivel as exc:
        if exc.status == 404:
            raise HTTPException(status.HTTP_404_NOT_FOUND, _NAO) from exc
        raise _do_gateway(exc) from exc
    return Response(content=conteudo, media_type=tipo or "application/octet-stream")
