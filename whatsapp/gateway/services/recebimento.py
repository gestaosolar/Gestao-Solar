"""O que fazer com a entrega da Meta — depois de já ter respondido 200 a ela.

## A ordem, e por que ela é essa

1. gravar o corpo cru (`wa_webhook_eventos`) — um INSERT, milissegundos;
2. responder 200 à Meta;
3. processar.

Quem responde devagar é reenviado, e reenvio vira mensagem repetida no celular de alguém.
Quem processa antes de responder é lento por construção. Gravando primeiro, uma queda no
meio do passo 3 não perde nada: a linha fica com `processado_em` nulo e a varredura a retoma.

## Idempotência

`wamid` é UNIQUE. Reentrega da mesma mensagem não cria linha nova — e não é erro: é o
comportamento normal da Meta quando a resposta demora. Status repetido também não regride o
que já avançou (ver `models.mensagem.avanca`).

## Tipo não suportado não é mensagem perdida

Imagem, áudio e documento entram com o `tipo` preenchido e `texto` nulo. Quem exibe escreve
"Áudio — não exibido nesta fase". Descartar aqui apagaria do histórico uma mensagem que o
cliente mandou, e ninguém saberia que ela existiu.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from gateway.core import cripto
from gateway.core.telefone import normalizar
from gateway.meta import payload as parser
from gateway.models.mensagem import ContatoDaCaixa, Mensagem, WebhookEvento, avanca
from gateway.services import caixa, contas

log = logging.getLogger(__name__)

#: Quantos eventos pendentes a varredura pega por volta. Teto para uma fila acumulada não
#: virar uma transação gigante que trava o resto.
LOTE_DA_VARREDURA = 50


def guardar(db: Session, corpo: dict[str, Any]) -> WebhookEvento:
    """Grava a entrega crua e devolve a linha. É o que acontece ANTES do 200."""
    # num número pessoal, a mensagem de contato que a dona não liberou sai do evento antes de ele tocar o disco
    evento = WebhookEvento(corpo=caixa.antes_de_guardar(db, corpo))
    db.add(evento)
    db.commit()
    db.refresh(evento)
    return evento


def _aplicar_mensagem(db: Session, m: parser.MensagemRecebida, donas: dict[str, int]) -> bool:
    """Grava a mensagem recebida. Devolve `True` quando ela é nova."""
    existente = db.scalar(select(Mensagem).where(Mensagem.wamid == m.wamid))
    if existente is not None:
        # Reentrega: atualiza só o que pode ter chegado depois (o nome do perfil costuma
        # vir na segunda). Não toca em texto nem em hora — a primeira versão é a boa.
        if m.nome_perfil and not existente.nome_perfil and existente.gs_user_id is None:
            existente.nome_perfil = m.nome_perfil
        return False

    return _na_caixa_se_pessoal(db, donas, Mensagem(
            wamid=m.wamid,
            direcao="entrada",
            phone_number_id=m.phone_number_id,
            wa_id=m.wa_id,
            telefone=_telefone(m.wa_id),
            nome_perfil=m.nome_perfil,
            tipo=m.tipo,
            texto=m.texto,
            midia=m.midia,
            botao=m.botao,
            ocorrida_em=m.ocorrida_em,
            # Mensagem recebida não tem status de entrega: ela chegou. `lida` seria mentira
            # (ninguém do lado de cá leu ainda) e `pendente` faria a tela cobrar um envio.
            status="recebida",
            status_em=m.ocorrida_em,
        ))


def _na_caixa_se_pessoal(db: Session, donas: dict[str, int], m: Mensagem) -> bool:
    """Grava; pelo número pessoal de alguém, na caixa DELA (cifrada), e não no caminho do bot. E só se ela liberou o
    contato: a de contato não liberado não é guardada (`False`). `guardar` já a tirou do evento; aqui é a segunda
    conferência, para a liberação tirada entre a chegada e o processamento."""
    dona = donas.get(m.phone_number_id or "")
    if dona is not None:
        if not caixa.esta_liberado(db, dona, m.phone_number_id, m.wa_id):
            return False
        caixa.lacrar(m, dona)
    db.add(m)
    return True


def _aplicar_eco(db: Session, e: parser.Eco, donas: dict[str, int]) -> bool:
    """O técnico mandou pelo celular: entra como SAÍDA, já enviada, com origem `celular`.

    Idempotente pelo `wamid`, como a recebida. `enviada` e não `pendente`: ela já saiu do
    aparelho, e os status que vierem depois (entregue, lida) só avançam a partir daí.
    """
    if db.scalar(select(Mensagem.id).where(Mensagem.wamid == e.wamid)) is not None:
        return False
    return _na_caixa_se_pessoal(db, donas, Mensagem(
            wamid=e.wamid,
            direcao="saida",
            phone_number_id=e.phone_number_id,
            wa_id=e.wa_id,
            telefone=_telefone(e.wa_id),
            tipo=e.tipo,
            texto=e.texto,
            midia=e.midia,
            ocorrida_em=e.ocorrida_em,
            status="enviada",
            status_em=e.ocorrida_em,
            origem="celular",
        ))


def _aplicar_historico(db: Session, h: parser.DoHistorico, donas: dict[str, int]) -> bool:
    """O histórico do celular entra só na caixa da dona do número; num número que não é pessoal, é descartado."""
    if h.phone_number_id not in donas:
        return False
    if db.scalar(select(Mensagem.id).where(Mensagem.wamid == h.wamid)) is not None:
        return False
    return _na_caixa_se_pessoal(db, donas, Mensagem(
        wamid=h.wamid, direcao=h.direcao, phone_number_id=h.phone_number_id, wa_id=h.wa_id,
        telefone=_telefone(h.wa_id), tipo=h.tipo, texto=h.texto, midia=h.midia, ocorrida_em=h.ocorrida_em,
        status="recebida" if h.direcao == "entrada" else "enviada", status_em=h.ocorrida_em, origem="historico",
    ))


def _aplicar_agenda(db: Session, a: parser.DaAgenda, donas: dict[str, int]) -> bool:
    """O contato da agenda do celular entra (cifrado) na caixa da dona do número; a mudança mais nova vence."""
    dona = donas.get(a.phone_number_id or "")
    if dona is None:
        return False
    contato = caixa.chave(a.numero)
    atual = db.scalar(select(ContatoDaCaixa).where(
        ContatoDaCaixa.gs_user_id == dona, ContatoDaCaixa.phone_number_id == a.phone_number_id,
        ContatoDaCaixa.contato == contato))
    if atual is not None:
        de = atual.atualizado_em if atual.atualizado_em.tzinfo else atual.atualizado_em.replace(tzinfo=UTC)
        if de > a.ocorrida_em:
            return False
    if a.remover:
        if atual is None:
            return False
        if atual.liberado:      # saiu da agenda, mas a conversa segue liberada: fica a linha, sem o nome
            atual.nome_cifrado, atual.atualizado_em = None, a.ocorrida_em
        else:
            db.delete(atual)
    elif atual is None:
        db.add(ContatoDaCaixa(gs_user_id=dona, phone_number_id=a.phone_number_id, contato=contato,
                              nome_cifrado=cripto.cifrar_da_pessoa(dona, a.nome), atualizado_em=a.ocorrida_em))
    else:
        atual.nome_cifrado, atual.atualizado_em = cripto.cifrar_da_pessoa(dona, a.nome), a.ocorrida_em
    db.flush()   # a sessão não dá flush sozinha, e a agenda inteira vem num evento só: o mesmo contato pode repetir
    return True


def _telefone(wa_id: str) -> str | None:
    try:
        return normalizar(wa_id)
    except ValueError:
        # `wa_id` que não vira E.164 (número de outro país, por exemplo) fica sem telefone:
        # a conversa continua chaveada pelo `wa_id`, que é o que a Meta usa.
        return None


def _aplicar_status(db: Session, s: parser.AvisoDeStatus) -> None:
    mensagem = db.scalar(select(Mensagem).where(Mensagem.wamid == s.wamid))
    if mensagem is None:
        # Status de mensagem que não é nossa (outro sistema usando o mesmo número) — não é
        # erro, e criar linha aqui inventaria uma mensagem que este gateway nunca mandou.
        return
    if not avanca(mensagem.status, s.status):
        return
    mensagem.status = s.status
    mensagem.status_em = s.ocorrida_em
    if s.status == "falhou":
        mensagem.erro_codigo = s.erro_codigo
        mensagem.erro_detalhe = s.erro_detalhe


def processar(db: Session, evento: WebhookEvento) -> dict[str, int]:
    """Aplica uma entrega. Idempotente: rodar duas vezes não duplica nada."""
    contagem = {"mensagens": 0, "novas": 0, "status": 0, "ecos": 0, "desconectadas": 0, "historico": 0,
                "agenda": 0}
    try:
        leitura = parser.ler(evento.corpo or {})
        donas = caixa.donas(db, caixa.numeros_do_corpo(evento.corpo or {}))
        for m in leitura.mensagens:
            contagem["mensagens"] += 1
            if _aplicar_mensagem(db, m, donas):
                contagem["novas"] += 1
        for s in leitura.status:
            contagem["status"] += 1
            _aplicar_status(db, s)
        for e in leitura.ecos:
            if _aplicar_eco(db, e, donas):
                contagem["ecos"] += 1
        for h in leitura.historico:
            if _aplicar_historico(db, h, donas):
                contagem["historico"] += 1
        for a in leitura.agenda:
            if _aplicar_agenda(db, a, donas):
                contagem["agenda"] += 1
        # O evento cru guardado perde o conteúdo do que veio por número pessoal: a caixa é a única cópia, e cifrada.
        if donas:
            evento.corpo = caixa.sem_o_privado(evento.corpo, set(donas))
        for aviso in leitura.contas:
            contagem["desconectadas"] += contas.aplicar_aviso(db, aviso)

        evento.processado_em = datetime.now(UTC)
        evento.erro = None
        evento.tentativas = (evento.tentativas or 0) + 1
        # O commit DENTRO do try: é nele que o INSERT acontece, e um erro de banco aqui
        # (a coluna curta para o `wamid` de 82 caracteres, 10/2026) escapava, deixava o
        # evento com `tentativas=0` e derrubava a volta inteira da varredura.
        db.commit()
    except Exception as exc:  # noqa: BLE001 — a varredura tenta de novo
        db.rollback()
        evento.tentativas = (evento.tentativas or 0) + 1
        evento.erro = f"{type(exc).__name__}: {exc}"[:500]
        log.exception("webhook: falha ao processar evento %s", evento.id)
        db.commit()
    return contagem


MAX_TENTATIVAS = 10


def varrer(db: Session, limite: int = LOTE_DA_VARREDURA) -> int:
    """Reprocessa o que ficou para trás. Devolve quantos eventos foram tocados.

    É a rede de segurança do processamento em segundo plano: deploy no meio, exceção, banco
    fora do ar por um instante. Sem ela, a mensagem do cliente ficaria gravada e invisível.
    """
    pendentes = list(
        db.scalars(
            select(WebhookEvento)
            # Um evento que falha sempre não pode ocupar o lote para sempre: depois de
            # MAX_TENTATIVAS ele fica de lado (com o erro gravado) e os outros andam.
            .where(WebhookEvento.processado_em.is_(None), WebhookEvento.tentativas < MAX_TENTATIVAS)
            .order_by(WebhookEvento.id)
            .limit(limite)
        ).all()
    )
    for evento in pendentes:
        processar(db, evento)
    return len(pendentes)
