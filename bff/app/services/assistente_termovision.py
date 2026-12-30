"""'Processar <usina>' pelo WhatsApp: o TermoVision organiza o voo, roda os ortomosaicos e devolve o link (pedido do dono,
23/11/2026: "eu quero enviar no whats 'Processar ibitinga' aí o sistema vai organizar as pastas, falar que deu certo,
no meio do caminho manda um link público com os status, quando acabar, ele manda um link público com o ortomosaico").

Contrato: `docs/contrato-gs-processar.md` do repositório do TermoVision (outro projeto, outro terminal; quem muda avisa).
- Quem pede é a PESSOA: o GS assina a asserção dela (`login_externo.assinar_login`, a mesma do "Entrar com o Gestão
  Solar") e o TermoVision abre a sessão dela; a plataforma nunca. Sem o TermoVision liberado, a ferramenta não existe.
- Ler as opções volta na hora; pedir o processamento é AÇÃO com o Sim (roda horas nos PCs e pode criar a usina).
- O andamento chega no aviso (`api/v1/termovision_aviso.py`): ele só RELÊ o andamento no TermoVision pelo token de um
  pedido daqui (`gs_processamentos_tv`) e manda uma mensagem curta quando a etapa muda.
"""

import re
import logging
import time
import unicodedata

import httpx

from app.core.config import get_settings
from app.models.processamento_tv import ProcessamentoTV
from app.models.user import Perfil
from app.services import assistente_helper as helper
from app.services import login_externo

log = logging.getLogger(__name__)

PRAZO_S = 600
_PORTAO = {Perfil.GESTOR_EMPRESA: "empresa", Perfil.TECNICO: "tecnico", Perfil.CLIENTE: "cliente"}
AVISO = "/api/v1/interno/termovision/processar"


def _base() -> str:
    return get_settings().termovision_api_url.rstrip("/")


def disponivel(user) -> bool:
    return user.perfil in _PORTAO and bool(user.termovision_liberado)


def assercao(db, user, liberado: bool | None = None) -> str:
    """A asserção da pessoa para o TermoVision (2 min, uso único). `liberado` sobrepõe o acesso (desligar)."""
    return login_externo.assinar_login(user, login_externo.TERMOVISION, _PORTAO.get(user.perfil, "painel"),
                                       getattr(user, "empresa_da_sessao", None) or user.empresa_id,
                                       login_externo.meuplano_id_de(db, user.id), db=db, liberado=liberado)


