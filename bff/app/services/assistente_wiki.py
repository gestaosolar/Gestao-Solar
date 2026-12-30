"""ENSINAR O BOT (10/12/2026, pedido do Renan; plano `docs/planos/2026-12-10-ensinar-o-bot-wiki.md`).

A pessoa manda, em linguagem natural (texto ou áudio), um aprendizado ou procedimento ("Ensina o bot: o procedimento
de programação das SKCs dos trackers…"), com fotos, vídeos, ZIP, RAR, PDF e links. O bot:

1. a IA dá TÍTULO e ESTRUTURA (`ensinar_bot`) — e o CÓDIGO confere que ela não inventou: toda palavra com número,
   sigla em maiúscula e nome próprio da estrutura tem de estar no ORIGINAL (`fiel`). Errou, refaz uma vez; na
   segunda, grava só o original com o título;
2. grava um RASCUNHO no wiki central do meuPlano, com o token PESSOAL de quem fala (`so_proprio`), autor, canal,
   origem e o texto original inteiro; rascunho fica FORA do índice da IA;
3. sobe os anexos (lá o tipo é decidido pelos bytes, os tetos são dado, zip/rar nunca são abertos);
4. relê a página e manda a PROVA montada pelo código (não pela IA): título, contagem e os 3 primeiros passos, a
   classificação com o porquê ("MODELO 1 (genérico), a confirmar" quando só a família é certa), os anexos e as
   falhas, o link — com os botões «Está certo» · «Corrigir» · «Descartar» (`wk:<tok>:<ação>`);
5. «Está certo» VALIDA (indexa): daí em diante o bot (pela `manutencao`) e o site respondem com ela, citando o link.

O estado da conversa mora em `gs_wiki_ensinos` (um por pessoa, 12 h); o conteúdo, só no meuPlano.

Decisões provisórias (o Renan ainda não respondeu as perguntas do plano): a prova vai só ao autor e não é quiz; dono
de usina não ensina (a ferramenta não existe para ele); o conhecimento é da EMPRESA; sem antivírus, zip/rar guardados
sem abrir; o rascunho só o autor e a equipe veem.
"""

import asyncio
import json
import logging
import re
import secrets
import unicodedata
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients import whatsapp
from app.core import cripto
from app.models.ensino_wiki import EnsinoWiki
from app.models.user import Perfil
from app.services import assistente_fotos as fotos

log = logging.getLogger(__name__)

PREFIXO = "wk:"
VALIDADE = timedelta(hours=12)
#: O texto livre (título novo, a correção) só vale até isto depois da pergunta; depois é outro assunto.
CORRIGIR_EM = timedelta(minutes=30)
#: Os arquivos (ZIP, RAR, Word, PDF…) que chegaram e ainda não foram anexados, como as fotos (`assistente_fotos`).
#: ponytail: em memória; um deploy esquece, e a pessoa manda de novo.
_RECEBIDOS: dict[str, list[dict]] = {}
VALIDADE_S = 30 * 60
TETO = 20
#: A estrutura recusada uma vez neste pedido (a 2ª grava só o original).
_RECUSADAS: dict[tuple[int, int], float] = {}
#: Só quem é da EQUIPE ensina (decisão provisória P2: dono de usina não).
PERFIS = (Perfil.GESTOR_EMPRESA, Perfil.TECNICO)

SEM_TOKEN = ("Para ensinar o bot, a sua conta precisa do token do meuPlano (o gerente cola em oem-gs → Bot do "
             "WhatsApp).")
SEM_PERMISSAO = "Ensinar o bot é da equipe da O&M; o seu papel no meuPlano não edita o wiki."
TENTAR_DE_NOVO = {"tentar de novo", "tenta de novo", "tente de novo", "tentar novamente", "tenta novamente"}
#: O meuPlano fora do ar (deploy, 502): o ensino fica no banco (`aguardando_meuplano`) e a volta de um minuto
#: (`reenviar_pendentes`, em `main.py`) tenta de novo nestes intervalos, ~30 min ao todo; depois, só «tentar de novo».
ESPERAS_S = (60, 120, 240, 480, 900)
VOLTA_S = 30
AGUARDANDO = ("aguardando_meuplano", "sem_conexao")        # sem_conexao: o nome de antes (linhas já gravadas)
#: A página aberta há até isto recebe o que chega depois (o mesmo aprendizado: arquivos, vídeos, links).
MESMO_APRENDIZADO = timedelta(minutes=30)
ATIVOS = ("prova", "pergunta_classificacao", "corrigir", "corrigindo_titulo", "corrigindo_classificacao",
          "corrigindo_texto", "validado")
#: O que o gateway baixa da Meta por arquivo (`whatsapp/gateway/meta/graph.py`, `TETO_DO_ARQUIVO`). O WhatsApp em si
#: aceita documento maior (a Meta fala em 100 MB); acima de 16 MB o arquivo não chega aqui.
TETO_MB = 16
GRANDE = (f"passa de {TETO_MB} MB, o máximo que eu baixo do WhatsApp. Mande o LINK do arquivo (Drive, OneDrive, site "
          "do fabricante): ele entra na página como link")


def _fora_do_ar(n: int, pagina: str | None = None) -> str:
    if pagina and not n:            # tudo entrou; só não deu para reler a página para montar a prova
        return (f"⏳ A página «{pagina}» foi salva no meuPlano, mas ele não respondeu quando fui reler para a prova. "
                "Tento de novo sozinho e mando a prova assim que ele responder.")
    if pagina:
        return (f"⏳ O meuPlano saiu do ar no meio do envio: faltam {n} anexo(s) da página «{pagina}». Guardei tudo e "
                "mando assim que ele voltar, com a prova. Nada do que você mandou se perde.")
    oque = f"o seu texto e {n} anexo(s)" if n else "o seu texto"
    return (f"⏳ O meuPlano está fora do ar agora (pode ser uma atualização). Guardei {oque}: tento de novo sozinho "
            "pelos próximos 30 minutos e mando a prova assim que salvar. Nada do que você mandou se perde.")


DESISTI = ("⏳ O meuPlano continua fora do ar depois de 30 minutos de tentativas. Está tudo guardado aqui por 12 h: "
           "mande «tentar de novo» quando quiser.")


# =========================================================================== arquivos e links
def e_arquivo(evento: dict) -> bool:
    """Documento que não é foto nem vídeo (ZIP, RAR, EXE, Word, PDF, outro): guardado na chegada."""
    return evento.get("tipo") == "document" and not fotos.e_foto(evento)


def _e_pdf(a: dict) -> bool:
    return a["nome"].lower().endswith(".pdf") or str(a.get("mime") or "").startswith("application/pdf")


def _nome(evento: dict) -> str:
    return str((evento.get("midia") or {}).get("nome") or "").strip() or "arquivo"


def recebidos(telefone: str) -> list[dict]:
    agora = monotonic()
    return [a for a in _RECEBIDOS.get(telefone, []) if agora - a["em"] < VALIDADE_S]


def guardar(telefone: str, evento: dict) -> None:
    agora = monotonic()
    for velho in [t for t, xs in _RECEBIDOS.items() if not xs or agora - xs[-1]["em"] >= VALIDADE_S]:
        del _RECEBIDOS[velho]
    m = evento.get("midia") or {}
    _RECEBIDOS[telefone] = [*recebidos(telefone), {
        "id": evento.get("id"), "nome": _nome(evento), "mime": m.get("mime"),
        "legenda": str(m.get("legenda") or "").strip(), "em": agora}][-TETO:]


