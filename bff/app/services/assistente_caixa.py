"""A caixa pessoal do WhatsApp de QUEM fala com o bot (01/12/2026): ela diz o que o sistema lê, e o bot a ajuda.

**Por padrão o sistema não lê nada** (o dono, 02/01/2027). `liberar_conversa`: a pessoa diz "as mensagens do Fulano
devem entrar no help-desk tal" e o bot propõe, com o Sim, liberar aquele contato para aquele assunto do meuPlano (ou
tirar a liberação). `minha_caixa` procura só nas conversas que ela liberou: as outras o gateway nem guarda.

Só a caixa da própria pessoa (`ctx.user.id`, a conta casada com o número que escreveu): o gateway não devolve a de
outra. A resposta do turno que usa estas ferramentas fica fora do Log do bot e da cópia do gateway (`assistente`:
`RESPOSTA_OMITIDA`), e a automação não as recebe. A IA lê na hora da pergunta; nada é guardado aqui.
"""
from __future__ import annotations

import re
import unicodedata

from app.clients import whatsapp as gateway
from app.services import assistente_helper as helper, caixa_pessoal
from app.services.assistente_geracao import Recusa

PRAZO_S = 600
#: quantos achados (ou conversas) voltam à IA de uma vez, e quantas mensagens da conversa de UM contato
ACHADOS, DA_CONVERSA = 40, 30

FERRAMENTA = {"type": "function", "function": {
    "name": "minha_caixa",
    "description": (
        "Procura nas conversas do WhatsApp PESSOAL desta pessoa que ELA LIBEROU o sistema a ler (o número dela conectado "
        "em Meu WhatsApp; por padrão o sistema não lê nada, e a conversa de contato não liberado não existe aqui). 'O que o fornecedor da Huawei me disse sobre o "
        "inversor?', 'acha a mensagem do Fulano com o protocolo', 'quais conversas eu tive hoje?', 'o que o Fulano "
        "me mandou?'. Sem nada, lista as conversas recentes. Só com `contato`, traz as últimas mensagens da conversa "
        "com ele (ou as conversas, se mais de uma casa). Com `procurar`, as mensagens que têm TODAS as palavras, da "
        "mais nova à mais antiga. O nome do contato é o da agenda do celular dela ou o do perfil dele; conversa "
        "antiga pode estar só com o número. Se vier `nota` dizendo que há mais, conte isso à pessoa."),
    "parameters": {"type": "object", "properties": {
        "procurar": {"type": "string", "description": "palavras a achar no texto das mensagens (todas)"},
        "contato": {"type": "string", "description": "parte do nome ou do número do contato"},
    }}}}


def _curta(m: dict) -> dict:
    return {k: m.get(k) for k in ("id", "direcao", "texto", "tipo", "ocorrida_em", "nome_perfil", "telefone") if m.get(k)}


async def minha_caixa(ctx, a: dict) -> dict:
    if getattr(ctx, "automacao", False):
        raise Recusa("A caixa pessoal não é lida por automação: só quando a própria pessoa pergunta.")
    procurar, contato = str(a.get("procurar") or "").strip(), str(a.get("contato") or "").strip()
    try:
        r = await gateway.caixa_buscar(ctx.user.id, palavras=procurar, contato=contato, limite=ACHADOS)
        sem_o_contato = {}
        if contato and procurar and not r.get("total_de_conversas"):
            # o histórico vem só com o número: sem conversa com esse nome, as palavras valem na caixa inteira
            r = await gateway.caixa_buscar(ctx.user.id, palavras=procurar, limite=ACHADOS)
            sem_o_contato = {"aviso": f"Nenhuma conversa liberada tem «{contato}» no nome: procurei as palavras em "
                                      "TODAS as conversas que a pessoa liberou. Diga isso."}
        if not r.get("total_de_conversas"):
            if contato:
                return {"nota": f"Nenhuma conversa LIBERADA com «{contato}». O sistema só lê o contato que a pessoa "
                                "liberou (oem-gs › Meu WhatsApp, ou 'as mensagens do Fulano entram no help-desk "
                                "tal'); o nome é o da agenda do celular ou o do perfil: tente também pelo número."}
            return {"nota": "Nenhuma conversa: o sistema só lê o WhatsApp pessoal dos contatos que a própria pessoa "
                            "LIBERA (por padrão, nenhum), e só o que chega depois de liberar. Ela libera na tela "
                            "oem-gs › Meu WhatsApp ou dizendo aqui 'as mensagens do Fulano entram no help-desk tal'."}
        mais = ({"nota": f"Há mais do que isto: vieram só os {ACHADOS} mais recentes. Diga isso à pessoa; com mais "
                         "palavras ou o contato a busca afina."} if r.get("tem_mais") else {})
        if "achados" in r:
            return {"achados": [{**_curta(m), "contato": m.get("nome") or m.get("telefone")} for m in r["achados"]],
                    "procurou_em": f"{r['total_de_conversas']} conversa(s), {r.get('mensagens_olhadas')} mensagem(ns)",
                    **mais, **sem_o_contato}
        conversas = r["conversas"]
        if contato and len(conversas) == 1:
            c = conversas[0]
            msgs = await gateway.caixa_mensagens(ctx.user.id, c["phone_number_id"], c["wa_id"], limite=DA_CONVERSA)
            return {"contato": c.get("nome"), "telefone": c.get("telefone"),
                    "ultimas_mensagens": [_curta(m) for m in msgs],
                    "nota": f"São as {len(msgs)} mais recentes da conversa; para as de antes, use `procurar`."}
    except gateway.GatewayIndisponivel as exc:
        raise Recusa(f"Não consegui abrir a sua caixa agora: {exc}") from exc
    return {"conversas": [{"contato": c.get("nome"), "telefone": c.get("telefone"),
                           "ultima": _curta(c.get("ultima") or {})} for c in conversas],
            "total_de_conversas": r["total_de_conversas"], **mais}


