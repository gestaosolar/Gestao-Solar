"""As faturas da locação de usina e as contas de energia pelo bot: o minhaFatura, da família Gestão Solar (13/12/2026;
plano em `docs/plano-bot.md` do repositório `gestaosolar/minhafatura`).

⛔ Vocabulário (regra do dono, 13/12/2026): por lei NÃO se vende energia, é LOCAÇÃO DE USINA. O cliente ALUGA a usina,
a geração dela vira CRÉDITO na conta de energia dele e ele paga a LOCAÇÃO (o aluguel). Todo texto daqui que chega ao
cliente ou à equipe (prompt, descrição de ferramenta, frase fixa) fala assim, e a regra vai escrita ao modelo
(`VOCABULARIO`); um teste varre as frases do módulo.

- Quem: a parte `bot_minhafatura` (oem-gs → Bot do WhatsApp; nasce desligada, só com o minhaFatura liberado) e quem NÃO
  tem conta no GS mas o minhaFatura reconhece pelo número do WhatsApp (cliente ou vendedor de lá: `DeFora`).
- Identidade: sem token. A porta de lá (`clients/minhafatura.py`, chave interna) recebe QUEM pergunta — a conta do GS,
  com os mesmos dados do passe de entrada, ou o telefone — e decide o que a pessoa vê. Aqui só se repassa.
- Só leitura. As consultas vêm do catálogo de lá (guardado por 10 min), não de uma lista fixa daqui.
- O PDF da conta vai como documento; o link da fatura vai ao pé da resposta, pelo sistema, e entra em `ctx.segredos`
  (abre a fatura sem login: quem lê o Log do bot não a abre); o PIX copia e cola vai numa mensagem só dele.
- Dúvida, reclamação, negociação e pedido de desconto não são com o bot: o sistema manda o contato cadastrado lá.
"""

import base64
import logging
import re
from dataclasses import dataclass
from time import monotonic

import httpx
from fastapi import HTTPException

from app.clients import minhafatura as porta
from app.clients import whatsapp
from app.core.datas import agora, hoje
from app.services.integracoes import detalhe_do_upstream

log = logging.getLogger("gs.assistente.minhafatura")

PARTE = "bot_minhafatura"
#: O catálogo de lá, por 10 min: {em, lista}. Falhou: vale o de antes (é só o cardápio das consultas) e a próxima
#: tentativa fica para daqui a 1 min, para o minhaFatura fora do ar não segurar cada mensagem.
CACHE_S = 600
_CATALOGO: dict = {}
#: "De quem é este número?", por número: (até quando vale, a pessoa ou None). O não e a falha também ficam, para um
#: desconhecido não custar uma ida ao minhaFatura a cada mensagem.
QUEM_S = 300          # conhecido: curto, porque a chave "pode perguntar ao bot" de lá desliga a pessoa
NAO_S = 600           # o minhaFatura não conhece o número
FALHA_S = 60          # o minhaFatura não respondeu: segue como sempre, e tenta de novo daqui a 1 min
_QUEM: dict[str, tuple[float, "DeFora | None"]] = {}
#: O que o bot diz a quem só tem o minhaFatura e manda áudio, foto ou arquivo.
SO_TEXTO = ("Por aqui eu só entendo texto. Escreva a sua pergunta sobre a fatura da locação da usina ou a conta de "
            "energia.")
#: A regra de vocabulário, dita ao modelo nos dois prompts e na descrição das ferramentas.
VOCABULARIO = ("VOCABULÁRIO (por lei não se vende energia, é LOCAÇÃO DE USINA): o cliente ALUGA a usina, a geração dela "
               "vira CRÉDITO na conta de energia dele, e ele paga a LOCAÇÃO (o aluguel) da usina. Diga «fatura da "
               "locação da usina», «créditos da usina», «economia na conta de energia». NUNCA diga «fatura de energia solar», "
               "«pagar a energia», «comprar energia» ou «vender energia», nem dê preço por kWh.")