def _tirar(telefone: str, mensagem_id: Any) -> None:
    _RECEBIDOS[telefone] = [a for a in _RECEBIDOS.get(telefone, []) if a["id"] != mensagem_id]


def _ref_arquivo(evento: dict) -> dict:
    m = evento.get("midia") or {}
    return {"id": evento.get("id"), "nome": _nome(evento), "mime": m.get("mime"),
            "legenda": str(m.get("legenda") or "").strip(), "foto": False, "video": False}


def _ref_foto(f: dict) -> dict:
    return {"id": f["id"], "nome": None, "mime": None, "legenda": f.get("legenda") or "", "foto": True,
            "video": bool(f.get("video"))}


def _refs_da_memoria(telefone: str, pedido: str) -> list[dict]:
    """O que chegou e ainda não foi anexado: fotos e vídeos, e os arquivos (o PDF só se o pedido o cita: o PDF tem os
    caminhos dele — assinar, conta de energia)."""
    citados = set(re.findall(r"«([^»]+)»", pedido or ""))
    return [_ref_foto(f) for f in fotos.recebidas(telefone)] + [
        {k: a.get(k) for k in ("id", "nome", "mime", "legenda")} | {"foto": False, "video": False}
        for a in recebidos(telefone) if not _e_pdf(a) or a["nome"] in citados]


def _juntar(*listas) -> list[dict]:
    vistos, out = set(), []
    for lista in listas:
        for r in lista or []:
            if r["id"] not in vistos:
                vistos.add(r["id"])
                out.append(r)
    return out[-TETO:]


def _rotulo_ref(r: dict) -> str:
    return ("vídeo" if r.get("video") else "foto") if r.get("foto") else f"«{r.get('nome')}»"


def mensagem(evento: dict) -> str:
    """O que a IA lê no lugar do arquivo (ela não o abre, ninguém abre)."""
    legenda = str((evento.get("midia") or {}).get("legenda") or "").strip()
    return f"[📎 arquivo «{_nome(evento)}» recebido, ainda não anexado]" + (f" {legenda}" if legenda else "")


_LINK = re.compile(r"https?://[^\s<>«»\"']+", re.I)
_MAPA = re.compile(r"(?i)^https?://(?:maps\.app\.goo\.gl|goo\.gl/maps|(?:www\.)?google\.[a-z.]+/maps|maps\.google\.)")


def links(texto: str) -> list[str]:
    """Os links da mensagem (fora os do Google Maps, que o `assistente_local` já lê). Ninguém os busca: vão como
    texto para a página."""
    out = []
    for u in _LINK.findall(texto or ""):
        u = u.rstrip(".,;:!?)]")
        if not _MAPA.match(u) and u not in out:
            out.append(u)
    return out


# =========================================================================== fidelidade
#: As palavras que a ESTRUTURA pode ter sem estarem no original: o esqueleto do procedimento.
_DO_FORMATO = {"passos", "passo", "pre-requisitos", "prerequisitos", "requisitos", "avisos", "aviso", "atencao",
               "importante", "observacoes", "observacao", "objetivo", "materiais", "procedimento", "resumo",
               "aprendizado", "dica", "dicas", "como", "foi", "enviado", "nota", "notas", "ferramentas", "seguranca"}
_MARCAS = re.compile(r"\[(?:📎|📷|📄|🎙️|📍|👤|✏️)[^\]]*\]")


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


def _a_conferir(estrutura: str) -> set[str]:
    """Os tokens que NÃO podem ser inventados: com dígito, sigla em maiúscula (2+ letras) e nome próprio (Maiúscula no
    meio da frase). A primeira palavra de cada frase/linha não conta como nome próprio; o esqueleto também não."""
    out: set[str] = set()
    for linha in (estrutura or "").splitlines():
        linha = re.sub(r"^\s*(?:#+|[-*•]|\d+[.)]|[a-z][.)])\s*", "", linha).replace("**", "").replace("__", "")
        for frase in re.split(r"[.!?;:]\s+|\n", linha):
            palavras = re.findall(r"[\w][\w\-/.,]*\w|\w", frase)
            for i, p in enumerate(palavras):
                n = _norm(p).strip(".,-/")
                if not n or n in _DO_FORMATO or (len(n) == 1 and not n.isdigit()):   # a unidade solta ("24 V")
                    continue
                if any(c.isdigit() for c in p):
                    out.add(n)
                elif len(p) >= 2 and p.isupper():
                    out.add(n)
                elif i > 0 and p[:1].isupper():
                    out.add(n)
    return out


def fiel(original: str, estrutura: str) -> list[str]:
    """As palavras da estrutura que o original não tem (vazio = fiel). Compara sem acento e sem caixa; o número vale
    também colado ("24V" × "24 V")."""
    orig = _norm(original)
    tokens = set(re.findall(r"[\w][\w\-/.,]*\w|\w", orig)) | {t.strip(".,-/") for t in re.findall(r"\S+", orig)}
    colado = re.sub(r"\s+", "", orig)
    faltam = []
    for t in sorted(_a_conferir(estrutura)):
        if t in tokens or (any(c.isdigit() for c in t) and t.replace(" ", "") in colado):
            continue
        if re.sub(r"s$", "", t) in tokens or f"{t}s" in tokens:       # o plural ("SKCs" × "SKC")
            continue
        faltam.append(t)
    return faltam


def _original_do_pedido(pedido: str) -> str:
    """O texto como a pessoa mandou (escrito ou o áudio transcrito), sem as marcas do sistema."""
    t = _MARCAS.sub("", pedido or "")
    audio = "🎙️" in (pedido or "")
    t = t.replace("🎙️", "").strip()
    return t + ("\n\n(enviado por áudio, transcrito)" if audio and t else "")


# =========================================================================== estado
def _agora() -> datetime:
    return datetime.now(UTC)


def _carregar(db: Session, user_id: int) -> tuple[EnsinoWiki, dict] | None:
    e = db.scalar(select(EnsinoWiki).where(EnsinoWiki.gs_user_id == user_id))
    if e is None:
        return None
    expira = e.expira_em if e.expira_em.tzinfo else e.expira_em.replace(tzinfo=UTC)
    if expira < _agora():
        return None
    try:
        return e, json.loads(cripto.decifrar(e.dados_cifrados))
    except Exception:                                      # noqa: BLE001 — chave trocada: o ensino recomeça
        return None


def _salvar(db: Session, user, telefone: str, estado: str, dados: dict, wiki_id: int | None,
            manter_tok: bool = False) -> str:
    """`manter_tok`: guarda sem mudar o passo (os botões da prova seguem valendo), como o seletor do vídeo."""
    e = db.scalar(select(EnsinoWiki).where(EnsinoWiki.gs_user_id == user.id))
    if e is None:
        e = EnsinoWiki(gs_user_id=user.id)
        db.add(e)
    tok = e.tok if manter_tok and e.tok else secrets.token_hex(3)
    e.empresa_id, e.telefone, e.mp_wiki_id, e.estado, e.tok = user.empresa_id, telefone, wiki_id, estado, tok
    e.dados_cifrados = cripto.cifrar(json.dumps(dados, ensure_ascii=False))
    e.expira_em = _agora() + VALIDADE
    db.commit()
    return tok