def _n(t) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(t or "").lower()) if unicodedata.category(c) != "Mn")


FERRAMENTA_LIBERAR = {"type": "function", "function": {
    "name": "liberar_conversa",
    "description": (
        "A pessoa diz o que o sistema pode LER do WhatsApp PESSOAL dela (por padrão, nada): 'as mensagens do Fulano "
        "devem entrar no help-desk da garantia 12', 'libera o fornecedor da Huawei para a pendência do inversor', "
        "'para de mandar as mensagens do Fulano para o help-desk'. Libera UM contato para UM assunto do help-desk do "
        "meuPlano (garantia, pendência, sinistro ou obra): dali em diante a conversa com ele entra lá. Com `tirar`, "
        "tira a liberação. Passe o contato e o assunto COMO A PESSOA DISSE (nome ou número; número do assunto ou "
        "palavras do título): não invente nem complete. Se faltar um dos dois, pergunte. O sistema mostra o resumo e "
        "confirma com o Sim; escreva só uma linha."),
    "parameters": {"type": "object", "required": ["contato"], "properties": {
        "contato": {"type": "string", "description": "o nome ou o número do contato, como a pessoa disse"},
        "assunto": {"type": "string", "description": "o help-desk: o tipo e o número (garantia 12) ou palavras do título"},
        "tirar": {"type": "boolean", "description": "true = parar de ler as mensagens desse contato"},
    }}}}

_TIPOS = {"garantia": "Garantia", "pendencia": "Pendência", "sinistro": "Sinistro", "obra": "Obra"}
_VAZIAS = {"help", "desk", "helpdesk", "de", "da", "do", "a", "o", "e", "para", "no", "na", "numero", "n", "assunto"}


def _do_contato(lista: list[dict], dito: str) -> list[dict]:
    """Os contatos da lista que casam com o que ela disse: o nome (sem acento; o igual vence o que contém) ou um
    pedaço do número com 8 dígitos ou mais."""
    alvo, digitos = _n(dito).strip(), "".join(d for d in dito if d.isdigit())
    por_numero = [c for c in lista if len(digitos) >= 8 and digitos in c["contato"]]
    if por_numero:
        return por_numero
    iguais = [c for c in lista if c.get("nome") and _n(c["nome"]).strip() == alvo]
    return iguais or [c for c in lista if alvo and c.get("nome") and alvo in _n(c["nome"])]


def _do_assunto(assuntos: list[dict], dito: str) -> list[dict]:
    """Os assuntos ABERTOS que casam: o tipo (se dito), o número (se dito e existir) e todas as outras palavras no
    título ou na usina."""
    n = _n(dito)
    numeros = re.findall(r"\d+", n)
    tipo = next((v for k, v in _TIPOS.items() if k in n), None)
    palavras = [w for w in re.findall(r"[a-z0-9]+", n) if w not in _TIPOS and w not in _VAZIAS and not w.isdigit()]
    cand = [a for a in assuntos if a["aberto"] and (tipo is None or a["tipo"] == tipo)]
    if numeros:
        pelo_numero = [a for a in cand if str(a.get("numero")) in numeros]
        if pelo_numero or not palavras:
            return pelo_numero
    if not palavras:
        return cand if tipo and len(cand) == 1 else ([] if not tipo else cand)
    return [a for a in cand if all(w in _n(f"{a.get('titulo')} {a.get('usina')}") for w in palavras)]


def _opcoes(itens: list[str], limite: int = 10) -> list[str]:
    return itens[:limite] + ([f"… e mais {len(itens) - limite}: peça um nome ou número mais exato"] if len(itens) > limite else [])


def _quem(c: dict) -> str:
    return f"{c['nome']} ({c['numero']})" if c.get("nome") else c["numero"]