@dataclass
class DeFora:
    """Quem fala com o bot SEM conta no Gestão Solar: o minhaFatura a reconheceu pelo número (cliente ou vendedor de
    lá). Só tem as ferramentas daqui, e cada consulta vai com `{"telefone": …}`."""
    telefone: str
    nome: str
    perfil: str
    empresa: str


def disponivel() -> bool:
    return porta.configurado()


def identidade(db, user) -> dict:
    """A conta do GS como o minhaFatura a recebe: os MESMOS dados do passe de entrada de lá
    (`login_externo.assinar_login`: `sub`, o nome, o apelido, o perfil, o portão e a empresa em que ela opera, com o
    nome). O bot não tem sessão: o portão é o do perfil (`pessoas.escopo_do_perfil`), como na sessão de entrada."""
    from app.models.empresa import Empresa
    from app.services import pessoas

    empresa_id = getattr(user, "empresa_da_sessao", None) or user.empresa_id
    empresa = db.get(Empresa, empresa_id) if empresa_id else None
    return {"sub": str(user.id), "apelido": user.apelido, "nome": user.nome,
            "portao": pessoas.escopo_do_perfil(user.perfil), "perfil": user.perfil.value,
            "empresa_id": empresa_id, "empresa_nome": empresa.nome if empresa is not None else None}


def _pessoa(ctx) -> dict:
    u = ctx.user
    return {"telefone": u.telefone} if isinstance(u, DeFora) else {"gs": identidade(ctx.db, u)}


def _recusa(e: httpx.HTTPError) -> str:
    """A falha da porta em português. A frase do minhaFatura (403 e 422) vai como veio."""
    if isinstance(e, httpx.HTTPStatusError):
        st, frase = e.response.status_code, detalhe_do_upstream(e.response)
        frase = (frase or "").rstrip(". ")
        if st == 401:
            return ("O minhaFatura recusou a chave do Gestão Solar: é configuração do servidor, não da pessoa. Diga "
                    "que as faturas estão fora do ar por aqui e que a equipe da plataforma precisa ver.")
        if st == 403:
            return f"O minhaFatura não liberou: {frase or 'esta pessoa não tem acesso a isso lá'}."
        if st == 404:
            return "O minhaFatura não tem essa consulta: use uma da lista."
        if st == 422:
            return f"O minhaFatura não entendeu o pedido: {frase or 'um argumento veio fora do formato'}."
        return f"O minhaFatura respondeu com erro ({st}). Nada foi lido."
    return "O minhaFatura não respondeu agora. Nada foi lido: diga isso e peça para tentar de novo em instantes."


# --------------------------------------------------------------------------- o catálogo de lá
async def preparar() -> list[dict]:
    """O catálogo das consultas, do minhaFatura (cache curto). Fora do ar: o que já se tinha, ou nada."""
    if _CATALOGO and monotonic() - _CATALOGO["em"] < CACHE_S:
        return _CATALOGO["lista"]
    try:
        lista = [c for c in await porta.catalogo() if isinstance(c, dict) and c.get("consulta")]
    except (httpx.HTTPError, ValueError, TypeError):
        log.warning("minhafatura: o catálogo das consultas não veio", exc_info=True)
        _CATALOGO.update(em=monotonic() - CACHE_S + FALHA_S, lista=_CATALOGO.get("lista") or [])
        return _CATALOGO["lista"]
    _CATALOGO.update(em=monotonic(), lista=lista)
    return lista


def _linhas(catalogo: list[dict]) -> str:
    if not catalogo:
        return ("  (a lista das consultas não veio agora: chame `minhafatura` sem `consulta` para vê-la; se nem assim "
                "vier, diga que as faturas da locação estão fora do ar no momento)")
    return "\n".join(
        f"  · `{c['consulta']}`: {c.get('descricao') or ''} Argumentos (todos opcionais): "
        + ("; ".join(f"{k} = {v}" for k, v in (c.get("parametros") or {}).items()) or "nenhum") + "."
        for c in catalogo)