def _ultimo_passo(e: EnsinoWiki) -> datetime:
    expira = e.expira_em if e.expira_em.tzinfo else e.expira_em.replace(tzinfo=UTC)
    return expira - VALIDADE


def _ativo(e: EnsinoWiki) -> bool:
    """A página deste ensino recebe o que chega agora (o mesmo aprendizado, até 30 min do último passo)."""
    return (e.mp_wiki_id is not None and e.estado in ATIVOS
            and _agora() - _ultimo_passo(e) <= MESMO_APRENDIZADO)


def _soltos(e: EnsinoWiki) -> bool:
    return e.estado == "arquivos_soltos" and _agora() - _ultimo_passo(e) <= MESMO_APRENDIZADO


# =========================================================================== a prova
def _secao(conteudo: str, nomes: tuple[str, ...]) -> list[str]:
    """As linhas de lista debaixo do título de uma seção ("Pré-requisitos", "Avisos")."""
    dentro, out = False, []
    for linha in (conteudo or "").splitlines():
        if re.match(r"^\s*#+\s*", linha) or (linha.strip().endswith(":") and len(linha) < 40):
            dentro = _norm(linha).strip("#: ").strip() in nomes
            continue
        if dentro and (m := re.match(r"^\s*(?:[-*•]|\d+[.)])\s+(.+)", linha)):
            out.append(m.group(1).strip())
    return out


def _passos(conteudo: str) -> list[str]:
    secao = _secao(conteudo, ("passos", "passo a passo", "procedimento"))
    if secao:
        return secao
    return [m.group(1).strip() for linha in (conteudo or "").splitlines()
            if (m := re.match(r"^\s*\d+[.)]\s+(.+)", linha))]


_NOME_DO_TIPO = {"executavel": "programa", "zip": "ZIP", "rar": "RAR", "pdf": "PDF", "documento": "documento",
                 "video": "vídeo", "foto": "foto"}


def _rotulo_anexo(a: dict) -> str:
    if a.get("tipo") == "link":
        return a.get("url") or "link"
    rotulo = f"{_NOME_DO_TIPO.get(a.get('tipo'), a.get('tipo'))} «{a.get('filename')}»"
    return rotulo + (f" (⚠️ {a['risco']})" if a.get("risco") else "")


def prova(pagina: dict, resolucao: dict | None, falhas: list[str], aviso_mascarado: str | None = None) -> str:
    """A prova é do que FICOU gravado (relido do meuPlano), montada pelo código."""
    c = pagina.get("classificacao") or {}
    conteudo = pagina.get("conteudo") or ""
    passos = _passos(conteudo)
    pre = _secao(conteudo, ("pre-requisitos", "prerequisitos", "requisitos"))
    avisos = _secao(conteudo, ("avisos", "aviso", "atencao", "importante"))
    linhas = [f"📘 *Rascunho no wiki do meuPlano* (o bot ainda não usa)\n*{pagina.get('titulo')}*"]
    contagem = " · ".join(x for x in (f"{len(pre)} pré-requisito(s)" if pre else "",
                                      f"{len(passos)} passo(s)" if passos else "") if x)
    if contagem:
        linhas.append(contagem)
    linhas += [f"{i}. {p}" for i, p in enumerate(passos[:3], 1)]
    if len(passos) > 3:
        linhas.append(f"… e mais {len(passos) - 3} no link")
    if not passos:
        primeira = next((ln.strip() for ln in conteudo.splitlines() if ln.strip() and not ln.startswith("#")), "")
        if primeira:
            linhas.append(primeira)
    linhas += [f"⚠️ {a}" for a in avisos[:2]]
    classe = " · ".join(x for x in (
        f"Tipo: {c['tipo']}" if c.get("tipo") else "", f"Família: {c['familia']}" if c.get("familia") else "",
        f"Modelo: {c['modelo']}" if c.get("modelo") else "", f"Usina: {c['usina']}" if c.get("usina") else "") if x)
    linhas.append(f"🏷️ {classe or 'Sem classificação (conhecimento geral da empresa)'}")
    porque = [p for p in (resolucao or {}).get("porque") or []]
    if porque:
        linhas.append("Por quê: " + "; ".join(porque))
    anexos = pagina.get("anexos") or []
    if anexos:
        linhas.append(f"📎 {len(anexos)} anexo(s):" + "".join(f"\n• {_rotulo_anexo(a)}" for a in anexos))
    if aviso_mascarado:                                   # o que o meuPlano tirou do texto (nunca o valor)
        linhas.append(f"🔒 {aviso_mascarado}")
    if falhas:
        linhas.append("Não entraram:" + "".join(f"\n• {f}" for f in falhas))
    linhas.append(f"🔗 {pagina.get('link')}")
    linhas.append("Está certo?")
    return "\n".join(linhas)


def _botoes(tok: str, pares: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(f"{PREFIXO}{tok}:{a}", t) for a, t in pares]


def _msg(texto: str, botoes: list[tuple[str, str]] | None = None, lista: dict | None = None) -> dict:
    m: dict[str, Any] = {"texto": texto}
    if botoes:
        m["botoes"] = botoes
        m["alternativa"] = "Responda: " + " ou ".join(f"«{t}»" for _, t in botoes) + "."
    if lista:
        m["lista"] = lista
    return m


PROVA = [("ok", "✅ Está certo"), ("corrigir", "✏️ Corrigir"), ("descartar", "🗑️ Descartar")]


def _saida_da_prova(db, user, telefone, pagina: dict, resolucao: dict | None, falhas: list[str],
                    dados: dict) -> list[dict]:
    """A prova com os botões — ou, se a classificação ficou ambígua, UMA pergunta com as opções antes."""
    opcoes = (resolucao or {}).get("opcoes") or []
    texto = prova(pagina, resolucao, falhas, dados.get("aviso_mascarado"))
    if (resolucao or {}).get("pergunta") and opcoes:
        dados = {**dados, "opcoes": opcoes}
        tok = _salvar(db, user, telefone, "pergunta_classificacao", dados, pagina["id"])
        campo = resolucao["pergunta"]
        linhas = [{"id": f"{PREFIXO}{tok}:op{i}", "titulo": o["rotulo"][:24],
                   "descricao": o["rotulo"] if len(o["rotulo"]) > 24 else ""} for i, o in enumerate(opcoes[:10])]
        pergunta = f"Qual {campo} é? Escolha na lista."
        return [_msg(texto.rsplit("\nEstá certo?", 1)[0]),
                {**_msg(pergunta, lista={"botao": "Ver opções", "secao": campo.capitalize()[:24], "linhas": linhas}),
                 "alternativa": "\n".join(f"{i + 1}. {o['rotulo']}" for i, o in enumerate(opcoes[:10]))}]
    tok = _salvar(db, user, telefone, "prova", dados, pagina["id"])
    return [_msg(texto, _botoes(tok, PROVA))]


