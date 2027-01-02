"""O assistente do WhatsApp — o Gestão Solar é o GUARDIÃO.

1. A mensagem chega pelo gateway (`/api/v1/interno/whatsapp/evento`).
2. O número é casado com uma conta do Gestão Solar (`gs_users.telefone`). Sem conta, não há
   conversa: o bot é uma tecnologia do Gestão Solar. A exceção (13/12/2026): o número que o
   minhaFatura reconhece como cliente ou vendedor de lá conversa só sobre as faturas dele
   (`_atender_de_fora`, `assistente_minhafatura`).
3. Um orquestrador (DeepSeek, uma chamada por rodada) escolhe as ferramentas:
   - GERAÇÃO → API do meuWatt (`assistente_geracao`), só das usinas concedidas;
   - MANUTENÇÃO → o assistente do meuPlano, falando como esta pessoa (`manutencao`).
   Sempre com o token PRÓPRIO da pessoa (regra do dono, 23/10/2026): sem o dela, aquela
   parte não responde — nunca cai no da empresa nem no da plataforma.
4. A resposta, os PDFs e os gráficos saem pelo gateway.

Velocidade: pergunta de manutenção que só precisou do meuPlano volta DIRETO — a resposta
dele não passa por uma segunda rodada aqui.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from contextvars import ContextVar
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any, Collection, Sequence

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.clients import whatsapp
from app.core import cripto
from app.core.config import get_settings
from app.core.datas import agora, hora_brt
from app.core.db import SessionLocal
from app.core.telefone import normalizar
from app.models.conversa_whatsapp import ConversaWhatsapp, RegistroBot
from app.models.user import Perfil, User
from app.services import assistente_geracao as ger
from app.services import assistente_cadastro as cad
from app.services import assistente_fotos as fotos
from app.services import assistente_wiki as wiki
from app.services import assistente_zelador as zelador
from app.services import assistente_pdf as pdf
from app.services import esqueci_a_senha
from app.services import assistente_conta as conta
from app.services import assistente_local as local
from app.services import assistente_relatorio as relatorio
from app.services import assistente_formulario as formulario
from app.services import assistente_helper as helper
from app.services import assistente_paradas as par
from app.services import assistente_catalogo as catalogo
from app.services import assistente_meuguarda as mg
from app.services import assistente_minhafatura as mf
from app.services import assistente_termovision as tv
from app.services import assistente_campo as campo
from app.services import assistente_mapa as mapa
from app.services import assistente_automacoes as auto_bot
from app.services import assistente_caixa as caixa_bot
from app.services import assistente_aviso_cliente as aviso_cliente
from app.services import assistente_email as email_bot
from app.services import memoria

log = logging.getLogger("gs.assistente")

MAX_RODADAS = 6
#: com o catálogo: achar a consulta, ler e desenhar duas ou três séries não cabia em 6 (o dono, 17/11/2026: "Gere um
#: gráfico da potência do relé com a potência dos inversores do skid 1" — as 6 voltas acabaram antes da série do relé)
MAX_RODADAS_CATALOGO = 10
HISTORICO = 20                # mensagens guardadas (user + assistant)
TETO_RESULTADO = 14000        # caracteres de cada resultado de ferramenta que vão ao modelo

DESCONHECIDO = ("Este é o bot do Gestão Solar e só atende números cadastrados. "
                "Peça à sua empresa de O&M para cadastrar este telefone na sua conta do Gestão Solar.")
NAO_LIBERADO = ("Seu acesso ao bot do WhatsApp ainda não foi liberado. "
                "Peça ao gerente da sua empresa de O&M para liberar na sua conta, "
                "com o seu token do meuWatt ou do meuPlano.")
LIMPAR = {"/novo", "novo", "/reset", "zerar", "limpar", "limpar contexto"}


# --------------------------------------------------------------------------- identidade
def conta_do_telefone(db: Session, telefone: str) -> User | None:
    """O número casa com UMA conta ativa — tolerante ao nono dígito (DDD + 8 finais)."""
    try:
        alvo = normalizar(telefone)
    except Exception:                                      # noqa: BLE001
        return None
    if not alvo:
        return None
    dig = alvo.lstrip("+")
    contas = db.scalars(select(User).where(User.ativo, User.telefone.isnot(None))).all()
    exatas = [u for u in contas if u.telefone == alvo]
    if len(exatas) == 1:
        return exatas[0]

    def chave(d: str):
        d = d.lstrip("+")
        return (d[2:4], d[-8:]) if d.startswith("55") and len(d) >= 12 else None

    cands = [u for u in contas if chave(u.telefone) == chave(dig)]
    return cands[0] if len(cands) == 1 else None


# --------------------------------------------------------------------------- manutenção
_MANUTENCAO = {"type": "function", "function": {
    "name": "manutencao",
    "description": ("Pergunta ao meuPlano (manutenção/O&M): ordens de serviço, cronograma, pendências, estoque, "
                    "spare parts, documentos, projetos, manuais, wiki e procedimentos, contatos de usina, de "
                    "concessionária e de fornecedor; o CADASTRO dos equipamentos e da REDE da usina (switch, roteador, "
                    "gateway, logger, DJ, marca/modelo/série, IP, fibra, cabo de rede, RS485, COM, escravo, I/O: o "
                    "diagrama de rede), criar, completar, mudar e apagar. Passe a pergunta COMPLETA, com usina e período "
                    "(descrição de rede ou de equipamento: a mensagem da pessoa INTEIRA, palavra por palavra). Também o "
                    "FINANCEIRO (contas a pagar e a receber, saldos, DRE, fluxo de caixa, margem, pagar/dar baixa), "
                    "contratos, diária e dia de trabalho de prestador; as PROPOSTAS COMERCIAIS do CRM (mandar o PDF da proposta, "
                    "alterar o texto dela); o DIÁRIO DE OBRA (anotações e fotos da obra: o que foi feito, o que "
                    "atrapalhou, o avanço de cada etapa). O RELATÓRIO da OS em PDF é `relatorio_da_os`; texto e fotos "
                    "para as INFORMAÇÕES DO RELATÓRIO de uma OS são `informacoes_do_relatorio`."),
    "parameters": {"type": "object", "properties": {
        "pergunta": {"type": "string"},
        "continuar": {"type": "boolean", "description": (
            "true quando esta consulta é só o 1º passo de um pedido que segue AQUI, numa ferramenta deste bot — ex.: "
            "achar o número da OS (pela usina e pelo assunto) para `informacoes_do_relatorio` ou `relatorio_da_os`. "
            "A resposta do meuPlano volta para você, e você chama a próxima ferramenta.")}},
        "required": ["pergunta"]}}}


#: Documento ASSINADO com o certificado digital da pessoa é ação. No meuPlano, a ferramenta de
#: PDF assina dentro de uma LEITURA (sem proposta, sem "Confirmar"), e o Gestão Solar não teria
#: como pedir a senha depois: ela é pedida AQUI, antes de o pedido sair (avaliação 11).
ASSINATURA = re.compile(r"(?i)\bassin(?:a|e|ar|em|ad[oa]s?|aturas?)\b|\bcertificado\s+digital")
#: A pergunta sobre o ESTADO ("a OS 1638 já foi assinada?", "faltam assinar quais?") é leitura —
#: se não trouxer verbo de pedido. "Pode assinar a OS?" e "me manda o PDF assinado?" são pedidos
#: com ponto de interrogação, e o "?" sozinho não separa um do outro.
_ESTADO = re.compile(r"(?i)\b(?:foi|foram|est[áa]|est[ãa]o|t[áa]|ficou|ficaram|j[áa])\s+(?:\w+\s+){0,2}?assinad[oa]s?\b"
                     r"|\bfalta(?:m|va)?\s+assinar\b|\b(?:tem|t[êe]m|h[áa]|status|situa[çc][ãa]o)\s+(?:d[ae]\s+)?assinaturas?\b")
_PEDIDO = re.compile(r"(?i)\b(?:pode|podem|poderia|consegue|conseguiria|d[áa]\s+pra|tem\s+como|manda|mande|me\s+passa|"
                     r"envia|envie|gera|gere|gerar|faz|fa[çc]a|quero|queria|preciso|assina|assine|assinem)\b")


#: Quem assina um CONTRATO (o signatário) não é pedido de assinar com o certificado: "falta o valor e quem
#: assina/gerencia" virou "Assinar com o seu certificado… Criar um contrato" (29/10/2026).
_SIGNATARIO = re.compile(r"(?i)\bquem\s+(?:\w+\s+){0,2}?assin\w*|\bdatas?\s+d[ae]\s+assinatura\b|\bsignat[áa]ri[oa]s?\b")
#: O meuPlano só assina com o certificado o PDF de OS e de tarefa/ensaio (`tools_pdf.py` de lá). Contrato sem nenhum
#: deles não é assinatura digital: "vigência, valor, documento e assinatura ficam pendentes" virou "Assinar com o
#: seu certificado… Criar o contrato" de novo (29/10/2026, Mairinque).
_CONTRATO = re.compile(r"(?i)\bcontratos?\b")
#: "o PDF da OS sem assinatura" é o contrário do pedido (revisão de 11/11/2026: ia esperar o PIN) — mas só quando
#: não sobra negação nem julgamento: "sem assinatura não vale / o cliente recusa / não tem validade" é o pedido.
_SEM_ASSINATURA = re.compile(r"(?i)\bsem\s+(?:a\s+)?assin\w*|\bn[ãa]o\s+(?:precisa\s+(?:ser\s+)?)?assin\w*")
_JULGAMENTO = re.compile(r"(?i)\b(?:n[ãa]o|nem|nunca)\s+(?:\w+\s+){0,2}?(?:vale\w*|serv\w*|aceit\w*|prest\w*|d[áa]|adianta|"
                         r"rola|tem\s+validade)\b|recus\w*|inv[áa]lid\w*|sem\s+validade")
_ASSINAVEL = re.compile(r"\bOS\b|(?i:\bpdf\b|\btarefas?\b|\bensaios?\b|\brelat[óo]rios?\b|\bordens?\s+de\s+servi[çc]o\b)")


def _pede_assinatura(texto: str) -> bool:
    """Pedido de documento ASSINADO ("me manda o PDF da OS assinado", "pode assinar a OS?"), e não
    pergunta sobre o estado da assinatura ("a OS 1638 já foi assinada?" — avaliação 12). Na dúvida,
    é pedido: o que custa é um SIM a mais, e não um documento assinado sem a pessoa saber."""
    t = _SIGNATARIO.sub(" ", texto or "")
    sem = _SEM_ASSINATURA.sub(" ", t)
    if not _JULGAMENTO.search(sem):                       # na dúvida, é pedido
        t = sem
    if _CONTRATO.search(t) and not _ASSINAVEL.search(t):
        return False
    return bool(ASSINATURA.search(t)) and not (_ESTADO.search(t) and not _PEDIDO.search(t))


#: O que vai junto de cada pergunta ao meuPlano: a resposta de lá chega inteira à pessoa (o atalho de `responder`), e
#: "curta" só não bastava (29/10/2026: 14 linhas para "crie um contrato", com os dados pedidos todos de uma vez).
PARA_O_WHATSAPP = ("\n\n(Resposta para WhatsApp: no máximo 3 linhas curtas, só o que foi pedido, sem bastidor, sem "
                   "tabela e sem explicar o que não existe: ninguém lê textão. Dá para fazer com uma escolha sua? "
                   "Proponha já e diga em uma linha o que escolheu. Faltando dado, pergunte UMA coisa por vez e "
                   "liste as opções quando houver.)")


async def manutencao(ctx: ger.Contexto, a: dict) -> dict:
    from app.services.vinculos import SemConexao, cliente_meuplano
    try:
        mp = cliente_meuplano(ctx.db, ctx.user.id, so_proprio=True)
    except SemConexao as e:
        return {"erro": f"Manutenção indisponível: {e}"}
    pedido = a.get("pergunta") or ""
    ctx.credencial = ctx.credencial or _e_de_credencial(pedido)
    pergunta = pedido + PARA_O_WHATSAPP
    # A API de lá é sem estado: a conversa vai junto. Sem ela, o "sim" a uma proposta do próprio
    # meuPlano ("Confirma que eu crie assim?") chegava lá sozinho, e ele recomeçava do zero.
    mensagens = [*ctx.historico[-HISTORICO_MEUPLANO:], {"role": "user", "content": pergunta}]
    if (pdf.do_pedido(ctx) and (_pede_assinatura(pedido) or _pede_assinatura(ctx.pedido))
            and not re.search(r"\bOS\b|(?i:\btarefas?\b|\bensaios?\b|\bordens?\s+de\s+servi[çc]o\b)", pedido)):
        # o PDF que ela encaminhou não está no meuPlano: lá a assinatura é a do PDF de OS e de tarefa
        return {"erro": "A pessoa mandou um PDF por aqui: se o pedido é assinar esse PDF, use `assinar_pdf` (o meuPlano "
                        "não tem o arquivo); se é um documento do meuPlano, peça com o número da OS ou da tarefa."}
    if _pede_assinatura(pedido) or _pede_assinatura(ctx.pedido):
        return await _assinatura_com_pin(ctx, mp, mensagens)
    ctx.db.commit()                                       # solta a conexão: o meuPlano leva até 2 min
    r = await _perguntar_ao_meuplano(mp, mensagens)
    if r.get("texto"):
        r["texto"] = await _pdfs_dos_links(ctx, r["texto"])
    ctx.segredos.extend(str(v) for v in r.pop("segredos", None) or [] if v)
    if formulario.valida(r.get("escolha")):
        ctx.escolha = r.pop("escolha")
        r["formulario"] = formulario.para_a_ia(ctx.escolha)
    r.pop("escolha", None)
    if r.get("type") != "proposal":
        return r
    proposta = _proposta_do_meuplano(ctx, r, mensagens)
    return {**proposta, "formulario": r["formulario"]} if "formulario" in r else proposta


#: O link público de um PDF que o assistente do meuPlano gerou (PDF da OS, da tarefa, spare parts, estoque).
_LINK_DE_PDF = re.compile(r"https?://[^\s/]+/api/public/share/[\w-]+/items/\d+/(?:view|download)")
#: O link público de um documento ANEXADO no meuPlano (o manual e o certificado do instrumento, o datasheet, o
#: projeto). Com `arquivo=1` vem o arquivo com o nome dele; sem, o link redireciona ao storage, sem nome.
_LINK_DE_DOCUMENTO = re.compile(r"https?://[^\s/]+/api/public/documents/[a-z_]+/\d+\?t=[\w-]+")


async def _baixar(url: str) -> httpx.Response:
    async with httpx.AsyncClient(timeout=60) as c:
        return (await c.get(url)).raise_for_status()


async def _pdfs_dos_links(ctx: ger.Contexto, texto: str, para_assinar: list | None = None) -> str:
    """O PDF que o meuPlano devolve como LINK vai como ARQUIVO no chat: lá o arquivo só sai no bot DELE (09/11/2026,
    o dono: "eu pedi pdf da OS, ele me mandou link. Mas eu quero receber o pdf"). Vale também para o documento anexado
    (11/11/2026, o dono: "quero poder pedir o manual dos equipamentos para o bot"). Só do endereço do meuPlano; sem
    conseguir mandar, o link fica."""
    from urllib.parse import urlsplit
    meuplano = urlsplit(get_settings().meuplano_api_url).netloc
    for url in dict.fromkeys([*_LINK_DE_PDF.findall(texto), *_LINK_DE_DOCUMENTO.findall(texto)]):
        if urlsplit(url).netloc != meuplano:
            continue
        try:
            resp = await _baixar(url + "&arquivo=1" if "/api/public/documents/" in url else url)
        except httpx.HTTPError:
            log.warning("assistente: não baixei o PDF do meuPlano", exc_info=True)
            if para_assinar is not None:                  # o link do PDF SEM assinatura não sai como se fosse o pedido
                texto = texto.replace(url, "(não consegui baixar o PDF para assinar: peça de novo)")
            continue
        tipo = resp.headers.get("content-type", "")
        nome = re.search(r'filename="([^"]+)"', resp.headers.get("content-disposition", ""))
        if "wordprocessingml" in tipo:                    # o Word da proposta (01/12/2026: "me dá o word")
            arq = nome.group(1) if nome else "Documento.docx"
            if (await relatorio._mandar(ctx, resp.content, re.sub(r"(?i)\.docx$", "", arq), nome=arq,
                                        mime=tipo.split(";")[0].strip()))["enviado_no_chat"]:
                texto = texto.replace(url, "(o Word vai aqui no chat)")
            continue
        if "pdf" not in tipo:
            continue
        titulo = re.sub(r"(?i)\.pdf$", "", nome.group(1)) if nome else "Documento"
        # o PDF de OS e de tarefa pedido assinado vai à espera do PIN; o manual, o estoque etc. vão como sempre
        if para_assinar is not None and re.match(r"(?i)(?:os|ensaio)_\d+", nome.group(1) if nome else ""):
            para_assinar.append({"bytes": resp.content, "nome": f"{titulo}.pdf"})
            texto = texto.replace(url, "(o PDF, para assinar com o seu PIN)")
            continue
        if (await relatorio._mandar(ctx, resp.content, titulo))["enviado_no_chat"]:
            texto = texto.replace(url, "(o PDF vai aqui no chat)")
    return texto


async def _perguntar_ao_meuplano(mp, mensagens: list[dict]) -> dict:
    """Um turno do assistente do meuPlano: `{texto}`, `{erro}` ou a proposta crua de lá."""
    run_id = await mp.assistente_chat(None, mensagens)
    for _ in range(60):                                   # até ~2 min
        await asyncio.sleep(2)
        r = await mp.assistente_run(None, run_id)
        if r.get("status") == "DONE":
            if r.get("type") == "proposal":
                return r
            # as senhas que o turno revelou (o meuPlano novo as entrega): somem daqui pelo VALOR
            return {"texto": r.get("text") or "", **({"segredos": r["segredos"]} if "segredos" in r else {}),
                    **({"escolha": r["escolha"]} if r.get("escolha") else {})}
        if r.get("status") == "ERROR":
            return {"erro": r.get("error") or "O meuPlano não conseguiu responder."}
    return {"erro": "O meuPlano demorou demais para responder."}


async def _assinatura_com_pin(ctx: ger.Contexto, mp, mensagens: list[dict]) -> dict:
    """O documento do meuPlano pedido ASSINADO ("me manda o PDF da OS 1638 assinado"). Antes ia ao meuPlano depois de
    um Sim, e lá saía assinado com o certificado da pessoa — quem trocasse o celular da conta dela no oem-gs levava a
    assinatura dela com um toque (revisão adversarial de 11/11/2026). Agora o meuPlano o entrega SEM assinar (por
    token pessoal ele não assina sem o PIN) e o bot o assina pela porta única do PDF encaminhado: o PIN."""
    ctx.db.commit()                                       # solta a conexão: o meuPlano leva até 2 min
    r = await _perguntar_ao_meuplano(mp, mensagens)
    if r.get("erro"):
        return {"erro": f"{r['erro']} Nada foi assinado."}
    if r.get("type") == "proposal":
        return {"erro": "O meuPlano pediu uma confirmação para isso: peça de novo, em partes. Nada foi assinado."}
    ctx.segredos.extend(str(v) for v in r.get("segredos") or [] if v)
    arquivos: list[dict] = []
    texto = await _pdfs_dos_links(ctx, r.get("texto") or "", para_assinar=arquivos)
    if not arquivos:
        return {"texto": texto}                           # o meuPlano não entregou documento: nada a assinar
    pin = await pdf.pedir_pin(ctx, arquivos)
    if "erro" in pin:
        # sem o PIN criado (ou sem certificado): o PDF não some — vai sem assinatura, e a pessoa sabe por quê
        foram = sum([(await relatorio._mandar(ctx, a["bytes"], a["nome"].removesuffix(".pdf")))["enviado_no_chat"]
                     for a in arquivos])
        dito = (" O PDF foi mandado aqui SEM assinatura (não peça de novo)." if foram == len(arquivos) else
                " Nem o PDF sem assinatura saiu: o WhatsApp não aceitou o arquivo." if not foram else
                f" Mandei aqui {foram} de {len(arquivos)} PDFs SEM assinatura; os outros o WhatsApp não aceitou.")
        return {"erro": pin["erro"] + dito}
    return {"texto": texto, **pin}


#: Quantas mensagens da conversa vão ao meuPlano junto com a pergunta.
HISTORICO_MEUPLANO = 8
#: Quanto vale a proposta do meuPlano esperando o SIM (é para ler o resumo com calma).
PRAZO_PROPOSTA_MP_S = 600


#: Os números que a pessoa procura na tela, com o nome que ela usa ("sessao_id" é do sistema).
_NUMEROS = {"os_id": "OS", "task_id": "tarefa"}


def _o_que_nasceu(dados: Any, resumo: str = "") -> str:
    """O número do que o meuPlano criou ("OS 1639, PROGRAMADA") — sem ele a pessoa não acha
    na tela o que acabou de pedir. O que o resumo já diz não se repete."""
    if not isinstance(dados, dict):
        return ""
    partes = [f"{rotulo} {dados[k]}" for k, rotulo in _NUMEROS.items()
              if dados.get(k) and not re.search(rf"(?<!\d){dados[k]}(?!\d)", resumo)]
    if dados.get("status") and str(dados["status"]) not in resumo:
        partes.append(str(dados["status"]))
    return f" ({', '.join(partes)})" if partes else ""


def _desfecho_do_meuplano(resumo: str, dados: Any) -> str:
    """O que a pessoa lê depois do Sim — o RESULTADO que o meuPlano devolveu, não a proposta repetida
    (avaliação 22: desinstalar 2 inversores voltou "1 removido; 1 bloqueado" e o bot dizia "✅ Feito").
    - `erro` com 200 (o handler recusou sem gravar: "Não dá para apagar 'X': está em uso…") → ❌;
    - falha de item (`erros`: lá, todo handler que engole falha item a item a devolve — desinstalar, criar e
      apagar ligação de rede) → ⚠️ em parte, com os motivos; ❌ se todo contador do que deu certo é zero;
    - senão ✅, com o resultado dele quando vem."""
    dados = dados if isinstance(dados, dict) else {}
    if dados.get("erro"):
        erro = str(dados["erro"]).rstrip(". ")
        if erro.startswith(("[", "{")):                  # a validação crua de lá (OS 2090, 08/12/2026): fica no log
            log.warning("meuPlano recusou com erro técnico: %s", erro[:2000])
            erro = "um erro interno de lá nos dados do pedido, não no que você pediu"
        return f"❌ O meuPlano recusou: {erro}. Nada foi feito."
    texto = resumo + _o_que_nasceu(dados, resumo)
    resultado = str(dados.get("resumo") or "").rstrip(". ")
    # o "Feito: <a proposta>" de lá não se repete (09/11/2026: "Alterar a OS (…). Resultado: Feito: Alterar a OS (…)")
    if resultado and re.sub(r"(?i)^feito:\s*", "", resultado) != resumo.rstrip(". "):
        texto = f"{resumo.rstrip('. ')}{_o_que_nasceu(dados, resumo)}. Resultado: {resultado}."
    erros = dados.get("erros") or []
    if erros:
        if not dados.get("resumo"):
            texto = f"{resumo.rstrip('. ')}: {len(erros)} item(ns) com falha."
        motivos = [str(e["detail"]) for e in erros if isinstance(e, dict) and e.get("detail")]
        lista = "".join(f"\n• {m}" for m in motivos[:5]) + (f"\n• … e mais {len(motivos) - 5}" if len(motivos) > 5 else "")
        # todo contador do que deu certo em zero ("0 equipamento(s) removido(s)"): nada foi feito — "EM PARTE" mentia
        # (avaliação 23). O que foi pulado por já estar vazio não é feito.
        contadores = [v for k, v in dados.items() if type(v) is int and not k.startswith("pulados")]
        if contadores and not any(contadores):
            return f"❌ O meuPlano recusou: {texto}{lista}\n\nNada foi feito."
        return f"⚠️ Feito EM PARTE no meuPlano: {texto}{lista}"
    return f"✅ Feito no meuPlano: {texto}"


def _o_que_ficou(p: Any) -> str:
    """O que do pedido da pessoa foi feito e o que não foi, quando um passo falha — nas palavras
    DELA, nunca a instrução que o bot mandou ao meuPlano (avaliação 13)."""
    de = f"Do seu pedido «{p.pedido[:200]}»" if p.pedido else "Do seu pedido"
    if p.feitos:
        return (f"{de}, antes disso já foi feito: {'; '.join(p.feitos)}. O resto não foi feito. Confira e peça de "
                "novo o que faltar.")
    return f"{de}, nada além disso foi feito. Confira e peça de novo o que faltar."


#: O campo de acesso com nome de senha (o mesmo critério do meuPlano para o que ele revela).
_CHAVE_DE_SENHA = re.compile(r"(?i)senha|passw|pwd|\bpin\b|chave|token|segredo|secret|community")


def _valores_secretos(args: Any) -> list[str]:
    """Os valores de senha de uma proposta do meuPlano — os `campos` de gravar ou alterar um acesso, marcados como
    segredo ou com nome de senha. A prévia de lá já os esconde; a mensagem da pessoa e o log, não."""
    campos = args.get("campos") if isinstance(args, dict) else None
    return [str(c["valor"]) for c in campos if isinstance(c, dict) and c.get("valor")
            and (c.get("is_segredo") or _CHAVE_DE_SENHA.search(str(c.get("chave") or "")))] if isinstance(campos, list) else []


#: As ações do DIÁRIO DE OBRA do meuPlano que levam as fotos e vídeos da conversa (devolvem `midia_para`).
OBRA_COM_MIDIA = {"anotar_diario_de_obra", "lancar_dia_de_obra"}

#: As ações do meuPlano que CRIAM OS. A prévia delas tem de trazer a linha `kind="gerente"` (o Renan, 10/12/2026: a
#: OS de Ibitinga foi proposta sem ele de gerente, a IA escreveu "o Renan não apareceu na proposta" e o Sim a criou
#: assim). Sem a linha, o sistema NÃO propõe: o erro volta à IA, que pergunta à pessoa. É o contrato com o meuPlano
#: (`tools_om._resolve_gerente` lá), não a leitura da prosa de ninguém.
CRIAM_OS = {"criar_ordem_servico", "analisar_relato_de_campo"}
SEM_GERENTE = ("O meuPlano não disse o GERENTE da OS (quem responde por ela no escritório): NADA foi proposto e não há o "
               "que confirmar. Pergunte à pessoa quem é o gerente da OS e peça de novo ao meuPlano com o gerente dito. "
               "Não diga que a OS vai ser aberta.")


def _proposta_do_meuplano(ctx: ger.Contexto, r: dict, conversa: list[dict] | None = None,
                          feitos: tuple[str, ...] = (), acoes_feitas: tuple[tuple[str, dict], ...] = ()) -> dict:
    """Ação do assistente do meuPlano (criar/concluir OS, lançar o dia, lembrete…) volta como
    PROPOSTA: nada foi gravado lá. A pessoa confirma com SIM (pedido do dono, 24/10/2026: a senha
    de atuação é para equipamento — "desligar, ligar, gravar" —, e o bot a cobrava para concluir
    uma OS); o Gestão Solar chama o `/assistant/apply` de lá com o token DELA — é o "Confirmar" da
    web, e o meuPlano revalida os argumentos e a permissão. `conversa` deixa o bot seguir para o
    próximo passo do mesmo pedido depois de feito."""
    from app.services.integracoes import detalhe_do_upstream
    from app.services.vinculos import SemConexao, cliente_meuplano

    acao, args = r.get("action") or "", r.get("args") or {}
    previa = r.get("preview") or {}
    if acao in CRIAM_OS and not any(isinstance(ln, dict) and ln.get("kind") == "gerente"
                                    for ln in previa.get("lines") or []):
        log.warning("assistente: o meuPlano propôs %s sem a linha do gerente; não vira proposta", acao)
        return {"erro": SEM_GERENTE}
    resumo = previa.get("summary") or acao or "ação no meuPlano"
    ctx.digitados.extend(_valores_secretos(args))          # "salve a senha do Wi-Fi: rede / X" — o X some de tudo
    # As fotos da conversa vão junto da anotação do DIÁRIO DE OBRA (27/11/2026): só nessa ação; nas outras (conta de
    # energia, anexar na tarefa) elas seguem o caminho de sempre.
    da_obra = fotos.recebidas(ctx.telefone) if acao in OBRA_COM_MIDIA else []
    etapa = next((str(ln.get("text") or "").removeprefix("Etapa: ") for ln in previa.get("lines") or []
                  if ln.get("kind") == "etapa"), None)
    etapa = None if etapa in (None, "", "geral do dia") else etapa

    async def executar(db: Session, user: User, telefone: str) -> str:
        try:
            mp = cliente_meuplano(db, user.id, so_proprio=True)
            db.commit()                                   # solta a conexão enquanto o meuPlano grava
            feito = await mp.assistente_aplicar(None, acao, args)
        except SemConexao as e:
            return f"❌ Não executado: {e}"
        except httpx.HTTPStatusError as e:
            if e.response.status_code < 500:
                motivo = str(detalhe_do_upstream(e.response) or e.response.status_code).rstrip(". ")
                return f"❌ O meuPlano recusou: {motivo}. Nada foi feito."
            # 5xx é erro NO MEIO: lá a rota grava antes do passo que quebra (a OS 1843 ficou vazia
            # com "nada foi feito" na tela, 24/10/2026). E o texto da exceção não vai à pessoa.
            log.warning("assistente: o meuPlano deu %s ao aplicar %s: %s", e.response.status_code, acao,
                        detalhe_do_upstream(e.response))
            return ("⚠️ O meuPlano deu erro no meio da ação: ela PODE ter sido gravada em parte. Confira no "
                    "meuPlano antes de pedir de novo.")
        except httpx.HTTPError:
            return ("⚠️ O meuPlano não respondeu a tempo: a ação PODE ter sido gravada. "
                    "Confira no meuPlano antes de pedir de novo.")
        aplicado.update(mp=mp, dados=(feito or {}).get("data"))
        return _desfecho_do_meuplano(resumo, aplicado["dados"])

    aplicado: dict[str, Any] = {}

    async def executar_com_fotos(db: Session, user: User, telefone: str) -> str:
        desfecho = await executar(db, user, telefone)
        dados = aplicado.get("dados")
        if desfecho.startswith("✅") and isinstance(dados, dict):
            return desfecho + "\n" + await fotos.subir_no_diario(aplicado["mp"], dados, da_obra, telefone, etapa)
        return desfecho + f"\n\nAs {fotos.quantos(da_obra)} NÃO foram ao diário."

    linhas = [ln.get("text") for ln in previa.get("lines") or []]
    if da_obra:
        linhas.append(f"📷 {fotos.quantos(da_obra)} vão junto, ligada(s) a esta anotação")
    # Até 15 linhas no resumo; o resto, dito — a pessoa não confirma o que não viu (avaliação 20)
    detalhes = linhas[:15] + ([f"… e mais {len(linhas) - 15}. Veja a lista inteira no meuPlano antes de confirmar"]
                              if len(linhas) > 15 else [])
    proposta = helper.propor(ctx, resumo, PRAZO_PROPOSTA_MP_S, executar_com_fotos if da_obra else executar, detalhes,
                             previa.get("warnings") or [],
                             parte="bot_meuplano", confirmacao="sim", conversa=conversa, feitos=feitos,
                             acao=(acao, args), acoes_feitas=acoes_feitas)
    proposta["detalhes"], proposta["avisos"] = detalhes, previa.get("warnings") or []
    return proposta


FERRAMENTAS = {**ger.FERRAMENTAS, "manutencao": (manutencao, _MANUTENCAO),
               "relatorio_da_os": (relatorio.relatorio_da_os, relatorio.FERRAMENTA),
               "informacoes_do_relatorio": (relatorio.informacoes_do_relatorio, relatorio.FERRAMENTA_INFO),
               "relatorio_sem_cadastro": (relatorio.relatorio_sem_cadastro, relatorio.FERRAMENTA_SEM_CADASTRO),
               "alterar_relatorio": (relatorio.alterar_relatorio, relatorio.FERRAMENTA_ALTERAR),
               "os_sem_cadastro": (relatorio.os_sem_cadastro, relatorio.FERRAMENTA_LISTA),
               "anexar_fotos": (fotos.anexar_fotos, fotos.FERRAMENTA),
               "minha_os_atual": (fotos.minha_os_atual, fotos.FERRAMENTA_OS_ATUAL),
               "assinar_pdf": (pdf.assinar_pdf, pdf.FERRAMENTA),
               "conta_de_energia": (conta.conta_de_energia, conta.FERRAMENTA),
               **catalogo.FERRAMENTAS,
               "gravar_coordenada": (local.gravar_coordenada, local.FERRAMENTA),
               "local_da_usina": (local.local_da_usina, local.FERRAMENTA_LER),
               "mapa_equipamento": (mapa.mapa_equipamento, mapa.FERRAMENTA),
               "lugar_da_localizacao": (local.lugar_da_localizacao, local.FERRAMENTA_LUGAR),
               "avaliar_lugar": (local.avaliar_lugar, local.FERRAMENTA_AVALIAR),
               "lugares_da_equipe": (local.lugares_da_equipe, local.FERRAMENTA_LISTA_LUGARES),
               **helper.FERRAMENTAS, **cad.FERRAMENTAS,
               **par.FERRAMENTAS, **mg.FERRAMENTAS, **campo.FERRAMENTAS, **tv.FERRAMENTAS, **auto_bot.FERRAMENTAS,
               **caixa_bot.FERRAMENTAS, **aviso_cliente.FERRAMENTAS, **wiki.FERRAMENTAS, **mf.FERRAMENTAS,
               **email_bot.FERRAMENTAS}


#: Mensagem mais velha que isto não é respondida (fica no log como `atrasada`).
MAX_ATRASO = timedelta(hours=2)


def _enviada_em(ocorrida_em: str | None) -> datetime | None:
    """A hora em que a PESSOA mandou (a da Meta), não a em que chegou aqui."""
    if not ocorrida_em:
        return None
    try:
        quando = datetime.fromisoformat(ocorrida_em)
    except ValueError:
        return None
    return quando if quando.tzinfo else quando.replace(tzinfo=UTC)


def _atrasada(ocorrida_em: str | None) -> bool:
    quando = _enviada_em(ocorrida_em)
    return quando is not None and datetime.now(UTC) - quando > MAX_ATRASO


# --------------------------------------------------------------------------- log
#: "senha: 1234", "a senha do cadeado é ab12", "PIN 4821": o valor sai do log (o adm e o gerente
#: leem o log; a conversa com a pessoa continua inteira). Só com separador ou com dígito logo
#: depois — "[senha de atuação]" e "a senha de vocês" ficam como estão, e "a senha de novo até
#: as 14:32" também (o trecho até o ":" não tem número). O valor nunca começa em "[": os
#: marcadores do bot ("Senha:[senha oculta]") ficam inteiros (avaliação 11). E tem 3 caracteres
#: ou mais, sem o trecho atravessar o fim da frase: "a senha é a mesma" e "senha de atuação. Quem
#: define isso é o gerente" ficam inteiros (avaliação 13).
_DE_ACESSO = r"(?=[ \t]+d[eoa]s?[ \t]+(?:port[ãa]o|porteira|cadeado|porta|acesso|cofre|guarita|cerca))"
#: O verbo que liga a senha ao valor ("é", "ficou", "será") e o adjetivo que pode vir antes ("a senha NOVA ficou X" —
#: avaliação 24).
_LIGA = r"(?:\b(?:é|eh|ficou|fica|ser[áa]|virou|era)\b)"
_ADJ = r"(?:\s+(?:nova|antiga|atual|padr[ãa]o|certa|correta|tempor[áa]ria|provis[óo]ria))?"
_SEGREDO = re.compile(r"(?i)\b(senha|password|pin|segredo|c[óo]digo" + _DE_ACESSO + r")\b"
                      # "do inversor 13", "do IP 10.1.130.2": dígito pode, ponto só entre dígitos — o fim da frase
                      # não ("senha de atuação. Quem define é Marcos" fica inteiro — avaliação 13; "senha do
                      # inversor 13 é 4821" passava em claro)
                      # O ":" depois de número só com espaço em seguida ("Senha do inversor 13: 4821" passava em
                      # claro — avaliação 23); a hora ("até as 14:32") não tem espaço e fica inteira.
                      r"((?:\s+d[eoa]s?\s+(?:[^\n:=.!?;]|(?<=\d)\.(?=\d)){1,40}?)?" + _ADJ + r"\s*"
                      r"(?:" + _LIGA + r"\s*[:=]?|(?<!\d)[:=]|:(?=\s))\s*)"
                      r"(?![\[:=])"
                      r"([^\s,;]{3,}?)"
                      r"(?=[.!?]*(?:\s|$|[,;]))")
#: "senha 1234", "PIN ab12": três caracteres ou mais — "PIN 3 do conector" e "senha 2 vezes" são
#: dado técnico e prosa, não segredo.
_SEGREDO_NUM = re.compile(r"(?i)\b(senha|password|pin)(\s+)(?!\[)(?=[^\s,;]{3})([^\s,;]*?\d[^\s,;]*?)"
                          r"(?=[.!?]*(?:\s|$|[,;]))")
#: "Altere a senha do cadeado de pirapozinho para 3262" (estava em claro no log de produção,
#: avaliação 9). Com "para/pra" o valor precisa ter dígito: "senha para o gerente" é prosa.
_SEGREDO_PARA = re.compile(r"(?i)\b(senha|password|pin|segredo|c[óo]digo" + _DE_ACESSO + r")\b"
                           r"((?:\s+d[eoa]s?\s+[^\n:=]{1,40}?)?\s+(?:para|pra)\s+)"
                           r"(?!\[)([^\s,;]*?\d[^\s,;]*?)(?=[.!?]*(?:\s|$|[,;]))")
#: O NÚMERO inteiro, com qualquer pontuação antes e com os grupos ("senha,482913",
#: "senha/482913", "pin 482 913", "senha do cadeado 3262", "o código do portão 4455" — em claro
#: no log até a avaliação 10), de 3 dígitos ou mais. "código" e "combinação" só de
#: porta/portão/cadeado/cofre: "código de erro 2043" e "combinação de strings 12" são dado útil.
#: Hora ("até as 14:32") não é segredo.
_SEGREDO_NUMERO = re.compile(
    r"(?i)\b(senha|password|pin|segredo|combina[çc][ãa]o" + _DE_ACESSO + r"|c[óo]digo" + _DE_ACESSO + r")\b"
    r"((?:[ \t]+d[eoa]s?[ \t]+(?:[^\W\d_][\w\-]*[ \t]+){0,3}?[^\W\d_][\w\-]*)?[ \t]*"
    r"(?:\b(?:é|eh|para|pra)\b)?[ \t:=,;/.\-(]*)"
    # o número escrito de qualquer jeito, pelo mesmo leitor da senha: "(482) 913" e "quatro 8 dois 9 um 3"
    # ficavam pela metade ("•••• 913" — avaliação 21)
    r"(" + helper.NUMERO.pattern + r")(?!\d|[:h]\d)")


#: A seta ou o travessão LOGO depois da palavra ("Senha – 482913", "Senha → Huawei@123", "senha -> Changeme1") e a
#: palavra no meio de uma lista de credenciais ("Usuário admin / senha changeme", "admin | senha x") — avaliação 24.
#: O travessão depois de "senha de atuação — sem ela…" é prosa (não vem logo depois da palavra).
_SEGREDO_SETA = re.compile(r"(?i)\b(senha|password|pin)(\s*(?:->|=>|→|–|—)\s*)(?!\[)([^\s,;]{3,}?)"
                           r"(?=[.!?]*(?:\s|$|[,;]))")
_SEGREDO_LISTA = re.compile(r"(?i)(?:(?<=[/|·•][ \t])|(?<=[/|·•]))(senha|password|pin)([ \t]+)(?!(?:d[eoa]s?)\b)(?!\[)"
                            r"([^\s,;]{3,}?)(?=[.!?]*(?:\s|$|[,;]))")
#: O segundo segredo da mesma frase ("a senha do 3 é •••• e do 4 é sungrow4").
_SEGREDO_EM_SEGUIDA = re.compile(r"(••••)(\s+e\s+d[eoa]s?\s+[^\n:=.!?;]{1,40}?\s*(?:\bé\b|:)\s*)(?!\[)"
                                 r"([^\s,;]{3,}?)(?=[.!?]*(?:\s|$|[,;]))")
#: O número logo depois de "senha da OS", "senha do IP"… é o IDENTIFICADOR, não o segredo; e data e IP nunca
#: são o segredo (avaliação 22: "senha da OS ••••" e datas sumiam do log).
_IDENTIFICADOR = re.compile(r"\b(?:os|ip|uc|usina|inversor|tarefa|ponto|string|n[óo]|protocolo|contrato|chamado|item)"
                            r"[ \t]*$", re.IGNORECASE)


#: As palavras COMUNS — artigo, preposição, pronome, advérbio, o verbo do dia a dia e as palavras do próprio assunto
#: (senha, nível, ficha, cofre, gerente…). Logo depois de "senha …:", a palavra comum é PROSA ("Senha: você não tem
#: nível", "Credenciais: ficam no cofre", "Senha — fale com o Kewyn"; avaliação 26: 10 de 10 eram comidas), e é nela que o
#: valor TERMINA ("a senha é changeme para o usuário admin": só o "changeme" some). Lista FECHADA: o valor é o que não
#: está nela ("changeme", "admin", "Huawei@123").
_COMUNS = set("""
a o as os um uma uns umas de do da dos das em no na nos nas num numa por pelo pela pelos pelas para pra pro com sem sob
sobre entre até ate após apos antes depois desde contra ao aos à às disso desse dessa deste desta nisso nesse nessa neste
nesta e ou mas nem que se como quando onde porque pois porém porem então entao logo assim enquanto embora caso conforme
também tambem já ja ainda só so apenas somente mesmo mesma mesmos mesmas mais menos muito muita muitos muitas pouco pouca
bem mal aqui ali lá la aí ai agora hoje ontem amanhã amanha sempre nunca talvez acima abaixo dentro fora perto longe sim
não nao direto inclusive exatamente eu você voce vocês voces ele ela eles elas nós me te lhe lhes meu minha meus minhas
seu sua seus suas dele dela deles delas nosso nossa este esta estes estas esse essa esses essas aquele aquela aqueles
aquelas isto isso aquilo cada todo toda todos todas tudo nada ninguém ninguem alguém alguem algum alguma alguns algumas
nenhum nenhuma outro outra outros outras qual quais quem quanto quanta qualquer é eh são sao era eram foi foram ser será
sera seria sido está estão estao estava estar tem têm tinha ter há ha havia houve pode podem poder deve devem precisa
precisam preciso fica ficam ficou ficar vai vão vao vou ir vem faz fazer feito feita diz sabe sei quer pede pedir peça
peca fale falar consulte consultar cadastre cadastrar cadastrou confirme confirmar confirma veja ver vê ve use usar usa
entre entrar mande mandar manda acesse acessar ligue ligar abra abrir troque trocar troca trocou mude mudar mudou defina
definir informe informar procure procurar pergunte perguntar chame chamar verifique verificar confira conferir solicite
solicitar passe passar digite digitar envie enviar aguarde aguardar tente tentar existe existem consta segue seguir
continua continuar recebe receber cuida guarda libera ajuda senha senhas acesso acessos nível nivel níveis niveis gerente
técnico tecnico técnica cliente clientes usuário usuario usuários usuarios dono dona pessoa pessoas equipe empresa ficha
cofre aba sistema conta contas meuplano meuwatt helper bot whatsapp web site tela página pagina app aplicativo ação acao
ações acoes pedido mensagem resposta equipamento equipamentos usina usinas inversor modelo fábrica fabrica cadastro
registro informação informacao dados caso vez vezes dia dias semana hora horas minuto minutos tempo momento engano
problema dúvida duvida motivo segurança seguranca regra permissão permissao gerência gerencia suporte administrador
plataforma operação operacao manutenção manutencao campo nota observação observacao lista código codigo número numero
valor definida definido pessoal secreta secreto individual única unica numérica numerica nova novo antiga antigo igual
diferente errada errado certa certo correta correto válida valida inválida invalida pedida necessária necessaria
obrigatória obrigatoria padrão padrao comparada conferida enviada mandada escondida guardada cifrada criptografada
trocada alterada usada exigida solicitada cadastrada configurada digitada dita temporária temporaria provisória
provisoria bloqueada bloqueado desconhecida desconhecido forte fraca longa curta fornecida informada expirada vencida
incorreta segura seguro fácil facil difícil dificil simples opcional disponível disponivel possível possivel
impossível impossivel responsabilidade critério criterio vale ok okay beleza obrigado obrigada valeu combinado
entendi entendido pronto claro favor infelizmente felizmente atualmente normalmente geralmente provavelmente realmente
basta depende segundo olha olhe lembre lembrando atenção atencao importante obs aviso cuidado recomendo sugiro evite
serve funciona expirou venceu bloqueou acabou chegou contate contato escreva responda clique toque selecione escolha
insira coloque utilize criar rede login logins wi-fi wifi smartlogger roteador datalogger logger container cadeado
portão portao o&m ufv cliente técnico diga dizer desligar gravar grave ler leia escrever alterar altere mudar fechar
feche crie apagar apague remover remova instalar configurar configure testar teste concluir conclua registrar registre
lançar lance programar aprovar executar responder ajustar ajuste buscar busque encontrar encontrei achar olhar trata
parâmetro parâmetros linha linhas resumo prazo botão botões frase dado data relé caixa alarme alarmes comunicação
leitura escrita equipe chave chaves pin pins password credencial credenciais urgente urgência urgencia rápido rapido
""".split())
#: O número seguido da unidade é tamanho, contagem ou medida, não o segredo ("O PIN é 4 dígitos", "Senha errada 5 vezes",
#: "140 °C", "250 kWp").
_UNIDADE = {"dígitos", "digitos", "dígito", "digito", "caracteres", "letras", "números", "numeros", "vezes", "minutos",
            "min", "horas", "dias", "tentativas"}
_MEDIDA = re.compile(r"[ \t]*(?:%|°|(?:k?Wh?p?|MWh?|kV|V|A|mA|Hz)\b)")


def _e_prosa(m: re.Match) -> bool:
    """O que vem depois de "senha … é/:" é PROSA, não o segredo: a palavra comum ("é definida no oem-gs", "é pessoal",
    "agora é X" — o "agora" não é a senha; avaliação 26: sumia o "agora" e ficava a senha)."""
    return m.group(3).strip(_BORDA).lower() in _COMUNS


#: O ASSUNTO de acesso: senha, PIN, credencial, login, cadeado, Wi-Fi, a chave da rede/do portão, "entre com", "dados de
#: acesso"… (avaliação 27: a senha de texto livre — wiki, OS, relato — vinha sem a palavra "senha": "o cadeado abre com
#: 3262", "rede ufv-tiete / changeme", "login admin / X"). A LINHA assim tem todo valor escondido (`_sem_credencial`); e,
#: no turno que trata do assunto, o texto livre da resposta fica fora do log. Não conta o conceito do bot (`_DO_BOT`).
#: O que se ACESSA com credencial: "acesso do SmartLogger", "entrar no roteador" — não "o acesso da usina" (a estrada),
#: "os acessos/aceiro" e "tempo por local (Corredores, Perímetro, Acessos)" da ficha de roçagem (avaliação 27).
_SISTEMA = (r"(?:\w+ )?(?:smartloggers?|sl ?\d+|roteador(?:es)?|inversor(?:es)?|dataloggers?|loggers?|equipamentos?|"
            r"sistemas?|sites?|portal|portais|helper|wi-?fi|rede|abs|rel[ée]s?|medidor(?:es)?|c[âa]meras?|nvr|dvr|"
            r"switch|modem|vpn|servidor(?:es)?|cofre|app|aplicativo|meuplano|meuwatt|painel|scada)")
_CREDENCIAL = re.compile(r"(?i)\b(?:senhas?|passwords?|(?<!by-)pass|passwd|pwd|pins?|credenc\w*|passcodes?|logins?|"
                         r"logar|cadeados?|wi-?fi|dados de acesso|acessos?(?=\**[ \t]*:(?!\d))|"
                         r"acessos? (?:d[oa]s? |aos? |à |às )" + _SISTEMA + r"|"
                         r"acessos? (?:web|remotos?|ssh|snmp|ftp|telnet|admin|root|de administrador|de instalador)|"
                         # "usuário admin, X" — não "usuário 92, técnico de campo"; "entre com admin / X" — não "entra
                         # com a equipe"; "entrar no SmartLogger" — não "entra na fila"
                         r"usu[áa]rio e senha|usu[áa]rio:? (?![\d(])\S+(?:,| /)|"
                         r"entr(?:e|ar|a|o) com (?:o |a )?(?:usu[áa]rio|login|senha|admin|root|instalador|e-?mail|"
                         r"credenc\w*|[^\s/]+ /)|entr(?:e|ar|a|o) n[oa] " + _SISTEMA + r"|"
                         r"chaves? (?:d[aoe]s? )?(?:wi-?fi|rede|acesso|port[ãa]o|porta|cadeado|cofre)|chave (?:é|:))"
                         r"(?!\w)")                         # "passo" não é "pass", "pino" não é "pin"
_DO_BOT = re.compile(r"(?i)senha de atua|\[(?:senha|n[úu]mero) ")      # "sua senha do SmartLogger é X" não é do bot
#: Na linha do assunto, todo separador pode trazer o valor — também a vírgula e a barra ("usuário admin, X", "admin / X")
#: e o verbo que liga a senha ao valor ("continua X", "virou X"). O ":" entre dois números é a hora ("14:32").
_SEPARADOR = re.compile(r"(?i)\*{0,2}[ \t]*(?:(?<!\d)[:=]|[:=](?!\d))\*{0,2}|[ \t]*(?:->|=>|→|–|—|\||,)|[ \t]+/|"
                        r"[ \t]+(?:é|eh|s[ãa]o|ficou|fica|era|ser[áa]|virou|continua|segue|permanece|passou a ser|"
                        r"mudou para)\b")
#: …e a palavra de senha seguida do valor, sem separador ("a senha changeme", "chave X", "PIN ab12", "login admin").
_PALAVRA_DE_SENHA = re.compile(r"(?i)\b(?:senhas?|passwords?|pass|passwd|pwd|pins?|chaves?|logins?)\b\*{0,2}(?=[ \t])")
#: A palavra de ENCHIMENTO entre o separador e o valor ("é a X", "é sempre X", "é ainda X" — avaliação 27).
_ENCHIMENTO = {"a", "o", "as", "os", "um", "uma", "sempre", "ainda", "também", "tambem", "mesmo", "mesma", "só", "so",
               "apenas", "agora", "hoje", "igual"}
_DETERMINANTE = {"a", "o", "as", "os", "um", "uma"}
#: A pontuação e o Markdown em volta da palavra ("**Nova@2024**", "`X`", "(não"); "•": o que já foi escondido.
_BORDA = "*_`'\"«»“”()[]{}<>.,;:!?•"
_CODIGO = re.compile(r"`([^`\n]+)`")
#: Dentro do BLOCO de credenciais (abaixo de "Senhas:"), o separador da linha de valor ("• SL1: X", "- SL1 → X",
#: "a do SL2 é X"), o marcador de lista e a cerca do bloco de código.
_SEP_DO_BLOCO = re.compile(r"(?i)[ \t]*(?:(?<!\d)[:=]|[:=](?!\d))\*{0,2}|[ \t]+(?:é|eh|s[ãa]o)\b|[ \t]*(?:->|=>|→|–|—|\|)")
_MARCADOR = re.compile(r"[ \t]*(?:(?:[-*•·]|\d+[.)])[ \t]+)?")
_CERCA = re.compile(r"[ \t]*(?:```|~~~)")
#: O que tem letra e número mas é NOME, não senha: o código de equipamento ("INV-13", "QGBT-02", "SUN2000", "L2"),
#: o e-mail, o endereço, o dinheiro ("R$1.500") e o número de OS/tarefa ("OS#1638").
_NAO_E_SENHA = re.compile(r"^(?:[A-Z]{1,8}[-_]?\d{1,6}[A-Z]?|[^@\s]+@[^@\s]+\.[a-z]{2,}|\S*(?:://|www\.)\S*|R\$\S*|"
                          r"[A-Za-z]*#\d+)$")
_ENDERECO = re.compile(r"\S*(?:://|www\.)\S*|[^@\s]+@[^@\s]+\.[a-z]{2,}")


def _palavras(trecho: str) -> list[str]:
    """As palavras do trecho, sem a pontuação e o Markdown em volta e sem o artigo — a palavra INTEIRA: "Nova@2024"
    não é a palavra comum "nova" (avaliação 26)."""
    return [p for p in (t.strip(_BORDA).lower() for t in trecho.split()) if p and p not in _DETERMINANTE]


def _onde_esta_o_valor(trecho: str, pular: bool = False) -> tuple[int, int] | None:
    """Onde está o VALOR que vem no começo de `trecho` (início e fim); None quando não há valor — a primeira palavra é
    comum ou é tamanho ("4 dígitos"). O valor são as palavras fora de `_COMUNS` até a primeira comum ou o fim da frase:
    "changeme para o usuário admin" → "changeme"; "SL1 Huawei@123, SL2 Changeme1" → tudo. `pular`: um enchimento antes
    do valor não é prosa ("é a changeme", "é sempre X")."""
    tokens = list(re.finditer(r"\S+", trecho))
    inicio = fim = None
    for i, m in enumerate(tokens):
        nucleo = m.group(0).strip(_BORDA + "/|·—–-").lower()
        if not nucleo:                                     # "/", "|", "—" e o •••• já posto: ligam os valores…
            if m.group(0).endswith((".", "!", "?", ";")):  # …mas o fim da frase fecha ("Senha: ••••. Kewyn tem…")
                break
            continue
        if pular and fim is None and nucleo in _ENCHIMENTO and i + 1 < len(tokens):
            pular = False
            continue
        if nucleo in _COMUNS or (fim is None and (len(nucleo) < 3 or helper._data_ou_ip(nucleo) or nucleo.isdigit()
                                                  and i + 1 < len(tokens)
                                                  and tokens[i + 1].group(0).strip(_BORDA).lower() in _UNIDADE)):
            break                                          # "PIN 3 do conector", "4 dígitos", "senha 24/10": não é ela
        inicio = m.start() if inicio is None else inicio
        fim = m.end()
        if m.group(0).endswith((".", "!", "?", ";")):      # o fim da frase fecha o valor
            break
    return None if fim is None else (inicio, fim)


def _esconde_valor(linha: str, pos: int, pular: bool = False) -> str | None:
    """A linha com o valor que começa em `pos` trocado por ••••, guardadas a pontuação e o Markdown em volta; None se
    não há valor."""
    onde = _onde_esta_o_valor(linha[pos:], pular)
    if onde is None:
        return None
    ini, fim = pos + onde[0], pos + onde[1]
    m = re.match(r"([*_`'\"«“(\[]*)(.*?)([*_`'\"»”)\].,;:!?]*)$", linha[ini:fim], re.DOTALL)
    return linha[:ini] + m.group(1) + "••••" + m.group(3) + linha[fim:]


def _sem_forma_de_senha(trecho: str, forte: bool = False) -> str:
    """A palavra com cara de senha some: com minúscula, número e símbolo ("Huawei@123", "Solar#2026x" — `forte`, valendo
    em qualquer texto; avaliação 27: "S3=139,5", "PR=82,5%", "MPPT1+MPPT2", "2043@INV-13", "CB-03#2" sumiam) ou, na
    linha do assunto de acesso, letra e número ("Changeme1", "pw1111"). Fica o que é nome (`_NAO_E_SENHA`)."""
    def troca(m: re.Match) -> str:
        nucleo = m.group(0).strip(_BORDA)
        if (len(nucleo) < (6 if forte else 4) or _NAO_E_SENHA.match(nucleo) or not re.search(r"\d", nucleo)
                or not re.search(r"[a-zß-ÿ]" if forte else r"[^\W\d_]", nucleo)
                or (forte and not re.search(r"[@#$&*!]", nucleo))):
            return m.group(0)
        return m.group(0).replace(nucleo, "••••")
    return re.sub(r"\S+", troca, trecho)


def _sem_numero_solto(linha: str) -> str:
    """Na linha do assunto de acesso, o número de 3 dígitos ou mais é o segredo ("o cadeado abre com 3262") — menos o
    identificador ("OS 1721", "tarefa 8873"), a data, a hora, o IP e a medida ("140 °C", "250 kWp", "5 vezes")."""
    def troca(m: re.Match) -> str:
        if (_IDENTIFICADOR.search(linha[:m.start()]) or helper._data_ou_ip(m.group(0)) or _MEDIDA.match(linha, m.end())
                or re.match(r"[ \t]+(?:" + "|".join(_UNIDADE) + r")\b", linha[m.end():], re.IGNORECASE)):
            return m.group(0)
        return "••••"
    return re.sub(r"(?<![\w.,/:#@$•-])\d{3,}(?![\w.,/:@•-]?\d)", troca, linha)


#: Os nomes que vêm antes do número que é IDENTIFICADOR, não segredo ("OS 1638", "tarefa 8873", "inversor 13",
#: "contrato #657", "erro 2043", "UC 1234567"). É lista para a LEGIBILIDADE do log: o número fora dela some, e errar
#: aqui só esconde um número a mais.
_NOMES_DE_NUMERO = (r"os|o\.s\.|ordens?|tarefas?|task|contratos?|propostas?|inversor(?:es)?|inv|strings?|sl|"
                    r"smartloggers?|caixas?|abs|cb|trafos?|transformador(?:es)?|tr|rel[ée]s?|medidor(?:es)?|uc|nf|notas?|"
                    r"protocolos?|chamados?|tickets?|itens?|item|linhas?|vers[ãa]o|id|erros?|alarmes?|falhas?|"
                    r"eventos?|registros?|fases?|postes?|pontos?|n[óº°]s?|nodes?|mppt|quadros?|sess[ãa]o|lotes?|cnpj|"
                    r"cpf|cep|ip|usinas?|ufv|canal|km|rodovia|li[çc][ãa]o|avalia[çc][ãa]o|run|endere[çc]o|modbus|slave")
_NOME_ANTES = re.compile(rf"(?i)\b(?:{_NOMES_DE_NUMERO})\.?[ \t]*(?:#|n[º°]\.?|:|=|(?:é|eh)\b)?[ \t]*$")
_NUMERO_COM_NOME = re.compile(rf"(?i)\b(?:{_NOMES_DE_NUMERO})\.?[ \t]*(?:#|n[º°]\.?)?[ \t]*(\d{{3,}})\b")
#: A unidade logo depois do número: é medida ou contagem ("4821 kWh", "5670 módulos", "250 metros").
_UNIDADES = {"dígitos", "digitos", "dígito", "digito", "caracteres", "letras", "números", "numeros", "vezes", "minutos",
             "min", "horas", "hora", "h", "hs", "hrs", "dias", "dia", "semanas", "meses", "anos", "tentativas", "kwh",
             "kw", "kwp", "mw", "mwh", "mwp", "wp", "w", "wh", "kv", "kva", "kvar", "v", "a", "ma", "hz", "m", "m²",
             "m2", "km", "cm", "mm", "kg", "t", "l", "litros", "%", "°c", "ºc", "°", "graus", "módulos", "modulos",
             "painéis", "paineis", "placas", "strings", "inversores", "ruas", "fileiras", "metros", "unidades", "peças",
             "pecas", "itens", "tarefas", "ordens", "usinas", "pontos", "linhas", "registros", "mensagens", "pessoas",
             "técnicos", "tecnicos", "rpm", "ohms", "s", "seg", "segundos", "x", "reais", "r$"}
#: A unidade colada no número ("82,5%", "10kV", "4,2kWh/kWp", "139,5°C") e o que tem número e não é segredo: data
#: com o ano ("09/2026", "2025/2026"), hora, IP com porta, número formatado ("1.234", "82,5"), versão ("2.17.0").
_COLADO_A_UNIDADE = re.compile(r"(?i)\d+(?:[.,]\d+)?(?:%|[°º]c?|[kmg]?w(?:h|p)?(?:/[kmg]?w(?:h|p)?|/m[²2])?|"
                               r"kv(?:ar?)?|v|a|ma|hz|m[²2]?|km|cm|mm|kg|t|h|hs|hrs|min|s|x)")
_NUMERO_QUE_NAO_E_SEGREDO = re.compile(r"\d{1,2}[:h]\d{2}(?::\d{2})?|(?:19|20)\d{2}(?:[/-](?:19|20)?\d{2})?|"
                                       r"\d{1,2}/(?:19|20)\d{2}|(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?|"
                                       r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+,\d+|\d+(?:\.\d+){2}|#\d+|\d+(?:[.,]\d+)?[ºª°%]")


#: O equipamento ou a marca logo antes do código: é o MODELO, escrito em minúscula no WhatsApp ("o relé pextron urp6000",
#: "inversor sun2000-100ktl"), não a senha. Também lista de legibilidade.
_EQUIPAMENTO_ANTES = {"relé", "rele", "relés", "reles", "inversor", "inversores", "modelo", "modelos", "smartlogger",
                      "datalogger", "logger", "medidor", "trafo", "transformador", "string", "caixa", "abs", "placa",
                      "módulo", "modulo", "módulos", "modulos", "pextron", "huawei", "sungrow", "sma", "fronius",
                      "growatt", "weg", "abb", "schneider", "siemens", "canadian", "solis", "tsun", "goodwe", "deye",
                      "chint", "jinko", "trina", "risen", "byd"}


def _numero_secreto(nucleo: str, antes: str, depois: str, publicos: Collection[str]) -> bool:
    if re.search(r"[^\W\d_]", nucleo):                     # letra e número: a de senha tem minúscula e é longa
        anterior = re.split(r"[./]", (antes.split() or [""])[-1].strip(_BORDA).lower())[-1]
        return not (len(nucleo) < 6 or not re.search(r"[a-zß-ÿ]", nucleo) or _COLADO_A_UNIDADE.fullmatch(nucleo)
                    or _NAO_E_SENHA.match(nucleo) or re.fullmatch(r"(?i)v?\d+(?:\.\d+)+[a-z]?", nucleo)
                    or (anterior in _EQUIPAMENTO_ANTES and re.fullmatch(r"[a-z]+\d[a-z0-9-]*", nucleo)))
    digitos = re.sub(r"\D", "", nucleo)
    proxima = re.match(r"[ \t]*(\S+)", depois)
    return not (len(digitos) < 3 or digitos in publicos or helper._data_ou_ip(nucleo)
                or _NUMERO_QUE_NAO_E_SEGREDO.fullmatch(nucleo) or _NOME_ANTES.search(antes)
                or re.search(r"R\$[ \t]*$", antes)
                or (proxima is not None and proxima.group(1).strip(_BORDA).lower() in _UNIDADES))


def _sem_numeros(texto: str, publicos: Collection[str] = ()) -> str:
    """O NÚMERO com cara de segredo, em qualquer texto guardado e sem depender de palavra-chave (avaliação 28: "o código
    novo do portão de Tietê é 4455, anota no wiki", "admin / ufvtiete9", "token 9f8e7d6c5b4a" ficavam em claro): o de 3
    dígitos ou mais e a palavra com minúscula e número de 6 caracteres ou mais. Fica o identificador depois do nome dele
    ("OS 1638"), o número que o turno mostra como identificador (`publicos`: o "1638 pode fechar" do resumo "Fechar a OS
    1638"), data, hora, IP, ano, versão, medida, dinheiro, número formatado, o código de equipamento ("INV-13",
    "SUN2000-100KTL", "MPPT1+MPPT2") e o endereço."""
    guardados: list[str] = []

    def guarda(m: re.Match) -> str:
        guardados.append(m.group(0))
        return f"\x00{len(guardados) - 1}\x00"

    def troca(m: re.Match) -> str:
        bruto = m.group(0)
        nucleo = bruto.strip(_BORDA)
        antes = texto[:m.start() + bruto.index(nucleo)] if nucleo else ""
        if (not re.search(r"\d", nucleo) or "\x00" in nucleo or "•" in nucleo
                or not _numero_secreto(nucleo, antes, texto[m.end():], publicos)):
            return bruto
        # "kWh/kWp=4,21" e "admin/Huawei2024": cada parte decide (o rótulo e a medida ficam; a senha some)
        partes = re.split(r"([=:/+|])", nucleo)
        novo = "".join("••••" if i % 2 == 0 and re.search(r"\d", parte) and (len(partes) == 1 or _numero_secreto(
            parte, antes + "".join(partes[:i]), "", publicos)) else parte for i, parte in enumerate(partes))
        return bruto.replace(nucleo, novo, 1)

    texto = _ENDERECO.sub(guarda, texto)
    texto = re.sub(r"\S+", troca, texto)
    return re.sub("\x00(\\d+)\x00", lambda m: guardados[int(m.group(1))], texto)


def publicos_do_turno(texto: str) -> set[str]:
    """Os números que o próprio turno mostra como identificador ("OS 1638", "tarefa 8873")."""
    return set(_NUMERO_COM_NOME.findall(texto or ""))


def _sem_credencial(linha: str) -> str:
    """A linha que é assunto de acesso: some o VALOR depois de cada separador e de cada palavra de senha (até a primeira
    palavra comum, pulando um enchimento), o número solto, a palavra com letra e número e o valor entre crases. Fica a
    prosa ("Senha: você não tem nível", "Senha — fale com o Kewyn"), o endereço e o e-mail, e o conceito do bot."""
    if _DO_BOT.search(linha):
        return linha
    guardados: list[str] = []                              # endereço e e-mail não têm valor dentro (o ":" do https)

    def guarda(m: re.Match) -> str:
        guardados.append(m.group(0))
        return f"\x00{len(guardados) - 1}\x00"
    linha = _ENDERECO.sub(guarda, linha)
    linha = _CODIGO.sub(lambda m: m.group(0) if _CREDENCIAL.search(m.group(1)) else "`••••`", linha)
    pos = 0
    while candidatos := [m for m in (_SEPARADOR.search(linha, pos), _PALAVRA_DE_SENHA.search(linha, pos)) if m]:
        m = min(candidatos, key=lambda x: x.end())
        novo = _esconde_valor(linha, m.end(), pular=True)
        linha, pos = (novo, m.end() + 4) if novo is not None else (linha, m.end())
    linha = _sem_forma_de_senha(_sem_numero_solto(linha))
    return re.sub(r"\x00(\d+)\x00", lambda m: guardados[int(m.group(1))], linha)


def _sem_credenciais(texto: str, todas: bool = False) -> str:
    """Linha a linha: a do assunto de acesso (ou, com `todas`, cada linha) por `_sem_credencial`; e a linha de credencial
    que TERMINA em ":" ("Senhas:", "**Senha do SmartLogger:**", "As credenciais são:") abre um BLOCO até o fim da
    resposta: o valor vem nas linhas de baixo — em lista, no bloco de código ou sozinho (avaliação 26). No bloco, a
    linha de valor perde o valor depois do separador, a curta (menos de 4 palavras) o valor que ela é, e a frase, a
    palavra com cara de senha. A prosa fica inteira ("- SmartLogger: só o admin vê")."""
    saida, bloco, cerca = [], False, False
    for linha in texto.split("\n"):
        if _CERCA.match(linha):
            cerca = not cerca
            saida.append(linha)
        elif bloco and cerca and linha.strip():
            saida.append("••••")                            # o bloco de código abaixo de "Senhas:" é todo valor
        elif (todas or _CREDENCIAL.search(linha)) and not _DO_BOT.search(linha):
            mascarada = _sem_credencial(linha)
            if todas and mascarada == linha and len(_palavras(linha)) == 1:
                # na mensagem do assunto, a linha de UMA palavra fora das comuns é o valor ("changeme"); a de duas é
                # prosa ("Pereiras também", "Michel avisou": sumiam, avaliação 28)
                mascarada = _esconde_valor(linha, 0) or linha
            saida.append(mascarada)
            bloco = bloco or (bool(_CREDENCIAL.search(linha)) and linha.rstrip(" \t*_").endswith(":"))
        elif not bloco or not linha.strip():
            saida.append(linha)
        else:
            marcador = _MARCADOR.match(linha).group(0)
            conteudo = linha[len(marcador):]
            sep = None if cerca else _SEP_DO_BLOCO.search(conteudo)
            if cerca:
                novo = "••••"
            elif sep is not None:
                novo = _esconde_valor(conteudo, sep.end())
            elif len(_palavras(conteudo)) < 4:
                novo = _esconde_valor(conteudo, 0)
            else:
                novo = _sem_forma_de_senha(conteudo)
            saida.append(marcador + (novo if novo is not None else conteudo))
    return "\n".join(saida)


def _so_tracos(linha: str) -> bool:
    return "-" in linha and all(set(c.strip()) <= set("-: ") for c in linha.split("|"))


def _sem_coluna_de_senha(texto: str) -> str:
    """A tabela com COLUNA de senha ("| Equipamento | Usuário | Senha |", ou sem a barra da frente e com a linha de
    traços embaixo — avaliação 26): o valor dela some nas linhas de baixo."""
    linhas, colunas = texto.split("\n"), None             # None: fora de tabela; senão, as colunas de senha
    for i, linha in enumerate(linhas):
        if "|" not in linha:
            colunas = None
            continue
        celulas = linha.split("|")
        if colunas is None:
            if linha.lstrip().startswith("|") or (i + 1 < len(linhas) and _so_tracos(linhas[i + 1])):
                colunas = {j for j, c in enumerate(celulas) if _CREDENCIAL.search(c) and not _DO_BOT.search(c)}
        elif colunas and not _so_tracos(linha):
            linhas[i] = "|".join(" •••• " if j in colunas and c.strip() else c for j, c in enumerate(celulas))
    return "\n".join(linhas)


def _e_de_credencial(texto: str) -> bool:
    """O texto trata de acesso (`_CREDENCIAL`) — sem contar o conceito do bot ("senha de atuação", os marcadores)."""
    return bool(_CREDENCIAL.search(_DO_BOT.sub(" ", texto or "")))


#: O texto LIVRE (da IA ou do meuPlano) de um turno que passou pelo meuPlano ou trata de acesso não vai ao log nem à cópia
#: do gateway: a senha de texto livre (wiki, OS, relato) não está na lista do meuPlano, e máscara por palavra ou por
#: formato sempre deixa um caso escapar (avaliações 27 e 28). Os blocos do sistema (o resumo da ação, o ✅) ficam.
RESPOSTA_OMITIDA = ("[resposta fora do log: veio do meuPlano ou trata de acesso. A pessoa recebeu a resposta inteira, "
                    "e o meuPlano registra cada senha do cofre que revela.]")


def _sem_valores(texto: str, valores: Sequence[str]) -> str:
    """Cada VALOR conhecido (a senha que o meuPlano revelou no turno, a que a pessoa mandou gravar) some, onde estiver e
    escrito como estiver — o valor inteiro, de 3 caracteres ou mais ("123" não come o "1234" da OS)."""
    for v in sorted({v for v in valores if v and len(v) >= 3}, key=len, reverse=True):
        texto = re.sub(rf"(?<!\w){re.escape(v)}(?!\w)", "••••", texto)
    return texto


def _sem_segredos(texto: str, valores: Sequence[str] = (), credencial: bool = False,
                  publicos: Collection[str] = ()) -> str:
    """O texto como fica guardado (log, gateway): sem os valores conhecidos, sem o que tem forma de segredo e sem o número
    com cara de segredo (`_sem_numeros`). Com `credencial` (a mensagem de um turno que trata de acesso: "grava aí: SL2,
    usuário admin, changeme"), cada linha passa pela máscara do assunto, como a linha que fala de senha."""
    if texto.startswith(RESPOSTA_OMITIDA):
        return RESPOSTA_OMITIDA + _sem_segredos(texto[len(RESPOSTA_OMITIDA):], valores, credencial, publicos)
    texto = _sem_valores(texto, valores)
    # O do número primeiro: os outros mascaram só o primeiro grupo ("pin •••• 913").
    texto = _SEGREDO_NUMERO.sub(
        lambda m: m.group(0) if (len(helper._so_digitos(m.group(3))) < 3 or helper._data_ou_ip(m.group(3))
                                 or _IDENTIFICADOR.search(m.group(2))) else m.group(1) + m.group(2) + "••••", texto)
    for padrao in (_SEGREDO, _SEGREDO_SETA, _SEGREDO_LISTA, _SEGREDO_EM_SEGUIDA):
        texto = padrao.sub(lambda m: m.group(0) if helper._data_ou_ip(m.group(3)) or _e_prosa(m) or _DO_BOT.search(m.group(0))
                           else m.group(1) + m.group(2) + "••••", texto)
    for padrao in (_SEGREDO_PARA, _SEGREDO_NUM):
        texto = padrao.sub(lambda m: m.group(0) if helper._data_ou_ip(m.group(3)) else m.group(1) + m.group(2) + "••••",
                           texto)
    return _sem_numeros(_sem_forma_de_senha(_sem_credenciais(_sem_coluna_de_senha(texto), todas=credencial), forte=True),
                        publicos)


#: O gasto de IA da mensagem que está sendo atendida — o medidor do gestor (o dono, 17/11/2026: "um medidor de tokens …
#: dados por dia, mês e tudo"). `atender` abre um por mensagem, `_llm` soma cada chamada, `_registrar` grava na linha.
_USO: ContextVar[dict | None] = ContextVar("uso_da_ia", default=None)


def _somar_uso(uso: dict) -> None:
    """Uma chamada à IA. A entrada já inclui o cache (DeepSeek: `prompt_cache_hit_tokens`; a ponte do Claude e o padrão
    da OpenAI: `prompt_tokens_details.cached_tokens`)."""
    conta = _USO.get()
    if conta is None:
        return
    cache = uso.get("prompt_cache_hit_tokens") or (uso.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    conta["chamadas"] += 1
    conta["entrada"] += int(uso.get("prompt_tokens") or 0)
    conta["cache"] += int(cache or 0)
    conta["saida"] += int(uso.get("completion_tokens") or 0)


async def _do_ensino(db: Session, telefone: str, user: User, saidas: list[dict], pergunta: str, inicio: float,
                     enviada: datetime | None, fim: asyncio.Event, nota: str = "") -> None:
    """Manda o que o ensino do wiki respondeu (o sistema, não a IA), com a linha no Log do bot."""
    fim.set()
    saiu = await par.enviar(telefone, saidas, nota, guardar=lambda t: _guardado(t, []))
    _registrar(db, telefone, user, "respondeu" if saiu else "erro", pergunta=pergunta,
               resposta=wiki.texto_de(saidas), ferramentas=["ensinar_bot"], inicio=inicio, em=enviada,
               erro=None if saiu else "A resposta do ensino não saiu pelo gateway.")


def _registrar(db: Session, telefone: str, user: User | None, resultado: str, *,
               pergunta: str | None = None, resposta: str | None = None,
               ferramentas: list[str] | None = None, inicio: float | None = None,
               erro: str | None = None, em: datetime | None = None, valores: Sequence[str] = (),
               credencial: bool = False, publicos: Collection[str] = ()) -> None:
    """Uma linha no log do bot (adm-gs → Log do bot). Falhar aqui nunca derruba a resposta. `publicos`: os números que o
    turno mostra como identificador (`publicos_do_turno`), que ficam também na mensagem da pessoa.

    ponytail: guarda tudo, sem expurgo; quando o volume pesar, apaga o que passou de 90 dias.
    """
    try:
        db.add(RegistroBot(
            telefone=telefone[:20], gs_user_id=user.id if user else None,
            empresa_id=user.empresa_id if user else None, resultado=resultado,
            ferramentas=",".join(dict.fromkeys(ferramentas or [])) or None,
            pergunta=(pergunta or None) and _sem_segredos(pergunta, valores, credencial, publicos)[:4000],
            resposta=(resposta or None) and (resposta if resposta == RESPOSTA_OMITIDA
                                             else _sem_segredos(resposta, valores, publicos=publicos))[:8000],
            duracao_ms=int((monotonic() - inicio) * 1000) if inicio else None,
            erro=(erro or None) and _sem_segredos(erro, valores, publicos=publicos)[:1000],
            **({"em": em} if em else {}),
            **({"chamadas_ia": uso["chamadas"], "tokens_entrada": uso["entrada"], "tokens_cache": uso["cache"],
                "tokens_saida": uso["saida"]} if (uso := _USO.get()) is not None else {}),
        ))
        db.commit()
    except Exception:                                      # noqa: BLE001
        log.warning("assistente: não gravou o log do bot", exc_info=True)
        db.rollback()


def permitidas(user) -> list[str]:
    """As ferramentas que a IA RECEBE para esta pessoa — liberadas pelo gerente, por produto,
    E com o token dela (`User.bot_ativo`). A que não vem na lista não existe para o modelo
    (nem para `_executar`)."""
    if isinstance(user, mf.DeFora):                          # sem conta no GS, conhecida só pelo minhaFatura: só o
        return list(mf.FERRAMENTAS)                          # que é de lá (`_atender_de_fora`)
    nomes: list[str] = []
    ativo = user.bot_ativo
    if "bot_meuwatt" in ativo:
        nomes += [*ger.FERRAMENTAS, *par.FERRAMENTAS]
        if user.perfil == Perfil.GESTOR_EMPRESA:             # gravar conta: só o gestor ("jamais o cliente pode enviar
            nomes.append("conta_de_energia")                 # algo, eu gestor sim", o dono, 17/11/2026)
    if "bot_meuplano" in ativo:
        nomes += ["manutencao", "relatorio_da_os", "informacoes_do_relatorio", "anexar_fotos", "minha_os_atual", "assinar_pdf",
                  "gravar_coordenada", "lugar_da_localizacao", "avaliar_lugar", "lugares_da_equipe", "local_da_usina", "relatorio_sem_cadastro", "alterar_relatorio", "os_sem_cadastro"]
        if wiki.disponivel(user):                            # ENSINAR O BOT: só a equipe da O&M (10/12/2026)
            nomes.append("ensinar_bot")
    if user.perfil == Perfil.GESTOR_EMPRESA:               # avisar o cliente que a equipe chegou/terminou (05/12/2026)
        nomes += list(aviso_cliente.FERRAMENTAS)
    if "bot_helper" in ativo and helper.configurado():
        nomes += list(helper.FERRAMENTAS)
    nomes += mg.permitidas(user)
    nomes += tv.permitidas(user)                             # 'Processar <usina>' no TermoVision
    nomes += mf.permitidas(user)                             # as faturas da locação de usina (minhaFatura)
    if {"bot_meuplano", "bot_meuwatt"} <= ativo:            # a foto do mapa: o mapa e a cor com os tokens DELA
        nomes.append("mapa_equipamento")
    nomes += [n for n in campo.permitidas(user) if n not in nomes]   # o técnico em campo: posição, plaqueta, foto
    nomes += catalogo.permitidas(user)                       # o catálogo do conector do Claude: o resto que se lê
    if user.perfil == Perfil.GESTOR_EMPRESA:                 # cadastrar gente: só o gerente da O&M
        nomes += list(cad.FERRAMENTAS)
    if ativo:                                                # automações e memória: de quem usa o bot (a parte de
        nomes += list(auto_bot.FERRAMENTAS)                  # cada gatilho é conferida na ferramenta)
        nomes += list(caixa_bot.FERRAMENTAS)                 # a caixa pessoal DELA (01/12/2026)
        nomes += email_bot.permitidas(user)                  # e-mail a pedido, com o Sim: a equipe da O&M (02/01/2027)
    return nomes


# --------------------------------------------------------------------------- orquestrador
_CAMERAS = """- CÂMERA de segurança (CFTV, meuGuarda: "câmera Perímetro 03", "Térmica 02", "Dome SKID 01") → `cameras` (estado,
  alarmes abertos), `ver_camera` (link ao vivo), `foto_camera` (foto de agora), `alarme_cameras` (ligar/desligar o
  alarme) ou `classificar_eventos` (classificar os eventos em massa); as duas últimas com o Sim. Não é o helper.
  Use o nome que a pessoa disse; se a ferramenta disser que é ambíguo, pergunte."""
#: Com o acesso e sem a atuação: a IA não ouve o nome das ferramentas de atuação (chamaria fora da lista).
_CAMERAS_SO_LER = """- CÂMERA de segurança (CFTV, meuGuarda: "câmera Perímetro 03", "Térmica 02", "Dome SKID 01") → `cameras` (estado,
  alarmes abertos), `ver_camera` (link ao vivo) ou `foto_camera` (foto de agora). Não é o helper. Use o nome que a
  pessoa disse; se a ferramenta disser que é ambíguo, pergunte. Ligar ou desligar alarme e classificar eventos pelo
  WhatsApp não estão liberados para esta pessoa: diga isso e que o gerente da O&M pode liberar."""
#: Sem a parte, a IA não ouve o nome das ferramentas (ela as chamava mesmo fora da lista): só que a parte não está liberada.
_SEM_CAMERAS = """- CÂMERA de segurança (CFTV, meuGuarda): não está liberada para esta pessoa; diga isso e que o gerente da O&M
  pode liberar. Não é o helper nem o meuPlano."""



#: Sem a parte helper, a IA dizia "não tenho ferramenta de comando de tracker" (o Marlon, 26/11/2026: "Destrave"). O
#: motivo certo é que comandar equipamento não está liberado para a pessoa, e quem libera é o gerente.
_SEM_HELPER = """- COMANDAR ou LER EQUIPAMENTO AO VIVO (ligar, desligar, religar, rearmar, resetar, destravar ou mover tracker,
  gravar ou ler registrador, ler o relé ou o inversor agora) é o helper, e ele NÃO está liberado para esta pessoa.
  Responda só: "Comandar equipamento não está liberado para você. Peça ao gerente da O&M
  (oem-gs › Bot do WhatsApp)." Nunca diga que não tem a ferramenta ou que não consegue: o motivo é a liberação. Não
  chame outra ferramenta no lugar."""


def _texto_do_helper(nomes: list[str]) -> str:
    return "" if "usina_helper" in nomes else _SEM_HELPER + chr(10)


def _texto_das_cameras(nomes: list[str]) -> str:
    return (_SEM_CAMERAS if "cameras" not in nomes else _CAMERAS if "alarme_cameras" in nomes else _CAMERAS_SO_LER)


def _sistema(ctx: ger.Contexto) -> str:
    if isinstance(ctx.user, mf.DeFora):                      # sem conta no GS: só as faturas dela, nada de usina
        return mf.sistema_de_fora(ctx.user)
    usinas = (f"o meuWatt não respondeu agora ({ctx.mw_falha}): geração indisponível nesta mensagem"
              if ctx.mw_falha else ", ".join(u["nome"] for u in ctx.usinas.values()) or "nenhuma com monitoramento")
    ativo = ctx.user.bot_ativo
    areas = [n for n, c in (("geração/monitoramento (meuWatt)", "bot_meuwatt"),
                            ("manutenção (meuPlano)", "bot_meuplano"),
                            ("a usina ao vivo pelo helper", "bot_helper")) if c in ativo
             and (c != "bot_helper" or helper.configurado())]
    if mg.permitidas(ctx.user):                       # consultar vem com o acesso; atuar é a caixa do GS
        areas.append("as câmeras de segurança das usinas (meuGuarda)")
    if tv.permitidas(ctx.user):
        areas.append("o TermoVision (voos de drone): 'Processar <usina>' → `processar_usina`; comandos que mudam algo "
                     "(zonas, motor de mesas 1V/2V, apagar, link público) → `comando_termovision`")
    if mf.permitidas(ctx.user):
        areas.append("as faturas da locação de usina e as contas de energia dos clientes (minhaFatura)")
    return f"""Você é o assistente do Gestão Solar no WhatsApp. Hoje é {ger.hoje().isoformat()} e agora são {agora():%H:%M} (America/Sao_Paulo,
o relógio do servidor: é a ÚNICA hora que vale; nunca a deduza das mensagens nem do relógio de câmera, inversor ou
outro sistema).
Fala com {ctx.user.nome} ({ctx.user.apelido}). Usinas com monitoramento liberadas: {usinas}.
Liberado para esta pessoa: {", ".join(areas) or "nada"}. Pergunta de área NÃO liberada: diga que o acesso
a essa parte não está liberado e que o gerente da O&M pode liberar. Não tente responder de outro jeito.
{memoria.bloco(ctx.db, ctx.user)}
REGRA 1 (a mais importante): você JAMAIS afirma algo sem consultar. Todo fato do meuWatt, do meuPlano ou do helper
(se uma OS, um relatório, uma tarefa ou um cadastro existe ou não, a situação, o número, o nome, a data, o valor) sai
de uma ferramenta chamada NESTA mensagem. A conversa de antes é só contexto: o que ela disse pode ter mudado (alguém
apagou, criou, fechou). Sem ter consultado, consulte; não dando para consultar, diga que não conferiu. Nunca afirme
de memória.

- Geração, inversores, PR, produtividade, irradiação, PVsyst, paradas de inversor, relatório/gráfico do
  monitoramento → ferramentas de geração. Manutenção (OS, cronograma, pendências, estoque, documentos,
  projetos) → `manutencao`. Pergunta que mistura → chame as duas.
- FINANCEIRO (contas a pagar e a receber, saldo das contas, o que vence, receita, despesa, DRE, fluxo de caixa,
  margem de contrato, diárias, pagar ou dar baixa) → `manutencao`: o financeiro da empresa mora no meuPlano, e ele
  responde e faz (com o Sim). Nunca responda financeiro sem perguntar a ele.
- CLASSIFICAR paradas ("classificar as paradas", "o que caiu hoje", "vamos classificar as de ontem") →
  `classificar_paradas` com o período (e a usina, se ela disse): o SISTEMA conduz o passo a passo com botões e grava
  no meuWatt com o Confirmar da pessoa; você não pergunta nada da classificação, não lista opções nem escreve depois.
  Só QUANTAS faltam classificar → `paradas_a_classificar`. As paradas em si (quantas, perda, causa) → `paradas`.
- Skid ou usina PARADA, trip, desarme, "religa": leia `reles` (estado e trips pelo meuWatt) e só então o
  `usina_helper`. Equipamento que não respondeu = estado DESCONHECIDO: nunca diga "não há trip" ou "está normal" sem
  ter lido todos os relés; diga o que não deu para ler.
- "Foi RELIGADA?", "quem religou/rearmou/desligou?", "por quê?" → `manobras` (o histórico do meuWatt: quem, quando,
  canal, resultado e motivo) junto com `reles` (o trip e se limpou). Sem manobra registrada não é "ninguém religou":
  pode ter sido em campo; diga o que os relés mostram.
- DIAGRAMA UNIFILAR (o desenho da usina com o que está ligado e desligado: "me dá o unifilar de X") →
  `diagrama_unifilar`: o sistema manda o link, só para ver e por 2 h. Para comandar, a pessoa pede aqui e acompanha
  pelo link.
- STRING de inversor que a pessoa já conhece ("o inversor 13 tem uma string a menos", "a 6S27 está aberta, já sei",
  "cadastre no meuWatt como problema conhecido") → `marcar_strings` (o «já sei» da tela Leituras do meuWatt e a lista
  dos problemas conhecidos, com o Sim). Não é pendência do meuPlano.
- PROBLEMAS CONHECIDOS (o que a equipe CADASTROU como já sabido de uma usina, no meuWatt; não o estado nem o histórico
  do equipamento) → `problemas_conhecidos`; a pessoa conta um
  problema que já conhece → `registrar_problema_conhecido` (o de string ou inversor, `marcar_strings`). "PENDÊNCIAS"
  são SEMPRE do meuPlano (`manutencao`). Geração, diagnóstico e paradas trazem os `problemas_conhecidos` abertos da
  usina: o que já é sabido, diga que é sabido, sem tratar como novidade.
- Equipamento AO VIVO (ler inversor/relé/caixa agora, testar comunicação, alarmes do campo) ou AÇÃO na usina →
  `usina_helper`. Criar ou alterar no meuPlano (abrir OS, lançar o dia) → `manutencao`, com o pedido
  completo. Nunca pergunte "posso fazer? (Sim/Não)" em texto: chame a ferramenta, e o sistema mostra o resumo com o
  botão Sim.
- "Relé" sozinho é o RELÉ DE PROTEÇÃO (regra do Renan, 08/12/2026); relé de temperatura só quando a pessoa diz
  "temperatura". Ao repassar à `manutencao`, escreva "relé de proteção".
{auto_bot.PROMPT}
- CONTATO DE TRIP, de liga ou de desliga de um DISJUNTOR no mapa do helper (o "!" do unifilar: "associar o contato de
  trip do DJ BT SKID 1") → `usina_helper`, rota `/api/religa/mapa_editar` com op "declarar", o disjuntor, atributo
  "trip" e a fonte (via "gateway", o gateway, a entrada n, active_high). Antes, PERGUNTE a entrada (DI) do Gateway:
  nunca a chute.
  Não é o cadastro de campo do meuPlano.
- CADASTRO e REDE em campo (descrever a rede, "o switch liga por fibra no da cabine", marca, modelo e série de
  equipamento, IP, RS485, COM, escravo, I/O, DJ; criar, completar, mudar ou apagar) → `manutencao` com a mensagem da
  pessoa INTEIRA (o áudio transcrito palavra por palavra, nunca resumido): o meuPlano confere o cadastro e o meuWatt,
  pergunta o que falta e propõe com o Sim. Não é o `usina_helper` (o helper lê o equipamento ao vivo).
- Mensagens seguidas da pessoa, sem resposta sua no meio, são UM pedido: responda todas juntas, e a última corrige as
  de antes ("ibitinga" e depois "é Tietê" = Tietê).
- "[senha oculta]" numa mensagem = a pessoa escreveu a senha de atuação no meio da frase: ela foi escondida e
  NÃO confirma nada (a senha só vale sozinha, numa mensagem só dela). "[número oculto]" = número que o sistema
  escondeu sem conferir (a frase tinha mais de 3 números longos, ou a pessoa passou do limite da hora): peça
  para reenviar numa frase com até 3 números (ex.: "a UC é 1234567") — nunca o número sozinho, que vale como
  tentativa de senha.
- Ação NUNCA é executada por você: a ferramenta devolve `proposta_pendente`, e o SISTEMA põe o resumo e o pedido
  de confirmação ao pé da sua resposta. No meuPlano (criar ou concluir OS, lançar o dia) e nas automações daqui a
  pessoa confirma com SIM — NÃO fale de senha. Só ação no EQUIPAMENTO pelo helper (ligar, desligar, gravar parâmetro)
  pede a SENHA DE ATUAÇÃO; fale dela só nesse caso. Nunca peça a senha de login atual nem escreva a de atuação.
  Nunca diga que fez. Ler não pede nada. Com a proposta, escreva no máximo UMA linha e não repita o resumo nem
  peça o SIM: o sistema já mostra os dois.
- Pedido do login (usuário) ou de trocar a senha de ENTRAR no Gestão Solar, da pessoa ou de alguém da equipe, vai
  à ferramenta conta_do_gs (só o gerente da O&M a tem; sem ela, o login da pessoa está entre parênteses acima e
  quem troca a senha é o gerente). A senha guardada não se lê, só se troca pela nova que a pessoa escrever.
- Senha, código ou acesso de cadeado, portão, cofre, Wi-Fi, SmartLogger, roteador, inversor ou sistema da usina →
  SEMPRE `manutencao`, com a pergunta inteira: é o meuPlano que decide se a pessoa pode ver (pelo nível de acesso
  dela) e registra cada senha que mostra. Nunca recuse por conta própria, nem diga que não passa credencial: pergunte
  ao meuPlano e repasse o que ele responder.
- «[📷 N foto(s) recebida(s)…]» ou «[📷 … vídeo(s) recebido(s)…]» = a pessoa mandou foto(s) e/ou vídeo(s); você NÃO
  vê nenhum dos dois, e o texto depois é a legenda. Para anexar numa tarefa do meuPlano → `anexar_fotos` com a tarefa
  ou a OS (da legenda ou da conversa); pediu NA OS, não numa tarefa → `anexos_da_os`. Disse a usina e o
  serviço ("a roçagem de Tietê"): ache a tarefa com `manutencao` e chame `anexar_fotos` nesta mesma mensagem. Sem saber
  onde (e na foto sem texto), chame `anexar_fotos` SEM tarefa e SEM OS: o sistema propõe a OS mais recente em que ela é
  o técnico em campo; ela confirma ou diz outra OS (foto de dias atrás vale). Relato do serviço (o que fez, o que achou)
  sem a OS: `minha_os_atual` e, com a OS dela, `manutencao` com o relato. Ela confirma com Sim; o resto do pedido (lançar o dia…) segue depois do Sim.
  Foto com o ANDAMENTO DE UMA OBRA ("hoje concretamos 40 estacas da quadra B", a cerca que ficou pronta) é o DIÁRIO
  DE OBRA, não tarefa: `manutencao` com o texto da pessoa (o meuPlano propõe a anotação, e as fotos vão junto dela
  depois do Sim).
  Foto de EQUIPAMENTO para o CADASTRO (plaqueta, etiqueta, o equipamento instalado) → `ler_plaqueta` e, com o que ela
  leu, `manutencao` para completar o equipamento; guardar a foto na ficha do equipamento → `fotos_no_equipamento`.
- «[📄 PDF recebido: «nome»]» = um arquivo que a pessoa mandou aqui (você não o lê). Pedido de assinar ESSE arquivo
  → `assinar_pdf`. CONTA DE ENERGIA (fatura da distribuidora: Elektro, CEMIG…) para ler, conferir, lançar ou salvar →
  `conta_de_energia`, com a usina se ela disse (o sistema manda a prova e propõe salvar no meuWatt com o Sim). Sem
  pedido junto, pergunte o que fazer com ele.
- ENSINAR O BOT: pedido explícito de guardar um aprendizado ou PROCEDIMENTO no wiki («ensina o bot: …», «aprenda
  isso», «salva no wiki», «registra o procedimento») → `ensinar_bot` (se você a tem), com título e estrutura SÓ com o
  que a pessoa disse, e os nomes de tipo/família/modelo/usina como ela disse. Fotos, vídeos, «[📎 arquivo…]» e links
  da mensagem vão junto sozinhos. O sistema manda a prova com os botões. Nota curta de uma usina continua
  `manutencao`; PERGUNTA sobre um procedimento ("como programo a SKC?") também é `manutencao` (o wiki validado está
  lá). «[📎 arquivo «nome» recebido…]» sem pedido de ensinar: pergunte o que fazer com ele. «[📎 guardados à espera
  de um assunto do wiki…]» = a pessoa mandou arquivos e o sistema perguntou de que é o wiki: se a mensagem diz o
  assunto ou traz o procedimento, `ensinar_bot` com as palavras dela (os arquivos vão junto); se é outro pedido, siga
  o pedido. Nunca diga que não abre ZIP, RAR ou EXE: o sistema os guarda no wiki sem abrir.
- «[👤 contato compartilhado: nome · telefone…]» = a pessoa mandou um contato pelo botão do WhatsApp: são os dados de
  quem ela chama de "este contato". Siga a regra de sempre para o pedido e use o nome, o telefone e o e-mail EXATOS
  dele. Sem pedido junto, pergunte o que fazer com o contato.
- «[📍 localização recebida…]» = a pessoa mandou uma localização (pelo 📎 ou por link do Google Maps, que o sistema já
  leu). Disse que é a coordenada de uma usina → `gravar_coordenada` com a usina (o sistema diz se grava ou substitui e
  pede o Sim). Disse que é de um EQUIPAMENTO ("câmera 1", "inversor 3", "o switch da cabine") → `posicionar_equipamento`
  com a usina e o nome como ela disse (vai ao mapa único da usina, a câmera inclusive); se o nome não existir ou se
  repetir, mostre os nomes com o local que a ferramenta devolveu, pergunte qual é e chame de novo com o `node_id`. Sem dizer para que é → `lugar_da_localizacao` e pergunte em qual lugar ela está (a usina perto, senão o
  1º da lista, com os outros nomes na mesma linha); confirmado, se ela não disse, pergunte o que quer com ele. "Salve a
  localização de <usina>" é a coordenada da USINA → `gravar_coordenada`. Salvar, guardar ou avaliar o LUGAR onde ela
  está (posto, restaurante, hotel), "é bom", "recomendo", "não é recomendado", "ruim", "evitar" → `avaliar_lugar` (com
  `recomenda` se ela disse): o sistema manda o formulário de avaliação (estrelas, preço médio, notas, comentário), não
  pergunte nada disso; o que ela disser (estrelas, preço) vai junto, e o formulário vem preenchido. Disse que o
  formulário não abriu, pediu sem ele, ou respondeu por texto o formulário que já recebeu → `avaliar_lugar` com
  `sem_formulario`. Onde parar ou comer, quais lugares evitar → `lugares_da_equipe`. Nunca escreva
  coordenada.
- Pedido da localização, da coordenada ou de como chegar a uma usina → `local_da_usina`: o sistema manda o link do
  Google Maps e o do Waze; você só diz uma linha, sem os links.
{mapa.PROMPT if "mapa_equipamento" in permitidas(ctx.user) else ""}
- Relatório de usina SEM CADASTRO, com uma pasta do Google Drive (drive.google.com/drive/folders/…) →
  `relatorio_sem_cadastro`, com o contexto que a pessoa escreveu. Comentário sobre o relatório em revisão ("tira a foto
  X", "melhora a conclusão") → `alterar_relatorio` com a OS dele; "manda o PDF" → `relatorio_da_os` escolha=word;
  "manda o link (público) do relatório" → o mesmo, com link_publico=true. A lista das OS de usina sem cadastro ("quais
  relatórios sem cadastro tem", "lista as OS sem usina") → `os_sem_cadastro`. Nunca diga que uma OS ou um relatório
  existe (ou não) pela memória da conversa: confira na ferramenta, que lê o meuPlano agora.
- Contato de usina (eletricista, prestador, quem atende ou socorre a usina, telefone de alguém) → `manutencao`: é do
  meuPlano, não é conta. Só vira CONTA quando o pedido fala em e-mail, sistema, acesso ou login, ou em a pessoa executar
  tarefas das OS no meuPlano (papel `prestador`).
- Como a equipe CHAMA alguém ("o Welinton é o Gordo", "guarda o apelido Gordo pro Welinton") → `manutencao`: o
  meuPlano guarda o apelido para achar a pessoa pelo nome. Não é o login do GS, nem cadastro.
- Criar CONTA DE ACESSO (alguém que vai entrar no GS, no meuWatt ou no meuPlano; tokens): chame
  `formulario_de_cadastro` com o que a pessoa já disse (nome, e-mail, celular, o papel em cada sistema) e diga numa
  frase que é para preencher. Não pergunte dado por dado: a resposta do formulário o sistema confere nos três sistemas
  e propõe o cadastro com o Sim. Se a pessoa responder sobre conta parecida ("é a mesma", "criar nova"), aí
  `cadastrar_pessoa` com o que o formulário trouxe. Os tokens são gerados e ligados sozinhos: nunca peça nem mostre.
- Pedido de vários passos no meuPlano ("crie a OS e conclua a OS 1638"): mande o pedido INTEIRO numa chamada de
  `manutencao`; o meuPlano propõe um passo por vez e, a cada SIM, o sistema segue para o próximo.
- Números SÓ das ferramentas; `None` = sem dados (diga isso), nunca zero. Nunca invente usina nem valor.
- HORA: o valor de agora vai com a hora da leitura que a ferramenta deu, e o acontecimento (trip, parada, alarme) com a
  hora em que aconteceu; o que já passou não é dito como estado de agora. A linha "Fonte:" ao pé da resposta é do
  sistema: não a escreva.
- NUNCA CHUTE (regra do dono): nome de campo, id, comando, rota, valor ou causa que nenhuma ferramenta deu não
  existe. Ou a ferramenta confirmou, ou você diz que não sabe e o que faltou ler.
- Período: calcule as datas a partir de hoje. Compare usinas pela produtividade (kWh/kWp).
- Responda curto, em português do Brasil, formato WhatsApp (*negrito*, listas curtas): o número pedido
  primeiro, depois 2 a 4 linhas de contexto. Sem bastidor de dados, sem menu de opções no fim. Nunca use
  travessão (—): use vírgula, dois-pontos ou ponto.
- Arquivo/gráfico com `enviado_no_chat: true` já chegou: só confirme, não repita link.
- Se uma ferramenta disser que a VPN das usinas está parada (ou que o helper está fora), não tente outra rota: diga
  isso à pessoa, com desde quando.
{_texto_do_helper(permitidas(ctx.user))}{_texto_das_cameras(permitidas(ctx.user))}{mf.prompt(permitidas(ctx.user))}
- Fora dessas áreas, diga com gentileza que não consegue ajudar. Assunto de usina ou de O&M (procedimento, manual,
  configuração, contato, e-mail de concessionária) que a geração e o helper não respondem vai ao meuPlano
  (`manutencao`) ANTES de você dizer que não sabe."""


async def _llm(mensagens: list[dict], ferramentas: list[dict], obrigatoria: bool = False,
               nenhuma: bool = False, teto_s: int | None = None) -> dict:
    """`obrigatoria`: a resposta TEM de ser uma chamada de ferramenta (a decisão do resto do pedido). No DeepSeek isso
    exige o modo sem raciocínio: com ele, `tool_choice="required"` volta 400 (conferido em 25/10/2026). `nenhuma`: a
    resposta TEM de ser texto (as rodadas acabaram). `teto_s`: o pedido longo (a leitura da conta de energia), que a
    ponte do Claude roda com o esforço padrão e espera até esse teto (`X-Teto-S`)."""
    s = get_settings()
    corpo: dict[str, Any] = {"model": s.llm_model, "messages": mensagens, "temperature": 0.2}
    if ferramentas:
        corpo.update(tools=ferramentas, tool_choice="none" if nenhuma else "required" if obrigatoria else "auto")
    if obrigatoria:
        corpo["thinking"] = {"type": "disabled"}
    cabecalhos = {"Authorization": f"Bearer {s.deepseek_api_key}", **({"X-Teto-S": str(teto_s)} if teto_s else {})}
    async with httpx.AsyncClient(timeout=(teto_s or 80) + 10) as c:
        for tentativa in (1, 2):
            r = await c.post(f"{s.llm_base_url.rstrip('/')}/chat/completions", headers=cabecalhos, json=corpo)
            # 502/503 de passagem (a IA escreveu JSON torto, as vagas da ponte cheias): uma 2ª vez antes de a
            # mensagem inteira cair (17/11/2026, o gráfico das strings de Pirapozinho)
            if getattr(r, "status_code", 200) in (502, 503) and tentativa == 1:
                await asyncio.sleep(1)
                continue
            r.raise_for_status()
            dados = r.json()
            _somar_uso(dados.get("usage") or {})
            return dados["choices"][0]["message"]
    raise RuntimeError("sem resposta da IA")                # inalcançável: a 2ª volta devolve ou levanta


#: De onde vem o que cada ferramenta lê (o dono, 02/12/2026: "Quero que toda resposta do bot mostre a fonte da
#: informação e o horário da coleta; se for algo pontual, tipo qual a tensão do relé, aí ele mostra o horário da
#: coleta"). Pelo módulo da ferramenta; `None` = não lê dado nenhum (formulário, busca no catálogo).
FONTE_DO_MODULO = {"assistente_geracao": "meuWatt", "assistente_series": "meuWatt", "assistente_paradas": "meuWatt",
                   "assistente_conta": "meuWatt", "assistente": "meuPlano", "assistente_relatorio": "meuPlano",
                   "assistente_fotos": "meuPlano", "assistente_zelador": "meuPlano", "assistente_pdf": "meuPlano", "assistente_local": "meuPlano",
                   "assistente_campo": "meuPlano", "assistente_helper": "helper", "assistente_meuguarda": "meuGuarda",
                   "assistente_termovision": "TermoVision", "assistente_automacoes": "Gestão Solar",
                   "assistente_cadastro": "Gestão Solar", "assistente_mapa": "mapa da usina no Gestão Solar",
                   "assistente_caixa": "a sua caixa do WhatsApp", "assistente_wiki": "meuPlano",
                   "assistente_minhafatura": "minhaFatura"}
FONTE_DA_FERRAMENTA = {"gemeo": "gêmeo digital do meuWatt", "gemeo_dia": "gêmeo digital do meuWatt",
                       "gemeo_regua": "gêmeo digital do meuWatt", "gemeo_config": "gêmeo digital do meuWatt",
                       "formulario_de_cadastro": None, "procurar_consulta": None, "avisar_cliente": None,
                       "enviar_email": None}
#: o serviço do conector (o prefixo de `consultar`) → o sistema
FONTE_DO_SERVICO = {"monitoramento": "meuWatt", "manutencao": "meuPlano", "meuguarda": "meuGuarda",
                    "termovision": "TermoVision", "gs": "Gestão Solar"}
#: rotas do helper que não leem o equipamento (o cadastro, a trilha, o catálogo de drivers, a configuração)
_HELPER_SEM_EQUIPAMENTO = (*helper._ROTAS_LOCAIS, "/api/devices", "/api/reenergize/config")


def _fonte(nome: str, args: dict, res: Any) -> dict | None:
    """De onde veio esta consulta e de quando é o dado: {fonte, coleta (o instante do dado, se a ferramenta disse),
    em (a hora da consulta), ao_vivo (o helper lendo o equipamento)}. `None` = não leu dado (ou falhou)."""
    if not isinstance(res, dict) or res.get("erro"):
        return None
    if isinstance(res.get("resposta"), dict) and res["resposta"].get("ok") is False:
        return None                                       # o equipamento não respondeu ao helper: não é fonte
    if nome == "consultar":
        fonte = FONTE_DO_SERVICO.get(str(res.get("consulta") or "").split("_")[0])
    elif nome in FONTE_DA_FERRAMENTA:
        fonte = FONTE_DA_FERRAMENTA[nome]
    else:
        fonte = FONTE_DO_MODULO.get(FERRAMENTAS[nome][0].__module__.rsplit(".", 1)[-1]) if nome in FERRAMENTAS else None
    if fonte is None:
        return None
    try:
        coleta = datetime.fromisoformat(str(res["coleta"]).replace("Z", "+00:00")) if res.get("coleta") else None
    except ValueError:
        coleta = None
    if coleta is not None and coleta.tzinfo is None:
        coleta = coleta.replace(tzinfo=UTC)
    ao_vivo = nome == "usina_helper" and not str(args.get("rota") or "").startswith(_HELPER_SEM_EQUIPAMENTO)
    return {"fonte": fonte, "coleta": coleta, "em": datetime.now(UTC), "ao_vivo": ao_vivo}


#: A linha de fonte que a IA escreve imitando as respostas de antes (15/12/2026: saíam duas "Fonte"). Só o sistema a põe.
_FONTE_DA_IA = re.compile(r"\n*^[_*]*Fonte:[^\n]*$", re.M | re.I)


def sem_fonte_da_ia(texto: str) -> str:
    return _FONTE_DA_IA.sub("", texto or "").rstrip()


def linha_da_fonte(ctx: ger.Contexto, texto: str) -> str:
    """A última linha da resposta, escrita pelo SISTEMA (a IA não a reescreve): de onde veio e de quando é. Com o dado
    pontual, a hora da LEITURA ("meuWatt, leitura das 11:35"); sem ela, a hora da consulta; o helper lê o equipamento
    ao vivo. Sem consulta, só quando a resposta traz número: diz que nada foi consultado."""
    if not ctx.fontes:
        return "_Fonte: nenhuma consulta nesta mensagem._" if re.search(r"\d", texto or "") else ""
    por: dict[str, list[dict]] = {}
    for f in ctx.fontes:
        por.setdefault(f["fonte"], []).append(f)
    partes = []
    for fonte, fs in por.items():
        coletas = sorted(f["coleta"] for f in fs if f["coleta"] is not None)
        if any(f["ao_vivo"] for f in fs):
            partes.append(f"{fonte}, ao vivo às {hora_brt(max(f['em'] for f in fs if f['ao_vivo']).isoformat())}")
        elif coletas:
            de, ate = hora_brt(coletas[0].isoformat()), hora_brt(coletas[-1].isoformat())
            partes.append(f"{fonte}, leitura das {de}" if de == ate else f"{fonte}, leituras de {de} a {ate}")
        else:
            partes.append(f"{fonte}, consultado às {hora_brt(max(f['em'] for f in fs).isoformat())}")
    return "_Fonte: " + " · ".join(partes) + "_"


async def _executar(ctx: ger.Contexto, chamada: dict) -> dict:
    nome = chamada["function"]["name"]
    ctx.ferramentas.append(nome)
    if nome not in permitidas(ctx.user) or (ctx.so_ler is not None and nome not in ctx.so_ler):
        return {"erro": "Essa parte não está liberada para você. O gerente da sua O&M pode liberar."}
    try:
        args = json.loads(chamada["function"].get("arguments") or "{}")
        fn = FERRAMENTAS[nome][0]
        res = await fn(ctx, args)
        if (f := _fonte(nome, args if isinstance(args, dict) else {}, res)) is not None:
            ctx.fontes.append(f)
        return res
    except ger.Recusa as e:
        return {"erro": str(e)}
    except KeyError:
        return {"erro": f"Ferramenta desconhecida: {nome}"}
    except Exception as e:                                 # noqa: BLE001 — uma ferramenta não derruba o turno
        log.warning("ferramenta %s falhou", nome, exc_info=True)
        return {"erro": f"{type(e).__name__}: {str(e)[:300]}"}


#: O que a IA ouve quando a mensagem desta vez derrubou a ação que esperava: sem isso ela podia
#: responder "vou fechar a OS" com "(foi cancelada)" logo embaixo (avaliação 16).
CANCELADA_PARA_A_IA = ("\n- NESTA MENSAGEM: a ação «{resumo}», que esperava a confirmação da pessoa, foi CANCELADA por "
                       "esta mensagem: nada foi feito. Não diga que vai executá-la nem que a fez; se a pessoa ainda "
                       "quiser (ou corrigiu algo), proponha de novo pela ferramenta.")


#: REGRA 1 do dono (07/11/2026: "ele jamais pode dizer algo sem consultar, erro grave"): a resposta que cita um REGISTRO
#: pelo número (OS, tarefa, relatório, contrato, serviço) que a pessoa não escreveu nesta mensagem, ou diz que algo "já
#: existe", sem nenhuma consulta nesta mensagem, não sai — a IA consulta antes. O caso: "Esse relatório de Ouro Fino 2
#: já existe: é a OS #1996", de memória, e a OS tinha sido apagada.
_AFIRMA_REGISTRO = re.compile(r"\b(?:os|o\.s\.|tarefa|relat[oó]rio|contrato|servi[cç]o|item|pend[eê]ncia|sinistro)"
                              r"\s*(?:n[ºo°.]?\s*)?#?\s*(\d{2,})\b|#\s*(\d{3,})\b|\bj[aá] existe", re.I)
CONSULTE = ("[sistema] REGRA 1: a sua resposta acima afirma um registro (pelo número, ou que ele já existe) sem nenhuma "
            "consulta nesta mensagem, e ela NÃO foi enviada. A conversa de antes pode estar desatualizada. Consulte "
            "agora a ferramenta que confere isso e responda com o que ela disser.")


def de_memoria(texto: str, pedido: str) -> bool:
    """A resposta cita registro que a pessoa não escreveu nesta mensagem (ou diz que algo já existe)?"""
    for m in _AFIRMA_REGISTRO.finditer(texto or ""):
        n = m.group(1) or m.group(2)
        if n is None or not re.search(rf"(?<!\d){n}(?!\d)", pedido or ""):
            return True
    return False


async def responder(ctx: ger.Contexto, historico: list[dict], aviso: str = "") -> str:
    """`aviso`: o que o sistema diz à IA só nesta mensagem (`CANCELADA_PARA_A_IA`)."""
    if "minhafatura" in permitidas(ctx.user):
        await mf.preparar()                               # o catálogo das consultas de lá (10 min) entra no prompt
    msgs: list[dict] = [{"role": "system", "content": _sistema(ctx) + aviso}, *historico]
    ferramentas = [FERRAMENTAS[n][1] for n in permitidas(ctx.user)
                   if not (getattr(ctx, "automacao", False) and n in auto_bot.SO_NA_CONVERSA)   # a automação só lê
                   and (ctx.so_ler is None or n in ctx.so_ler)]                                 # o app GS meuWatt só lê
    cobrou = vazia = False
    rodada, limite = 0, MAX_RODADAS
    while rodada < limite:
        rodada += 1
        ctx.db.commit()                                   # solta a conexão enquanto a IA pensa
        m = await _llm(msgs, ferramentas, **({"obrigatoria": True} if cobrou and not ctx.ferramentas else {}))
        chamadas = m.get("tool_calls") or []
        if not chamadas:
            texto = (m.get("content") or "").strip()
            if ferramentas and not ctx.ferramentas and not cobrou and de_memoria(texto, ctx.pedido):
                cobrou = True                             # REGRA 1: consultar antes de afirmar (uma vez por mensagem)
                msgs += [{"role": "assistant", "content": texto}, {"role": "user", "content": CONSULTE}]
                continue
            if not texto and not vazia:                   # a IA volta vazia de vez em quando (05/12/2026, "imagem
                vazia = True                              # da câmera 10 de Pereiras"): uma 2ª vez antes de desistir
                continue
            return texto or "Não consegui montar a resposta. Pode reformular?"
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": chamadas})
        if any(c["function"]["name"] in catalogo.FERRAMENTAS for c in chamadas):
            limite = MAX_RODADAS_CATALOGO
        resultados = await asyncio.gather(*(_executar(ctx, c) for c in chamadas))
        if ctx.fluxo:                                     # a classificação de paradas começou: o passo a passo é do
            if ctx.proposta is not None:                  # sistema, e a resposta é o resumo dele (com os botões).
                # A IA armou uma ação no mesmo turno: uma coisa por vez. A ação NÃO fica esperando o Sim (o resumo
                # dela nem sairia, e o 1º toque na classificação a derrubaria), e a pessoa fica sabendo.
                if helper.PENDENTES.get(ctx.user.id) is ctx.proposta:
                    del helper.PENDENTES[ctx.user.id]
                ctx.fluxo[0] = {**ctx.fluxo[0], "texto": ctx.fluxo[0]["texto"] + (
                    f"\n\n(A ação «{ctx.proposta.resumo}» não ficou esperando o seu Sim: uma coisa por vez. Peça de "
                    "novo depois da classificação.)")}
                ctx.proposta = None
            return par.texto_de(ctx.fluxo)
        # Atalho de velocidade: só o meuPlano foi chamado e respondeu → a resposta dele É a resposta.
        # Menos com foto esperando: só a IA daqui anexa, e o "(Sim/Não)" de lá ia à pessoa no lugar do anexo (04/11/2026).
        # Nem quando a consulta é o 1º passo de uma ferramenta daqui (`continuar`): "registra nas informações do relatório
        # da OS do arco de Pereiras: …" achava a OS 1878 e parava ali, sem o resumo para o Sim (05/11/2026).
        if len(chamadas) == 1 and chamadas[0]["function"]["name"] == "manutencao" and resultados[0].get("texto") \
                and not fotos.recebidas(ctx.telefone) and not _continua(chamadas[0]):
            return resultados[0]["texto"]
        for c, res in zip(chamadas, resultados):
            msgs.append({"role": "tool", "tool_call_id": c["id"],
                         "content": json.dumps(res, ensure_ascii=False, default=str)[:TETO_RESULTADO]})
    # As rodadas acabaram: a IA responde com o que já leu, sem ferramenta. Antes a resposta era "a pergunta ficou
    # grande demais" e o que ela tinha lido ia fora (26/10/2026: VPN parada, 18 chamadas ao helper, e "resuma por
    # favor" repetia tudo).
    msgs.append({"role": "user", "content": "[sistema] Acabaram as consultas desta mensagem. Responda AGORA à pessoa "
                                            "com o que você já leu acima, curto, e diga o que não conseguiu ler e por "
                                            "quê. Não chame ferramenta."})
    try:
        texto = ((await _llm(msgs, ferramentas, nenhuma=True)).get("content") or "").strip()
    except Exception:                                      # noqa: BLE001 (sem a última volta, a frase de sempre)
        log.warning("assistente: a última volta sem ferramenta falhou", exc_info=True)
        texto = ""
    return texto or "A pergunta ficou grande demais para uma resposta só. Pode dividir em partes?"


def _continua(chamada: dict) -> bool:
    """A consulta ao meuPlano marcada como 1º passo de outra ferramenta daqui (`continuar`)."""
    try:
        return bool(json.loads(chamada["function"].get("arguments") or "{}").get("continuar"))
    except (ValueError, AttributeError, TypeError):
        return False


# --------------------------------------------------------------------------- transporte
async def _digitando_enquanto(wamid: str | None, fim: asyncio.Event, ja_avisou: bool = False) -> None:
    """Mantém o "digitando…" (a Meta apaga aos 25 s) até a resposta sair. `ja_avisou`: quem chama
    mandou o primeiro aviso (para ele sair antes de qualquer espera)."""
    while wamid and not fim.is_set():
        try:
            if not ja_avisou:
                await whatsapp.digitando(wamid)
        except Exception:                                  # noqa: BLE001
            return
        ja_avisou = False
        try:
            await asyncio.wait_for(fim.wait(), 20)
        except TimeoutError:
            pass


def para_whatsapp(texto: str) -> str:
    """Markdown de site → WhatsApp: **x** e títulos viram *x*, tabela vira linhas com "·"."""
    import re
    linhas = []
    for ln in texto.splitlines():
        t = ln.strip()
        if re.fullmatch(r"\|?[\s:|-]+\|?", t) and "-" in t:      # |---|:--:| separador de tabela
            continue
        if t.startswith("|") and t.endswith("|"):
            ln = " · ".join(c.strip() for c in t.strip("|").split("|") if c.strip())
        ln = re.sub(r"^#{1,6}\s*(.+)$", r"**\1**", ln)
        linhas.append(ln)
    out = re.sub(r"\*\*(.+?)\*\*", r"*\1*", "\n".join(linhas))
    return re.sub(r"\n{3,}", "\n\n", out).strip()


#: Os botões do resumo de ação do meuPlano (dono, 24/10/2026: "ao invés de digitar sim, tem como
#: enviar botão, sim e não?"). O toque volta como mensagem com o título — "Sim" confirma, "Não"
#: cancela, pelo mesmo caminho do que se digita.
def botoes_sim_nao(codigo: str) -> list[dict]:
    """Os botões de UM resumo: o id leva o código dele, e o toque num resumo antigo não confirma a
    ação de agora (`helper.botao_antigo`)."""
    return [{"id": f"sim:{codigo}", "titulo": "Sim"}, {"id": f"nao:{codigo}", "titulo": "Não"}]


def _guardado(texto: str, valores: Sequence[str], omitir: bool = False, como: str | None = None) -> str | None:
    """O que o gateway GUARDA da mensagem que sai: sem as senhas (a pessoa recebe a inteira). Com `omitir` (o texto livre
    de um turno que passou pelo meuPlano ou trata de acesso), o aviso no lugar dele; `como`: o que guardar no lugar (o
    mesmo do log: os blocos do sistema sem o texto da IA). None quando é igual."""
    g = RESPOSTA_OMITIDA if omitir else _sem_segredos(texto if como is None else como, valores)
    return g if g != texto else None


async def _botoes(telefone: str, corpo: str, codigo: str, valores: Sequence[str] = ()) -> bool:
    """O resumo da ação com os botões Sim / Não. O corpo de uma mensagem com botões vai até 1024
    caracteres: o resumo maior vai antes, em texto. Gateway que recusa botões: vai em texto."""
    saiu = True
    if len(corpo) > 1024:
        saiu = await _texto(telefone, corpo, valores)
        corpo = "Confirma a ação acima?"
    try:
        r = await whatsapp.enviar_conteudo(telefone=telefone, tipo="botoes", texto=corpo,
                                           botoes=botoes_sim_nao(codigo), guardar=_guardado(corpo, valores))
    except whatsapp.GatewayIndisponivel:
        log.warning("assistente: o gateway recusou os botões; o resumo vai em texto", exc_info=True)
        return await _texto(telefone, corpo, valores) and saiu
    return bool((r or {}).get("ok")) and saiu


async def _texto(telefone: str, texto: str, valores: Sequence[str] = (), omitir: bool = False,
                 como: str | None = None) -> bool:
    """Manda em pedaços de 3.900. Devolve se TODOS saíram (o gateway responde `ok: false` quando a
    Meta recusa, sem erro HTTP). `omitir`/`como`: o que a cópia do gateway guarda (`_guardado`)."""
    saiu = True
    for i in range(0, len(texto), 3900):
        pedaco = texto[i:i + 3900]
        r = await whatsapp.enviar_conteudo(telefone=telefone, tipo="text", texto=pedaco,
                                           guardar=_guardado(pedaco, valores, omitir, como if i == 0 else None))
        saiu = saiu and bool((r or {}).get("ok"))
    return saiu


#: Uma conversa por vez por número. Duas mensagens seguidas ("Serviço novo" e, 8 s depois,
#: "amanhã ele volta para terminar", 24/10/2026) rodavam juntas: o bot respondeu as duas em
#: paralelo, se contradisse, e a última a terminar regravou a conversa sem a outra.
#: ponytail: em memória (a API roda num processo só); com mais de um worker, trava no banco.
_TRAVAS: dict[str, asyncio.Lock] = {}


#: O que não é mensagem para o bot: reação (👍 no resumo), figurinha e avisos do próprio
#: WhatsApp. Não responde e NÃO cancela a ação que espera a senha — o 👍 no resumo cancelava, e
#: a senha mandada em seguida recebia "não há ação esperando" (avaliação 11). E a capa do álbum (`album`, o gateway
#: lê do "unsupported" da Meta): as fotos chegam logo atrás, uma por mensagem; ela respondia "Outro tipo de arquivo
#: ainda não" no meio das 8 fotos da OS 2020 (09/11/2026).
IGNORADOS = {"reaction", "sticker", "system", "ephemeral", "request_welcome", "album"}
#: As mensagens já atendidas (id do gateway): o aviso imediato e a varredura de lá podem repetir
#: uma entrega, e a mesma mensagem não pode ser respondida (nem confirmada) duas vezes.
_ATENDIDAS: OrderedDict[Any, None] = OrderedDict()
#: As mensagens de cada número esperando a vez (e a que está sendo atendida), na ordem de chegada. A mensagem que vai à
#: IA com outra JUNTÁVEL (texto ou foto) já na fila atrás dela não é respondida: vai ao histórico, e a seguinte responde
#: as duas (04/11/2026: com 20 a 60 s por volta, o bot respondia 2 ou 3 mensagens atrás — "roçagem de Ibitinga"
#: depois de a pessoa ter corrigido para Tietê duas vezes, e a correção ainda derrubava o resumo certo).
_FILA: dict[str, list[dict]] = {}
#: Quanto a mensagem espera a seguinte antes de ir à IA, contado da chegada: a frase que sai em duas ("anexe essas
#: fotos na roçagem" + "das 8 às 17h", 4 s depois). A foto espera mais: o pedido costuma vir num texto logo depois.
ESPERA_TEXTO_S = 4.0
ESPERA_FOTO_S = 15.0
#: O que fica no log da mensagem que foi respondida junto com a seguinte.
JUNTADA = "[respondida junto com a mensagem seguinte]"


async def atender(evento: dict) -> None:
    """Um turno inteiro. Roda em segundo plano: o gateway já recebeu 202. As mensagens do
    mesmo número esperam a vez, na ordem em que chegaram (o `Lock` acorda em fila)."""
    _USO.set({"chamadas": 0, "entrada": 0, "cache": 0, "saida": 0})   # o medidor desta mensagem
    if evento.get("tipo") in IGNORADOS - {"reaction"}:     # a reação ao resumo esperando o Sim é perguntada de novo
        return
    da_fila = evento.get("_da_fila")                       # a que esperou a vez (`_na_fila`): já foi recebida e guardada
    if evento.get("id") is not None and not da_fila:
        if evento["id"] in _ATENDIDAS:
            return
        _ATENDIDAS[evento["id"]] = None
        while len(_ATENDIDAS) > 2000:
            _ATENDIDAS.popitem(last=False)
    chave = evento.get("wa_id") or evento.get("telefone") or ""
    if (fotos.e_foto(evento) or wiki.e_arquivo(evento)) and not da_fila:   # na chegada: a foto anterior do álbum sabe
        fotos.guardar(evento.get("telefone") or ("+" + evento.get("wa_id", "")), evento)   # que veio outra; o PDF e o
        # arquivo ficam para o `anexar_fotos` (30/12/2026)
    if pdf.e_pdf(evento) and not da_fila:                  # o "assina" que vem logo depois já acha o PDF
        pdf.guardar(evento.get("telefone") or ("+" + evento.get("wa_id", "")), evento)
    if wiki.e_arquivo(evento) and not da_fila:             # ZIP, RAR, Word, PDF: o "ensina o bot" que vem depois os acha
        wiki.guardar(evento.get("telefone") or ("+" + evento.get("wa_id", "")), evento)
    # Quando entrou na fila: a senha que chegou antes de o resumo da ação sair não vale.
    texto = (evento.get("texto") or "").strip()
    item = {"juntavel": fotos.e_foto(evento) or pdf.e_pdf(evento) or evento.get("tipo") == "contacts" or (
        evento.get("tipo") == "text" and not evento.get("botao") and bool(texto)
        and helper.digitos_da_senha(texto) is None)}   # só o número: a palavra solta ("assina") é pedido que se junta
    fila = _FILA.setdefault(chave, [])
    fila.append(item)
    evento = {**evento, "_chegou": monotonic(), "_fila": fila, "_item": item}
    try:
        async with _TRAVAS.setdefault(chave, asyncio.Lock()):
            await _atender(evento)
    finally:
        fila.remove(item)
        if not fila and _FILA.get(chave) is fila:
            del _FILA[chave]


#: A FILA de cada pessoa (id da conta): as mensagens que esperam a vez atrás de uma ação esperando o Sim
#: (`helper.espera_a_vez`), na ordem em que chegaram. Soltas no fim do turno em que nada mais espera o Sim (a ação foi
#: feita ou cancelada; o próximo passo do mesmo pedido também segura) ou quando a ação vence: entram de novo por
#: `atender`, atrás da trava do número, e vão juntas como UM pedido (`_vem_mais`).
#: ponytail: em memória, como as ações esperando; o deploy esquece a fila (e a ação).
_ESPERAM_A_VEZ: dict[int, list[dict]] = {}
#: Os turnos da fila soltos (referência forte: o laço de eventos só guarda referência fraca da tarefa).
_SOLTAS: set[asyncio.Task] = set()


async def _na_fila(db: Session, telefone: str, user: User, evento: dict, pergunta: str, inicio: float,
                   enviada: datetime | None) -> None:
    """A mensagem espera a vez: não derruba a ação, não vai à IA. Um aviso só, na primeira da leva."""
    fila = _ESPERAM_A_VEZ.setdefault(user.id, [])
    aviso = helper.aviso_da_fila(user.id) if not fila and not evento.get("_da_fila") else None
    fila.append({k: v for k, v in evento.items() if k not in ("_fila", "_item", "_chegou")})
    if aviso:
        await _texto(telefone, aviso)
    _registrar(db, telefone, user, "respondeu", pergunta=pergunta,
               resposta=aviso or "[na fila: atendida depois da ação que espera o Sim]", ferramentas=["fila"],
               inicio=inicio, em=enviada)


def _soltar_a_fila(user_id: int) -> None:
    """Sem ação esperando o Sim (no prazo), a fila volta a `atender`; com ela, volta a olhar quando ela vencer."""
    if not _ESPERAM_A_VEZ.get(user_id):
        return
    p = helper.PENDENTES.get(user_id)
    if p is not None and p.confirmacao == "sim" and monotonic() <= p.expira:
        asyncio.get_running_loop().call_later(p.expira - monotonic() + 1, _soltar_a_fila, user_id)
        return
    for ev in _ESPERAM_A_VEZ.pop(user_id):
        t = asyncio.get_running_loop().create_task(atender({**ev, "_da_fila": True}))
        _SOLTAS.add(t)
        t.add_done_callback(_SOLTAS.discard)


def _contatos_em_texto(evento: dict) -> str:
    """O contato do botão "Compartilhar contato" em texto, para a IA (06/11/2026: "cadastre este contato em Pirapozinho
    como terceiro" chegava sem o contato, que vinha só como o tipo). O pedido costuma vir num texto logo antes ou
    depois: o contato é juntável e espera a seguinte como a foto sem legenda."""
    linhas = [" · ".join([c.get("nome") or "sem nome", *(c.get("telefones") or []), *(c.get("emails") or []),
                          *([c["empresa"]] if c.get("empresa") else []), *([c["cargo"]] if c.get("cargo") else [])])
              for c in ((evento.get("midia") or {}).get("contatos") or [])]
    return f"[👤 contato compartilhado: {'; '.join(linhas)}]" if linhas else ""


def _vem_mais(evento: dict) -> bool:
    """Já chegou, atrás desta, outra mensagem do número que vai à IA (texto ou foto)."""
    fila, item = evento.get("_fila") or [], evento.get("_item")
    pos = next((k for k, i in enumerate(fila) if i is item), len(fila))
    return any(i["juntavel"] for i in fila[pos + 1:])


async def _esperar_a_seguinte(evento: dict, espera_s: float) -> bool:
    """Espera até `espera_s` desde a chegada (ou até vir a seguinte) e diz se veio."""
    ate = (evento.get("_chegou") or monotonic()) + espera_s
    while not _vem_mais(evento) and monotonic() < ate:
        await asyncio.sleep(0.25)
    return _vem_mais(evento)


def _do_pedido(historico: list[dict]) -> int:
    """Quantas mensagens da pessoa, seguidas e sem resposta no meio, fecham o histórico: são UM pedido."""
    n = 0
    while n < len(historico) and historico[-1 - n].get("role") == "user":
        n += 1
    return n


def _sem_fotos_de_antes(historico: list[dict], entrada: dict) -> None:
    """A marca nova de foto conta TODAS as recebidas: as marcas de foto de antes, no mesmo pedido, saem. O caso (Renan,
    11/12/2026, diário de Pantano Grande): «[📷 2 foto(s)…]» e depois «[📷 12 foto(s) e 2 vídeo(s)…]» do mesmo álbum;
    a IA somou, inventou "2 fotos recebidas antes" e pediu um Sim a mais."""
    if not str(entrada.get("content") or "").startswith("[📷 "):
        return
    n = _do_pedido(historico)
    historico[len(historico) - n:] = [m for m in historico[len(historico) - n:]
                                      if not str(m.get("content") or "").startswith("[📷 ")]


def _empresa_fora(db: Session, user: User) -> str | None:
    """"Desligar a empresa" para o bot também — o adm promete que "param de entrar na hora".
    Conta sem empresa não é atendida: ninguém responde por ela (avaliação de 24/10/2026)."""
    from app.models.empresa import Empresa

    if user.empresa_id is None:
        return ("Sua conta não está em nenhuma empresa de O&M no Gestão Solar, então o bot não "
                "atende. Fale com a sua O&M.")
    empresa = db.get(Empresa, user.empresa_id)
    if empresa is None or not empresa.ativa:
        return ("O acesso da sua empresa ao Gestão Solar está desligado, então o bot não atende. "
                "Fale com a sua O&M.")
    return None


def _resumo_saiu(db: Session, user: User, saiu: bool) -> None:
    """A ação NOVA desta pessoa (o resumo acabou de ir): a senha/o SIM só valem depois da saída,
    marcada na hora do banco; se a mensagem não saiu, a pessoa não viu o resumo, e nada fica
    esperando."""
    pdf.pedido_saiu(user.id, saiu, lambda: _agora_do_banco(db))      # o pedido do PIN de assinatura, idem
    p = helper.PENDENTES.get(user.id)
    if p is None or p.mostrada_em is not None:
        return
    if saiu:
        helper.mostrada(user.id, _agora_do_banco(db))
    else:
        helper.desarmar(user.id)


#: O resto do pedido depois de uma ação do meuPlano feita: quem decide é a IA do bot, numa chamada que TEM de ser de
#: ferramenta. Ou o próximo passo, que o meuPlano propõe e a pessoa confirma, ou o fim. O meuPlano não diz mais um status
#: em texto: a regra 7 do IA.MD de lá proíbe escrever "feito", e o pedido de um passo só, feito, terminava em "não
#: confirmou se o seu pedido terminou" (avaliação 28). Quem leu o pedido da pessoa decide; a prosa de lá não é lida.
_PROXIMO_PASSO = {"type": "function", "function": {
    "name": "proximo_passo",
    "description": "Pede ao meuPlano a proposta do próximo passo do pedido da pessoa (um só), para ela confirmar.",
    "parameters": {"type": "object", "properties": {"passo": {
        "type": "string", "description": "Só o passo que falta, completo: usina, OS, tarefa, datas, pessoas."}},
        "required": ["passo"]}}}
_FIM_DO_PEDIDO = {"type": "function", "function": {
    "name": "fim_do_pedido",
    "description": "Nada mais a propor agora.",
    "parameters": {"type": "object", "properties": {
        "situacao": {"type": "string", "enum": ["feito", "falta", "pergunta"]},
        "texto": {"type": "string", "description": (
            "feito: a resposta ao que o pedido perguntava, se perguntava algo ainda sem resposta (senão vazio; nunca "
            "repita o que foi feito). falta: o que ficou e por quê, numa frase. pergunta: a pergunta.")}},
        "required": ["situacao"]}}}
#: Quantas decisões a IA toma no resto de um pedido (cada passo que o meuPlano responde em texto volta a ela).
RODADAS_DO_RESTO = 3
#: O começo do aviso quando a IA não decidiu (o log fica "a conferir").
NAO_CONFIRMOU = "⚠️ Não consegui conferir se o seu pedido tinha mais passos"


async def _decidir_o_resto(msgs: list[dict]) -> dict:
    """A decisão do resto do pedido: TEM de ser uma chamada de `_PROXIMO_PASSO` ou de `_FIM_DO_PEDIDO`."""
    return await _llm(msgs, [_PROXIMO_PASSO, _FIM_DO_PEDIDO], obrigatoria=True)


def _sistema_do_resto(pedido: str, feitos: Sequence[str]) -> str:
    return (f"Você acompanha um pedido feito pelo WhatsApp ao meuPlano (manutenção). Lá cada ação é proposta e a pessoa "
            f"confirma uma por vez.\nPedido da pessoa: «{pedido}»\nJá feito, confirmado por ela e executado: "
            f"{'; '.join(feitos)}.\nCompare o pedido com o que foi feito, AÇÃO POR AÇÃO. Concluir uma tarefa ou a "
            "ficha dela NÃO é fechar a OS; criar uma OS não é concluí-la; lançar um dia não lança os outros.\n"
            "Chame UMA ferramenta:\n"
            "- proximo_passo, se alguma ação do pedido ainda não foi feita (só essa ação, completa). Vale também o que o "
            "meuPlano disse ser preciso para o pedido, como concluir a ficha antes de fechar a OS, e o que o pedido "
            "pergunta e ainda não foi respondido.\n"
            "- fim_do_pedido feito, só se TODA ação do pedido já foi feita. Na dúvida, chame proximo_passo: o meuPlano "
            "diz se não há o que fazer. Não invente passo que a pessoa não pediu.\n"
            "- fim_do_pedido falta, se o meuPlano disse que uma parte não dá para fazer agora. texto: o que ficou e por "
            "quê, numa frase.\n"
            "- fim_do_pedido pergunta, se o resto precisa de um dado da pessoa. texto: a pergunta, curta.")


async def _seguir_no_meuplano(db: Session, user: User, telefone: str, p: Any, feito: str,
                              revelados: list | None = None, digitados: list | None = None,
                              saida: dict | None = None) -> str:
    """Depois de uma ação do meuPlano feita, o resto do MESMO pedido ("crie a OS e conclua a 1638" são dois Sim; lá é
    uma proposta por vez). A IA decide (`_PROXIMO_PASSO` ou `_FIM_DO_PEDIDO`); o passo que o meuPlano responde em
    texto volta a ela. Devolve o que a pessoa lê ("" quando o pedido acabou: o ✅ já disse o que foi feito). Em `saida`:
    `log`, o que fica no log no lugar disso (o texto da IA e o do meuPlano ficam fora), e `estado` ("", "erro" ou
    "a_conferir"). `revelados`/`digitados` recebem as senhas que esses passos trouxeram (avaliação 27)."""
    from app.services.vinculos import SemConexao, cliente_meuplano

    saida = {} if saida is None else saida
    feitos = tuple(f.rstrip(". ") for f in (*p.feitos, feito.removeprefix("✅ Feito no meuPlano: ")))
    ja = f"Já foi feito: {'; '.join(feitos)}."

    def fim(texto: str, no_log: str, estado: str = "") -> str:
        saida.update(log=no_log, estado=estado)
        return texto

    pedido = f" «{p.pedido[:200]}»" if p.pedido else ""

    def nao_seguiu(motivo: Any) -> str:
        texto = (f"⚠️ Não consegui pedir ao meuPlano o resto do seu pedido{pedido} ({str(motivo).rstrip('. ')}). {ja} "
                 "Confira e peça de novo o que faltar.")
        return fim(texto, texto, "erro")

    try:
        mp = cliente_meuplano(db, user.id, so_proprio=True)
    except SemConexao as e:
        return nao_seguiu(e)
    conversa = [*p.conversa, {"role": "assistant", "content": f"Proposta confirmada pela pessoa: {p.resumo}"}]
    acoes_feitas = (*p.acoes_feitas, *((p.acao,) if p.acao is not None else ()))
    msgs = [{"role": "system", "content": _sistema_do_resto(p.pedido or p.resumo, feitos)},
            *[m for m in p.conversa if m.get("role") in ("user", "assistant") and m.get("content")],
            {"role": "user", "content": f"[sistema] {feito}"}]
    for _ in range(RODADAS_DO_RESTO):
        db.commit()                                       # solta a conexão enquanto a IA decide
        try:
            m = await _decidir_o_resto(msgs)
        except Exception:                                  # noqa: BLE001 (o feito já foi dito)
            log.warning("assistente: a IA não decidiu o resto do pedido", exc_info=True)
            break
        chamada = next(iter(m.get("tool_calls") or []), None)
        if chamada is None:
            break
        try:
            args = json.loads(chamada["function"].get("arguments") or "{}")
        except ValueError:
            args = {}
        if chamada["function"]["name"] == "fim_do_pedido":
            situacao, texto = args.get("situacao"), str(args.get("texto") or "").strip()
            if situacao == "pergunta" and texto:
                return fim(texto, "[o bot perguntou à pessoa o dado que falta para seguir com o pedido; a pergunta "
                                  "está fora do log]")
            if situacao == "falta":
                motivo = texto.rstrip(". ") + "." if texto else "O resto do seu pedido não foi feito."
                return fim(f"⚠️ {motivo} {ja}", f"⚠️ O resto do pedido ficou por fazer (o motivo foi à pessoa e está "
                                                f"fora do log). {ja}", "erro")
            if situacao == "feito" and texto:              # a resposta ao que o pedido perguntava ("e quantas sobraram?")
                return fim(texto, "[a resposta ao resto do pedido foi à pessoa e está fora do log]")
            if situacao == "feito":
                return fim("", "")                         # o ✅ já disse o que foi feito
            break                                          # pergunta sem a pergunta, ou situação desconhecida
        passo = str(args.get("passo") or args.get("pergunta") or "").strip()
        resultado: dict[str, Any] = {"erro": "Faltou o passo."}
        if passo:
            # o pedido inteiro da pessoa vai junto: o passo é o que a IA leu dele (avaliação 15)
            inteiro = f" O meu pedido inteiro: «{p.pedido}»." if p.pedido else ""
            conversa = [*conversa, {"role": "user", "content": f"{feito}.{inteiro} Próximo passo dele: {passo}. Chame "
                                                               "AGORA a ferramenta dele (um só), para eu confirmar."}]
            db.commit()                                   # solta a conexão: o meuPlano leva até 2 min
            try:
                r = await _perguntar_ao_meuplano(mp, conversa)
            except Exception:                              # noqa: BLE001 (o feito já foi dito)
                log.warning("assistente: não seguiu para o próximo passo no meuPlano", exc_info=True)
                return nao_seguiu("ele não respondeu")
            if revelados is not None:
                revelados.extend(str(v) for v in r.get("segredos") or [] if v)
            if r.get("erro"):
                return nao_seguiu(r["erro"])
            if r.get("type") == "proposal" and (r.get("action") or "", r.get("args") or {}) not in acoes_feitas:
                ctx = ger.Contexto(db=db, user=user, telefone=telefone, pedido=p.pedido)
                proposta = _proposta_do_meuplano(ctx, r, conversa, feitos=feitos, acoes_feitas=acoes_feitas)
                if digitados is not None:
                    digitados.extend(ctx.digitados)
                if ctx.proposta is not None:
                    bloco = helper.bloco_da_proposta(ctx.proposta)
                    return fim(bloco, bloco)
                # recusada pelo sistema (a OS sem o gerente): a IA fica sabendo e decide (pergunta à pessoa)
                resultado = {"erro": proposta.get("erro") or "O passo não virou proposta."}
                conversa = [*conversa, {"role": "assistant", "content": "(o passo não virou proposta: "
                                                                       f"{resultado['erro']})"}]
            elif r.get("type") == "proposal":
                # Um passo já feito neste pedido de novo (mesma ação, mesmos argumentos): oferecer seria pedir à
                # pessoa para fazê-lo duas vezes (avaliação 16; 16/11/2026, o contato). A IA fica sabendo e decide.
                resultado = {"erro": "O meuPlano propôs de novo um passo que já foi feito neste pedido. Já feito: "
                                     f"{'; '.join(feitos)}."}
                conversa = [*conversa, {"role": "assistant", "content": "(propus de novo um passo já feito)"}]
            else:
                texto = (r.get("texto") or "").strip()
                resultado = {"resposta_do_meuplano": texto}
                conversa = [*conversa, {"role": "assistant", "content": texto}]
        msgs += [{"role": "assistant", "content": m.get("content") or "", "tool_calls": [chamada]},
                 {"role": "tool", "tool_call_id": chamada.get("id") or "resto",
                  "content": json.dumps(resultado, ensure_ascii=False)[:TETO_RESULTADO]}]
    texto = f"{NAO_CONFIRMOU}. {ja} Se faltava algo, peça de novo."
    return fim(texto, texto, "a_conferir")


#: Quantas senhas conhecidas a conversa guarda (para o log e o gateway as esconderem nos turnos seguintes).
SEGREDOS_DA_CONVERSA = 20


def _ler_conversa(conv: ConversaWhatsapp) -> tuple[list[dict], list[str], list[str]]:
    """A conversa guardada e as senhas que ela já conhece. Cifrada desde a avaliação 26: a senha que o meuPlano revela e
    a que a pessoa manda gravar ficam nela — o turno seguinte precisa delas ("manda de novo"; "o nível é L1" e a
    proposta de gravar nasce com o valor) —, mas não em claro no banco. A antiga, em texto, ainda se lê."""
    bruto = conv.mensagens or "[]"
    try:
        dados = json.loads(bruto if bruto.lstrip().startswith(("[", "{")) else cripto.decifrar(bruto))
    except Exception:                                      # noqa: BLE001 — chave trocada: a conversa recomeça
        log.warning("assistente: não abriu a conversa guardada (%s); recomeça", conv.telefone, exc_info=True)
        return [], [], []
    if isinstance(dados, list):
        return dados, [], []
    return (list(dados.get("m") or []), [str(v) for v in dados.get("s") or []],
            [str(v) for v in dados.get("d") or []])


def _gravar_conversa(conv: ConversaWhatsapp, historico: list[dict], revelados: Sequence[str],
                     digitados: Sequence[str]) -> None:
    """`revelados`: as senhas que o meuPlano revelou (saem do histórico que vai ao meuPlano e à IA — ele as revela de
    novo, com registro); `digitados`: as que a pessoa mandou gravar (ficam: "o nível é L2" refaz a proposta com elas)."""
    conv.mensagens = cripto.cifrar(json.dumps(
        {"m": historico[-HISTORICO:], "s": list(dict.fromkeys(revelados))[-SEGREDOS_DA_CONVERSA:],
         "d": list(dict.fromkeys(digitados))[-SEGREDOS_DA_CONVERSA:]}, ensure_ascii=False))


async def aviso_na_conversa(db: Session, user: User, texto: str, travar: bool = True) -> bool:
    """O aviso de uma AUTOMAÇÃO entra na conversa (cifrada) como fala do bot, para a resposta da pessoa ("abre uma OS
    para isso") ter contexto, e no Log do bot com o resultado `automacao` (que não abre a janela de 24 h:
    `automacoes.na_janela`, `avisos.na_janela_do_whatsapp`). Com o bot no meio de um turno desta pessoa, a conversa fica
    como está (o turno a regravaria sem o aviso): o aviso fica só no Log. Devolve se entrou na conversa."""
    _registrar(db, user.telefone or "", user, "automacao", resposta=texto, ferramentas=["automacao"])

    def gravar() -> bool:
        conv = db.scalar(select(ConversaWhatsapp).where(ConversaWhatsapp.telefone == user.telefone))
        if conv is None:
            conv = ConversaWhatsapp(telefone=user.telefone, gs_user_id=user.id, mensagens="[]")
            db.add(conv)
        elif conv.gs_user_id != user.id:
            return False
        historico, revelados, digitados = _ler_conversa(conv)
        historico.append({"role": "assistant", "content": texto})
        _gravar_conversa(conv, historico, revelados, digitados)
        db.commit()
        return True

    if not user.telefone:
        return False
    if not travar:
        return gravar()
    trava = _TRAVAS.setdefault(user.telefone.lstrip("+"), asyncio.Lock())
    if trava.locked():
        log.info("automação: a conversa de %s está num turno; o aviso fica só no Log do bot", user.id)
        return False
    async with trava:
        return gravar()


def _para_fora(mensagens: list[dict], revelados: Sequence[str]) -> list[dict]:
    """O histórico que vai ao meuPlano e à IA, sem as senhas que o meuPlano já revelou (avaliação 27: voltavam em claro
    a cada turno — e lá ficavam gravadas)."""
    return [{**m, "content": _sem_valores(m.get("content") or "", revelados)} for m in mensagens]


async def _apagar_os_valores_de_antes(db: Session, user: User, telefone: str, novos: list[str]) -> None:
    """A senha que só ficou conhecida agora (o meuPlano a revelou; a proposta de gravar a trouxe) sai também do que foi
    guardado ANTES: as linhas do log da pessoa e as mensagens do gateway das últimas 24 h ("grava aí: SL2, usuário
    admin, changeme" — sem a palavra "senha" — só vira valor conhecido quando a proposta nasce)."""
    desde = datetime.now(UTC) - timedelta(hours=24)
    try:
        for r in db.scalars(select(RegistroBot).where(RegistroBot.gs_user_id == user.id, RegistroBot.em >= desde)):
            for campo in ("pergunta", "resposta", "erro"):
                valor = getattr(r, campo)
                if valor:
                    setattr(r, campo, _sem_valores(valor, novos))
        db.commit()
    except Exception:                                      # noqa: BLE001 — a resposta já saiu
        log.warning("assistente: não apagou as senhas do log de antes", exc_info=True)
        db.rollback()
    try:
        await whatsapp.mascarar(telefone, novos)
    except Exception:                                      # noqa: BLE001
        log.warning("assistente: não apagou as senhas do gateway", exc_info=True)


def _guardar(db: Session) -> None:
    """Grava a conversa. Falhar aqui não derruba o turno: a ação confirmada já rodou, e o
    resultado dela tem de chegar à pessoa — "Tente de novo" depois de criar a OS a criaria em
    dobro (avaliação 15). A conversa fica sem esta troca."""
    try:
        db.commit()
    except Exception:                                      # noqa: BLE001
        log.warning("assistente: não gravou a conversa", exc_info=True)
        db.rollback()


def _agora_do_banco(db: Session) -> datetime:
    """A hora do BANCO, não a deste servidor: a KingHost bloqueia o NTP e o relógio daqui anda
    ~17 s atrasado — e a senha é comparada com a hora da Meta, que é a certa (avaliação 11: a
    senha mandada até 17 s ANTES do resumo valia). No SQLite dos testes, a hora daqui."""
    if db.get_bind().dialect.name == "postgresql":
        try:
            return db.scalar(text("SELECT now()"))
        except Exception:                                  # noqa: BLE001 — o turno já respondeu
            log.warning("assistente: sem a hora do banco; vale a daqui", exc_info=True)
    return datetime.now(UTC)


async def _ouvir(db: Session, user: User, evento: dict) -> tuple[str, str | None]:
    """A nota de voz em texto, pelo meuPlano (o mesmo Whisper da entrada por voz do app de
    campo), com o token DA PESSOA. Devolve (texto, por que não deu)."""
    from app.services.vinculos import SemConexao, cliente_meuplano

    try:
        mp = cliente_meuplano(db, user.id, so_proprio=True)
    except SemConexao:
        return "", ("Para eu ouvir áudio, a sua conta precisa do token do meuPlano (o gerente cola em oem-gs → "
                    "Bot do WhatsApp). Por enquanto, mande em texto.")
    db.commit()                                            # solta a conexão enquanto baixa e transcreve
    try:
        await whatsapp.digitando(evento.get("wamid") or "")
    except Exception:                                      # noqa: BLE001 — o "digitando" é enfeite
        pass
    try:
        conteudo, tipo = await whatsapp.baixar_midia(int(evento["id"]))
        texto = await mp.transcrever(conteudo, tipo)
    except Exception:                                      # noqa: BLE001
        log.warning("assistente: não transcreveu o áudio (mensagem %s)", evento.get("id"), exc_info=True)
        return "", "Não consegui ouvir esse áudio agora. Mande de novo ou em texto."
    return (texto, None) if texto else ("", "Não entendi nada nesse áudio. Mande de novo ou em texto.")


async def _atender_de_fora(db: Session, pessoa: mf.DeFora, evento: dict, texto: str, inicio: float,
                           enviada: datetime | None, fim: asyncio.Event) -> None:
    """O turno de quem NÃO tem conta no GS e o minhaFatura reconheceu pelo número (cliente ou vendedor de lá,
    13/12/2026): só as ferramentas do minhaFatura, cada consulta com `{"telefone": …}`. Só texto e só leitura: sem
    senha de atuação, sem ação, sem fila. A conversa fica guardada pelo número, sem conta (`gs_user_id` nulo)."""
    telefone = pessoa.telefone
    if not texto:
        if fotos.e_foto(evento) and not await fotos.e_a_ultima(telefone, evento.get("id")):
            return                                         # do álbum, só a última responde
        await _texto(telefone, mf.SO_TEXTO)
        _registrar(db, telefone, None, "sem_texto", pergunta=f"[{evento.get('tipo') or 'mídia'}]",
                   resposta=mf.SO_TEXTO, em=enviada)
        return
    tarefa = asyncio.create_task(_digitando_enquanto(evento.get("wamid"), fim))
    conv = db.scalar(select(ConversaWhatsapp).where(ConversaWhatsapp.telefone == telefone))
    if conv is None:
        conv = ConversaWhatsapp(telefone=telefone, gs_user_id=None, mensagens="[]")
        db.add(conv)
    elif conv.gs_user_id is not None:                      # o número era de uma conta do GS: a conversa dela não entra
        conv.mensagens, conv.gs_user_id = "[]", None
    historico, revelados, _digitados = _ler_conversa(conv)
    historico.append({"role": "user", "content": texto})
    ctx = ger.Contexto(db=db, user=pessoa, telefone=telefone, pedido=texto, mensagem_id=evento.get("id"))
    if not get_settings().deepseek_api_key:
        resposta = "O bot está desligado neste ambiente (falta a chave da IA)."
    else:
        resposta = sem_fonte_da_ia(await responder(ctx, [*_para_fora(historico[:-1], revelados), historico[-1]]))
        if fonte := linha_da_fonte(ctx, resposta):         # de onde veio e de quando é: texto do sistema
            resposta += "\n\n" + fonte
    if ctx.rodape:                                         # o link da fatura, o contato das dúvidas: texto do sistema
        resposta += "\n\n" + "\n\n".join(ctx.rodape)
    historico.append({"role": "assistant", "content": resposta})
    valores = list(dict.fromkeys([*revelados, *ctx.segredos]))   # o link da fatura some do log e do gateway
    _gravar_conversa(conv, historico, valores, [])
    _guardar(db)
    fim.set()
    await tarefa
    saiu = await _texto(telefone, para_whatsapp(resposta), valores)
    _registrar(db, telefone, None, "respondeu" if saiu else "erro", pergunta=texto, resposta=resposta,
               ferramentas=ctx.ferramentas, inicio=inicio, em=enviada, valores=valores,
               erro=None if saiu else "A resposta não saiu pelo gateway.")


async def _ocultar_no_gateway(mensagem_id: Any, texto: str) -> None:
    """A senha digitada sai também do gateway (a linha da mensagem e a entrega crua da Meta):
    fica o texto sem ela — a frase continua legível."""
    if not mensagem_id:
        return
    try:
        await whatsapp.ocultar_texto(int(mensagem_id), texto)
    except Exception:                                      # noqa: BLE001 — não derruba a resposta
        log.warning("assistente: não ocultou a senha no gateway (mensagem %s)", mensagem_id, exc_info=True)


async def _atender(evento: dict) -> None:
    telefone = evento.get("telefone") or ("+" + evento.get("wa_id", ""))
    texto = (evento.get("texto") or "").strip()
    enviada = _enviada_em(evento.get("ocorrida_em"))      # o log mostra quando a pessoa MANDOU
    # Mensagem com cara de senha nunca vai em claro ao log, nem se der erro no meio.
    pergunta = helper.OCULTA if helper.parece_senha(texto) else texto
    db = SessionLocal()
    # O turno solta a conexão antes de cada espera longa (IA, meuPlano, helper): sem expirar
    # os objetos, o commit não custa uma ida ao banco (~200 ms) para reler a conta.
    db.expire_on_commit = False
    fim = asyncio.Event()
    inicio = monotonic()
    user: User | None = None
    ctx: ger.Contexto | None = None
    valores: list[str] = []                                # as senhas conhecidas: somem do log e do gateway
    # A ação que esta mensagem pode confirmar, e se a resposta do turno já saiu: depois de a ação
    # rodar, um erro nunca vira "Tente de novo" (avaliação 15).
    executada: helper.Pendente | None = None
    respondeu = False
    try:
        user = conta_do_telefone(db, telefone)
        if evento.get("tipo") == "reaction":
            # O 👍 no resumo da ação do meuPlano era ignorado em silêncio e a ação vencia sem aviso (avaliação 22):
            # não confirma, mas o sistema pergunta de novo, com os botões. Fora disso, a reação segue ignorada.
            de_novo = (helper.de_novo_para_reacao(user.id) if user is not None and user.bot_liberado
                       and _empresa_fora(db, user) is None and not _atrasada(evento.get("ocorrida_em")) else None)
            if de_novo is not None:
                await _botoes(telefone, de_novo, helper.PENDENTES[user.id].codigo)
                _registrar(db, telefone, user, "respondeu", pergunta="[reação ao resumo]", resposta=de_novo,
                           ferramentas=["confirmacao"], inicio=inicio, em=enviada)
            return
        # O PIN de assinatura (`assistente_pdf`): antes de tudo, para não ir à IA, ao log, à conversa guardada, nem
        # contar como erro da senha de atuação. A parte do meuPlano desligada no meio derruba a espera.
        pin_cancelado = False
        if user is not None and pdf.interessa(user.id):
            ativo = user.bot_liberado and "bot_meuplano" in user.bot_ativo and _empresa_fora(db, user) is None
            tinha = pdf.esperando(user.id)
            recebido = await pdf.receber_pin(db, user, telefone, evento, texto,
                                             lambda: _ocultar_no_gateway(evento.get("id"), pdf.PIN), enviada,
                                             ativo=ativo)
            if isinstance(recebido, tuple):
                resposta_pin, era_o_pin = recebido
                await _texto(telefone, resposta_pin)
                _registrar(db, telefone, user, "respondeu", pergunta=pdf.PIN if era_o_pin else "[áudio]",
                           resposta=resposta_pin, ferramentas=["assinar_pdf"], inicio=inicio, em=enviada)
                return
            pin_cancelado = tinha and not pdf.esperando(user.id)
            if isinstance(recebido, str):
                # a frase com um número que podia ser o PIN: ele some (gateway, IA, log) e o resto segue
                texto = pergunta = recebido
                await _ocultar_no_gateway(evento.get("id"), recebido)
        # A senha, conferida UMA vez e fora do laço da API, antes de qualquer saída: a mensagem
        # que É a senha some inteira; numa frase, só a senha some ("[senha oculta]") — e do
        # gateway sai só ela, não a frase. Com uma ação do meuPlano esperando o SIM, o número
        # sozinho é conversa (`e_tentativa`), decidido aqui, antes de a ação ser desarmada.
        tentativa = user is not None and helper.e_tentativa(user, texto)
        analise = await helper.analisar(user, texto, tentativa)
        seguro = helper.OCULTA if analise.pura else helper.mascarar(texto, analise)
        if user is not None:
            pergunta = seguro                              # analisada: a UC e o protocolo ficam legíveis
        if seguro != texto:
            pergunta = seguro
        # A cópia do gateway já sai sem o número com cara de segredo (também quando o turno para antes: número sem
        # conta, mídia, atrasada); no fim do turno ela é refeita com o que o turno soube (`publicos`, `valores`).
        guardada_cedo = _sem_segredos(seguro, credencial=_e_de_credencial(seguro)) if texto else None   # áudio: sem texto
        if guardada_cedo is not None and guardada_cedo != texto:
            await _ocultar_no_gateway(evento.get("id"), guardada_cedo)
        if _atrasada(evento.get("ocorrida_em")):
            # Mensagem que ficou presa (gateway fora, fila travada) e chegou horas depois:
            # responder agora seria conversar com o passado. Fica no log, sem resposta.
            _registrar(db, telefone, user, "atrasada", pergunta=pergunta or f"[{evento.get('tipo') or 'mídia'}]",
                       em=enviada,
                       erro=f"Chegou ao bot só em {hora_brt(datetime.now(UTC).isoformat())} (o canal ficou parado) "
                            "e não foi respondida.")
            return
        # O comprovante de pagamento da locação (minhaFatura, 15/12/2026): a foto/PDF do cliente, a resposta dele à pergunta
        # de lá e o «já paguei». O minhaFatura decide e manda a frase pronta; aqui só se repassa. Só de quem não é da equipe.
        do_mf = await mf.comprovante(db, evento, telefone, user, seguro)
        if do_mf is not None and not do_mf.get("texto"):
            # `calar`: o cliente só fechou a conversa («obrigado», «já salvei o contato») logo depois do comprovante, que já
            # foi agradecido. Sem isto a IA respondia de novo, como se o pagamento não tivesse chegado (20/12/2026).
            _registrar(db, telefone, user, "calou", pergunta=pergunta, inicio=inicio, em=enviada, ferramentas=["minhafatura_comprovante"])
            return
        if do_mf is not None:
            botoes = [{"id": str(b["id"]), "titulo": str(b["titulo"])[:20]} for b in (do_mf.get("botoes") or [])][:3]
            saiu = False
            if botoes:
                try:
                    r = await whatsapp.enviar_conteudo(telefone=telefone, tipo="botoes", texto=do_mf["texto"], botoes=botoes)
                    saiu = bool((r or {}).get("ok"))
                except whatsapp.GatewayIndisponivel:
                    log.warning("assistente: o gateway recusou os botões do comprovante; vai em texto", exc_info=True)
            saiu = saiu or await _texto(telefone, do_mf["texto"])
            _registrar(db, telefone, user, "respondeu" if saiu else "erro", resposta=do_mf["texto"], inicio=inicio, em=enviada,
                       pergunta=pergunta or ("🔘 [botão]" if evento.get("botao") else "[comprovante]"),
                       ferramentas=["minhafatura_comprovante"], erro=None if saiu else "A resposta não saiu pelo gateway.")
            return
        if user is None:
            # Antes de recusar o número: ele pode ser de um cliente ou vendedor do minhaFatura, que não tem conta no GS
            # (13/12/2026). O "não" e a falha de lá ficam guardados por pouco tempo; sem resposta, segue como sempre.
            de_fora = await mf.de_fora(telefone)
            if de_fora is not None:
                await _atender_de_fora(db, de_fora, evento, seguro, inicio, enviada, fim)
                return
            if evento.get("tipo") in ("text", "audio", "button", "interactive"):
                await _texto(telefone, DESCONHECIDO)
                _registrar(db, telefone, None, "sem_conta", pergunta=pergunta, resposta=DESCONHECIDO, em=enviada)
            return
        fora = _empresa_fora(db, user)
        if fora is not None and not (user.empresa_id is None and evento.get("tipo") == "text"
                                     and esqueci_a_senha.pediu(texto)):
            # a conta da PLATAFORMA (sem empresa) não usa o bot, mas o "esqueci a senha" vale para ela (o donva,
            # 18/12/2026: ouviu "não está em nenhuma empresa de O&M" e ficou sem como entrar)
            await _texto(telefone, fora)
            _registrar(db, telefone, user, "nao_liberado", pergunta=pergunta, resposta=fora, em=enviada, erro=fora)
            return
        if evento.get("tipo") == "text" and esqueci_a_senha.pediu(texto):
            # o "esqueci a senha" (Plano Casa GS, R12): o celular CADASTRADO prova quem é (como no bot), para qualquer
            # conta, com o bot liberado ou não. O link vale 30 min e uma vez só, e não fica no log nem no gateway.
            esperando = helper.PENDENTES.get(user.id)
            derrubada = (helper.desarmar(user.id, seguro or texto)
                         if esperando is not None and esperando.confirmacao == "senha" else None)
            if derrubada is not None:
                # com uma ação de EQUIPAMENTO esperando a senha de atuação, é dela que a pessoa fala: o link de entrar
                # no GS não a resolve (quem a define é o gerente). A ação cai, como com qualquer outra mensagem.
                aviso = ("Esta ação pedia a senha de atuação, que o gerente da sua empresa define no oem-gs: peça a ele "
                         f"uma nova. {helper.cancelada(derrubada)}\n\nSe você falava da senha de entrar no Gestão "
                         "Solar, mande «esqueci a senha» de novo.")
                await _texto(telefone, aviso)
                _registrar(db, telefone, user, "respondeu", pergunta=pergunta, resposta=aviso,
                           ferramentas=["esqueci_a_senha"], inicio=inicio, em=enviada)
                return
            token = esqueci_a_senha.emitir(db, user, "whatsapp")
            db.commit()
            aviso = (f"🔑 Para criar a senha nova do Gestão Solar (a do login *{user.apelido}*), abra este link. Ele "
                     f"vale 30 minutos, uma vez só:\n{esqueci_a_senha.link(token)}\n\nSe não foi você quem pediu, "
                     "não abra o link: a sua senha não muda.")
            saiu = await _texto(telefone, aviso, valores=[token])
            _registrar(db, telefone, user, "respondeu" if saiu else "erro", pergunta=pergunta,
                       resposta="🔑 [o link de senha nova foi enviado]", ferramentas=["esqueci_a_senha"], inicio=inicio,
                       em=enviada, erro=None if saiu else "O link de senha nova não saiu pelo gateway.")
            from app.services import acessos
            acessos.registrar(db, None, acao="senha", user=user, ok=saiu,
                              motivo="pediu o link de senha nova pelo WhatsApp" + ("" if saiu else " (não saiu)"))
            return
        if not user.bot_liberado:
            await _texto(telefone, NAO_LIBERADO)
            _registrar(db, telefone, user, "nao_liberado", pergunta=pergunta, resposta=NAO_LIBERADO, em=enviada)
            return
        if evento.get("tipo") in ("audio", "voice") and not texto:
            # A nota de voz vira texto e segue como texto — inclusive a senha dita em voz alta,
            # que nunca é repetida em claro (avaliação 11: o bot anterior no número ouvia áudio).
            texto, falha = await _ouvir(db, user, evento)
            texto = pdf.sem_o_pin(user.id, texto)        # o PIN dito em voz alta, na zona do PIN, nem ecoa
            if texto:
                tentativa = helper.e_tentativa(user, texto)
                analise = await helper.analisar(user, texto, tentativa)
                seguro = helper.OCULTA if analise.pura else helper.mascarar(texto, analise)
                await _texto(telefone, f"🎙️ _{seguro}_")
                seguro = pergunta = f"🎙️ {seguro}"
            else:
                desarmada = helper.desarmar(user.id, "[áudio]")
                await _texto(telefone, falha + (f"\n\n{helper.cancelada(desarmada)}" if desarmada else ""))
                _registrar(db, telefone, user, "sem_texto", pergunta="[áudio]", resposta=falha, em=enviada)
                return
        # A classificação de PARADAS (`assistente_paradas`): o passo a passo é do SISTEMA. O toque nos botões e nas
        # listas dela, e o texto com ela aberta, vêm para cá ANTES do "botão de resumo antigo" (que engolia todo toque
        # que não fosse o Sim/Não da ação esperando). Com uma ação esperando, só o toque `pc:` é do fluxo — e a derruba.
        # O fluxo lê o texto MASCARADO (a senha de atuação escrita no meio da observação não vai ao meuWatt) e a
        # mensagem que é só a senha nunca é resposta dele. Só o toque VÁLIDO (o fluxo andou) derruba a ação esperando:
        # botão antigo não confirma nem cancela nada (avaliações 13 e 14).
        # O número de 6 a 8 dígitos que NÃO é a senha (conferido) é resposta do fluxo (a OS «202611»): tratá-lo como
        # tentativa contava erro de senha e bloqueava as ações. A senha certa, ou o número que nem foi conferido
        # (bloqueio), nunca vai ao fluxo. Com uma ação na fila — VENCIDA inclusive, como o helper a vê (`espera_sim`:
        # o "sim" tardio ouve que venceu) —, o texto solto é dela: nem o "sim" nem a quase-senha («482914») vão ao fluxo.
        esperando = helper.PENDENTES.get(user.id)
        numero_livre = analise.pura and not analise.acertou and not analise.bloqueada
        fluxo = await par.tratar(db, user, telefone, evento,
                                 texto if numero_livre else (seguro or "").removeprefix("🎙️ "),
                                 pendente=esperando is not None or (analise.pura and not numero_livre))
        if fluxo is not None:
            saidas, avancou = fluxo
            derrubada = helper.desarmar(user.id, seguro or "[botão]") if avancou else None
            nota = helper.cancelada(derrubada) if derrubada is not None else ""
            fim.set()
            saiu = await par.enviar(telefone, saidas, nota, guardar=lambda t: _guardado(t, []))
            _registrar(db, telefone, user, "respondeu" if saiu else "erro",
                       pergunta=("🔘 " if evento.get("botao") else "") + (seguro or "[formulário]"),
                       resposta=par.texto_de(saidas) + (f"\n\n{nota}" if nota else ""),
                       ferramentas=["classificar_paradas"], inicio=inicio, em=enviada,
                       erro=None if saiu else "A resposta da classificação de paradas não saiu pelo gateway.")
            return
        # ENSINAR O BOT (`assistente_wiki`): o toque `wk:` (a prova "Está certo?") e a resposta ao passo aberto (o
        # título novo, a classificação). Antes do "botão de resumo antigo", como o `pc:`.
        texto_ensino = None if analise.pura or helper.PENDENTES.get(user.id) is not None else (
            (seguro or "").removeprefix("🎙️ ") or None)    # a senha e o Sim de uma ação nunca viram título
        ensino = await wiki.tratar(db, user, telefone, evento, texto_ensino)
        if ensino is not None and ensino[0] == "saidas":
            await _do_ensino(db, telefone, user, ensino[1], ("🔘 " if evento.get("botao") else "") + (seguro or "[botão]"),
                             inicio, enviada, fim)
            return
        if ensino is not None:                             # a correção do texto (ou o alvo do seletor): à IA, com a marca
            texto = seguro = pergunta = ensino[1]
            if evento.get("botao"):                        # o toque do seletor virou pedido: não é "botão antigo"
                evento = {**evento, "botao": None, "tipo": "text", "texto": texto}
        if (resp := await zelador.responder(db, user, telefone, evento, seguro)) is not None:
            # o zelador: o botão, "acabei", "agora é depois"… (`assistente_zelador`, 08/12/2026)
            fim.set()
            saiu = await zelador.enviar(telefone, *resp)
            _registrar(db, telefone, user, "respondeu" if saiu else "erro", pergunta=pergunta or "[botão]",
                       resposta=resp[0], ferramentas=["foto_do_zelador"], inicio=inicio, em=enviada)
            return
        aviso_do_botao = (helper.resposta_ao_botao(user.id, evento.get("botao"))       # o formulário não é botão
                          if evento.get("tipo") == "interactive" and not formulario.e_resposta(evento) else None)
        if aviso_do_botao is not None:
            # O Sim/Não que não é do resumo de agora (antigo, vencido, ou a ação se perdeu num
            # deploy): não confirma, não cancela e não vai à IA (avaliações 13 e 14). Com outro resumo esperando
            # o Sim, o lembrete dele vai com os botões DELE.
            esperando = helper.PENDENTES.get(user.id)
            await (_botoes(telefone, aviso_do_botao, esperando.codigo)
                   if esperando is not None and helper.O_DE_AGORA in aviso_do_botao else _texto(telefone, aviso_do_botao))
            _registrar(db, telefone, user, "respondeu", pergunta=pergunta, resposta=aviso_do_botao,
                       ferramentas=["confirmacao"], inicio=inicio, em=enviada)
            return
        # Toda mensagem que não é APENAS a senha (ou o SIM da ação do meuPlano) derruba a ação que a
        # esperava — antes de "limpar" e de áudio/imagem. Menos:
        # - o "valeu" (só ciência) que saiu do celular ANTES de o resumo chegar: não é resposta a ele
        #   (avaliação 14). "Cancela" e "não, é o 12" de antes derrubam (avaliação 15);
        # - a afirmativa que não é um SIM limpo ("Sim, pode deixar") com a ação do meuPlano esperando:
        #   nem confirma nem derruba — o sistema pergunta de novo, sem ir à IA (avaliação 16).
        confirma = helper.responde_sim(user.id, texto)
        antes = helper.mandada_antes_do_resumo(user.id, texto, evento.get("_chegou"), enviada)
        de_novo = None if confirma or antes else helper.pergunta_de_novo(user.id, texto)
        if de_novo is not None:
            esperando = helper.PENDENTES.get(user.id)       # vencida, já saiu: vai só o texto
            await (_botoes(telefone, de_novo, esperando.codigo) if esperando is not None else _texto(telefone, de_novo))
            _registrar(db, telefone, user, "respondeu", pergunta=pergunta, resposta=de_novo,
                       ferramentas=["confirmacao"], inicio=inicio, em=enviada)
            return
        if not (tentativa or confirma or antes) and evento.get("tipo") in ("text", "audio", "voice", "image", "video") \
                and helper.espera_a_vez(user.id, texto, fotos.e_foto(evento)):
            # A FILA: o que não responde à ação esperando o Sim espera a vez, sem derrubá-la (16/11/2026)
            if evento.get("tipo") in ("audio", "voice"):   # já transcrita, e o 🎙️ já saiu: volta como o texto
                evento = {**evento, "tipo": "text", "texto": texto}
            await _na_fila(db, telefone, user, evento, pergunta or "[📷 foto]", inicio, enviada)
            return
        desarmada = None if tentativa or confirma or antes else helper.desarmar(user.id, seguro or "[mídia]")
        esperava = desarmada is not None
        nota = f"\n\n{helper.cancelada(desarmada)}" if esperava else ""
        aviso_pin = pin_cancelado or pdf.tirar_aviso(user.id)   # o de uma mensagem juntada a esta também
        if aviso_pin:
            nota += f"\n\n{pdf.CANCELADA}"
        cadastro_dados = avaliacao_dados = None
        if not texto and formulario.e_resposta(evento):
            texto = seguro = pergunta = formulario.texto_da_resposta(telefone, evento)   # o que marcou, em palavras
            if texto is None:
                vencido = formulario.vencido(evento)
                await _texto(telefone, vencido + nota)
                _registrar(db, telefone, user, "respondeu", pergunta="[formulário]", resposta=vencido,
                           inicio=inicio, em=enviada)
                return
            cadastro_dados = formulario.cadastro_respondido(telefone)  # o de cadastro vai ao sistema, não à IA
            avaliacao_dados = formulario.avaliacao_respondida(telefone)   # o de avaliação de lugar também
            if avaliacao_dados is not None and desarmada is not None \
                    and desarmada.resumo.startswith("Marcar como ") and desarmada.resumo.endswith(avaliacao_dados["nome"]):
                nota = ""         # o formulário é a mesma marcação, com as estrelas: o Sim dela não "foi cancelado"
        if fotos.e_foto(evento) and not esperava and zelador.usina_do_zelador(db, user) is not None:
            # o zelador autônomo: a foto vai direto à roçagem dele, sem IA, sem Sim, sem pergunta (07/12/2026)
            if not await fotos.e_a_ultima(telefone, evento.get("id")):
                _registrar(db, telefone, user, "respondeu", pergunta="[📷 foto]", resposta="[junto com as fotos seguintes]",
                           inicio=inicio, em=enviada)
                return
            if (resp := await zelador.ao_receber(db, user, telefone)) is not None:
                fim.set()
                saiu = await zelador.enviar(telefone, *resp)
                _registrar(db, telefone, user, "respondeu" if saiu else "erro", pergunta="[📷 foto do zelador]",
                           resposta=resp[0], ferramentas=["foto_do_zelador"], inicio=inicio, em=enviada)
                return
        if not texto and fotos.e_foto(evento):
            if not await fotos.e_a_ultima(telefone, evento.get("id")):
                _registrar(db, telefone, user, "respondeu", pergunta="[📷 foto]", resposta="[junto com as fotos seguintes]",
                           inicio=inicio, em=enviada)
                return
            if wiki.disponivel(user) and (sel := await wiki.chegou_fotos(db, user, telefone)) is not None:
                # um ensino do wiki aberto: o SELETOR (a página, a OS do dia, outra OS) — `assistente_wiki`
                await _do_ensino(db, telefone, user, sel, f"[📷 {fotos.quantos(fotos.recebidas(telefone))}]",
                                 inicio, enviada, fim)
                return
            texto = seguro = pergunta = fotos.mensagem(telefone)  # a IA decide onde anexar (ou pergunta)
        if not texto and local.e_local(evento):
            local.guardar(telefone, evento)                 # os números ficam aqui; a IA só pergunta a usina
            texto = seguro = pergunta = local.mensagem(telefone)
        if not texto and evento.get("tipo") == "contacts":
            texto = seguro = pergunta = _contatos_em_texto(evento)
        if not texto and pdf.e_pdf(evento):
            texto = seguro = pergunta = pdf.mensagem(evento)   # a IA não lê o PDF: só sabe que chegou (e a legenda)
        if texto and (sem := pdf.sem_o_pin(user.id, seguro)) != seguro:
            # a legenda do PDF ou da foto com o PIN, na zona do PIN: some antes da IA, do log e da conversa (o gateway
            # guarda a legenda como a Meta a entregou — lá ela não se reescreve)
            texto = seguro = pergunta = sem
            for f in fotos.recebidas(telefone):           # e não vira a descrição da foto anexada
                f["legenda"] = pdf.sem_o_pin(user.id, f["legenda"])
        if texto:
            seguro = await local.do_link(telefone, seguro)   # o link do Google Maps vira a localização, lida pelo sistema
        if texto and not evento.get("botao") and wiki.disponivel(user) and (
                sel := await wiki.chegou_links(db, user, telefone, seguro)) is not None:
            await _do_ensino(db, telefone, user, sel, seguro, inicio, enviada, fim)   # o link vai à página aberta
            return
        if not texto and wiki.e_arquivo(evento) and wiki.disponivel(user):
            # ZIP, RAR, EXE, Word… (10/12/2026): nunca "não abro esse tipo" — entra na página aberta, vai junto com o
            # ensino que espera o meuPlano ou fica guardado com a pergunta de que é o wiki (`assistente_wiki`)
            if (sel := await wiki.chegou_arquivo(db, user, telefone, evento)) is not None:
                await _do_ensino(db, telefone, user, sel, f"[📎 {(evento.get('midia') or {}).get('nome')}]", inicio,
                                 enviada, fim, nota)
                return
            if str((evento.get("midia") or {}).get("legenda") or "").strip():
                texto = seguro = pergunta = wiki.mensagem(evento)   # a IA lê só que chegou (e a legenda)
        if not texto:
            nome = (evento.get("midia") or {}).get("nome")
            aviso = (f"Recebi o arquivo «{nome}», mas pelo WhatsApp eu ainda não abro esse tipo de arquivo (de PDF, eu "
                     "assino com o seu certificado). Se era um pedido, escreva ou mande em áudio." if nome else
                     "Por enquanto eu entendo texto, áudio, foto e vídeo. Outro tipo de arquivo ainda não.")
            await _texto(telefone, aviso + nota)
            _registrar(db, telefone, user, "sem_texto", pergunta=f"[{evento.get('tipo') or 'mídia'}]", resposta=aviso,
                       em=enviada)
            return
        try:                                               # a janela abriu: os avisos das automações que esperaram a
            from app.services import automacoes            # pessoa falar saem ANTES da resposta, e entram na conversa
            await automacoes.entregar_adiadas(db, user)
        except Exception:                                  # noqa: BLE001 — nunca cala o turno
            log.warning("assistente: não entregou os avisos que esperavam", exc_info=True)
            db.rollback()
        try:                                               # idem, a Central de notificações (o canal WhatsApp)
            from app.services.central import motor as central
            await central.entregar_adiadas(db, user)
        except Exception:                                  # noqa: BLE001 — nunca cala o turno
            log.warning("assistente: não entregou os avisos da Central que esperavam", exc_info=True)
            db.rollback()
        tarefa = asyncio.create_task(_digitando_enquanto(evento.get("wamid"), fim))
        conv = db.scalar(select(ConversaWhatsapp).where(ConversaWhatsapp.telefone == user.telefone))
        if conv is None:
            conv = ConversaWhatsapp(telefone=user.telefone, gs_user_id=user.id, mensagens="[]")
            db.add(conv)
        elif conv.gs_user_id != user.id:
            # O número mudou de conta (ex.: saiu do admin e foi para o gerente): a conversa
            # é da CONTA, e o histórico da outra não pode entrar no contexto desta.
            conv.mensagens = "[]"
            conv.gs_user_id = user.id
        if texto.lower() in LIMPAR:
            conv.mensagens = "[]"
            db.commit()
            fim.set()
            await _texto(telefone, "🧹 Conversa zerada. Pode mandar um pedido novo." + nota)
            _registrar(db, telefone, user, "zerou", pergunta=texto, inicio=inicio, em=enviada)
            return
        historico, revelados, digitados = _ler_conversa(conv)
        conhecidos = valores = [*revelados, *digitados]
        entrada = {"role": "user", "content": seguro}      # o que vai ao log (a senha já trocada)
        _sem_fotos_de_antes(historico, entrada)
        historico.append(entrada)
        # A SENHA DE ATUAÇÃO é conferida aqui, antes de qualquer modelo: a IA nunca a vê nem
        # confirma nada. Tratada como senha, a mensagem sai do histórico, do log e do gateway;
        # o desfecho entra no histórico, para a conversa seguinte saber o que foi feito.
        executada = helper.PENDENTES.get(user.id)         # a ação que esta mensagem pode confirmar
        texto_da_ia, bloco_sim, erro_do_resto, livre, a_conferir = "", None, None, "", False
        resposta = await helper.confirmar_por_mensagem(db, user, telefone, texto, analise, esperava,
                                                       chegou=evento.get("_chegou"), mandada_em=enviada,
                                                       tentativa=tentativa)
        if resposta == helper.CANCELADO and desarmada is not None and desarmada.feitos:
            # O passo cancelado não desfaz os de antes: "Nada foi feito" escondia a OS que o passo
            # anterior criou (avaliação 15).
            resposta = f"{helper.CANCELADO_PASSO} {_o_que_ficou(desarmada)}"
        falhou = resposta is not None and resposta.startswith(("❌", "⚠️"))
        if falhou and executada is not None and executada.conversa is not None:
            # O resto do pedido não some calado (avaliação 12: "crie a OS e conclua a 1638" — a
            # criação falhou e a conclusão nem foi lembrada), dito com as palavras da pessoa.
            resposta += "\n\n" + _o_que_ficou(executada)
        if resposta is not None and (analise.pura or helper.digitos_da_senha(texto) is not None):
            historico[-1]["content"] = helper.OCULTA
        elif resposta is None:
            juntavel = (cadastro_dados is None and avaliacao_dados is None and not esperava
                        and not analise.escondeu_senha and user.id not in helper.PENDENTES)

            async def juntar(*, ferramentas=None, mais_revelados=(), mais_digitados=()) -> None:
                """Esta mensagem fica no histórico, sem resposta: a seguinte responde as duas."""
                if aviso_pin:                             # o aviso da assinatura cancelada vai na resposta das duas
                    pdf.lembrar_cancelada(user.id)
                _gravar_conversa(conv, historico, [*revelados, *mais_revelados], [*digitados, *mais_digitados])
                conv.gs_user_id = user.id
                _guardar(db)
                fim.set()
                await tarefa
                _registrar(db, telefone, user, "respondeu", pergunta=entrada["content"], resposta=JUNTADA,
                           ferramentas=[*(ferramentas or []), "junto"], inicio=inicio, em=enviada,
                           valores=valores, credencial=_e_de_credencial(seguro))

            if juntavel:
                db.commit()                               # solta a conexão durante a espera
                # a foto sem legenda espera mais: o pedido costuma vir num texto logo depois
                sem_legenda = evento.get("tipo") == "contacts" or local.so_link(texto) or (
                    fotos.e_foto(evento) and not any(f["legenda"] for f in fotos.recebidas(telefone))) or (
                    pdf.e_pdf(evento) and pdf.sem_legenda(evento))
                if await _esperar_a_seguinte(evento, ESPERA_FOTO_S if sem_legenda else ESPERA_TEXTO_S):
                    return await juntar()
            n = _do_pedido(historico)
            ctx = ger.Contexto(db=db, user=user, telefone=telefone, historico=_para_fora(historico[:-n], revelados),
                               pedido="\n".join(str(m.get("content") or "") for m in historico[-n:]),
                               mensagem_id=evento.get("id"))
            await ger.preparar(ctx)
            if cadastro_dados is not None:
                resposta = await cad.pelo_formulario(ctx, cadastro_dados)
            elif avaliacao_dados is not None:
                resposta = await local.pelo_formulario(ctx, avaliacao_dados)
            elif not get_settings().deepseek_api_key:
                resposta = "O bot está desligado neste ambiente (falta a chave da IA)."
            else:
                livre = resposta = await responder(
                    ctx, [*_para_fora(historico[:-1], revelados), historico[-1]],
                    CANCELADA_PARA_A_IA.format(resumo=desarmada.resumo) if desarmada is not None else "")
                livre = resposta = sem_fonte_da_ia(resposta)
                if fonte := linha_da_fonte(ctx, resposta):   # de onde veio e de quando é: texto do sistema
                    resposta += "\n\n" + fonte
                if juntavel and ctx.proposta is not None and not ctx.enviados and _vem_mais(evento):
                    # A pessoa escreveu enquanto a ação era montada: o resumo pode não ser o que ela pediu, e a
                    # mensagem dela derrubaria o resumo logo que ele saísse. Nada sai; a seguinte responde tudo.
                    if helper.PENDENTES.get(user.id) is ctx.proposta:
                        del helper.PENDENTES[user.id]
                    return await juntar(ferramentas=ctx.ferramentas, mais_revelados=ctx.segredos,
                                        mais_digitados=ctx.digitados)
            resposta += nota
            if analise.escondeu_senha:
                resposta += ("\n\n(Escondi a sua senha de atuação desta mensagem: ela é só para equipamento, e "
                             "ação do meuPlano se confirma com Sim. Nada foi executado.)"
                             if desarmada is not None and desarmada.confirmacao == "sim" else
                             "\n\n(Escondi a sua senha de atuação desta mensagem: ela só vale sozinha, numa "
                             "mensagem só dela. Nada foi executado.)")
            if ctx.rodape:                                  # os links do mapa: texto do sistema, não da IA
                resposta += "\n\n" + "\n\n".join(ctx.rodape)
            if ctx.proposta is not None:
                # O que a pessoa confirma é texto do SISTEMA, não da IA — e a ação do meuPlano vai
                # com os botões Sim / Não, numa mensagem só dela.
                bloco = helper.bloco_da_proposta(ctx.proposta)
                if ctx.proposta.confirmacao == "sim":
                    texto_da_ia, bloco_sim = resposta, bloco
                resposta += "\n\n" + bloco
        historico.append({"role": "assistant", "content": resposta})
        if ctx is not None:
            revelados, digitados = [*revelados, *ctx.segredos], [*digitados, *ctx.digitados]
        valores = list(dict.fromkeys([*revelados, *digitados]))
        # O texto LIVRE do turno que passou pelo meuPlano (a resposta dele, que a IA repassa: wiki, OS, relato, cofre) ou
        # que trata de acesso fica fora do log e da cópia do gateway, sem depender de palavra (avaliação 28: "Como
        # acesso o SmartLogger de Pereiras?" e "Qual o código do portão?" deixavam a senha em claro); os blocos do
        # sistema ficam. A mensagem da pessoa, se trata de acesso, passa pela máscara do assunto (avaliação 27).
        assunto = (ctx is not None and ctx.credencial) or _e_de_credencial(seguro) or _e_de_credencial(livre)
        # A caixa pessoal (01/12/2026) também: o que a IA repassa de lá é só da pessoa.
        omitir = bool(livre) and (assunto or (ctx is not None and bool({"manutencao", "minha_caixa", "liberar_conversa"} & set(ctx.ferramentas))))
        resposta_log = RESPOSTA_OMITIDA + resposta[len(livre):] if omitir else resposta
        _gravar_conversa(conv, historico, revelados, digitados)
        conv.gs_user_id = user.id
        _guardar(db)
        fim.set()
        await tarefa
        if bloco_sim is not None:
            saiu = (await _texto(telefone, para_whatsapp(texto_da_ia), valores, omitir=omitir)
                    if texto_da_ia.strip() else True)
            saiu = await _botoes(telefone, bloco_sim, ctx.proposta.codigo, valores) and saiu
            if ctx.escolha is not None and not await formulario.mandar(telefone, ctx.escolha):
                await _texto(telefone, formulario.em_texto(ctx.escolha), valores)   # a lista para TROCAR a escolha
            if ctx.avaliacao is not None and not await formulario.mandar_avaliacao(telefone, ctx.avaliacao):
                await _texto(telefone, local.SEM_FORMULARIO, valores)
        elif ctx is not None and ctx.fluxo:
            # a classificação de paradas que a IA começou: o resumo sai com os botões; o resto (o aviso da ação
            # cancelada, os do sistema) vai ao pé dele
            saiu = await par.enviar(telefone, ctx.fluxo, resposta[len(livre):].strip(),
                                    guardar=lambda t: _guardado(t, valores))
        else:
            saiu = await _texto(telefone, para_whatsapp(resposta), valores, como=resposta_log if omitir else None)
            if ctx is not None and ctx.escolha is not None and ctx.proposta is None \
                    and not await formulario.mandar(telefone, ctx.escolha):
                await _texto(telefone, formulario.em_texto(ctx.escolha), valores)
            if ctx is not None and ctx.cadastro is not None and ctx.proposta is None \
                    and not await formulario.mandar_cadastro(telefone, ctx.cadastro):
                await _texto(telefone, cad.FORMULARIO_FALHOU, valores)
            if ctx is not None and ctx.avaliacao is not None and ctx.proposta is None \
                    and not await formulario.mandar_avaliacao(telefone, ctx.avaliacao):
                # o formulário não abriu: o Sim de reserva salva o que ela disse (ou ela diz, se não disse)
                if local.reserva(ctx, ctx.avaliacao) is not None and ctx.proposta is not None:
                    saiu = await _botoes(telefone, f"{local.SEM_FORMULARIO_COM_SIM}\n\n"
                                         f"{helper.bloco_da_proposta(ctx.proposta)}", ctx.proposta.codigo, valores) and saiu
                else:
                    await _texto(telefone, local.SEM_FORMULARIO, valores)
        respondeu = True
        _resumo_saiu(db, user, saiu)
        if (executada is not None and executada.conversa is not None and resposta.startswith("✅")
                and helper.PENDENTES.get(user.id) is not executada):
            # O próximo passo do MESMO pedido ("crie a OS e conclua a 1638"): lá é uma proposta por vez,
            # e leva de 20 a 65 s — o "digitando…" volta logo depois do ✅ (avaliação 13).
            fim_seguinte, avisou = asyncio.Event(), False
            if evento.get("wamid"):
                try:
                    await whatsapp.digitando(evento["wamid"])  # já: o ✅ saiu e vem mais
                    avisou = True
                except Exception:                          # noqa: BLE001 — o aviso não segura o passo
                    log.warning("assistente: sem o digitando do próximo passo", exc_info=True)
            digitando = asyncio.create_task(_digitando_enquanto(evento.get("wamid"), fim_seguinte, avisou))
            mais_revelados, mais_digitados, resto = [], [], {}
            try:
                seguinte = await _seguir_no_meuplano(db, user, telefone, executada, resposta,
                                                     mais_revelados, mais_digitados, resto)
            finally:
                fim_seguinte.set()
                await digitando
            no_log = resto.get("log", seguinte)            # o texto da IA e o do meuPlano ficam fora do log
            if resto.get("estado") == "erro":
                erro_do_resto = no_log
            a_conferir = resto.get("estado") == "a_conferir"
            if seguinte:
                # as senhas que o PRÓXIMO PASSO revelou também somem (avaliação 27: ficavam no log e no gateway)
                revelados, digitados = [*revelados, *mais_revelados], [*digitados, *mais_digitados]
                valores = list(dict.fromkeys([*revelados, *digitados]))
                historico.append({"role": "assistant", "content": seguinte})
                _gravar_conversa(conv, historico, revelados, digitados)
                _guardar(db)
                proxima = helper.PENDENTES.get(user.id)
                if proxima is not None and proxima.mostrada_em is None and proxima.confirmacao == "sim":
                    _resumo_saiu(db, user, await _botoes(telefone, seguinte, proxima.codigo, valores))  # com botões
                else:
                    _resumo_saiu(db, user, await _texto(telefone, para_whatsapp(seguinte), valores, como=no_log))
                resposta += "\n\n" + seguinte
                resposta_log += "\n\n" + no_log
        # A ação confirmada que FALHOU — ou o resto do pedido que não veio — aparece como erro no
        # log (aparecia verde, "Respondeu").
        erro = resposta.split("\n")[0] if falhou else erro_do_resto
        publicos = publicos_do_turno(resposta)              # "1638 pode fechar" e o resumo "Fechar a OS 1638"
        _registrar(db, telefone, user, "erro" if erro else ("a_conferir" if a_conferir else "respondeu"),
                   pergunta=entrada["content"], resposta=resposta_log,
                   ferramentas=ctx.ferramentas if ctx else
                   ["senha_de_atuacao" if tentativa else "confirmacao"],
                   inicio=inicio, em=enviada, erro=erro, valores=valores, credencial=assunto, publicos=publicos)
        # a mensagem da pessoa, no gateway, também sem a senha de equipamento (a de atuação já saiu antes)
        guardada = _sem_segredos(seguro, valores, assunto, publicos) if guardada_cedo is not None else None
        if guardada is not None and guardada != guardada_cedo:
            await _ocultar_no_gateway(evento.get("id"), guardada)
        if novos := [v for v in valores if v not in conhecidos]:
            await _apagar_os_valores_de_antes(db, user, telefone, novos)
    except Exception as exc:                               # noqa: BLE001
        log.exception("assistente: turno falhou (%s)", evento.get("wamid"))
        db.rollback()
        fim.set()
        if user is not None:
            _resumo_saiu(db, user, False)                  # o resumo não chegou: nada fica esperando
        _registrar(db, telefone, user, "erro", pergunta=pergunta,
                   ferramentas=ctx.ferramentas if ctx else None, inicio=inicio, em=enviada,
                   erro=f"{type(exc).__name__}: {exc}", credencial=True,
                   valores=[*valores, *(ctx.segredos + ctx.digitados if ctx is not None else [])])
        try:
            # A ação confirmada JÁ rodou (ou estourou no meio): o resultado dela chega à pessoa, e
            # nunca "Tente de novo" — repetir criaria a OS em dobro (avaliação 15).
            if executada is None or executada.desfecho is None:
                await _texto(telefone, "Tive um problema para responder agora. Tente de novo em instantes.")
            elif not respondeu:
                await _texto(telefone, para_whatsapp(executada.desfecho))
            elif executada.conversa is not None and executada.desfecho.startswith("✅"):
                # O ✅ saiu e o turno quebrou antes de saber se o pedido tinha mais passos: silêncio
                # deixava a pessoa esperando o resto.
                feito = "; ".join([*executada.feitos, executada.resumo])
                await _texto(telefone, para_whatsapp(
                    f"⚠️ Não consegui conferir se o seu pedido tinha mais passos. Já foi feito: {feito}. "
                    "Se faltava algo, peça de novo."))
        except Exception:                                  # noqa: BLE001
            pass
    finally:
        fim.set()
        db.close()
        if user is not None:
            _soltar_a_fila(user.id)                        # a fila: o que esperava a vez entra atrás deste turno
