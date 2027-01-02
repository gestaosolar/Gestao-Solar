"""Avisar o BFF de que chegou mensagem.

O gateway não sabe quem é cliente, nem o que responder — isso é regra de negócio, e mora no
BFF. Aqui ele só empurra o fato: "chegou isto, deste número".

Melhor esforço, com marca no banco. A falha não derruba o recebimento (a mensagem já está
gravada) e não se perde: `notificada_bff_em` fica nulo e a varredura tenta de novo. É a
mesma escolha do webhook — quem garante é o estado no banco, não a chamada.

Sem `BFF_URL` configurada, nada é tentado e as mensagens ficam marcadas como avisadas. É o
estado correto enquanto o motor do outro lado não existe: sem isso, toda mensagem recebida
acumularia uma tentativa de rede a cada volta, para sempre.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from gateway.core.config import get_settings
from gateway.core.seguranca import CABECALHO_CHAVE_INTERNA
from gateway.models.mensagem import Mensagem

log = logging.getLogger(__name__)

TIMEOUT_S = 10.0
CAMINHO = "/api/v1/interno/whatsapp/evento"
CAMINHO_STATUS = "/api/v1/interno/whatsapp/status"
LOTE = 50


def _corpo(m: Mensagem) -> dict:
    return {
        "id": m.id,
        "wamid": m.wamid,
        "wa_id": m.wa_id,
        "telefone": m.telefone,
        "nome_perfil": m.nome_perfil,
        "tipo": m.tipo,
        "texto": m.texto,
        "ocorrida_em": m.ocorrida_em.isoformat() if m.ocorrida_em else None,
        # Só o que diz o que é o arquivo; o id da Meta fica aqui (o BFF pede o arquivo por
        # `/interno/mensagens/{id}/midia`).
        "midia": {k: v for k, v in m.midia.items() if k != "id"} if m.midia else None,
        "botao": m.botao,
    }


#: Um aviso por vez: o webhook avisa na hora e a varredura avisa o que sobrou — sem a trava,
#: os dois pegariam a mesma mensagem e o bot responderia em dobro.
_AVISANDO = asyncio.Lock()


async def avisar_pendentes(db: Session, limite: int = LOTE) -> int:
    """Manda ao BFF o que ele ainda não viu. Devolve quantas mensagens foram avisadas."""
    async with _AVISANDO:
        return await _avisar_pendentes(db, limite)


async def _avisar_pendentes(db: Session, limite: int) -> int:
    s = get_settings()
    pendentes = list(
        db.scalars(
            select(Mensagem)
            .where(
                Mensagem.direcao == "entrada",
                Mensagem.notificada_bff_em.is_(None),
                # a caixa pessoal NUNCA vai ao bot (`avisar_caixa_pendentes`, sem conteúdo)
                Mensagem.gs_user_id.is_(None),
            )
            .order_by(Mensagem.id)
            .limit(limite)
        ).all()
    )
    if not pendentes:
        return 0

    if not s.bff_url or not s.whatsapp_chave_interna:
        # Nada para onde avisar: marca como avisadas para a varredura não ficar tentando a
        # mesma coisa a cada volta. A mensagem continua no banco, inteira.
        agora = datetime.now(UTC)
        for m in pendentes:
            m.notificada_bff_em = agora
        db.commit()
        return 0

    url = s.bff_url.rstrip("/") + CAMINHO
    enviadas = 0
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as cliente:
        for m in pendentes:
            try:
                r = await cliente.post(
                    url,
                    json=_corpo(m),
                    headers={CABECALHO_CHAVE_INTERNA: s.whatsapp_chave_interna},
                )
                r.raise_for_status()
            except httpx.HTTPError as e:
                # Fica pendente de propósito: a próxima volta tenta de novo.
                log.warning("aviso ao BFF falhou (mensagem %s): %s", m.id, e)
                continue
            m.notificada_bff_em = datetime.now(UTC)
            enviadas += 1
    db.commit()
    return enviadas


# ── o que aconteceu com o que NÓS mandamos ──────────────────────────────────


def _corpo_status(m: Mensagem) -> dict:
    return {
        "wamid": m.wamid,
        "status": m.status,
        "erro_codigo": m.erro_codigo,
        "erro_detalhe": m.erro_detalhe,
        "ocorrida_em": m.status_em.isoformat() if m.status_em else None,
    }


async def avisar_status_pendentes(db: Session, limite: int = LOTE) -> int:
    """Repassa ao BFF a trilha de entrega das mensagens que SAÍRAM daqui.

    É o que faz o log de notificações responder "foi entregue?" e "foi lida?" em vez de
    parar em "mandei". A Meta avisa isso pelo mesmo webhook, em entregas separadas e fora
    de ordem, e o gateway já as grava em `wa_mensagens.status`.

    **Sem coluna nova:** o critério de pendência é `status_em > notificada_bff_em`. Como
    cada avanço de status atualiza `status_em`, a mesma mensagem volta a ser pendente a
    cada mudança — e uma coluna a mais só repetiria essa informação.
    """
    s = get_settings()
    pendentes = list(
        db.scalars(
            select(Mensagem)
            .where(
                Mensagem.direcao == "saida",
                Mensagem.wamid.is_not(None),
                Mensagem.status_em.is_not(None),
                Mensagem.gs_user_id.is_(None),
                (Mensagem.notificada_bff_em.is_(None))
                | (Mensagem.status_em > Mensagem.notificada_bff_em),
            )
            .order_by(Mensagem.status_em)
            .limit(limite)
        ).all()
    )
    if not pendentes:
        return 0

    if not s.bff_url or not s.whatsapp_chave_interna:
        agora = datetime.now(UTC)
        for m in pendentes:
            m.notificada_bff_em = agora
        db.commit()
        return 0

    url = s.bff_url.rstrip("/") + CAMINHO_STATUS
    enviadas = 0
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as cliente:
        for m in pendentes:
            try:
                r = await cliente.post(
                    url,
                    json=_corpo_status(m),
                    headers={CABECALHO_CHAVE_INTERNA: s.whatsapp_chave_interna},
                )
                if r.status_code >= 400:
                    log.warning("BFF recusou o status de %s: %s", m.wamid, r.status_code)
                    continue
            except httpx.HTTPError as e:
                log.warning("não deu para avisar o status de %s: %s", m.wamid, e)
                continue
            m.notificada_bff_em = datetime.now(UTC)
            enviadas += 1
    db.commit()
    return enviadas


# ── a caixa pessoal: só o FATO, sem o conteúdo ──────────────────────────────

CAMINHO_CAIXA = "/api/v1/interno/whatsapp/caixa"


async def avisar_caixa_pendentes(db: Session, limite: int = 200) -> int:
    """Avisa o BFF de que entrou mensagem na caixa de alguém (entrada, eco do celular, histórico, envio dela): só o id,
    a dona, o número e o contato. É o que faz a conversa LIGADA a um assunto do help-desk chegar lá; o BFF pede o
    conteúdo pela porta da caixa quando há ligação, e responde quais ids tratou (os outros voltam na próxima volta)."""
    async with _AVISANDO:
        s = get_settings()
        pendentes = list(db.scalars(
            select(Mensagem)
            .where(Mensagem.gs_user_id.is_not(None), Mensagem.notificada_bff_em.is_(None),
                   Mensagem.wamid.is_not(None))
            .order_by(Mensagem.id).limit(limite)
        ).all())
        if not pendentes:
            return 0
        agora = datetime.now(UTC)
        if not s.bff_url or not s.whatsapp_chave_interna:
            for m in pendentes:
                m.notificada_bff_em = agora
            db.commit()
            return 0
        corpo = {"mensagens": [{"id": m.id, "gs_user_id": m.gs_user_id, "phone_number_id": m.phone_number_id,
                                "wa_id": m.wa_id, "contato": m.telefone or m.wa_id} for m in pendentes]}
        try:
            async with httpx.AsyncClient(timeout=60) as cliente:
                r = await cliente.post(s.bff_url.rstrip("/") + CAMINHO_CAIXA, json=corpo,
                                       headers={CABECALHO_CHAVE_INTERNA: s.whatsapp_chave_interna})
                r.raise_for_status()
                tratadas = set(r.json().get("tratadas") or [])
        except (httpx.HTTPError, ValueError) as e:
            log.warning("aviso da caixa ao BFF falhou: %s", e)
            return 0
        for m in pendentes:
            if m.id in tratadas:
                m.notificada_bff_em = agora
        db.commit()
        return len(tratadas)