_REGRAS = f"""  {VOCABULARIO}
  Quem decide o que a pessoa vê é o minhaFatura: a recusa de lá vai como veio. Mês em AAAA-MM, calculado a partir de
  hoje. Veio `escolha`: pergunte de qual conta de energia, com as opções como vieram, e chame de novo com `conta`;
  nunca escolha por ela. Veio `aviso`: repasse. O PDF da conta de energia, o link da fatura da locação e o PIX copia e
  cola são mandados pelo SISTEMA: não escreva link nem código. Valores em reais e créditos em kWh; campo vazio = sem
  dado, nunca zero.
- DÚVIDA, reclamação, negociação, contestação de valor ou pedido de desconto sobre a locação NÃO é com você: chame
  `duvida_de_fatura` e não responda o mérito (o sistema manda o contato de quem atende)."""


def prompt(nomes: list[str]) -> str:
    """O trecho do prompt de quem tem a parte (vazio para os demais: o prompt deles não muda)."""
    if "minhafatura" not in nomes:
        return ""
    outra = ("\n  Não é a `conta_de_energia`: essa só LANÇA no monitoramento o PDF de uma conta que a pessoa mandou "
             "aqui." if "conta_de_energia" in nomes else "")
    return f"""
- LOCAÇÃO DE USINA (minhaFatura: o cliente aluga a usina e a geração dela vira crédito na conta de energia dele): a
  fatura da locação de um cliente, quanto ele paga de locação, o desconto (a economia na conta de energia), receita,
  comissão de vendedor, lucro, os créditos da usina, a conta de energia da concessionária de um mês (com o PDF), o link
  e o PIX da fatura da locação → `minhafatura`, com a `consulta` e os `argumentos` desta lista:
{_linhas(_CATALOGO.get("lista") or [])}
{_REGRAS}{outra}"""


_PAPEL = {"cliente": "cliente", "vendedor": "vendedor(a)", "operador": "da equipe", "gerente": "gerente"}


def sistema_de_fora(pessoa: DeFora) -> str:
    """O prompt de quem não tem conta no GS: só as faturas da locação dela, nada de monitoramento nem manutenção."""
    return f"""Você é o assistente do Gestão Solar no WhatsApp. Hoje é {hoje().isoformat()} e agora são {agora():%H:%M} (America/Sao_Paulo,
o relógio do servidor: é a ÚNICA hora que vale; nunca a deduza das mensagens).
Fala com {pessoa.nome}, {_PAPEL.get(pessoa.perfil, pessoa.perfil)} de {pessoa.empresa} no minhaFatura (locação de usina: a
geração da usina alugada vira crédito na conta de energia), reconhecida pelo número do WhatsApp. Por aqui você SÓ
consulta as faturas da locação da usina e as contas de energia que o minhaFatura libera a ela. Outro assunto
(monitoramento da usina, manutenção, cadastro): diga com gentileza que por este número você só consulta as faturas da
locação.
REGRA 1 (a mais importante): você JAMAIS afirma algo sem consultar. Todo valor, data, vencimento, situação e nome sai
de uma ferramenta chamada NESTA mensagem; a conversa de antes é só contexto. Sem conseguir consultar, diga que não
conferiu. Nunca invente número.
- Fatura da locação, conta de energia, quanto pagar de locação, vencimento, desconto, créditos da usina, link, PIX,
  comissão → `minhafatura`, com a `consulta` e os `argumentos` desta lista:
{_linhas(_CATALOGO.get("lista") or [])}
{_REGRAS}
- Responda curto, em português do Brasil, formato WhatsApp (*negrito*, listas curtas): o número pedido primeiro. Sem
  bastidor de dados, sem menu de opções no fim. Nunca use travessão (—): use vírgula, dois-pontos ou ponto. A linha
  "Fonte:" ao pé da resposta é do sistema: não a escreva."""