# =========================================================================== a ferramenta
FERRAMENTA = {"type": "function", "function": {
    "name": "ensinar_bot",
    "description": (
        "ENSINAR O BOT: grava no wiki do meuPlano um aprendizado ou PROCEDIMENTO que a pessoa mandou em linguagem "
        "natural, quando ela pede explicitamente («ensina o bot», «aprenda isso», «salva no wiki», «registra o "
        "procedimento»). Você dá o TÍTULO e a ESTRUTURA em markdown (## Pré-requisitos, ## Passos numerados, ## Avisos) "
        "usando SÓ o que ela disse: nenhum número, sigla, nome, valor ou passo que não esteja no texto dela (o sistema "
        "confere e recusa). Passe os NOMES como ela disse para a classificação (tipo, família, modelo, usina, "
        "equipamento): quem decide o que eles são é o catálogo do meuPlano. Os arquivos, fotos e links que ela mandou "
        "vão junto sozinhos. O sistema manda a prova com os botões; escreva no máximo uma linha. Nota curta de usina "
        "(\"as chaves ficam com o vigia\") NÃO é aqui: é `manutencao`. Com `wiki_id` (a marca «[✏️ correção do "
        "texto…]»), refaz a estrutura daquela página com a correção."),
    "parameters": {"type": "object", "properties": {
        "titulo": {"type": "string", "description": "título curto (até 200), com as palavras dela"},
        "conteudo": {"type": "string", "description": "a estrutura em markdown, só com o que ela disse"},
        "categoria": {"type": "string", "enum": ["procedimento", "aprendizado", "aviso"]},
        "tipo": {"type": "string", "description": "tipo de equipamento dito (\"tracker\", \"relé\")"},
        "familia": {"type": "string", "description": "família/linha dita (\"SKC\", \"7SR51\")"},
        "modelo": {"type": "string", "description": "modelo exato dito, se ela disse"},
        "usina": {"type": "string", "description": "usina dita, se o aprendizado é de uma usina"},
        "equipamento": {"type": "string", "description": "equipamento dito (com a usina)"},
        "wiki_id": {"type": "integer", "description": "só na correção do texto: o número da página"}},
        "required": ["titulo", "conteudo"]}}}


def disponivel(user) -> bool:
    return user.perfil in PERFIS


def _nomes(a: dict) -> dict:
    return {k: str(a[k]).strip() for k in ("tipo", "familia", "modelo", "usina", "equipamento")
            if str(a.get(k) or "").strip()}


async def ensinar_bot(ctx, a: dict) -> dict:
    from app.services.vinculos import SemConexao, cliente_meuplano
    if not disponivel(ctx.user):
        return {"erro": "Ensinar o bot é da equipe da O&M: peça ao gerente."}
    titulo, conteudo = str(a.get("titulo") or "").strip()[:200], str(a.get("conteudo") or "").strip()
    if not titulo or not conteudo:
        return {"erro": "Falta o título ou a estrutura."}
    correcao = None
    aberto = _carregar(ctx.db, ctx.user.id)
    if a.get("wiki_id"):
        if aberto is None or aberto[0].mp_wiki_id != int(a["wiki_id"]) or "correcao" not in aberto[1]:
            return {"erro": "Essa correção não está mais aberta: peça para a pessoa tocar em «Corrigir» de novo."}
        dados = aberto[1]
        correcao = dados["correcao"]
        original = f"{dados['original']}\n\nCorreção: {correcao}"
    else:
        if aberto is not None and aberto[0].estado in AGUARDANDO and not aberto[1].get("wiki_id"):
            ctx.fluxo = [_msg(f"⏳ Ainda estou guardando «{aberto[1]['args']['titulo']}», esperando o meuPlano voltar. "
                              "Mande este procedimento de novo depois que eu mandar a prova daquele (os arquivos "
                              "ficam comigo 30 min).")]
            return {"ok": False, "nota": "O sistema já disse à pessoa. Não escreva nada."}
        original = _original_do_pedido(ctx.pedido)
        dados = {}
    if not original.strip():
        return {"erro": "Não há texto da pessoa para guardar: peça que ela escreva ou mande em áudio o procedimento."}
    chave = (ctx.user.id, hash(original))
    if faltam := fiel(original, f"{titulo}\n{conteudo}"):
        if chave not in _RECUSADAS:
            _RECUSADAS[chave] = monotonic()
            return {"erro": ("A estrutura tem o que a pessoa NÃO disse: " + ", ".join(faltam[:12]) + ". Refaça SÓ com "
                             "o que está no texto dela e chame `ensinar_bot` de novo.")}
        # a 2ª: grava o ORIGINAL, com o título se ele for fiel
        conteudo = original
        if fiel(original, titulo):
            titulo = original.strip().splitlines()[0][:120]
    _RECUSADAS.pop(chave, None)
    try:
        mp = cliente_meuplano(ctx.db, ctx.user.id, so_proprio=True)
    except SemConexao:
        ctx.fluxo = [_msg(SEM_TOKEN)]
        return {"ok": False, "nota": "O sistema já disse à pessoa. Não escreva nada."}
    ctx.db.commit()
    args = {"titulo": titulo, "conteudo": conteudo, "categoria": a.get("categoria"), "nomes": _nomes(a)}
    if correcao is not None:
        saidas = await _corrigir_texto(ctx.db, ctx.user, ctx.telefone, mp, aberto[0].mp_wiki_id, dados, args,
                                       original)
    else:
        origem = f"gs:wa:{ctx.mensagem_id}" if getattr(ctx, "mensagem_id", None) else f"gs:user:{ctx.user.id}"
        # os arquivos: os SOLTOS (guardados no banco à espera de "de quê é o wiki") e os da memória (desta conversa)
        # …e os que esperavam o meuPlano para ir a uma página anterior: chegaram há pouco, são deste aprendizado
        guardados = aberto is not None and (aberto[0].estado == "arquivos_soltos" or aberto[0].estado in AGUARDANDO)
        soltos = aberto[1].get("arquivos") if guardados else []
        links_soltos = aberto[1].get("links") if guardados else []
        novo = {"original": original, "args": args, "origem": origem, "pedido": ctx.pedido,
                "arquivos": _juntar(soltos, _refs_da_memoria(ctx.telefone, ctx.pedido)),
                "links": list(dict.fromkeys([*(links_soltos or []), *links(ctx.pedido)])), "falhas": []}
        saidas = await levar(ctx.db, ctx.user, ctx.telefone, mp, novo)
    if isinstance(saidas, dict):
        return saidas
    ctx.fluxo = saidas            # tudo o que sai daqui é do SISTEMA: a IA não tenta de novo nem reescreve
    return {"ok": True, "nota": "O sistema mandou a resposta. Escreva no máximo uma linha."}


def _ja_existe(ex: Exception) -> int | None:
    """O 409 do meuPlano "Já existe a página «…» (nº N)": o N (a página a atualizar)."""
    if isinstance(ex, httpx.HTTPStatusError) and ex.response.status_code == 409:
        from app.services.integracoes import detalhe_do_upstream
        m = re.search(r"n[ºo°]\s*(\d+)", str(detalhe_do_upstream(ex.response) or ""))
        return int(m[1]) if m else None
    return None


def _transitorio(ex: Exception) -> bool:
    """O meuPlano (ou o gateway) fora do ar ou no meio de um deploy: tentar de novo resolve."""
    if isinstance(ex, httpx.HTTPStatusError):
        return ex.response.status_code >= 500
    if isinstance(ex, whatsapp.GatewayIndisponivel):
        return getattr(ex, "status", None) in (None, 502, 503, 504)
    return isinstance(ex, httpx.HTTPError)