def _detalhe(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
    except ValueError:
        d = None
    return d if isinstance(d, str) and d else f"o TermoVision respondeu {r.status_code}"


#: a sessão de cada pessoa no TermoVision, reusada pelas leituras do bot e do conector (24/11/2026, o TermoVision: 853
#: entradas por dia na conta do Renan, uma por consulta, cada uma uma sessão de 30 dias lá). Vale 30 min aqui: a lista
#: de usinas do passe se renova nesse prazo. Um 401 de lá a descarta antes (`ClienteMcp.mcp`).
# ponytail: memória do processo; vários processos = uma sessão por processo, o que ainda é pouco
_SESSOES: dict[int, tuple[float, httpx.Cookies]] = {}
SESSAO_S = 1800


def esquecer(user_id: int) -> None:
    _SESSOES.pop(user_id, None)


async def _entrar(c: httpx.AsyncClient, db, user, reusar: bool = False) -> str | None:
    """Abre a sessão da pessoa no cliente `c` (o cookie fica nele). Devolve o erro em português, ou None. `reusar`: a
    sessão guardada da pessoa, se ainda vale aqui (as leituras); as ações entram de novo."""
    guardada = _SESSOES.get(user.id) if reusar else None
    if guardada and time.monotonic() - guardada[0] < SESSAO_S:
        c.cookies.update(guardada[1])
        return None
    try:
        r = await c.post(f"{_base()}/api/conta/gs", json={"assercao": assercao(db, user)})
    except login_externo.SemChave as e:
        return str(e)
    except httpx.HTTPError:
        return "O TermoVision não respondeu agora. Nada foi feito: tente de novo em alguns minutos."
    from app.services import acessos
    acessos.registrar(db, None, acao="passe", sistema="termovision", user=user, ok=r.status_code < 300,
                      motivo="pelo bot ou pelo conector do Claude", agrupar_s=600)
    if r.status_code >= 300:
        return f"O TermoVision recusou a entrada desta pessoa: {_detalhe(r)}."
    if reusar:
        _SESSOES[user.id] = (time.monotonic(), httpx.Cookies(c.cookies))
    return None


def _nome(s: str) -> str:
    return " ".join("".join(c for c in unicodedata.normalize("NFD", (s or "").lower())
                            if unicodedata.category(c) != "Mn").split())


def _dona(opcoes: dict, pedida: str | None) -> tuple[dict | None, str | None]:
    empresas = opcoes.get("empresas") or []
    if pedida:
        achadas = [e for e in empresas if _nome(pedida) in _nome(e["nome"])]
        if len(achadas) == 1:
            return achadas[0], None
        return None, (f"Empresa '{pedida}' não é uma das que esta pessoa escolhe: "
                      + ", ".join(e["nome"] for e in empresas) + ". Pergunte qual.")
    if len(empresas) == 1:
        return empresas[0], None
    sugerida = next((e for e in empresas if e["id"] == opcoes.get("dona_sugerida")), None)
    if sugerida:
        return sugerida, None
    return None, "De quem é a usina nova? Pergunte, com as opções: " + ", ".join(e["nome"] for e in empresas) + "."


# 30/11/2026, o dono: "enviar o link, falar o cliente, senao tiver, cadastrar, gerar ortomosaico, e enviar link do orto
# completo, tudo pelo whats". O TermoVision baixa as fotos dos links públicos (contrato §2b/§2c de lá).
_LINK_DE_FOTOS = re.compile(r"https?://(?:drive\.google\.com|1drv\.ms|onedrive\.live\.com|[\w.-]+\.sharepoint\.com|"
                            r"(?:www\.)?dropbox\.com|[\w.-]+(?::\d+)?/(?:index\.php/)?s/[A-Za-z0-9]+)[^\s<>\"')\]]*")


def links_de_fotos(ctx) -> list[str]:
    """Os links que a PESSOA mandou (esta mensagem, senão as de antes), nunca os que a IA escreveu."""
    for t in [ctx.pedido or ""] + [str(m.get("content") or "") for m in reversed(ctx.historico or [])
                                   if m.get("role") == "user"]:
        achados = list(dict.fromkeys(l.rstrip(".,;:!?") for l in _LINK_DE_FOTOS.findall(t)))
        if achados:
            return achados
    return []


def _norm(t: str) -> str:
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower().strip()


def _fila(s: dict) -> str:
    rodando = "; ".join(f"{r.get('usina') or '?'} ({r.get('estagio') or 'rodando'}"
                        + (f", {r['progresso']}%" if r.get("progresso") is not None else "") + ")"
                        for r in s.get("rodando") or [])
    partes = [f"rodando {rodando}" if rodando else "livre",
              f"{s['esperando']} esperando" if s.get("esperando") else ""]
    return f"{s.get('nome')}{' (o seu)' if s.get('seu') else ''}: " + ", ".join(p for p in partes if p)


def _pc(o: dict, pedido) -> tuple[dict | None, str | None]:
    """30/11/2026, o dono: "senao for o PC da pessoa, o bot pede para confirmar os PCs que tem disponivel, mostra a
    fila, e a pessoa escolhe". O PC dela no ar vai sem perguntar; sem lista de PCs (TermoVision antigo), nenhum."""
    servidores = o.get("servidores") or []
    if not servidores:
        return None, None
    alvo = _norm(str(pedido or ""))
    if not alvo and o.get("sugerido") is not None:
        alvo = _norm(str(o["sugerido"]))
    if alvo:
        achados = [x for x in servidores if alvo in (_norm(str(x.get("id"))), _norm(x.get("nome") or ""))] or \
                  [x for x in servidores if alvo in _norm(x.get("nome") or "")]
        if len(achados) == 1:
            if not achados[0].get("disponivel"):
                return None, f"O PC {achados[0].get('nome')} não roda agora: {achados[0].get('motivo') or 'sem motivo dito'}. Diga e peça outro."
            return achados[0], None
    livres = [_fila(x) for x in servidores if x.get("disponivel")]
    fora = [f"{x.get('nome')}: {x.get('motivo') or 'indisponível'}" for x in servidores if not x.get("disponivel")]
    if not livres:
        return None, "Nenhum PC pode processar agora (" + "; ".join(fora) + "). Diga isso. Nada foi feito."
    return None, ("Em qual PC processar? Mostre a fila de cada um e peça que a pessoa escolha (chame de novo com `pc`). "
                  "Disponíveis: " + " | ".join(livres) + (". Fora: " + "; ".join(fora) if fora else "")
                  + (f". {o['na_fila_sem_pc']} pedido(s) esperam qualquer PC" if o.get("na_fila_sem_pc") else ""))


async def processar_usina(ctx, a: dict) -> dict:
    pasta = (a.get("usina") or "").strip()
    if not pasta:
        return {"erro": "Falta o nome da usina (a pasta no drive de envio). Pergunte."}
    db, user = ctx.db, ctx.user
    async with httpx.AsyncClient(timeout=30) as c:
        erro = await _entrar(c, db, user)
        if erro:
            return {"erro": erro}
        try:
            r = await c.get(f"{_base()}/api/processar/opcoes", params={"pasta": pasta})
        except httpx.HTTPError:
            return {"erro": "O TermoVision não respondeu agora. Nada foi feito."}
    if r.status_code >= 300:
        return {"erro": f"{_detalhe(r)}. Nada foi feito."}
    o = r.json()
    usina, envio = o.get("usina"), o.get("no_envio") or {}
    if (o.get("usinas_com_o_nome") or 0) > 1:
        return {"erro": f"Há {o['usinas_com_o_nome']} usinas com o nome '{pasta}' no TermoVision: diga isso, não escolha."}
    if o.get("processando"):
        nome = (usina or {}).get("nome") or pasta
        link = f" Andamento: {o['status_url']}" if o.get("status_url") else ""
        return {"erro": f"{nome} já está sendo processada: não abri outro.{link}"}
    links = links_de_fotos(ctx) if a.get("com_links") else []
    if a.get("com_links") and not links:
        return {"erro": "Não achei o link das fotos na mensagem da pessoa (Google Drive, OneDrive, Dropbox ou "
                        "Nextcloud, aberto a qualquer pessoa com o link). Peça o link."}
    if not usina and not envio.get("arquivos") and not links:
        return {"erro": f"Não achei a usina nem a pasta '{pasta}' no drive de envio do TermoVision. As fotos vão numa "
                        f"pasta com o nome da usina, no drive de envio da empresa; depois é só pedir de novo."}
    ultimo, refazer = o.get("ultimo") or {}, bool(a.get("refazer"))
    if usina and not envio.get("arquivos") and not links and ultimo.get("estado") == "concluido" and not refazer:
        # 24/11/2026: o "Processar" de uma usina já pronta reabria tudo (horas de PC). Pronta, manda o link;
        # refazer só quando a pessoa pede.
        # "o link do bot sempre é link publico do orto" (o dono, 30/11/2026)
        if not ultimo.get("link_final"):
            return {"ja_pronta": True, "usina": usina["nome"], "instrucao": "Diga que já está pronta, mas que o link "
                    "público do orto não veio; ofereça gerar pelo comando usina_link_publico."}
        return {"ja_pronta": True, "usina": usina["nome"], "link": f"{_base()}{ultimo['link_final']}",
                "instrucao": "Diga que já está pronta e mande o link. Só refaça (refazer=true) se a pessoa pedir."}
    dona = None
    if not usina:
        dona, erro = _dona(o, a.get("dona"))
        if erro:
            return {"erro": erro, "empresas": [e["nome"] for e in o.get("empresas") or []]}
    # "toda usina que tem da Splendor O&M, ela tem que ser de alguém, ou é própria ou é de alguém" (o dono, 30/11):
    # o cliente é um nome na ficha da usina (o TermoVision cadastra o novo), não uma empresa do sistema.
    cliente, propria = (a.get("cliente") or "").strip(), bool(a.get("propria"))
    if not usina and not cliente and not propria:
        return {"erro": "Usina nova: falta dizer de quem ela é, um cliente (o nome) ou própria da O&M. Pergunte.",
                "clientes_conhecidos": o.get("clientes") or []}
    pc, erro = _pc(o, a.get("pc"))
    if erro:
        return {"erro": erro}
    nome = (usina or {}).get("nome") or pasta
    resumo = (f"REFAZER {nome} inteira no TermoVision (leva horas nos PCs)" if refazer else
              f"Processar {nome} no TermoVision" + ("" if usina else
              f" (usina NOVA, da {dona['nome']}, " + ("própria)" if propria else f"cliente {cliente})")))
    detalhes = [f"Baixa as fotos de {len(links)} link(s): " + ", ".join(links) if links else
                f"{envio.get('arquivos')} arquivo(s) novos no drive de envio" if envio.get("arquivos") else "Nenhuma foto nova no drive de envio",
                *([f"No PC {pc.get('nome')}" + (" (o seu)" if pc.get("seu") else "")] if pc else []),
                "Organiza as fotos, roda os ortomosaicos e o mapa de temperatura nos PCs (pode levar horas)",
                "Mando o link do andamento agora e aviso a cada etapa"]
    slug, strings, sem = await _strings_do_meuwatt(ctx, nome)
    detalhes.append(f"Leva as {len(strings)} strings do mapa do meuWatt (a lista inteira: as que vieram de lá e "
                    "sumiram saem)" if strings else f"Sem as strings do meuWatt: {sem}")
    corpo = {"pasta": pasta, "avisar_url": get_settings().gs_api_publica.rstrip("/") + AVISO,
             **({"dona": dona["id"]} if dona else {}), **({"refazer": True} if refazer else {}),
             **({"links": links} if links else {}), **({"pc_id": pc["id"]} if pc else {}),
             **({} if usina else {"propria": True} if propria else {"cliente": cliente})}

    async def executar(db, user, telefone: str) -> str:
        async with httpx.AsyncClient(timeout=60) as c:
            erro = await _entrar(c, db, user)
            if erro:
                return f"❌ {erro}"
            try:
                r = await c.post(f"{_base()}/api/processar", json=corpo)
            except httpx.TimeoutException:
                return "⚠️ O TermoVision não respondeu a tempo: o pedido PODE ter entrado. Peça de novo em alguns minutos."
            except httpx.HTTPError:
                return "❌ O TermoVision não respondeu. Nada foi feito."
            if r.status_code == 404 and pc:
                return f"❌ O PC {pc.get('nome')} não é um que você vê no TermoVision. Nada foi feito."
            if r.status_code == 409:
                return f"⏳ {_detalhe(r)}"
            if r.status_code >= 300:
                return f"❌ {_detalhe(r)}. Nada foi feito."
            d = r.json()
            db.add(ProcessamentoTV(token=d["token"], gs_user_id=user.id, telefone=telefone,
                                   usina=(d.get("usina") or {}).get("nome") or nome))
            db.commit()
            codigo = (d.get("usina") or {}).get("codigo")
            extra = await _mandar_strings(c, codigo, slug, strings) if strings and codigo else ""
        return (f"✅ {(d.get('usina') or {}).get('nome') or nome} entrou para processar. "
                f"Andamento: {d['status_url']}\nAviso aqui a cada etapa." + (f"\n{extra}" if extra else ""))

    return helper.propor(ctx, resumo, PRAZO_S, executar, detalhes, parte=None, confirmacao="sim")


# --------------------------------------------------------------------------- as strings do meuWatt (24/11/2026)
# "Pegar o projeto de strings do meuWatt e alocar no TermoVision" (o dono): quando a usina existe no meuWatt, a string
# oficial é a do mapa de lá. Vai a lista INTEIRA (a que falta é tirada lá), lida com o token do meuWatt DA PESSOA.
async def _strings_do_meuwatt(ctx, nome: str) -> tuple[str | None, list[dict] | None, str | None]:
    """(slug, strings, motivo de não ter). Sem par no meuWatt, sem strings."""
    from app.services import assistente_geracao as ger

    if ctx.mw is None or not ctx.usinas:
        return None, None, "o meuWatt desta pessoa não está ligado ao bot"
    alvo = ger._norm(nome)
    pares = [u for u in ctx.usinas.values() if alvo and (alvo == ger._norm(u["nome"]) or alvo in ger._norm(u["nome"])
                                                         or ger._norm(u["nome"]) in alvo)]
    if len(pares) != 1:
        return None, None, ("a usina não está no meuWatt desta pessoa" if not pares
                            else "mais de uma usina do meuWatt casa com o nome")
    slug = pares[0]["slug"]
    try:
        objetos = (await ctx.mw.mapa(slug)).get("objetos") or []
    except Exception:                                      # noqa: BLE001
        return slug, None, "o mapa do meuWatt não respondeu"
    nomes: dict[int, str] = {}
    try:
        def _vagas(x):
            if isinstance(x, dict):
                if x.get("slot_id") is not None and x.get("label"):
                    nomes[x["slot_id"]] = x["label"]
                for v in x.values():
                    _vagas(v)
            elif isinstance(x, list):
                for v in x:
                    _vagas(v)
        _vagas(await ctx.mw.strings_por_vaga(slug))
    except Exception:                                      # noqa: BLE001 — sem o nome da vaga, vai o número
        pass
    strings = [{"id_meuwatt": o["id"], "nome": o.get("nome") or "", "geometria": o["geometria"],
                "slot_id": o.get("slot_id"), "inversor": nomes.get(o.get("slot_id")), "entrada": o.get("string_number")}
               for o in objetos if o.get("tipo") == "string" and o.get("geometria")]
    return slug, strings, None if strings else "o mapa do meuWatt não tem string desenhada"


async def _mandar_strings(c: httpx.AsyncClient, codigo: str, slug: str, strings: list[dict]) -> str:
    try:
        r = await c.post(f"{_base()}/api/usinas/{codigo}/strings/meuwatt", json={"slug": slug, "strings": strings})
    except httpx.HTTPError:
        return "⚠️ As strings do meuWatt não foram: o TermoVision não respondeu. Peça 'mande as strings' depois."
    if r.status_code == 409:
        return ("ℹ️ As strings do meuWatt vão quando as fotos estiverem organizadas: peça 'mande as strings de "
                "<usina> ao TermoVision' depois da primeira etapa.")
    if r.status_code >= 300:
        return f"⚠️ As strings do meuWatt não foram: {_detalhe(r)}."
    d = r.json()
    aviso = f" Avisos: {'; '.join(d['avisos'][:3])}." if d.get("avisos") else ""
    return (f"🧵 Strings do meuWatt no TermoVision: {d.get('criadas', 0)} novas, {d.get('atualizadas', 0)} atualizadas, "
            f"{d.get('removidas', 0)} tiradas.{aviso}")


FERRAMENTA = {"type": "function", "function": {
    "name": "processar_usina",
    "description": ("PROCESSAR um voo no TermoVision: 'Processar Ibitinga'. Organiza as fotos que estão no drive de "
                    "envio, roda os ortomosaicos (RGB e térmico) e o mapa de temperatura e devolve o link. É AÇÃO: o "
                    "sistema mostra o resumo e a pessoa confirma com Sim. Usina nova: se houver mais de uma empresa, "
                    "a ferramenta pede a dona; pergunte e chame de novo com `dona`. A pessoa mandou o LINK das fotos (Drive, "
                    "OneDrive, Dropbox, Nextcloud): `com_links`=true (o sistema lê o link da mensagem). Usina NOVA "
                    "precisa de quem ela é: `cliente` (o nome que a pessoa disse) ou `propria`; sem isso, pergunte. Quando a "
                    "ferramenta pedir o PC, mostre a fila e chame de novo com `pc` (o nome que a pessoa escolheu)."),
    "parameters": {"type": "object", "properties": {
        "usina": {"type": "string", "description": "o nome como a pessoa disse (a pasta no drive de envio)"},
        "dona": {"type": "string", "description": "a empresa dona da usina NOVA, só quando a ferramenta pedir"},
        "com_links": {"type": "boolean", "description": "true quando a pessoa mandou o link das fotos"},
        "cliente": {"type": "string", "description": "o cliente dono da usina NOVA, como a pessoa disse"},
        "propria": {"type": "boolean", "description": "true quando a usina NOVA é da própria O&M"},
        "pc": {"type": "string", "description": "o PC que a pessoa escolheu, só quando a ferramenta pedir"},
        "refazer": {"type": "boolean", "description": "true SÓ quando a pessoa pede para refazer/reprocessar uma usina "
                                                     "que já está pronta"}},
        "required": ["usina"]}}}

async def strings_ao_termovision(ctx, a: dict) -> dict:
    pasta = (a.get("usina") or "").strip()
    if not pasta:
        return {"erro": "Falta a usina. Pergunte."}
    async with httpx.AsyncClient(timeout=30) as c:
        erro = await _entrar(c, ctx.db, ctx.user)
        if erro:
            return {"erro": erro}
        try:
            r = await c.get(f"{_base()}/api/processar/opcoes", params={"pasta": pasta})
        except httpx.HTTPError:
            return {"erro": "O TermoVision não respondeu agora. Nada foi feito."}
    usina = r.json().get("usina") if r.status_code < 300 else None
    if not usina:
        return {"erro": f"Não achei a usina '{pasta}' no TermoVision desta pessoa. Nada foi feito."}
    slug, strings, sem = await _strings_do_meuwatt(ctx, usina["nome"])
    if not strings:
        return {"erro": f"Sem strings para mandar: {sem}."}
    resumo = f"Mandar as {len(strings)} strings do mapa do meuWatt para {usina['nome']} no TermoVision"
    detalhes = ["A lista inteira: a string que veio do meuWatt e sumiu de lá sai do TermoVision",
                "As desenhadas no próprio TermoVision ficam"]

    async def executar(db, user, telefone: str) -> str:
        async with httpx.AsyncClient(timeout=60) as c:
            erro = await _entrar(c, db, user)
            if erro:
                return f"❌ {erro}"
            return await _mandar_strings(c, usina["codigo"], slug, strings)

    return helper.propor(ctx, resumo, PRAZO_S, executar, detalhes, parte=None, confirmacao="sim")


FERRAMENTA_STRINGS = {"type": "function", "function": {
    "name": "strings_ao_termovision",
    "description": ("MANDA as strings do mapa do meuWatt de uma usina para o TermoVision ('mande as strings de Ouro "
                    "Fino ao TermoVision'). O 'Processar' já as leva; use quando a pessoa pedir só as strings. AÇÃO, "
                    "com o Sim."),
    "parameters": {"type": "object", "properties": {"usina": {"type": "string"}}, "required": ["usina"]}}}

# --------------------------------------------------------------------------- o catálogo do TermoVision (/mcp)
# 24/11/2026, o dono: "o TermoVision publica o /mcp e o GS lê sozinho, como o meuWatt". As LEITURAS entram no
# conector (`api/v1/mcp.py`, serviço termovision) e, por ele, no catálogo do bot; os comandos que mudam algo passam por
# `comando_termovision`, com o Sim onde o TermoVision pede (`_meta.confirmar`, destrutivo ou pesado).
class ClienteMcp:
    """O /mcp do TermoVision como a pessoa, na sessão guardada dela (`_entrar` com `reusar`)."""

    def __init__(self, db, user):
        self.db, self.user = db, user

    async def mcp(self, payload: dict) -> dict:
        async with httpx.AsyncClient(timeout=120) as c:
            for reusar in (True, False):                   # a guardada; recusada lá (401), uma entrada nova
                erro = await _entrar(c, self.db, self.user, reusar=reusar)
                if erro:                                   # a recusa de entrar chega como erro do JSON-RPC
                    return {"jsonrpc": "2.0", "id": payload.get("id"), "error": {"code": -32001, "message": erro}}
                r = await c.post(f"{_base()}/mcp", json=payload)
                if r.status_code != 401 or not reusar:
                    break
                esquecer(self.user.id)
                c.cookies.clear()
            r.raise_for_status()
            return r.json()


def so_le(t: dict) -> bool:
    return bool((t.get("annotations") or {}).get("readOnlyHint"))


#: o Processar tem caminho próprio (as strings do meuWatt e o aviso de cada etapa): não vai pelo comando genérico
_PROPRIOS = {"processar"}


async def _lista(c: ClienteMcp) -> list[dict]:
    r = await c.mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    if r.get("error"):
        raise RuntimeError(r["error"].get("message") or "o TermoVision recusou")
    return [t for t in ((r.get("result") or {}).get("tools") or []) if isinstance(t, dict) and t.get("name")]


async def localizar(db, user, usina: str, alvo: str) -> dict:
    """O "onde fica" no mapa do TermoVision (a leitura `localizar` de lá, 24/11/2026): string, mesa, fileira ou módulo,
    no recorte da pessoa. Devolve o `structuredContent` (nome, achados, total, sugestoes…) ou `{"erro"}`."""
    try:
        r = await ClienteMcp(db, user).mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": "localizar", "arguments": {"usina": usina, "alvo": alvo}}})
    except httpx.HTTPError:
        return {"erro": "o TermoVision não respondeu agora"}
    if r.get("error"):
        e = r["error"]
        return {"erro": str(e.get("message") if isinstance(e, dict) else e)}
    res = r.get("result") or {}
    if res.get("isError") or not isinstance(res.get("structuredContent"), dict):
        return {"erro": _texto_do_resultado(res) or "o TermoVision não respondeu a busca"}
    return res["structuredContent"]


def _texto_do_resultado(res: dict) -> str:
    return "\n".join(x.get("text") or "" for x in res.get("content") or [] if x.get("type") == "text")[:3000]


async def comando_termovision(ctx, a: dict) -> dict:
    cli = ClienteMcp(ctx.db, ctx.user)
    try:
        comandos = [t for t in await _lista(cli) if not so_le(t) and t["name"] not in _PROPRIOS]
    except RuntimeError as e:
        return {"erro": f"{e} Nada foi feito."}
    except httpx.HTTPError:
        return {"erro": "O TermoVision não respondeu agora. Nada foi feito."}
    nome, args = (a.get("nome") or "").strip(), a.get("argumentos") if isinstance(a.get("argumentos"), dict) else {}
    t = next((x for x in comandos if x["name"] == nome), None)
    if t is None:
        return {"comandos": [{"nome": x["name"], "descricao": x.get("description"),
                              "parametros": (x.get("inputSchema") or {}).get("properties")} for x in comandos],
                "instrucao": "Escolha o comando certo e chame de novo com nome e argumentos (o 'processar' é "
                             "processar_usina)."}
    meta, anot = t.get("_meta") or {}, t.get("annotations") or {}

    async def rodar(db, user) -> dict:
        r = await ClienteMcp(db, user).mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": nome, "arguments": args}})
        return r.get("result") or {"isError": True, "content": [{"type": "text", "text": str(r.get("error"))}]}

    if not (meta.get("confirmar") or anot.get("destructiveHint") or meta.get("pesado")):
        try:
            res = await rodar(ctx.db, ctx.user)
        except httpx.HTTPError:
            return {"erro": "O TermoVision não respondeu agora."}
        return {"erro" if res.get("isError") else "resultado": _texto_do_resultado(res)}
    alvo = ", ".join(f"{k} {v}" for k, v in args.items())
    resumo = (f"{'APAGAR no' if anot.get('destructiveHint') else 'Rodar no'} TermoVision: {nome}"
              + (f" ({alvo})" if alvo else "") + (" — roda horas num PC" if meta.get("pesado") else ""))

    async def executar(db, user, telefone: str) -> str:
        try:
            res = await rodar(db, user)
        except httpx.TimeoutException:
            return "⚠️ O TermoVision não respondeu a tempo: PODE ter rodado. Confira no TermoVision."
        except httpx.HTTPError:
            return "❌ O TermoVision não respondeu. Nada foi feito."
        return ("❌ " if res.get("isError") else "✅ ") + _texto_do_resultado(res)

    return helper.propor(ctx, resumo, PRAZO_S, executar, [t.get("description") or ""], parte=None, confirmacao="sim")


FERRAMENTA_COMANDO = {"type": "function", "function": {
    "name": "comando_termovision",
    "description": ("COMANDOS do TermoVision que MUDAM algo: gerar zonas, o motor de mesas (ex.: 'processar mesas 1V e "
                    "criar zona' = mesas_motor com profundidade 1), apagar zonas automáticas ou propostas, link "
                    "público, cancelar um processamento, contar mesas. Sem `nome`, devolve a lista de comandos com os "
                    "parâmetros. O que pede confirmação vira ação com o Sim. Consultas (estado, andamento) estão no "
                    "catálogo (procurar_consulta); 'Processar <usina>' é processar_usina."),
    "parameters": {"type": "object", "properties": {
        "nome": {"type": "string", "description": "o comando, como a lista devolve"},
        "argumentos": {"type": "object", "description": "os parâmetros do comando (ex.: usina, profundidade)"}}}}}

async def instalador_do_app(ctx, a: dict) -> dict:
    """O link do instalador do app do PC (30/12/2026, o dono: "faça o bot enviar o link do instalador via whatsapp")."""
    return {"link": f"{_base()}/api/app_pc/instalador",
            "como": ("Baixe no PC com Windows, abra o TermoVision-Setup e avance (não pede administrador; marque a "
                     "Instância de processamento para o PC processar). Depois abra o TermoVision, clique em Conectar "
                     "e entre com a conta do Gestão Solar.")}


FERRAMENTA_INSTALADOR = {"type": "function", "function": {
    "name": "instalador_termovision",
    "description": ("O LINK do instalador do app TermoVision para PC (Windows), com o passo a passo. Use quando pedirem o "
                    "app do PC, o instalador, ou para o PC virar servidor de processamento. Mande o link inteiro."),
    "parameters": {"type": "object", "properties": {}}}}

FERRAMENTAS = {"processar_usina": (processar_usina, FERRAMENTA),
               "strings_ao_termovision": (strings_ao_termovision, FERRAMENTA_STRINGS),
               "comando_termovision": (comando_termovision, FERRAMENTA_COMANDO),
               "instalador_termovision": (instalador_do_app, FERRAMENTA_INSTALADOR)}


def permitidas(user) -> list[str]:
    return list(FERRAMENTAS) if disponivel(user) else []


# --------------------------------------------------------------------------- o aviso de cada etapa
def mensagem(p: dict) -> tuple[str, str]:
    """(a chave do momento, a frase). A mesma chave de antes não vira mensagem nova."""
    usina, estado = p.get("usina") or "a usina", p.get("estado")
    if estado == "concluido":
        if not p.get("link_final"):
            return "concluido", f"✅ {usina} pronta. O link público do orto não veio: peça \"link público de {usina}\"."
        return "concluido", f"✅ {usina} pronta: {_base()}{p['link_final']}"
    if estado == "erro":
        e = next((x for x in p.get("etapas") or [] if x.get("estado") == "erro"), {})
        onde = f" em {e['titulo']}" if e.get("titulo") else ""
        return "erro", f"❌ O processamento de {usina} parou{onde}: {p.get('erro') or e.get('erro') or 'sem motivo dito'}"
    if estado == "cancelado":
        return "cancelado", f"⏹️ O processamento de {usina} foi cancelado."
    etapas = p.get("etapas") or []
    i, e = next(((i, x) for i, x in enumerate(etapas) if x.get("estado") == "rodando"), (None, None))
    if e is None:
        return f"{estado}", ""
    texto = f" ({e['texto']})" if e.get("texto") else ""
    return f"rodando:{i}", f"🛠️ {usina}: {e['titulo']}, etapa {i + 1} de {len(etapas)}{texto}"


async def provisionar(db, user, liberado: bool, por=None, empresa_id: int | None = None) -> str | None:
    """Liga (cria ou acha) ou desliga a conta da pessoa no TermoVision. Devolve o erro, ou None. Nunca levanta: quem
    chama já gravou a mudança no GS, e a tela do gerente não pode virar erro por causa do outro lado."""
    from app.services import acessos

    if user.perfil not in _PORTAO:
        return None                                        # a plataforma nunca nasce lá
    esquecer(user.id)                                      # o acesso mudou: a próxima leitura entra de novo
    erro = None
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(f"{_base()}/api/conta/gs/provisionar", json={"assercao": assercao(db, user, liberado)})
        if r.status_code >= 300:
            erro = _detalhe(r)
        else:
            log.info("termovision: provisionar %s → %s", user.apelido, r.json().get("acao"))
    except Exception as e:                                 # noqa: BLE001
        log.warning("termovision: provisionar %s falhou", user.apelido, exc_info=True)
        erro = "o TermoVision não respondeu" if isinstance(e, httpx.HTTPError) else f"falha aqui: {type(e).__name__}"
    acessos.registrar(db, None, acao="acesso", sistema="termovision", user=user, ok=erro is None, por=por,
                      empresa_id=empresa_id,
                      motivo=f"TermoVision {'liberado' if liberado else 'desligado'}" + (f"; lá: {erro}" if erro else ""))
    return erro
