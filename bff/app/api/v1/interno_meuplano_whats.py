"""O meuPlano manda um WhatsApp a uma pessoa pelo bot do GS (14/12/2026: o gerente pede ao técnico as anotações de uma
tarefa e é avisado quando ele preenche ou atrasa).

Porta da máquina (`X-Sistema: meuplano` + `X-Chave-Interna`). A pessoa é a conta do GS (`gs_user_id`, o `subject` do
vínculo no meuPlano); o celular é o da conta, o meuPlano não escolhe número. Só sai DENTRO da janela de 24 h (texto
livre; fora dela a Meta exige modelo aprovado): fora, volta `enviado: false` com o porquê, e o meuPlano fica no push.
A mensagem entra na conversa do bot como fala dele (`assistente.aviso_na_conversa`): a resposta da pessoa ("as câmeras
pararam porque…") tem contexto, e o bot grava na tarefa pelo meuPlano, com o token dela.
"""
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.clients import whatsapp
from app.core.db import get_db
from app.models.user import User
from app.services import acessos, assistente, automacoes

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/interno/meuplano", tags=["interno · meuPlano"])


def _porta(request: Request) -> None:
    if acessos.repasse(request) != "meuplano":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Chave inválida.")


class _Envio(BaseModel):
    gs_user_id: int
    texto: str = Field(min_length=1, max_length=1500)
    chave: str | None = Field(None, min_length=1, max_length=80)


class _Saida(BaseModel):
    enviado: bool
    motivo: str | None = None


@router.post("/whatsapp", response_model=_Saida, dependencies=[Depends(_porta)])
async def enviar(b: _Envio, db: Session = Depends(get_db)) -> _Saida:
    user = db.get(User, b.gs_user_id)
    if user is None or not user.ativo:
        return _Saida(enviado=False, motivo="Sem conta ativa no Gestão Solar.")
    if not user.telefone:
        return _Saida(enviado=False, motivo="Sem celular cadastrado no Gestão Solar.")
    if not automacoes.na_janela(db, user):
        return _Saida(enviado=False, motivo="Fora da janela de 24 h do WhatsApp (não escreveu ao bot nas últimas 24 h).")
    telefone = user.telefone
    try:
        r = await whatsapp.enviar_conteudo(telefone=telefone, tipo="text", texto=b.texto, origem="meuplano",
                                           evento_em=datetime.now(UTC),
                                           idempotencia=f"meuplano:{b.chave}" if b.chave else None)
    except whatsapp.GatewayIndisponivel as exc:
        log.warning("meuplano_whats: o gateway não mandou para %s: %s", user.id, exc)
        return _Saida(enviado=False, motivo=f"O WhatsApp do Gestão Solar não mandou: {str(exc)[:200]}")
    if not (r or {}).get("ok"):
        return _Saida(enviado=False, motivo=f"O WhatsApp recusou: {str((r or {}).get('erro') or 'sem resposta')[:200]}")
    try:
        await assistente.aviso_na_conversa(db, user, b.texto)
    except Exception:                                      # noqa: BLE001 — a mensagem já saiu
        log.warning("meuplano_whats: não entrou na conversa de %s", user.id, exc_info=True)
    return _Saida(enviado=True)