# --------------------------------------------------------------------------- o número que o GS não conhece
async def de_fora(telefone: str) -> DeFora | None:
    """O número sem conta no GS é de alguém do minhaFatura? None = não é, o minhaFatura não está ligado aqui ou não
    respondeu: o bot segue como sempre (o aviso de número não cadastrado). Nunca levanta."""
    if not disponivel() or not telefone:
        return None
    guardado = _QUEM.get(telefone)
    if guardado and monotonic() < guardado[0]:
        return guardado[1]
    if len(_QUEM) > 2000:                                  # ponytail: teto bruto; números demais, esquece todos
        _QUEM.clear()
    try:
        r = await porta.quem({"telefone": telefone})
        pessoa = None
        if isinstance(r, dict) and r.get("conhecido") is True:
            pessoa = DeFora(telefone=telefone, nome=str(r.get("nome") or "cliente"),
                            perfil=str(r.get("perfil") or "cliente"),
                            empresa=str(r.get("empresa") or "a locadora da usina"))
        prazo = QUEM_S if pessoa else NAO_S
    except Exception:                                      # noqa: BLE001 — o minhaFatura fora nunca derruba o bot
        log.warning("minhafatura: não respondeu de quem é o número", exc_info=True)
        pessoa, prazo = None, FALHA_S
    _QUEM[telefone] = (monotonic() + prazo, pessoa)
    return pessoa


# --------------------------------------------------------------------------- o comprovante de pagamento

#: No máximo isto de arquivos por número a cada hora vão à leitura de lá (cada um custa uma chamada de IA)
COMPROVANTES_POR_HORA = 6
_ARQUIVOS: dict[str, list[float]] = {}


def _e_cliente(user) -> bool:
    """Só quem NÃO é da equipe: o número sem conta no GS, ou a conta de cliente (a que a ficha do minhaFatura cria). A foto
    do técnico e a conta de energia do gestor seguem os fluxos deles."""
    if user is None:
        return True
    from app.services import pessoas
    return pessoas.escopo_do_perfil(user.perfil) == "cliente"


async def comprovante(db, evento: dict, telefone: str, user, texto: str) -> dict | None:
    """O comprovante de pagamento da locação e a conversa curta sobre ele (qual conta? o valor é esse? «já paguei»): o
    minhaFatura decide e manda a frase pronta (`{texto, botoes?}`) ou `{calar: true}` (não responder nada); aqui só se repassa. None = não é assunto de lá, o
    minhaFatura não está ligado ou não respondeu: o turno segue como sempre. Nunca levanta."""
    if not disponivel() or not telefone or not _e_cliente(user):
        return None
    tipo, mime = evento.get("tipo"), str((evento.get("midia") or {}).get("mime") or "")
    corpo: dict = {"telefone": telefone, **({"gs": identidade(db, user)} if user is not None else {})}
    try:
        if tipo == "image" or (tipo == "document" and (mime.startswith("image/") or mime == "application/pdf")):
            t0 = monotonic()
            vistos = [t for t in _ARQUIVOS.get(telefone, []) if t0 - t < 3600]
            if len(vistos) >= COMPROVANTES_POR_HORA or not evento.get("id"):
                return None
            if len(_ARQUIVOS) > 2000:                      # ponytail: teto bruto, como o `_QUEM`
                _ARQUIVOS.clear()
            _ARQUIVOS[telefone] = [*vistos, t0]
            conteudo, _ = await whatsapp.baixar_midia(int(evento["id"]))
            r = await porta.comprovante({**corpo, "arquivo_b64": base64.b64encode(conteudo).decode()})
        elif tipo in ("text", "button", "interactive") and (texto or evento.get("botao")):
            r = await porta.resposta({**corpo, "texto": (texto or "")[:1000], "botao": evento.get("botao")})
        else:
            return None
    except Exception:                                      # noqa: BLE001 — o minhaFatura fora nunca derruba o bot
        log.warning("minhafatura: não respondeu sobre o comprovante", exc_info=True)
        return None
    # `calar`: o minhaFatura atende ficando em silêncio (o «obrigado» do cliente logo depois do comprovante já agradecido)
    return r if isinstance(r, dict) and r.get("atende") is True and (r.get("texto") or r.get("calar") is True) else None


# --------------------------------------------------------------------------- as ferramentas
FERRAMENTA = {"type": "function", "function": {
    "name": "minhafatura",
    "description": ("A LOCAÇÃO DE USINA (minhaFatura): as faturas da locação, os créditos da usina e as contas de "
                    "energia dos clientes. Roda UMA consulta da lista que está nas suas instruções, com os argumentos "
                    "dela. Só leitura; o minhaFatura decide o que esta pessoa vê. Sem `consulta`, devolve a lista. "
                    + VOCABULARIO),
    "parameters": {"type": "object", "properties": {
        "consulta": {"type": "string", "description": "o nome da consulta, como na lista (ex.: faturas)"},
        "argumentos": {"type": "object", "description": ("os argumentos da consulta (ex.: {\"cliente\": \"padaria\", "
                                                         "\"mes\": \"2026-11\"})")}}}}}