async def levar(db, user, telefone: str, mp, dados: dict) -> list[dict]:
    """Leva o ensino ao meuPlano: cria a página (se ainda não), sobe os anexos e os links e manda a prova. Com o
    meuPlano fora do ar no meio, guarda o que falta no BANCO (`aguardando_meuplano`, sobrevive a deploy do GS) e
    `reenviar_pendentes` continua; nada do que a pessoa mandou se perde. Devolve sempre as mensagens do sistema."""
    from app.services.integracoes import detalhe_do_upstream
    dados = {**dados}
    if not dados.get("wiki_id"):
        a = dados["args"]
        corpo = {"titulo": a["titulo"], "conteudo": a["conteudo"], "texto_original": dados["original"],
                 "canal": "whatsapp", "origem_ref": dados["origem"][:120], "categoria": a.get("categoria"),
                 "nomes": a.get("nomes") or {}}
        try:
            pagina = await mp.wiki_ensinar(corpo)
        except (httpx.HTTPError, whatsapp.GatewayIndisponivel) as e1:
            erro, pagina = e1, None                       # `e1` some no fim do except: o erro segue em `erro`
            if (n := _ja_existe(e1)) is not None:
                # o meuPlano (11/12/2026): o mesmo título na mesma usina = 409 com o nº; atualiza a N (antes o bot
                # criava a 108 igual à 107)
                try:
                    await mp.wiki_alterar(n, {"titulo": a["titulo"], "conteudo": a["conteudo"],
                                              "texto_original": dados["original"], "canal": "whatsapp",
                                              "motivo": "ensinado_de_novo"})
                    pagina = {"id": n, "titulo": a["titulo"]}
                except (httpx.HTTPError, whatsapp.GatewayIndisponivel) as e2:
                    erro = e2
        if pagina is None:
            ex = erro
            if _transitorio(ex):
                return _aguardar(db, user, telefone, dados, primeira=True)
            if isinstance(ex, httpx.HTTPStatusError) and ex.response.status_code == 403:
                return [_msg(SEM_PERMISSAO)]
            # a recusa (o texto que é SÓ credencial, a validação): a frase de lá, e os arquivos ficam guardados à
            # espera do próximo «ensina o bot» (o rascunho não se perde)
            motivo = str(detalhe_do_upstream(ex.response) if isinstance(ex, httpx.HTTPStatusError) else ex)
            if dados.get("arquivos") or dados.get("links"):
                _salvar(db, user, telefone, "arquivos_soltos", {"arquivos": dados.get("arquivos") or [],
                                                               "links": dados.get("links") or []}, None)
                motivo += (f" Guardei {len(dados.get('arquivos') or []) + len(dados.get('links') or [])} anexo(s) "
                           "por 30 min: mande o procedimento de novo e eles vão junto.")
            return [_msg(f"❌ O meuPlano não gravou: {motivo}")]
        dados["wiki_id"], dados["titulo"] = pagina["id"], pagina.get("titulo")
        dados["resolucao"] = pagina.get("resolucao")
        dados["aviso_mascarado"] = pagina.get("aviso_mascarado")
    falhas, faltam, faltam_links, _ = await _subir(mp, dados["wiki_id"], telefone, dados.get("arquivos") or [],
                                                   dados.get("links") or [])
    dados["falhas"] = list(dict.fromkeys([*(dados.get("falhas") or []), *falhas]))   # cada volta repetia as recusas
    dados["arquivos"], dados["links"] = faltam, faltam_links
    if faltam or faltam_links:
        return _aguardar(db, user, telefone, dados, primeira="tentativas" not in dados)
    try:
        relida = await mp.wiki_pagina(dados["wiki_id"])
    except (httpx.HTTPError, whatsapp.GatewayIndisponivel) as ex:
        if not _transitorio(ex):     # 4xx é recusa, não "fora do ar" (11/12/2026: um 400 de lá virou "saiu do ar")
            _salvar(db, user, telefone, "validado", {k: v for k, v in dados.items()
                                                     if k not in ("arquivos", "links", "tentativas", "proxima_em")},
                    dados["wiki_id"])
            motivo = str(detalhe_do_upstream(ex.response) if isinstance(ex, httpx.HTTPStatusError) else ex)
            return [_msg(f"A página «{dados.get('titulo')}» foi salva no meuPlano (nº {dados['wiki_id']}), mas a "
                         f"releitura para a prova foi recusada: {motivo}")]
        relida = None
    if relida is None:
        return _aguardar(db, user, telefone, dados, primeira="tentativas" not in dados)
    fim = {k: v for k, v in dados.items() if k not in ("arquivos", "links", "tentativas", "proxima_em")}
    return _saida_da_prova(db, user, telefone, relida, dados.get("resolucao"), dados["falhas"], fim)


def _aguardar(db, user, telefone: str, dados: dict, primeira: bool) -> list[dict]:
    n = len(dados.get("arquivos") or []) + len(dados.get("links") or [])
    if primeira:
        dados["tentativas"] = 0
        dados["proxima_em"] = (_agora() + timedelta(seconds=ESPERAS_S[0])).isoformat()
    _salvar(db, user, telefone, "aguardando_meuplano", dados, dados.get("wiki_id"))
    return [_msg(_fora_do_ar(n, dados.get("titulo") if dados.get("wiki_id") else None))] if primeira else []


async def _subir(mp, wiki_id: int, telefone: str, refs: list[dict], urls: list[str]):
    """Sobe cada arquivo (baixado do gateway na hora; o meuPlano decide o tipo pelos bytes, ninguém abre) e cada link.
    Devolve `(falhas, refs_que_faltam, links_que_faltam, entraram)`: `entraram` são os anexos como o meuPlano os gravou
    (tipo pelos bytes e a marca de risco); o que faltou por o meuPlano ou o gateway estar fora fica
    para a próxima volta; a recusa (o tipo, o teto) vira a frase na prova. O que entrou sai da memória."""
    from app.services.integracoes import detalhe_do_upstream
    falhas: list[str] = []
    faltam: list[dict] = []
    entraram: list[dict] = []
    for i, f in enumerate(refs, 1):
        nome = f.get("nome") or f"whatsapp-{i}"
        try:
            conteudo, tipo = await whatsapp.baixar_midia(f["id"])
            if f.get("foto"):
                tipo = tipo or ("video/mp4" if f.get("video") else "image/jpeg")
                nome = f"whatsapp-{f['id']}.{tipo.split('/')[-1].split(';')[0]}"
            r = await mp.wiki_anexar(wiki_id, nome, conteudo, tipo or f.get("mime"), f.get("legenda"))
            entraram.append({"filename": nome, **(r if isinstance(r, dict) else {})})
        except whatsapp.GatewayIndisponivel as ex:
            if getattr(ex, "status", None) == 413:
                falhas.append(f"«{nome}»: {GRANDE}")
            elif _transitorio(ex):
                faltam.append(f)
                continue
            else:
                falhas.append(f"«{nome}»: não consegui baixar do WhatsApp (o arquivo pode ter vencido lá)")
        except httpx.HTTPStatusError as ex:
            if _transitorio(ex):
                faltam.append(f)
                continue
            falhas.append(str(detalhe_do_upstream(ex.response) or f"«{nome}»: o meuPlano deu erro "
                                                                  f"{ex.response.status_code}"))
        except httpx.HTTPError:
            faltam.append(f)
            continue
        (fotos._tirar if f.get("foto") else _tirar)(telefone, f["id"])
    faltam_links: list[str] = []
    for u in urls:
        try:
            await mp.wiki_link(wiki_id, u)
            entraram.append({"tipo": "link", "url": u})
        except httpx.HTTPStatusError as ex:
            if _transitorio(ex):
                faltam_links.append(u)
            else:
                falhas.append(str(detalhe_do_upstream(ex.response) or f"o link {u}: erro {ex.response.status_code}"))
        except httpx.HTTPError:
            faltam_links.append(u)
    return falhas, faltam, faltam_links, entraram


