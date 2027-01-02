"""A caixa pessoal do WhatsApp: o número de cada pessoa é só dela (regra do dono, 01/12/2026).

**Por padrão o sistema não lê nada** (o dono, 02/01/2027: "o usuário só fala o que pode ser lido pelo sistema, seja
clicando na tela de permissões do whats ou indicando via bot: as mensagens do fulano tal devem ingressar o help-desk
xyz"). A pessoa LIBERA um contato para um assunto do help-desk do meuPlano: dali em diante a conversa com ele é
guardada (cifrada, no gateway) e vai ao assunto. A do contato não liberado nem chega ao banco
(`whatsapp/gateway/services/caixa.py`). Tirar a liberação para o envio e apaga o que o gateway guardava; o que já foi
ao help-desk fica lá. Gestor, admin da empresa e admin da plataforma não leem por rota nenhuma: toda função recebe a
PESSOA, tirada da sessão dela.

A ligação (`gs_caixa_ligacoes`) é por contato: a coluna `wa_id` guarda a CHAVE do contato no gateway (o telefone
normalizado, +55… com o 9; de outro país, os dígitos), porque ela libera pelo número da agenda e a Meta entrega a
mesma pessoa com o `wa_id` sem o nono dígito.

O empurrão ao meuPlano: `POST {MEUPLANO_API_URL}/api/v1/interno/gs/helpdesk/mensagens` com a chave do meuPlano
(`X-Chave-Interna`) e `{assunto_id, gs_user_id, mensagem}`; idempotente lá pelo `wamid`. 404 = o assunto sumiu: a
ligação se desfaz aqui. ⛔ Lá a rota NÃO confere se a pessoa alcança o assunto: quem confere é `ligar`, contra os
assuntos que o token DELA lista (`assuntos`).
"""
from __future__ import annotations

import base64
import logging
from collections import defaultdict

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.clients import whatsapp as gateway
from app.core.config import get_settings
from app.models.caixa_pessoal import LigacaoDaCaixa

log = logging.getLogger("gs.caixa")
CAMINHO_DO_MEUPLANO = "/api/v1/interno/gs/helpdesk/mensagens"
#: o arquivo vai junto no empurrão (lá não há pessoa na tela para pedir a mídia); acima disto, só a legenda
TETO_DO_ARQUIVO = 16 * 1024 * 1024


async def _com_arquivo(dona: int, mensagem: dict) -> dict:
    if not mensagem.get("midia"):
        return mensagem
    try:
        conteudo, _tipo = await gateway.caixa_midia(dona, mensagem["id"])
    except gateway.GatewayIndisponivel as exc:
        if exc.status in (404, 502):          # sem arquivo na Meta (local, contato, número desligado): vai sem
            return mensagem
        raise
    if len(conteudo) > TETO_DO_ARQUIVO:
        return mensagem
    return {**mensagem, "midia": {**mensagem["midia"], "conteudo_b64": base64.b64encode(conteudo).decode()}}


def ligacoes(db: Session, gs_user_id: int) -> dict[tuple[str, str], str]:
    """`(phone_number_id, contato)` → o assunto do help-desk."""
    return {(l.phone_number_id, l.wa_id): l.assunto_id
            for l in db.scalars(select(LigacaoDaCaixa).where(LigacaoDaCaixa.gs_user_id == gs_user_id))}


class SemAssuntos(RuntimeError):
    """Não deu para ler os assuntos do help-desk com o token da pessoa. A frase vai à tela e ao bot."""


async def assuntos(db: Session, gs_user_id: int) -> tuple[list[dict], str | None]:
    """Os assuntos do help-desk que a PESSOA enxerga no meuPlano (com o token dela) e, se algum tipo não respondeu,
    a frase que diz qual: lista incompleta nunca passa por completa."""
    from app.services.vinculos import SemConexao, cliente_meuplano
    try:
        mp = cliente_meuplano(db, gs_user_id, so_proprio=True)
    except SemConexao as exc:
        raise SemAssuntos(f"Para escolher o help-desk é preciso a sua conta do meuPlano ligada aqui: {exc}") from exc
    db.commit()                                           # solta a conexão enquanto o meuPlano responde
    try:
        lista, falhas = await mp.assuntos_do_helpdesk()
    except httpx.HTTPError as exc:
        raise SemAssuntos("O meuPlano não respondeu agora. Tente de novo em instantes.") from exc
    if falhas and not lista:
        raise SemAssuntos("O meuPlano não respondeu agora. Tente de novo em instantes.")
    lista.sort(key=lambda a: (not a["aberto"], a["tipo"], -(a["numero"] or 0)))
    return lista, (f"O meuPlano não respondeu a lista de: {', '.join(falhas)}. Os outros tipos estão aqui."
                   if falhas else None)