def _mes(valor) -> str:
    """"2026-11" → "11/2026" (o que não tem esse formato vai como veio)."""
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(valor or ""))
    return f"{m.group(2)}/{m.group(1)}" if m else str(valor or "")


def _de_la(url) -> str | None:
    """Só endereço https do próprio minhaFatura (a mesma régua da porta daqui que manda a fatura); senão, None."""
    from app.api.v1.interno_minhafatura import _do_minhafatura

    try:
        return _do_minhafatura(str(url))
    except HTTPException:
        return None


async def _mandar(ctx, **conteudo) -> bool:
    try:
        r = await whatsapp.enviar_conteudo(telefone=ctx.telefone, **conteudo)
    except whatsapp.GatewayIndisponivel:
        log.warning("minhafatura: o gateway não mandou o conteúdo", exc_info=True)
        return False
    return bool(r and r.get("ok"))


async def _pdf(ctx, r: dict) -> None:
    """O PDF da conta de energia: baixado do minhaFatura e mandado como documento. A IA não vê o endereço."""
    from app.api.v1.interno_minhafatura import _baixar

    url = r.pop("pdf")
    if not url:
        r["pdf"] = "esta conta não tem o PDF guardado no minhaFatura"
        return
    url = _de_la(url)
    arquivo = await _baixar(url) if url else None
    if arquivo is None:
        r.update(pdf_enviado_no_chat=False, pdf_erro="Não consegui baixar o PDF da conta no minhaFatura.")
        return
    titulo = " · ".join(x for x in (f"📄 Conta de energia de {_mes(r.get('mes'))}", str(r.get("cliente") or "")) if x)
    ok = await _mandar(ctx, tipo="document", arquivo=arquivo, mime="application/pdf", texto=titulo,
                       filename=f"conta-de-energia-{r.get('mes') or 'mes'}.pdf")
    if ok:
        ctx.enviados.append(titulo)
    r.update(pdf_enviado_no_chat=ok, **({} if ok else {"pdf_erro": "O WhatsApp recusou o arquivo."}))


async def _link_e_pix(ctx, r: dict) -> None:
    """O link da fatura vai ao pé da resposta, pelo sistema (e fora do Log do bot: abre a fatura sem login); o PIX
    copia e cola, numa mensagem só dele, para copiar com um toque. A IA não escreve nenhum dos dois."""
    de = " · ".join(x for x in (f"Fatura da locação de {_mes(r.get('mes'))}", str(r.get("cliente") or "")) if x)
    if "link" in r:
        link = _de_la(r.pop("link") or "")
        if link:
            ctx.segredos.append(link)
            ctx.rodape.append(f"🧾 {de}:\n{link}")
        r["link_enviado_pelo_sistema"] = bool(link)
    pix = r.get("pix_copia_e_cola")
    if pix and await _mandar(ctx, tipo="text", texto=str(pix)):
        ctx.enviados.append(f"PIX copia e cola · {de}")
        r["pix_copia_e_cola"] = "já foi ao chat, numa mensagem só dele (antes desta resposta): não o escreva"