async def reenviar_pendentes(db: Session) -> int:
    """A volta de um minuto (`main.py`): o ensino que esperava o meuPlano voltar é levado de novo, no intervalo de
    `ESPERAS_S`; deu certo, a prova vai à pessoa pelo WhatsApp. A linha é tomada pelo `tok` (`UPDATE … WHERE tok`):
    duas instâncias no deploy não criam a página duas vezes. Devolve quantos foram tentados."""
    from sqlalchemy import update

    from app.models.user import User
    n = 0
    for e in db.scalars(select(EnsinoWiki).where(EnsinoWiki.estado.in_(AGUARDANDO))).all():
        carregado = _carregar(db, e.gs_user_id)
        if carregado is None:
            continue
        dados = carregado[1]
        proxima = dados.get("proxima_em")
        if not proxima or datetime.fromisoformat(proxima) > _agora():
            continue
        tomou = db.execute(update(EnsinoWiki).where(EnsinoWiki.id == e.id, EnsinoWiki.tok == e.tok)
                           .values(tok=secrets.token_hex(3)))
        db.commit()
        if tomou.rowcount != 1:
            continue
        user = db.get(User, e.gs_user_id)
        mp = _cliente(db, user) if user is not None and user.ativo else None
        if mp is None:
            continue
        n += 1
        dados["tentativas"] = int(dados.get("tentativas") or 0) + 1
        saidas = await levar(db, user, e.telefone, mp, dados)
        atual = db.scalar(select(EnsinoWiki).where(EnsinoWiki.id == e.id))
        if atual is not None and atual.estado in AGUARDANDO:          # ainda fora: a próxima, ou desiste
            d = json.loads(cripto.decifrar(atual.dados_cifrados))
            if dados["tentativas"] < len(ESPERAS_S):
                d["proxima_em"] = (_agora() + timedelta(seconds=ESPERAS_S[dados["tentativas"]])).isoformat()
            else:
                d["proxima_em"] = None
                saidas = [_msg(DESISTI)]
            d["tentativas"] = dados["tentativas"]
            _salvar(db, user, e.telefone, atual.estado, d, atual.mp_wiki_id)
        if saidas:
            await _mandar(db, user, e.telefone, saidas, "[⏳ o ensino guardado, levado de novo ao meuPlano]")
    return n


async def _mandar(db, user, telefone: str, saidas: list[dict], pergunta: str) -> bool:
    """O que o sistema manda fora do turno da pessoa (a volta de um minuto), com a linha no Log do bot."""
    from app.services import assistente
    from app.services import assistente_paradas as par
    saiu = await par.enviar(telefone, saidas, guardar=lambda t: assistente._guardado(t, []))
    assistente._registrar(db, telefone, user, "respondeu" if saiu else "erro", pergunta=pergunta,
                          resposta=texto_de(saidas), ferramentas=["ensinar_bot"],
                          erro=None if saiu else "A resposta do ensino não saiu pelo gateway.")
    return saiu


async def _corrigir_texto(db, user, telefone, mp, wiki_id: int, dados: dict, args: dict, original: str):
    from app.services.integracoes import detalhe_do_upstream
    try:
        await mp.wiki_alterar(wiki_id, {"titulo": args["titulo"], "conteudo": args["conteudo"],
                                        "texto_original": original, "canal": "whatsapp",
                                        "motivo": "corrigido_texto"})
        pagina = await mp.wiki_pagina(wiki_id)
    except httpx.HTTPStatusError as e:
        if e.response.status_code >= 500:
            return [_msg("O meuPlano está fora do ar agora; a correção não foi gravada. Mande de novo daqui a pouco.")]
        return [_msg(f"❌ O meuPlano não gravou a correção: "
                     f"{str(detalhe_do_upstream(e.response) or e.response.status_code)}")]
    except httpx.HTTPError:
        return [_msg("O meuPlano está fora do ar agora; a correção não foi gravada. Mande de novo daqui a pouco.")]
    novos = {k: v for k, v in dados.items() if k not in ("correcao", "opcoes")}
    novos["original"] = original
    return _saida_da_prova(db, user, telefone, pagina, None, [], novos)


# =========================================================================== os toques e as respostas
def _cliente(db, user):
    from app.services.vinculos import SemConexao, cliente_meuplano
    try:
        mp = cliente_meuplano(db, user.id, so_proprio=True)
    except SemConexao:
        return None
    db.commit()
    return mp


_PREFIXOS_CLASSE = (("modelo", "modelo"), ("familia", "familia"), ("família", "familia"), ("tipo", "tipo"))


def _nomes_da_correcao(texto: str) -> dict:
    t = texto.strip().strip(".")
    for palavra, campo in _PREFIXOS_CLASSE:
        if _norm(t).startswith(_norm(palavra) + " "):
            return {campo: t[len(palavra):].strip(" :-")}
    return {"familia": t, "modelo": t, "tipo": t}