async def liberar_conversa(ctx, a: dict) -> dict:
    if getattr(ctx, "automacao", False):
        raise Recusa("A caixa pessoal não é mexida por automação: só quando a própria pessoa pede.")
    dito, tirar = str(a.get("contato") or "").strip(), bool(a.get("tirar"))
    if not dito:
        return {"erro": "Falta o contato: pergunte de quem são as mensagens (o nome ou o número)."}
    try:
        if not any(c.get("estado") == "conectada" for c in await gateway.contas_de(ctx.user.id)):
            return {"erro": "Esta pessoa não tem WhatsApp pessoal conectado. Ela conecta em oem-gs › Meu WhatsApp."}
        lista = await caixa_pessoal.contatos(ctx.db, ctx.user.id)
    except gateway.GatewayIndisponivel as exc:
        raise Recusa(f"Não consegui abrir a lista de contatos agora: {exc}") from exc
    casam = _do_contato([c for c in lista if c["assunto_id"]] if tirar else lista, dito)
    digitos = "".join(d for d in dito if d.isdigit())
    if not casam and not tirar and len(digitos) >= 10:
        casam = [{"contato": digitos, "numero": dito, "nome": None, "phone_number_id": None, "assunto_id": None}]
    if not casam:
        if tirar:
            return {"erro": f"Nenhum contato LIBERADO casa com «{dito}».",
                    "liberados": _opcoes([_quem(c) for c in lista if c["assunto_id"]])}
        return {"erro": f"Nenhum contato da lista dela casa com «{dito}» (a lista tem quem está na agenda do celular "
                        "ou já escreveu). Peça o NÚMERO do contato, com DDD."}
    if len(casam) > 1:
        return {"erro": f"Mais de um contato casa com «{dito}»: pergunte qual.", "opcoes": _opcoes([_quem(c) for c in casam])}
    alvo = casam[0]

    if tirar:
        async def parar(db, user, telefone: str) -> str:
            try:
                r = await caixa_pessoal.liberar(db, user, alvo["contato"], None, alvo["phone_number_id"])
            except gateway.GatewayIndisponivel as exc:
                return f"❌ Não deu para tirar a liberação: {exc}. Nada mudou."
            return (f"✅ O sistema parou de ler as mensagens de {_quem(alvo)} e apagou o que guardava da conversa "
                    f"({r.get('apagadas') or 0} mensagem(ns)). O que já estava no help-desk continua lá.")

        return helper.propor(ctx, f"Parar de ler as mensagens de {_quem(alvo)} no seu WhatsApp pessoal", PRAZO_S, parar,
                             ["As mensagens deste contato deixam de ir ao help-desk.",
                              "O sistema apaga o que guardava da conversa; o que já está no help-desk fica lá."],
                             parte=None, confirmacao="sim")

    if not str(a.get("assunto") or "").strip():
        return {"erro": "Falta o help-desk: pergunte para qual assunto as mensagens vão (garantia, pendência, sinistro "
                        "ou obra; o número ou o título)."}
    try:
        assuntos, aviso = await caixa_pessoal.assuntos(ctx.db, ctx.user.id)
    except caixa_pessoal.SemAssuntos as exc:
        return {"erro": str(exc)}
    escolhidos = _do_assunto(assuntos, a["assunto"])
    if len(escolhidos) != 1:
        return {"erro": (f"Nenhum assunto aberto do help-desk casa com «{a['assunto']}»: pergunte qual é."
                         if not escolhidos else f"Mais de um assunto casa com «{a['assunto']}»: pergunte qual."),
                "opcoes": _opcoes([x["rotulo"] for x in (escolhidos or [x for x in assuntos if x["aberto"]])]),
                **({"aviso": aviso} if aviso else {})}
    assunto = escolhidos[0]

    async def executar(db, user, telefone: str) -> str:
        try:
            r = await caixa_pessoal.liberar(db, user, alvo["contato"], str(assunto["id"]), alvo["phone_number_id"])
        except caixa_pessoal.SemAssuntos as exc:
            return f"❌ Não liberado: {exc}"
        except gateway.GatewayIndisponivel as exc:
            if exc.status == 404:
                return "❌ Não liberado: esse número não parece um telefone. Mande o número com DDD."
            return f"❌ Não deu para liberar agora: {exc}. Nada mudou."
        quem = f"{alvo['nome']} ({r['numero']})" if alvo.get("nome") else r["numero"]
        return (f"✅ Liberado: as mensagens de {quem} passam a entrar em {assunto['rotulo']}, a partir de agora. "
                "Os outros contatos seguem sem leitura.")

    linhas = ["O sistema passa a guardar a conversa com este contato e a mandar para esse assunto, daqui em diante.",
              "As mensagens de antes não entram. Os outros contatos seguem sem leitura."]
    if alvo.get("assunto_id") and alvo["assunto_id"] != str(assunto["id"]):
        linhas.append("Hoje este contato vai para outro assunto: passa a ir para este.")
    return helper.propor(ctx, f"Liberar as mensagens de {_quem(alvo)} para o help-desk: {assunto['rotulo']}", PRAZO_S,
                         executar, linhas, parte=None, confirmacao="sim")


FERRAMENTAS = {"minha_caixa": (minha_caixa, FERRAMENTA), "liberar_conversa": (liberar_conversa, FERRAMENTA_LIBERAR)}
