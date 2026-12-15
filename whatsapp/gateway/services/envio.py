"""Mandar mensagem — e deixar registro do que aconteceu, inclusive quando falha.

A linha nasce `pendente` ANTES da chamada à Meta. Se a Graph recusar, ela vira `falhou` com
o código e a frase; se a rede cair no meio, ela fica `pendente` e alguém consegue ver que
houve tentativa. Gravar só depois do sucesso deixaria o pior caso — o envio que ninguém
sabe se saiu — sem rastro nenhum.

O `wamid` só existe depois de a Meta aceitar, e é por ele que os avisos de status voltam
(`enviada → entregue → lida`). Entre a resposta da Graph e o primeiro status pode passar um
tempo; a mensagem fica `enviada`, que é a verdade: saiu daqui, ninguém confirmou entrega.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from gateway.core.telefone import TelefoneInvalido, normalizar
from gateway.meta import graph
from gateway.models.mensagem import Mensagem
from gateway.services import credenciais


class EnvioIndisponivel(RuntimeError):
    """Sem credencial gravada. A rota responde 503 com esta frase, não 500."""


@dataclass
class Envio:
    id: int
    ok: bool
    wamid: str | None
    status: str
    erro: str | None


async def enviar_template(
    db: Session,
    *,
    telefone: str,
    template: str,
    parametros: list[str],
    idioma: str = "pt_BR",
    origem: str | None = None,
    idempotencia: str | None = None,
    imagem: str | None = None,
    botao_url: str | None = None,
) -> Envio:
    return await _registrar_e_enviar(
        db, telefone, tipo="template", template=template,
        texto=" · ".join(str(p) for p in [*parametros, *([botao_url] if botao_url else [])]) or None, origem=origem, idempotencia=idempotencia,
        chamada=lambda cred, destino: graph.enviar_template(
            token=cred.token or "", phone_number_id=cred.phone_number_id or "", telefone=destino,
            template=template, parametros=parametros, idioma=idioma, imagem=imagem, botao_url=botao_url),
    )


async def enviar_conteudo(
    db: Session, *, telefone: str, tipo: str, conteudo: dict, texto: str | None, origem: str | None = None,
    idempotencia: str | None = None,
) -> Envio:
    """Texto, documento ou imagem — a RESPOSTA do assistente (janela de 24 h)."""
    return await _registrar_e_enviar(
        db, telefone, tipo=tipo, template=None, texto=texto, origem=origem, idempotencia=idempotencia,
        chamada=lambda cred, destino: graph.enviar_conteudo(
            token=cred.token or "", phone_number_id=cred.phone_number_id or "", telefone=destino,
            tipo=tipo, conteudo=conteudo),
    )


def credencial_de_envio(db: Session):
    cred = credenciais.em_uso(db)
    if not cred.envio_pronto:
        raise EnvioIndisponivel(
            "WhatsApp ainda não configurado: cadastre o token e o número na tela de "
            "administração do WhatsApp, no painel."
        )
    return cred


def _ja_pedido(m: Mensagem) -> Envio:
    """A mensagem da primeira vez com esta chave, como foi (`pendente` = PODE ter saído: quem chama não repete)."""
    return Envio(id=m.id, ok=m.status not in ("falhou", "pendente"), wamid=m.wamid, status=m.status,
                 erro=m.erro_detalhe if m.status == "falhou" else (
                     "esta chave já foi pedida e não se sabe se saiu" if m.status == "pendente" else None))


async def _registrar_e_enviar(db: Session, telefone: str, *, tipo: str, template: str | None,
                              texto: str | None, origem: str | None, chamada,
                              idempotencia: str | None = None) -> Envio:
    cred = credencial_de_envio(db)
    if idempotencia and (ja := db.scalar(select(Mensagem).where(Mensagem.idempotencia == idempotencia))):
        return _ja_pedido(ja)
    try:
        destino = normalizar(telefone)
    except TelefoneInvalido as exc:
        raise ValueError(str(exc)) from exc
    if not destino:
        raise ValueError("Telefone vazio.")
    agora = datetime.now(UTC)
    mensagem = Mensagem(
        direcao="saida",
        wa_id=destino.lstrip("+"),
        telefone=destino,
        tipo=tipo,
        template=template,
        texto=texto,
        ocorrida_em=agora,
        status="pendente",
        status_em=agora,
        origem=origem,
        idempotencia=idempotencia,
    )
    db.add(mensagem)
    try:
        db.commit()
    except IntegrityError:                                 # o mesmo pedido, ao mesmo tempo, por outro caminho
        db.rollback()
        ja = db.scalar(select(Mensagem).where(Mensagem.idempotencia == idempotencia))
        if ja is None:
            raise
        return _ja_pedido(ja)
    db.refresh(mensagem)

    r = await chamada(cred, destino)

    if r.ok:
        mensagem.wamid = r.wamid
        mensagem.status = "enviada"
    else:
        mensagem.status = "falhou"
        mensagem.erro_codigo = r.erro_codigo
        mensagem.erro_detalhe = r.erro_detalhe
    mensagem.status_em = datetime.now(UTC)
    db.commit()

    return Envio(
        id=mensagem.id,
        ok=r.ok,
        wamid=mensagem.wamid,
        status=mensagem.status,
        erro=mensagem.erro_detalhe,
    )