async def contatos(db: Session, gs_user_id: int) -> list[dict]:
    """A lista dela: cada contato com o número, o nome e o assunto para onde a conversa vai (`None` = o sistema não
    lê). O contato liberado no gateway sem ligação aqui (gravação que caiu no meio) conta como não liberado."""
    ligadas = ligacoes(db, gs_user_id)
    lista = await gateway.caixa_contatos(gs_user_id)
    return [{"phone_number_id": c["phone_number_id"], "contato": c["contato"], "nome": c.get("nome"),
             "numero": numero_legivel(c["contato"]),
             "assunto_id": ligadas.get((c["phone_number_id"], c["contato"]))} for c in lista]


def numero_legivel(contato: str) -> str:
    """`+5516988887777` → `+55 16 98888-7777`; o fixo `+551121103001` → `+55 11 2110-3001`. O de outro país sai como veio."""
    d = contato.lstrip("+")
    if contato.startswith("+55") and len(d) in (12, 13):
        return f"+55 {d[2:4]} {d[4:-4]}-{d[-4:]}"
    return contato if contato.startswith("+") else f"+{d}"


async def ligar(db: Session, gs_user_id: int, phone_number_id: str | None, contato: str, assunto_id: str) -> dict | None:
    """A PESSOA libera o contato para o assunto: a conversa com ele passa a ser guardada e a ir ao help-desk, dali em
    diante. `None` = o número não é dela ou o contato não é um telefone (a mesma resposta de "não existe"). Trocar o
    assunto de um contato já liberado vale para o que chegar depois; o que já foi ao assunto anterior fica lá."""
    r = await gateway.caixa_liberar(gs_user_id, contato, True, phone_number_id)
    linha = db.scalar(select(LigacaoDaCaixa).where(
        LigacaoDaCaixa.gs_user_id == gs_user_id, LigacaoDaCaixa.phone_number_id == r["phone_number_id"],
        LigacaoDaCaixa.wa_id == r["contato"]))
    try:
        if linha is None:
            db.add(LigacaoDaCaixa(gs_user_id=gs_user_id, phone_number_id=r["phone_number_id"], wa_id=r["contato"],
                                  assunto_id=str(assunto_id)))
        else:
            linha.assunto_id = str(assunto_id)
        db.commit()
    except Exception:
        db.rollback()
        if linha is None:                                   # sem a ligação, liberado não pode ficar: nada iria a lugar nenhum
            await gateway.caixa_liberar(gs_user_id, r["contato"], False, r["phone_number_id"])
        raise
    return {**r, "numero": numero_legivel(r["contato"]), "assunto_id": str(assunto_id)}


async def desligar(db: Session, gs_user_id: int, phone_number_id: str | None, contato: str) -> dict:
    """Tira a liberação: o gateway para de guardar e apaga o que tinha do contato; a ligação sai daqui."""
    r = await gateway.caixa_liberar(gs_user_id, contato, False, phone_number_id)
    db.execute(delete(LigacaoDaCaixa).where(
        LigacaoDaCaixa.gs_user_id == gs_user_id, LigacaoDaCaixa.phone_number_id == r["phone_number_id"],
        LigacaoDaCaixa.wa_id == r["contato"]))
    db.commit()
    return {**r, "numero": numero_legivel(r["contato"])}