async def minhafatura(ctx, a: dict) -> dict:
    nome = str(a.get("consulta") or "").strip()
    args = a.get("argumentos") if isinstance(a.get("argumentos"), dict) else {}
    quem = _pessoa(ctx)
    ctx.db.commit()                                       # solta a conexão enquanto o minhaFatura responde
    catalogo = await preparar()
    consultas = {c["consulta"]: c for c in catalogo}
    if not nome or (consultas and nome not in consultas):
        if not catalogo:
            return {"erro": _recusa(httpx.ConnectError("sem o catálogo"))}
        falta = "Falta a consulta" if not nome else f"A consulta «{nome}» não existe"
        return {"erro": f"{falta}: escolha uma da lista.", "consultas": catalogo}
    try:
        r = await porta.consulta(quem, nome, args)
    except httpx.HTTPStatusError as e:
        st = e.response.status_code                       # a IA conserta com a lista (404) ou o formato (422) na mão
        extra = ({"consultas": catalogo} if st == 404
                 else {"parametros": consultas.get(nome, {}).get("parametros")} if st == 422 else {})
        return {"erro": _recusa(e), **extra}
    except httpx.HTTPError as e:
        return {"erro": _recusa(e)}
    if not isinstance(r, dict):
        return {"consulta": nome, "resultado": r}
    r = dict(r)
    if r.get("escolha"):
        r["instrucao"] = ("Mais de uma conta de energia serve: pergunte à pessoa de qual, mostrando as opções como "
                          "vieram (cliente e conta), e chame de novo com `conta`. Não escolha por ela.")
        return {"consulta": nome, **r}
    if "pdf" in r:
        await _pdf(ctx, r)
    await _link_e_pix(ctx, r)
    if r.get("aviso"):
        r["instrucao"] = "Repasse o aviso à pessoa, com as palavras dele."
    return {"consulta": nome, **r}


FERRAMENTA_DUVIDA = {"type": "function", "function": {
    "name": "duvida_de_fatura",
    "description": ("DÚVIDA, reclamação, negociação, contestação de valor ou pedido de desconto sobre a locação da "
                    "usina, a fatura dela ou a conta de energia (minhaFatura): o bot NÃO responde o mérito. O SISTEMA "
                    "manda à "
                    "pessoa, ao pé da sua resposta, o contato de quem atende. Não escreva o contato."),
    "parameters": {"type": "object", "properties": {
        "assunto": {"type": "string", "description": "do que é a dúvida, em poucas palavras"}}}}}


def _contato(c: dict) -> str:
    """O contato em texto, com o link que abre a conversa (o gateway ainda não manda cartão de contato)."""
    from app.core.telefone import exibir

    digitos = re.sub(r"\D", "", str(c["celular"]))
    return (f"👤 Para dúvidas sobre a fatura da locação, fale com {c['nome']}: {exibir(str(c['celular']))}\n"
            f"https://wa.me/{digitos}")


async def duvida_de_fatura(ctx, a: dict) -> dict:
    quem = _pessoa(ctx)
    ctx.db.commit()
    try:
        r = await porta.quem(quem, porta.ESPERA_S)
    except httpx.HTTPError as e:
        return {"erro": _recusa(e) + " Não responda a dúvida: diga que ela é com a equipe e que você não conseguiu "
                                     "pegar o contato agora."}
    if not (isinstance(r, dict) and r.get("conhecido")):
        return {"erro": "O minhaFatura não conhece esta pessoa. Não responda a dúvida."}
    c = r.get("duvidas_com") or {}
    if c.get("nome") and re.sub(r"\D", "", str(c.get("celular") or "")):
        ctx.rodape.append(_contato(c))
        return {"contato_enviado_pelo_sistema": True, "atende": c["nome"],
                "instrucao": (f"Não responda a dúvida. Diga numa linha que esse assunto é com {c['nome']} e que o "
                              "contato vai ao pé da resposta. Não escreva o número.")}
    return {"sem_contato_cadastrado": True, "empresa": r.get("empresa"),
            "instrucao": ("Não responda a dúvida nem invente contato. Diga só que esse assunto é com a equipe"
                          + (f" de {r['empresa']}" if r.get("empresa") else "") + " e que ela vai retornar.")}


FERRAMENTAS = {"minhafatura": (minhafatura, FERRAMENTA), "duvida_de_fatura": (duvida_de_fatura, FERRAMENTA_DUVIDA)}


def permitidas(user) -> list[str]:
    """Quem tem a parte ligada (e, por ela, o minhaFatura liberado: `cadastro.liberar_bot`), com a porta configurada."""
    if not (disponivel() and PARTE in user.bot_ativo and getattr(user, "entra_no_minhafatura", False)):
        return []
    return list(FERRAMENTAS)