async def tratar(db: Session, user, telefone: str, evento: dict, texto: str | None):
    """O toque `wk:` e a resposta ao passo aberto. `None` = não é do ensino. `("saidas", [...])` = o sistema
    responde; `("ia", texto)` = segue para a IA com este texto (a correção do texto, com a marca; o assunto dos
    arquivos soltos; a OS escolhida para a foto)."""
    botao = str(evento.get("botao") or "")
    aberto = _carregar(db, user.id) if (botao.startswith(PREFIXO) or texto) else None
    if botao.startswith(PREFIXO):
        _, tok, acao = (botao.split(":", 2) + ["", ""])[:3]
        if aberto is not None and aberto[1].get("escolha", {}).get("tok") == tok:
            return await _escolheu(db, user, telefone, aberto, acao)
        if aberto is None or aberto[0].tok != tok or aberto[0].mp_wiki_id is None:
            return "saidas", [_msg("Esse botão é de uma prova antiga do wiki — nada foi feito.")]
        return "saidas", await _tocar(db, user, telefone, aberto, acao)
    if aberto is None or not texto:
        return None
    e, dados = aberto
    t = texto.strip()
    if e.estado.startswith("corrigindo") and _agora() - _ultimo_passo(e) > CORRIGIR_EM:
        return None                                        # a resposta da correção vale 30 min; depois é outro assunto
    if e.estado in AGUARDANDO and _norm(t).strip(" .!") in TENTAR_DE_NOVO:
        mp = _cliente(db, user)
        if mp is None:
            return "saidas", [_msg(SEM_TOKEN)]
        saidas = await levar(db, user, telefone, mp, {k: v for k, v in dados.items() if k != "tentativas"})
        return "saidas", saidas or [_msg(_fora_do_ar(len(dados.get("arquivos") or []), dados.get("titulo")))]
    if _soltos(e) and not links_so(t):
        # a resposta a "Quer guardar no wiki de quê?": vai à IA com a marca, e os arquivos guardados vão junto
        nomes = ", ".join(_rotulo_ref(r) for r in dados.get("arquivos") or []) or ", ".join(dados.get("links") or [])
        return "ia", (f"[📎 guardados à espera de um assunto do wiki: {nomes}. Se a mensagem pede para anexar numa OS "
                      f"ou tarefa, chame `anexar_fotos`; se diz de que é (ou traz o procedimento), chame `ensinar_bot` "
                      f"só com as palavras dela; os anexos vão junto sozinhos] {t}")
    if e.estado == "corrigindo_titulo":
        mp = _cliente(db, user)
        if mp is None:
            return "saidas", [_msg(SEM_TOKEN)]
        try:
            await mp.wiki_alterar(e.mp_wiki_id, {"titulo": t[:200], "canal": "whatsapp", "motivo": "corrigido_titulo"})
            pagina = await mp.wiki_pagina(e.mp_wiki_id)
        except httpx.HTTPError:
            return "saidas", [_msg("Não consegui gravar o título no meuPlano agora. Mande de novo.")]
        return "saidas", _saida_da_prova(db, user, telefone, pagina, None, [], dados)
    if e.estado == "corrigindo_classificacao":
        mp = _cliente(db, user)
        if mp is None:
            return "saidas", [_msg(SEM_TOKEN)]
        try:
            r = await mp.wiki_classificar(e.mp_wiki_id, {"nomes": _nomes_da_correcao(t)})
        except httpx.HTTPError:
            return "saidas", [_msg("Não consegui falar com o meuPlano agora. Mande de novo.")]
        return "saidas", _saida_da_prova(db, user, telefone, r, r.get("resolucao"), [], dados)
    if e.estado == "corrigindo_texto":
        _salvar(db, user, telefone, "corrigindo_texto", {**dados, "correcao": t}, e.mp_wiki_id)
        return "ia", (f"[✏️ correção do texto da página {e.mp_wiki_id} do wiki: refaça a estrutura com `ensinar_bot`, "
                      f"wiki_id={e.mp_wiki_id}, usando só o original e a correção. Original: «{dados['original']}»] "
                      f"Correção: {t}")
    return None


async def _tocar(db, user, telefone: str, aberto: tuple[EnsinoWiki, dict], acao: str) -> list[dict]:
    e, dados = aberto
    wid = e.mp_wiki_id
    if acao == "corrigir":
        tok = _salvar(db, user, telefone, "corrigir", dados, wid)
        return [_msg("O que corrigir?", _botoes(tok, [("c_titulo", "Título"), ("c_classe", "Classificação"),
                                                      ("c_texto", "Texto")]))]
    if acao in ("c_titulo", "c_classe", "c_texto"):
        estado, frase = {"c_titulo": ("corrigindo_titulo", "Mande o título novo."),
                         "c_classe": ("corrigindo_classificacao",
                                      "Diga a família, o modelo ou o tipo certo (ex.: «modelo 7SR5111»)."),
                         "c_texto": ("corrigindo_texto", "Mande a correção do texto (escrita ou em áudio).")}[acao]
        _salvar(db, user, telefone, estado, dados, wid)
        return [_msg(frase)]
    mp = _cliente(db, user)
    if mp is None:
        return [_msg(SEM_TOKEN)]
    try:
        if acao == "ok":
            pagina = await mp.wiki_validar(wid)
            _salvar(db, user, telefone, "validado", dados, wid)
            return [_msg(f"✅ Validado: «{pagina.get('titulo')}». Daqui em diante eu respondo com ele.\n"
                         f"🔗 {pagina.get('link')}")]
        if acao == "descartar":
            await mp.wiki_descartar(wid)
            _salvar(db, user, telefone, "descartado", dados, wid)
            return [_msg("🗑️ Descartado. Fica no histórico do meuPlano, fora das respostas do bot.")]
        if acao.startswith("op") and acao[2:].isdigit():
            opcoes = dados.get("opcoes") or []
            i = int(acao[2:])
            if i >= len(opcoes):
                return [_msg("Essa opção não existe mais — nada foi feito.")]
            r = await mp.wiki_classificar(wid, {"campo": opcoes[i]["campo"], "id": str(opcoes[i]["id"])})
            return _saida_da_prova(db, user, telefone, r, r.get("resolucao"), [],
                                   {k: v for k, v in dados.items() if k != "opcoes"})
    except httpx.HTTPStatusError as ex:
        from app.services.integracoes import detalhe_do_upstream
        return [_msg(f"❌ O meuPlano recusou: {str(detalhe_do_upstream(ex.response) or ex.response.status_code)}")]
    except httpx.HTTPError:
        return [_msg("Não consegui falar com o meuPlano agora. Toque de novo daqui a pouco.")]
    return [_msg("Esse botão não é desta prova — nada foi feito.")]


# =========================================================================== o que chega DEPOIS (o mesmo aprendizado)
def links_so(texto: str) -> bool:
    """A mensagem é só link(s) (fora os do Google Maps)."""
    t = _LINK.sub("", texto or "").strip(" \n.,;")
    return bool(links(texto)) and not t


async def _para_a_pagina(db, user, telefone: str, aberto: tuple[EnsinoWiki, dict], refs: list[dict],
                         urls: list[str]) -> list[dict]:
    """Anexa JÁ na página aberta (sem pedir de novo). meuPlano fora: guarda e a volta de um minuto leva."""
    e, dados = aberto
    mp = _cliente(db, user)
    if mp is None:
        return [_msg(SEM_TOKEN)]
    titulo = dados.get("titulo") or dados.get("args", {}).get("titulo") or f"página {e.mp_wiki_id}"
    falhas, faltam, faltam_links, entraram = await _subir(mp, e.mp_wiki_id, telefone, refs, urls)
    if faltam or faltam_links:
        pend = {**dados, "wiki_id": e.mp_wiki_id, "titulo": titulo, "arquivos": faltam, "links": faltam_links,
                "falhas": falhas}
        return _aguardar(db, user, telefone, pend, primeira=True)
    try:
        pagina = await mp.wiki_pagina(e.mp_wiki_id)
    except (httpx.HTTPError, whatsapp.GatewayIndisponivel):
        pagina = None
    _salvar(db, user, telefone, e.estado, dados, e.mp_wiki_id, manter_tok=True)    # o passo segue; a validade renova
    linhas = []
    if entraram:
        linhas.append(f"📎 Entrou na página «{(pagina or {}).get('titulo') or titulo}»:" +
                      "".join(f"\n• {_rotulo_anexo(a)}" for a in entraram))
    if falhas:
        linhas.append("Não entraram:" + "".join(f"\n• {f}" for f in falhas))
    if pagina is not None:
        linhas.append(f"🔗 {pagina.get('link')}")
    return [_msg("\n".join(linhas))]


