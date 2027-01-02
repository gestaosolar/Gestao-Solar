"""A CAIXA PESSOAL: o WhatsApp de cada pessoa é só dela (regra do dono, 01/12/2026).

**Por padrão o sistema não lê nada** (regra do dono, 02/01/2027: "o usuário só fala o que pode ser lido pelo sistema").
A mensagem que passa pelo número pessoal de alguém só é guardada se ELA liberou aquele contato (`ContatoDaCaixa.
liberado`, pela tela Meu WhatsApp ou pelo bot). A do contato não liberado é tirada do evento ANTES de ele ser gravado
(`antes_de_guardar`): não toca o disco, e fica só o número e o nome do contato, para ela o achar na lista. Não há o que
ler, nem para quem administra o servidor.

A conversa liberada fica cifrada com a chave DA PESSOA (`cripto.cifrar_da_pessoa`), as colunas em claro nulas, e o
evento cru perde o conteúdo depois de processado (`sem_o_privado`). Ela não vai a `assistente.atender`, ao Log do bot
nem às telas da plataforma ou do gerente: sai daqui para o help-desk do meuPlano que a pessoa escolheu (pelo BFF, que
pede com o id dela). Tirar a liberação apaga daqui o que estava guardado daquele contato.

Toda função recebe o `gs_user_id` da DONA, e a mensagem de outra pessoa (ou que não existe) é `None`, a mesma resposta:
quem chama não descobre que ela existe. O id vem do BFF, que o tira da sessão da pessoa.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from gateway.core import cripto
from gateway.core.telefone import normalizar
from gateway.meta import graph
from gateway.models.conta import Conta
from gateway.models.mensagem import ContatoDaCaixa, Mensagem

log = logging.getLogger(__name__)

JANELA = timedelta(hours=24)
#: a linha que não veio da agenda (quem escreveu, ou o número que ela digitou): qualquer mudança da agenda vence
_SEM_AGENDA = datetime.fromtimestamp(0, UTC)
#: o que FICA no evento cru da Meta num número pessoal; todo o resto sai. Lista positiva (24/12/2026): a de
#: antes ("messages", "message_echoes", "history", "contacts") deixava a agenda do `smb_app_state_sync` em claro
_PUBLICO = ("messaging_product", "metadata", "statuses")


def donas(db: Session, phone_number_ids: set[str]) -> dict[str, int]:
    """Os números pessoais entre estes, com a dona de cada um."""
    if not phone_number_ids:
        return {}
    return dict(db.execute(
        select(Conta.phone_number_id, Conta.gs_user_id).where(Conta.phone_number_id.in_(phone_number_ids))
    ).all())


def chave(numero: Any) -> str:
    """O contato como a caixa o guarda: o telefone normalizado (+55…, com o 9) ou, de outro país, só os dígitos."""
    digitos = "".join(d for d in str(numero or "") if d.isdigit())
    try:
        return normalizar(digitos) or digitos
    except ValueError:
        return digitos


def esta_liberado(db: Session, gs_user_id: int, phone_number_id: str | None, numero: Any) -> bool:
    return db.scalar(select(ContatoDaCaixa.id).where(
        ContatoDaCaixa.gs_user_id == gs_user_id, ContatoDaCaixa.phone_number_id == phone_number_id,
        ContatoDaCaixa.contato == chave(numero), ContatoDaCaixa.liberado.is_(True))) is not None


def _dicts(valor: Any) -> list[dict[str, Any]]:
    return [x for x in valor if isinstance(x, dict)] if isinstance(valor, list) else []


def antes_de_guardar(db: Session, corpo: Any) -> Any:
    """O evento como ele pode ser GRAVADO: num número pessoal, só com o que é de contato liberado pela dona.

    Roda antes do primeiro INSERT do evento cru: a mensagem de contato não liberado não chega ao banco (nem à versão
    antiga da linha, nem ao WAL). Do contato que escreveu fica o número e o nome do perfil, na lista dela. Se o filtro
    falhar, nada do número pessoal é guardado (`sem_o_privado`) e o log grita: privacidade antes de completude.
    Sem commit: quem chama grava o evento na mesma transação.
    """
    try:
        pessoais = donas(db, numeros_do_corpo(corpo))
    except Exception:  # noqa: BLE001 — sem saber de quem é o número, segue como veio; `processar` confere de novo
        log.exception("caixa: não deu para ver de quem é o número do evento")
        db.rollback()
        return corpo
    if not pessoais:
        return corpo
    try:
        novo, vistos = _so_o_liberado(db, corpo, pessoais)
    except Exception:  # noqa: BLE001
        log.exception("caixa: o filtro do que foi liberado falhou; nada do número pessoal foi guardado")
        db.rollback()
        return sem_o_privado(corpo, set(pessoais))
    _registrar(db, pessoais, vistos)
    return novo


def _so_o_liberado(db: Session, corpo: Any, pessoais: dict[str, int]):
    novo = json.loads(json.dumps(corpo))
    liberados = {(c.phone_number_id, c.contato) for c in db.scalars(select(ContatoDaCaixa).where(
        ContatoDaCaixa.gs_user_id.in_(set(pessoais.values())), ContatoDaCaixa.liberado.is_(True)))}
    vistos: dict[tuple[str, str], str | None] = {}
    for entry in _dicts(novo.get("entry")):
        for change in _dicts(entry.get("changes")):
            valor = change.get("value")
            meta = valor.get("metadata") if isinstance(valor, dict) else None
            pn = str(meta.get("phone_number_id") or "") if isinstance(meta, dict) else ""
            if pn not in pessoais:
                continue
            perfis = {str(c.get("wa_id") or ""): (c.get("profile") or {}).get("name")
                      for c in _dicts(valor.get("contacts")) if isinstance(c.get("profile"), dict)}

            def fica(numero: Any, pn: str = pn, perfis: dict = perfis) -> bool:
                k = (pn, chave(numero))
                if not k[1]:
                    return False
                nome = perfis.get(str(numero or ""))
                if k in liberados:
                    if nome:                     # o liberado que não está na agenda ganha o nome do perfil na lista
                        vistos[k] = nome
                    return True
                vistos[k] = nome or vistos.get(k)
                return False

            if isinstance(valor.get("messages"), list):
                valor["messages"] = [m for m in _dicts(valor["messages"]) if fica(m.get("from"))]
            if isinstance(valor.get("message_echoes"), list):
                valor["message_echoes"] = [e for e in _dicts(valor["message_echoes"]) if fica(e.get("to"))]
            for bloco in _dicts(valor.get("history")):
                if isinstance(bloco.get("threads"), list):
                    bloco["threads"] = [c for c in _dicts(bloco["threads"]) if fica(c.get("id"))]
            if isinstance(valor.get("contacts"), list):
                valor["contacts"] = [c for c in _dicts(valor["contacts"]) if (pn, chave(c.get("wa_id"))) in liberados]
    return novo, vistos


def _registrar(db: Session, pessoais: dict[str, int], vistos: dict[tuple[str, str], str | None]) -> None:
    """Quem escreveu (ou recebeu) e não está liberado entra na lista da dona: o número e, se veio, o nome do perfil."""
    if not vistos:
        return

    def gravar(itens) -> None:
        with db.begin_nested():
            ja = {(c.phone_number_id, c.contato): c for c in db.scalars(select(ContatoDaCaixa).where(
                ContatoDaCaixa.gs_user_id.in_(set(pessoais.values())),
                ContatoDaCaixa.contato.in_({k[1] for k, _ in itens})))}
            for (pn, contato), nome in itens:
                atual = ja.get((pn, contato))
                cifrado = cripto.cifrar_da_pessoa(pessoais[pn], nome) if nome else None
                if atual is None:
                    db.add(ContatoDaCaixa(gs_user_id=pessoais[pn], phone_number_id=pn, contato=contato,
                                          nome_cifrado=cifrado, atualizado_em=_SEM_AGENDA))
                elif cifrado and not atual.nome_cifrado:
                    atual.nome_cifrado = cifrado
            db.flush()

    itens = list(vistos.items())
    try:
        gravar(itens)
    except IntegrityError:
        # outra entrega gravou o mesmo contato no mesmo instante (o histórico chega em dezenas de eventos juntos)
        for item in itens:
            try:
                gravar([item])
            except IntegrityError:
                pass


def lacrar(m: Mensagem, gs_user_id: int) -> None:
    """Passa o conteúdo da mensagem para a caixa da dona: cifrado com a chave dela, as colunas em claro nulas."""
    conteudo = {"texto": m.texto, "midia": m.midia, "nome_perfil": m.nome_perfil, "botao": m.botao}
    m.gs_user_id = gs_user_id
    m.conteudo_cifrado = cripto.cifrar_da_pessoa(gs_user_id, json.dumps(conteudo, ensure_ascii=False))
    m.texto = m.midia = m.nome_perfil = m.botao = None


def _aberta(m: Mensagem) -> dict[str, Any]:
    c = json.loads(cripto.decifrar_da_pessoa(m.gs_user_id, m.conteudo_cifrado)) if m.conteudo_cifrado else {}
    midia = c.get("midia")
    return {
        "id": m.id, "wamid": m.wamid, "direcao": m.direcao, "phone_number_id": m.phone_number_id,
        "wa_id": m.wa_id, "telefone": m.telefone, "nome_perfil": c.get("nome_perfil"), "tipo": m.tipo,
        "texto": c.get("texto"),
        # o id da Meta fica aqui: o arquivo se pede por `midia()`, que confere a dona
        "midia": {k: v for k, v in midia.items() if k != "id"} if isinstance(midia, dict) else None,
        "ocorrida_em": m.ocorrida_em.isoformat() if m.ocorrida_em else None,
        "status": m.status, "origem": m.origem,
    }


def sem_o_privado(corpo: Any, pessoais: set[str]) -> Any:
    """O evento cru sem o conteúdo das mudanças que vieram por um número pessoal (fica o `[caixa pessoal]`)."""
    if not pessoais or not isinstance(corpo, dict):
        return corpo
    novo = json.loads(json.dumps(corpo))
    for entry in novo.get("entry") or []:
        for change in (entry.get("changes") or []) if isinstance(entry, dict) else []:
            valor = change.get("value") if isinstance(change, dict) else None
            meta = valor.get("metadata") if isinstance(valor, dict) else None
            if isinstance(meta, dict) and str(meta.get("phone_number_id") or "") in pessoais:
                for chave in valor:
                    if chave not in _PUBLICO:
                        valor[chave] = "[caixa pessoal]"
    return novo


def numeros_do_corpo(corpo: Any) -> set[str]:
    achados = set()
    for entry in (corpo.get("entry") or []) if isinstance(corpo, dict) else []:
        for change in (entry.get("changes") or []) if isinstance(entry, dict) else []:
            meta = (change.get("value") or {}).get("metadata") if isinstance(change, dict) else None
            if isinstance(meta, dict) and meta.get("phone_number_id"):
                achados.add(str(meta["phone_number_id"]))
    return achados


# ── a leitura, só da dona ─────────────────────────────────────────────────────


def _dela(db: Session, gs_user_id: int):
    return select(Mensagem).where(Mensagem.gs_user_id == gs_user_id)


def conversas(db: Session, gs_user_id: int) -> list[dict[str, Any]]:
    """Uma linha por (número dela, contato), a mais recente primeiro, com a última mensagem aberta."""
    ultimas = (
        select(func.max(Mensagem.id))
        .where(Mensagem.gs_user_id == gs_user_id)
        .group_by(Mensagem.phone_number_id, Mensagem.wa_id)
    )
    linhas = list(db.scalars(select(Mensagem).where(Mensagem.id.in_(ultimas)).order_by(Mensagem.ocorrida_em.desc())))
    # o nome do contato vem na ENTRADA (a saída não traz): o da última recebida de cada conversa
    recebidas = (select(func.max(Mensagem.id)).where(Mensagem.gs_user_id == gs_user_id, Mensagem.direcao == "entrada")
                 .group_by(Mensagem.phone_number_id, Mensagem.wa_id))
    nomes = {(m.phone_number_id, m.wa_id): _aberta(m).get("nome_perfil")
             for m in db.scalars(select(Mensagem).where(Mensagem.id.in_(recebidas)))}
    # o nome que ELA deu ao contato na agenda do celular vale mais que o do perfil dele (e o histórico vem sem nome)
    agenda = {(c["phone_number_id"], c["contato"]): c["nome"] for c in contatos(db, gs_user_id)}
    return [{"phone_number_id": m.phone_number_id, "wa_id": m.wa_id, "telefone": m.telefone,
             "contato": m.telefone or m.wa_id,
             "nome": agenda.get((m.phone_number_id, m.telefone or m.wa_id)) or nomes.get((m.phone_number_id, m.wa_id)),
             "ultima": _aberta(m)} for m in linhas]


def contatos(db: Session, gs_user_id: int) -> list[dict[str, Any]]:
    """A lista dela: cada contato com o número, o nome e se está liberado. Os liberados primeiro, depois por nome."""
    lista = [{"phone_number_id": c.phone_number_id, "contato": c.contato, "liberado": bool(c.liberado),
              "nome": cripto.decifrar_da_pessoa(gs_user_id, c.nome_cifrado) if c.nome_cifrado else None}
             for c in db.scalars(select(ContatoDaCaixa).where(ContatoDaCaixa.gs_user_id == gs_user_id))]
    return sorted(lista, key=lambda c: (not c["liberado"], c["nome"] is None, _n(c["nome"]), c["contato"]))


def liberar(db: Session, gs_user_id: int, phone_number_id: str | None, numero: Any, liberado: bool) -> dict[str, Any] | None:
    """A DONA libera (ou tira a liberação de) um contato. `None` = o número não é dela, ou o contato não é um telefone.

    Liberar vale dali em diante: a mensagem de antes não foi guardada. Tirar a liberação APAGA daqui o que estava
    guardado da conversa (o que já foi ao help-desk fica lá: é o registro que ela quis deixar)."""
    if phone_number_id is None:
        dela = list(db.scalars(select(Conta).where(Conta.gs_user_id == gs_user_id, Conta.estado == "conectada")))
        if len(dela) != 1:
            return None
        phone_number_id = dela[0].phone_number_id
    elif conta_dela(db, gs_user_id, phone_number_id) is None:
        return None
    contato = chave(numero)
    if len(contato.lstrip("+")) < 8:
        return None
    c = db.scalar(select(ContatoDaCaixa).where(
        ContatoDaCaixa.gs_user_id == gs_user_id, ContatoDaCaixa.phone_number_id == phone_number_id,
        ContatoDaCaixa.contato == contato))
    if c is None:
        c = ContatoDaCaixa(gs_user_id=gs_user_id, phone_number_id=phone_number_id, contato=contato,
                           atualizado_em=_SEM_AGENDA)
        db.add(c)
    c.liberado = liberado
    apagadas = 0
    if not liberado:
        apagadas = db.execute(delete(Mensagem).where(
            Mensagem.gs_user_id == gs_user_id, Mensagem.phone_number_id == phone_number_id,
            func.coalesce(Mensagem.telefone, Mensagem.wa_id) == contato)).rowcount
    db.commit()
    return {"phone_number_id": phone_number_id, "contato": contato, "liberado": liberado, "apagadas": apagadas,
            "nome": cripto.decifrar_da_pessoa(gs_user_id, c.nome_cifrado) if c.nome_cifrado else None}


def _n(t: Any) -> str:
    """Minúsculas e sem acento, para comparar."""
    return "".join(c for c in unicodedata.normalize("NFD", str(t or "").lower()) if unicodedata.category(c) != "Mn")


def buscar(db: Session, gs_user_id: int, *, palavras: str = "", contato: str = "", limite: int = 40) -> dict[str, Any]:
    """Procura na caixa INTEIRA da dona: `contato` (parte do nome ou do número) escolhe as conversas, `palavras`
    (todas têm de estar no texto) escolhe as mensagens, da mais nova à mais antiga. Sem `palavras`, devolve as
    conversas. `tem_mais` diz que o limite cortou: quem chama conta isso à pessoa, nunca some em silêncio."""
    limite = max(1, min(limite, 100))
    todas = conversas(db, gs_user_id)
    alvo, digitos = _n(contato).strip(), "".join(d for d in contato if d.isdigit())
    if alvo:
        todas = [c for c in todas if alvo in _n(c["nome"])
                 or (len(digitos) >= 4 and digitos in (c["telefone"] or c["wa_id"] or ""))]
    termos = _n(palavras).split()
    if not termos or not todas:
        return {"conversas": todas[:limite], "total_de_conversas": len(todas), "tem_mais": len(todas) > limite}
    nomes = {(c["phone_number_id"], c["wa_id"]): c["nome"] for c in todas}
    q = _dela(db, gs_user_id).where(Mensagem.conteudo_cifrado.is_not(None))
    if alvo:
        q = q.where(Mensagem.wa_id.in_({c["wa_id"] for c in todas}))
    # ponytail: abre (decifra) mensagem por mensagem, alguns segundos em dezenas de milhares; o conteúdo é cifrado
    # por pessoa, então índice de texto não existe. Se pesar, guardar um índice cifrado de palavras por mensagem.
    achados: list[dict[str, Any]] = []
    olhadas, tem_mais = 0, False
    for m in db.scalars(q.order_by(Mensagem.ocorrida_em.desc(), Mensagem.id.desc()).execution_options(yield_per=2000)):
        if (m.phone_number_id, m.wa_id) not in nomes:
            continue
        olhadas += 1
        a = _aberta(m)
        if all(t in _n(a["texto"]) for t in termos):
            if len(achados) >= limite:
                tem_mais = True
                break
            achados.append({**a, "nome": nomes[(m.phone_number_id, m.wa_id)]})
    return {"achados": achados, "mensagens_olhadas": olhadas, "total_de_conversas": len(todas), "tem_mais": tem_mais}


def mensagens(db: Session, gs_user_id: int, phone_number_id: str, wa_id: str, *, antes: int | None = None,
              limite: int = 50) -> list[dict[str, Any]]:
    q = _dela(db, gs_user_id).where(Mensagem.phone_number_id == phone_number_id, Mensagem.wa_id == wa_id)
    if antes:
        q = q.where(Mensagem.id < antes)
    linhas = list(db.scalars(q.order_by(Mensagem.id.desc()).limit(max(1, min(limite, 200)))))
    return [_aberta(m) for m in reversed(linhas)]


def ler(db: Session, gs_user_id: int, ids: list[int]) -> list[dict[str, Any]] | None:
    """As mensagens pedidas, abertas. `None` se ALGUMA não é dela (ou não existe): tudo ou nada."""
    ids = list(dict.fromkeys(ids))
    linhas = list(db.scalars(_dela(db, gs_user_id).where(Mensagem.id.in_(ids)).order_by(Mensagem.id)))
    if len(linhas) != len(ids):
        return None
    return [_aberta(m) for m in linhas]


def da_conversa(db: Session, gs_user_id: int, phone_number_id: str, wa_id: str) -> list[dict[str, Any]]:
    """A conversa inteira, da mais antiga à mais nova (o que a ligação a um assunto leva de uma vez)."""
    q = _dela(db, gs_user_id).where(Mensagem.phone_number_id == phone_number_id, Mensagem.wa_id == wa_id)
    return [_aberta(m) for m in db.scalars(q.order_by(Mensagem.id))]


def conta_dela(db: Session, gs_user_id: int, phone_number_id: str) -> Conta | None:
    return db.scalar(select(Conta).where(Conta.phone_number_id == phone_number_id, Conta.gs_user_id == gs_user_id))


async def midia(db: Session, gs_user_id: int, mensagem_id: int) -> tuple[bytes | None, str | None, str | None]:
    """O arquivo de uma mensagem da caixa, baixado da Meta com o token do número DELA. `(None, None, None)` = não é
    dela (ou não tem arquivo)."""
    m = db.scalar(_dela(db, gs_user_id).where(Mensagem.id == mensagem_id))
    conta = conta_dela(db, gs_user_id, m.phone_number_id) if m and m.phone_number_id else None
    c = json.loads(cripto.decifrar_da_pessoa(gs_user_id, m.conteudo_cifrado)) if m and m.conteudo_cifrado else {}
    media_id = (c.get("midia") or {}).get("id") if isinstance(c.get("midia"), dict) else None
    if not media_id or conta is None:
        return None, None, None
    if not conta.conectada:
        return None, None, "O número está desconectado: o arquivo não se baixa mais."
    return await graph.baixar_midia(token=cripto.decifrar(conta.token_cifrado), media_id=media_id)


class ForaDaJanela(RuntimeError):
    pass


async def enviar(db: Session, gs_user_id: int, phone_number_id: str, wa_id: str, texto: str) -> dict[str, Any] | None:
    """Manda texto pelo número DELA (o token da conta). `None` = o número não é dela. `ForaDaJanela` = o contato não
    escreveu nas últimas 24 h (a Meta só aceita modelo aprovado, e a caixa não manda modelo)."""
    conta = conta_dela(db, gs_user_id, phone_number_id)
    if conta is None:
        return None
    if not conta.conectada:
        raise ForaDaJanela("O seu número está desconectado. Conecte de novo em Meu WhatsApp.")
    ultima = db.scalar(select(func.max(Mensagem.ocorrida_em)).where(
        Mensagem.gs_user_id == gs_user_id, Mensagem.phone_number_id == phone_number_id,
        Mensagem.wa_id == wa_id, Mensagem.direcao == "entrada"))
    agora = datetime.now(UTC)
    if ultima is None or agora - (ultima if ultima.tzinfo else ultima.replace(tzinfo=UTC)) > JANELA:
        raise ForaDaJanela("Fora da janela de 24 h: o contato não escreveu para este número nas últimas 24 horas, "
                           "e o WhatsApp só deixa a empresa escrever primeiro com um modelo aprovado.")
    m = Mensagem(direcao="saida", phone_number_id=phone_number_id, wa_id=wa_id, telefone=f"+{wa_id.lstrip('+')}",
                 tipo="text", texto=texto, ocorrida_em=agora, status="pendente", status_em=agora, origem="caixa")
    lacrar(m, gs_user_id)
    db.add(m)
    db.commit()
    r = await graph.enviar_conteudo(token=cripto.decifrar(conta.token_cifrado), phone_number_id=phone_number_id,
                                    telefone=f"+{wa_id.lstrip('+')}", tipo="text", conteudo={"body": texto})
    if r.ok:
        m.wamid, m.status = r.wamid, "enviada"
    else:
        m.status, m.erro_codigo, m.erro_detalhe = "falhou", r.erro_codigo, r.erro_detalhe
    m.status_em = datetime.now(UTC)
    db.commit()
    return {**_aberta(m), "erro": m.erro_detalhe}
