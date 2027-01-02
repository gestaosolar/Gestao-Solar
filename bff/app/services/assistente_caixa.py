"""O bot procura na caixa pessoal do WhatsApp de QUEM fala com ele, para ajudá-la (01/12/2026).

Só a caixa da própria pessoa (`ctx.user.id`, a conta casada com o número que escreveu): o gateway não devolve a de
outra. A resposta do turno que usa esta ferramenta fica fora do Log do bot e da cópia do gateway (`assistente`:
`RESPOSTA_OMITIDA`), e a automação não a recebe. A IA lê na hora da pergunta; nada é guardado aqui.
"""
from __future__ import annotations


from app.clients import whatsapp as gateway
from app.services.assistente_geracao import Recusa

#: quantos achados (ou conversas) voltam à IA de uma vez, e quantas mensagens da conversa de UM contato
ACHADOS, DA_CONVERSA = 40, 30

FERRAMENTA = {"type": "function", "function": {
    "name": "minha_caixa",
    "description": (
        "Procura nas conversas do WhatsApp PESSOAL desta pessoa (o número dela conectado em Meu WhatsApp; só a caixa "
        "dela, que só ela lê), na caixa INTEIRA, com o histórico. 'O que o fornecedor da Huawei me disse sobre o "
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
            sem_o_contato = {"aviso": f"Nenhuma conversa tem «{contato}» no nome (conversa antiga pode estar só com o "
                                      "número): procurei as palavras na caixa INTEIRA, de qualquer contato. Diga isso."}
        if not r.get("total_de_conversas"):
            if contato:
                return {"nota": f"Nenhuma conversa com «{contato}» na caixa. O nome é o da agenda do celular ou o do "
                                "perfil do contato; conversa antiga pode estar só com o número: tente pelo número."}
            return {"nota": "Nenhuma conversa: a pessoa não tem número pessoal conectado (oem-gs › Meu WhatsApp) ou "
                            "ele ainda não recebeu mensagem."}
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


FERRAMENTAS = {"minha_caixa": (minha_caixa, FERRAMENTA)}