def _segurar(db, user, telefone: str, aberto, refs: list[dict], urls: list[str]) -> list[dict]:
    """Sem página aberta: guarda no BANCO e pergunta UMA vez de que é o wiki (o que vier em 30 min vai junto)."""
    antes = aberto[1] if aberto is not None and _soltos(aberto[0]) else {}
    dados = {"arquivos": _juntar(antes.get("arquivos") or [], refs),
             "links": list(dict.fromkeys([*(antes.get("links") or []), *urls]))}
    _salvar(db, user, telefone, "arquivos_soltos", dados, None)
    rotulos = ", ".join([_rotulo_ref(r) for r in refs] + urls)
    if antes:
        return [_msg(f"📎 Guardei {rotulos} junto.")]
    return [_msg(f"📎 Guardei {rotulos}. Quer guardar no wiki de quê? Diga o assunto (ex.: «programação das SKCs dos "
                 "trackers») ou mande o procedimento: o que chegar nos próximos 30 minutos vai junto. Se é para anexar "
                 "numa OS ou tarefa, diga qual.")]


async def chegou_arquivo(db, user, telefone: str, evento: dict) -> list[dict] | None:
    """O ZIP, o RAR, o EXE, o Word… que chega (com ou sem frase). Página aberta: entra nela já. Ensino esperando o
    meuPlano: vai junto. Sem nada aberto: guardado no banco, e a pergunta curta de que é (a legenda, se houver, vai à
    IA, que decide). `None` = segue o caminho de sempre (o PDF tem os dele)."""
    ref = _ref_arquivo(evento)
    if _e_pdf(ref):
        return None
    aberto = _carregar(db, user.id)
    if aberto is not None and aberto[0].estado in AGUARDANDO:
        e, dados = aberto
        _salvar(db, user, telefone, e.estado, {**dados, "arquivos": _juntar(dados.get("arquivos") or [], [ref])},
                e.mp_wiki_id, manter_tok=True)
        return [_msg(f"📎 Guardei {_rotulo_ref(ref)} junto: vai quando o meuPlano voltar.")]
    if aberto is not None and _ativo(aberto[0]):
        return await _para_a_pagina(db, user, telefone, aberto, [ref], [])
    if ref["legenda"]:
        antes = aberto[1] if aberto is not None and _soltos(aberto[0]) else {}
        _salvar(db, user, telefone, "arquivos_soltos", {"arquivos": _juntar(antes.get("arquivos") or [], [ref]),
                                                       "links": antes.get("links") or []}, None)
        return None                                        # a legenda vai à IA (o pedido pode estar nela)
    return _segurar(db, user, telefone, aberto, [ref], [])


async def chegou_links(db, user, telefone: str, texto: str) -> list[dict] | None:
    """A mensagem que é SÓ link, com ensino aberto (página, esperando o meuPlano ou arquivos soltos)."""
    if not links_so(texto):
        return None
    aberto = _carregar(db, user.id)
    if aberto is None:
        return None
    e, dados = aberto
    urls = links(texto)
    if e.estado in AGUARDANDO:
        _salvar(db, user, telefone, e.estado, {**dados, "links": list(dict.fromkeys([*(dados.get("links") or []),
                                                                                       *urls]))},
                e.mp_wiki_id, manter_tok=True)
        return [_msg("🔗 Guardei o link junto: vai quando o meuPlano voltar.")]
    if _ativo(e):
        return await _para_a_pagina(db, user, telefone, aberto, [], urls)
    if _soltos(e):
        return _segurar(db, user, telefone, aberto, [], urls)
    return None


async def chegou_fotos(db, user, telefone: str) -> list[dict] | None:
    """Fotos/vídeos SEM legenda com um ensino aberto: o SELETOR curto (a página do wiki, ou a OS do dia, ou outra
    OS/tarefa), e o escolhido é salvo já. Ensino esperando o meuPlano: vai junto. `None` = o caminho de sempre."""
    lista = fotos.recebidas(telefone)
    if not lista or any(f.get("legenda") for f in lista):
        return None
    aberto = _carregar(db, user.id)
    if aberto is None:
        return None
    e, dados = aberto
    refs = [_ref_foto(f) for f in lista]
    if e.estado in AGUARDANDO:
        _salvar(db, user, telefone, e.estado, {**dados, "arquivos": _juntar(dados.get("arquivos") or [], refs)},
                e.mp_wiki_id, manter_tok=True)
        return [_msg(f"📷 Guardei {fotos.quantos(lista)} junto: vai quando o meuPlano voltar.")]
    if not (_ativo(e) or _soltos(e)):
        return None
    os_ = None
    mp = _cliente(db, user)
    if mp is not None:
        try:
            os_ = await asyncio.wait_for(fotos.os_atual(db, user, mp), timeout=8)
        except Exception:                                  # noqa: BLE001 — sem a OS do dia, o botão genérico
            os_ = None
    titulo = (dados.get("titulo") or dados.get("args", {}).get("titulo")) if _ativo(e) else None
    tok = secrets.token_hex(3)
    escolha = {"tok": tok, "refs": refs, "os": os_ and {"os": os_["os_id"], "tarefa": os_["id"],
                                                        "usina": os_.get("plant_name")}}
    _salvar(db, user, telefone, e.estado, {**dados, "escolha": escolha}, e.mp_wiki_id, manter_tok=True)
    botoes = [("mw", "📘 No wiki" if titulo else "📘 No wiki, junto")]
    if os_ is not None:
        botoes.append(("mo", f"📋 OS {os_['os_id']}"[:20]))
    botoes.append(("mx", "📋 Outra OS/tarefa"))
    onde = f"no wiki «{titulo}»" if titulo else "no wiki, junto com o que você mandou"
    os_txt = (f", na OS {os_['os_id']}" + (f" de {os_['plant_name']}" if os_.get("plant_name") else "")
              if os_ is not None else "")
    return [_msg(f"Onde guardo {fotos.quantos(lista)}? {onde}{os_txt}, ou em outra OS/tarefa?",
                 [(f"{PREFIXO}{tok}:{a}", t) for a, t in botoes])]


async def _escolheu(db, user, telefone: str, aberto: tuple[EnsinoWiki, dict], acao: str):
    """O toque no seletor das fotos/vídeos: o wiki salva JÁ; a OS segue para a IA com o alvo dito."""
    e, dados = aberto
    escolha = dados.pop("escolha")
    refs = escolha.get("refs") or []
    _salvar(db, user, telefone, e.estado, dados, e.mp_wiki_id, manter_tok=True)
    if acao == "mw":
        if _ativo(e):
            return "saidas", await _para_a_pagina(db, user, telefone, (e, dados), refs, [])
        return "saidas", _segurar(db, user, telefone, (e, dados) if _soltos(e) else None, refs, [])
    vistos = {f["id"] for f in fotos.recebidas(telefone)}
    if not any(r["id"] in vistos for r in refs):
        return "saidas", [_msg("As fotos/vídeos desta escolha já não estão comigo (passaram 30 min). Mande de novo.")]
    if acao == "mo" and escolha.get("os"):
        o = escolha["os"]
        return "ia", f"{fotos.mensagem(telefone)} Anexar na OS {o['os']}, tarefa {o['tarefa']} (a pessoa escolheu)."
    return "ia", f"{fotos.mensagem(telefone)} A pessoa quer numa OS ou tarefa: pergunte qual."


def texto_de(saidas: list[dict]) -> str:
    return "\n\n".join(s["texto"] for s in saidas)


FERRAMENTAS = {"ensinar_bot": (ensinar_bot, FERRAMENTA)}