async def liberar(db: Session, pessoa, contato: str, assunto_id: str | None, phone_number_id: str | None = None) -> dict:
    """A tela (Meu WhatsApp) e o bot passam por aqui: a PESSOA diz para qual assunto vai a conversa de um contato, ou
    (`assunto_id` nulo) tira a liberação. O assunto tem de estar entre os que o token DELA lista no meuPlano
    (`SemAssuntos` se não). Fica no Registro de acessos: ela mudou o que o sistema lê dela."""
    from app.services import acessos
    if assunto_id is None:
        r = await desligar(db, pessoa.id, phone_number_id, contato)
        o_que = f"WhatsApp pessoal: tirou a liberação do contato {r['numero']}"
    else:
        lista, _ = await assuntos(db, pessoa.id)
        assunto = next((a for a in lista if str(a["id"]) == str(assunto_id)), None)
        if assunto is None:
            raise SemAssuntos("Esse assunto do help-desk não está entre os que você enxerga no meuPlano.")
        r = await ligar(db, pessoa.id, phone_number_id, contato, str(assunto["id"]))
        o_que = f"WhatsApp pessoal: liberou o contato {r['numero']} para {assunto['rotulo']}"
    acessos.mudou(db, pessoa, pessoa, [o_que], "Meu WhatsApp", empresa_id=pessoa.empresa_id)
    return {k: r.get(k) for k in ("phone_number_id", "contato", "numero", "nome", "assunto_id", "apagadas")}


async def _empurrar(cliente: httpx.AsyncClient, assunto_id: str, gs_user_id: int, mensagem: dict) -> int:
    s = get_settings()
    r = await cliente.post(s.meuplano_api_url.rstrip("/") + CAMINHO_DO_MEUPLANO,
                           json={"assunto_id": assunto_id, "gs_user_id": gs_user_id, "mensagem": mensagem},
                           headers={"X-Chave-Interna": s.meuplano_chave_interna})
    return r.status_code


async def tratar_avisos(db: Session, avisos: list[dict]) -> list[int]:
    """O gateway avisa que entrou mensagem na caixa de alguém (só ids). A da conversa ligada vai ao assunto; a outra
    não sai daqui. Devolve os ids tratados (o gateway marca e não manda de novo); o que falhou volta na varredura."""
    tratadas: list[int] = []
    por_dona: dict[int, list[dict]] = defaultdict(list)
    for a in avisos:
        por_dona[int(a["gs_user_id"])].append(a)
    async with httpx.AsyncClient(timeout=20) as cliente:
        for dona, lista in por_dona.items():
            ligadas = ligacoes(db, dona)
            for a in lista:                                 # a chave do contato (o gateway de antes mandava só o wa_id)
                a["contato"] = a.get("contato") or a["wa_id"]
            a_mandar = [a for a in lista if (a["phone_number_id"], a["contato"]) in ligadas]
            tratadas += [a["id"] for a in lista if a not in a_mandar]
            if not a_mandar:
                continue
            if not get_settings().meuplano_chave_interna:
                log.warning("caixa: conversa ligada sem MEUPLANO_CHAVE_INTERNA; fica para depois")
                continue
            try:
                abertas = {m["id"]: m for m in await gateway.caixa_ler(dona, [a["id"] for a in a_mandar])}
            except gateway.GatewayIndisponivel as exc:
                log.warning("caixa: não deu para ler a caixa de %s: %s", dona, exc)
                continue
            for a in a_mandar:
                assunto = ligadas[(a["phone_number_id"], a["contato"])]
                try:
                    st = await _empurrar(cliente, assunto, dona, await _com_arquivo(dona, abertas[a["id"]]))
                except (httpx.HTTPError, KeyError, gateway.GatewayIndisponivel) as exc:
                    log.warning("caixa: empurrar %s ao meuPlano falhou: %s", a["id"], exc)
                    continue
                if st == 404:                               # o assunto sumiu lá: a liberação cai junto
                    try:
                        await desligar(db, dona, a["phone_number_id"], a["contato"])
                    except gateway.GatewayIndisponivel as exc:
                        log.warning("caixa: o assunto %s sumiu e não deu para tirar a liberação: %s", assunto, exc)
                        continue
                    tratadas.append(a["id"])
                elif st < 300:
                    tratadas.append(a["id"])
                else:
                    log.warning("caixa: o meuPlano respondeu %s à mensagem %s", st, a["id"])
    return tratadas
