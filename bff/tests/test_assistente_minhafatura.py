"""O minhaFatura (locação de usina com desconto na conta) no bot do WhatsApp (13/12/2026; plano em `docs/plano-bot.md`
do repositório `gestaosolar/minhafatura`).

A parte `bot_minhafatura` não pede token: a porta de lá recebe QUEM pergunta (a conta do GS, ou o telefone de quem não
tem conta aqui) e decide o que a pessoa vê. A porta entra simulada por `respx`, com o cliente real por cima: sem rede.
"""
import json

import httpx
import pytest
import respx
from fastapi import HTTPException

from app.core.config import get_settings
from app.models.conversa_whatsapp import ConversaWhatsapp, RegistroBot
from app.models.empresa import Empresa
from app.models.user import Perfil, User, VinculoProduto
from app.services import assistente, cadastro
from app.services import assistente_geracao as ger
from app.services import assistente_minhafatura as mf

B = "https://fatura.test"
BOT = f"{B}/api/interno/bot"
#: a descrição de `faturas` começa, lá, pela regra de vocabulário (é locação de usina): vai ao modelo como vem
REGRA_DE_LA = ("IMPORTANTE: por lei não se vende energia. O cliente ALUGA a usina (locação) e a geração dela vira crédito "
               "na conta dele: nunca diga que ele compra ou paga energia. Faturas e cálculos por conta de energia e mês.")
CATALOGO = [
    {"consulta": "faturas", "descricao": REGRA_DE_LA,
     "parametros": {"cliente": "nome do cliente", "mes": "um mês, AAAA-MM"}},
    {"consulta": "conta_de_energia", "descricao": "A conta da concessionária de UMA conta de energia num mês.",
     "parametros": {"cliente": "nome do cliente", "mes": "um mês, AAAA-MM"}},
    {"consulta": "link_da_fatura", "descricao": "O link da fatura da locação da usina do cliente num mês e o PIX.",
     "parametros": {"cliente": "nome do cliente", "mes": "um mês, AAAA-MM"}},
]
DE_FORA = "+5517997710001"


@pytest.fixture(autouse=True)
def _porta_configurada(monkeypatch):
    monkeypatch.setattr(get_settings(), "minhafatura_web_url", B)
    monkeypatch.setattr(get_settings(), "minhafatura_chave_interna", "chave-mf")


@pytest.fixture
def porta():
    """A porta do bot no minhaFatura, simulada: o catálogo responde; cada teste diz o resto."""
    with respx.mock(assert_all_called=False) as r:
        r.get(f"{BOT}/catalogo").respond(200, json=CATALOGO)
        yield r


@pytest.fixture
def enviados(monkeypatch):
    saidas = []

    async def enviar(**k):
        saidas.append(k)
        return {"ok": True}

    async def nada(*a, **k):
        return None

    monkeypatch.setattr(assistente.whatsapp, "enviar_conteudo", enviar)
    monkeypatch.setattr(assistente.whatsapp, "digitando", nada)
    return saidas


def _empresa(db):
    emp = db.query(Empresa).filter_by(nome="Locadora Sol").one_or_none() or Empresa(nome="Locadora Sol")
    db.add(emp)
    db.commit()
    return emp


def _conta(db, apelido="gerente.mf", perfil=Perfil.GESTOR_EMPRESA, telefone="+5517997370001", **campos):
    u = User(apelido=apelido, nome=apelido.title(), perfil=perfil, telefone=telefone, empresa_id=_empresa(db).id, **campos)
    db.add(u)
    db.commit()
    return u


def _ctx(db, **campos):
    u = _conta(db, **({"minhafatura_liberado": True, "bot_minhafatura": True} | campos))
    return ger.Contexto(db=db, user=u, telefone=u.telefone)


def _corpo(rota, i=-1) -> dict:
    return json.loads(rota.calls[i].request.content)


# ── A · a chave por pessoa ──────────────────────────────────────────────────
def test_a_parte_nasce_desligada_e_pede_o_celular_e_o_acesso(db):
    conta = _conta(db)
    assert conta.bot_minhafatura is False and not conta.bot_liberado
    with pytest.raises(HTTPException) as e:                # sem o acesso ao minhaFatura, não há o que consultar
        cadastro.liberar_bot(conta, "bot_minhafatura", True)
    assert "Libere o minhaFatura" in e.value.detail
    cadastro.liberar_minhafatura(conta, True)
    cadastro.liberar_bot(conta, "bot_minhafatura", True)   # nenhum token: a porta de lá recebe quem pergunta
    assert conta.bot_ativo == {"bot_minhafatura"} and conta.bot_liberado
    assert set(mf.FERRAMENTAS) <= set(assistente.permitidas(conta))
    cadastro.liberar_minhafatura(conta, False)             # tirar o acesso tira a parte junto
    assert not conta.bot_minhafatura and "minhafatura" not in assistente.permitidas(conta)

    sem_celular = _conta(db, "sem.celular", telefone=None, minhafatura_liberado=True)
    with pytest.raises(HTTPException) as e:
        cadastro.liberar_bot(sem_celular, "bot_minhafatura", True)
    assert "celular" in e.value.detail


async def test_o_gerente_liga_e_desliga_pela_tela_e_apagar_o_celular_desliga(db):
    from app.api.v1 import empresa as rotas

    gerente = _conta(db)
    operador = _conta(db, "operador.mf", Perfil.TECNICO, "+5517997370002")
    with pytest.raises(HTTPException):                     # a chave sozinha, sem o acesso: recusada
        await rotas.editar_conta_da_empresa(operador.id, rotas.ContaPatch(bot_minhafatura=True), db, gerente)
    out = await rotas.editar_conta_da_empresa(             # os dois juntos num pedido só: o acesso entra antes
        operador.id, rotas.ContaPatch(minhafatura_liberado=True, bot_minhafatura=True), db, gerente)
    assert out.minhafatura_liberado and out.bot_minhafatura and db.get(User, operador.id).bot_minhafatura
    assert {u.apelido: u.bot_minhafatura for u in await rotas.usuarios_detalhados(db, gerente)} == {
        "gerente.mf": False, "operador.mf": True}
    out = await rotas.editar_conta_da_empresa(operador.id, rotas.ContaPatch(minhafatura_liberado=False), db, gerente)
    assert not out.minhafatura_liberado and not out.bot_minhafatura

    conta = _conta(db, "outra.mf", telefone="+5517997370003", minhafatura_liberado=True, bot_minhafatura=True)
    await cadastro.gravar(db, conta, conta.empresa_id, telefone="")
    assert not conta.bot_minhafatura and conta.bot_ativo == set()


def test_quem_ja_usa_o_bot_nao_ganha_nada(db):
    """Tudo novo fica atrás da chave nova: quem tem as outras partes segue com as mesmas ferramentas e o mesmo prompt."""
    conta = _conta(db, "tecnico.mw", Perfil.TECNICO, "+5517997370004", bot_meuwatt=True, minhafatura_liberado=True)
    db.add(VinculoProduto(gs_user_id=conta.id, produto="meuwatt", usuario_remoto_id="1", token_cifrado="x"))
    db.commit()
    db.refresh(conta)
    nomes = assistente.permitidas(conta)
    assert nomes and not set(mf.FERRAMENTAS) & set(nomes) and mf.permitidas(conta) == []
    assert mf.prompt(nomes) == ""
    assert "minhaFatura" not in assistente._sistema(ger.Contexto(db=db, user=conta, telefone=conta.telefone))
    # sem a porta configurada neste servidor, nem quem tem a chave recebe as ferramentas
    com = _conta(db, "com.chave", telefone="+5517997370005", minhafatura_liberado=True, bot_minhafatura=True)
    assert "minhafatura" in assistente.permitidas(com)
    get_settings().minhafatura_chave_interna = ""          # (o monkeypatch do fixture devolve no fim)
    assert mf.permitidas(com) == []


# ── B · as ferramentas, com a porta simulada ────────────────────────────────
def test_a_identidade_e_a_do_passe_de_entrada(db, monkeypatch):
    """Os campos que o bot manda são os que o passe do minhaFatura leva: mudou um lado, este teste reprova."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jose import jwt

    from app.services import login_externo

    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(get_settings(), "gs_sso_private_key", chave.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())
    for perfil, portao in ((Perfil.GESTOR_EMPRESA, "empresa"), (Perfil.TECNICO, "tecnico"), (Perfil.CLIENTE, "cliente")):
        u = _conta(db, f"conta.{portao}", perfil, None)
        c = jwt.get_unverified_claims(login_externo.assinar_login(u, login_externo.MINHAFATURA, portao, u.empresa_id, db=db))
        assert mf.identidade(db, u) == {"sub": c["sub"], "apelido": c["apelido"], "nome": c["name"], "portao": c["portao"],
                                        "perfil": c["perfil"], "empresa_id": c["empresa_id"],
                                        "empresa_nome": c["empresa_nome"]}
    assert mf.identidade(db, u)["empresa_nome"] == "Locadora Sol" and mf.identidade(db, u)["sub"] == str(u.id)


async def test_a_consulta_vai_com_a_chave_e_com_quem_pergunta(db, porta, enviados):
    rota = porta.post(f"{BOT}/consulta").respond(200, json={
        "periodo": {"de": "2026-11", "ate": "2026-11"}, "contas": 1, "totais": {"cliente_paga_a_nos": 310.5},
        "linhas": [{"cliente": "Padaria Pão Quente", "mes": "2026-11", "creditos_da_usina_kwh": 412.0,
                    "cliente_paga_a_nos": 310.5}]})
    ctx = _ctx(db)
    r = await assistente._executar(ctx, {"function": {"name": "minhafatura", "arguments": json.dumps(
        {"consulta": "faturas", "argumentos": {"cliente": "padaria", "mes": "2026-11"}})}})
    assert r["consulta"] == "faturas" and r["totais"] == {"cliente_paga_a_nos": 310.5}
    assert r["linhas"][0]["creditos_da_usina_kwh"] == 412.0    # o que vem de lá passa como veio, com o nome de lá
    pedido = rota.calls[0].request
    assert pedido.headers["x-chave-interna"] == "chave-mf"
    assert _corpo(rota) == {"consulta": "faturas", "args": {"cliente": "padaria", "mes": "2026-11"},
                            "quem": {"gs": {"sub": str(ctx.user.id), "apelido": "gerente.mf", "nome": "Gerente.Mf",
                                            "portao": "empresa", "perfil": "gestor_empresa",
                                            "empresa_id": ctx.user.empresa_id, "empresa_nome": "Locadora Sol"}}}
    # a fonte da resposta é o minhaFatura, e nada foi mandado por fora
    assert [f["fonte"] for f in ctx.fontes] == ["minhaFatura"] and enviados == []
    assert assistente.linha_da_fonte(ctx, "R$ 310,50").startswith("_Fonte: minhaFatura, consultado às ")


async def test_as_recusas_viram_frase_em_portugues(db, porta):
    ctx = _ctx(db)
    rota = porta.post(f"{BOT}/consulta")
    pedir = lambda nome="faturas": mf.minhafatura(ctx, {"consulta": nome, "argumentos": {"mes": "11/2026"}})  # noqa: E731
    rota.respond(403, json={"detail": "Seu perfil não vê comissões."})
    assert (await pedir())["erro"] == "O minhaFatura não liberou: Seu perfil não vê comissões."
    rota.respond(403, json={"detail": "O minhaFatura não conhece esta pessoa."})
    assert (await pedir())["erro"] == "O minhaFatura não liberou: O minhaFatura não conhece esta pessoa."
    rota.respond(422, json={"detail": "mes: mês no formato AAAA-MM."})
    r = await pedir()
    assert r["erro"] == "O minhaFatura não entendeu o pedido: mes: mês no formato AAAA-MM."
    assert r["parametros"] == CATALOGO[0]["parametros"]    # a IA conserta o argumento com o formato na mão
    rota.respond(422, json={"detail": [{"loc": ["body", "consulta"], "msg": "String should have at most 40 characters"}]})
    assert (await pedir())["erro"] == "O minhaFatura não entendeu o pedido: um argumento veio fora do formato."
    rota.respond(404, json={"detail": "Consulta desconhecida."})   # o catálogo daqui estava velho
    r = await pedir()
    assert "não tem essa consulta" in r["erro"] and r["consultas"] == CATALOGO
    rota.respond(401, json={"detail": "Chave inválida."})
    assert "chave do Gestão Solar" in (await pedir())["erro"]
    rota.respond(500)
    assert (await pedir())["erro"] == "O minhaFatura respondeu com erro (500). Nada foi lido."
    for falha in (httpx.ConnectError("fora"), httpx.ReadTimeout("lento")):
        rota.mock(side_effect=falha)
        assert (await pedir())["erro"].startswith("O minhaFatura não respondeu agora.")
    # a consulta que não está no catálogo nem vai ao minhaFatura: volta a lista
    antes = rota.call_count
    r = await pedir("inventada")
    assert "não existe" in r["erro"] and r["consultas"] == CATALOGO and rota.call_count == antes
    # e a falha nunca vira fonte
    assert assistente._fonte("minhafatura", {}, r) is None


async def test_a_escolha_vira_pergunta_e_o_aviso_e_repassado(db, porta):
    ctx = _ctx(db)
    rota = porta.post(f"{BOT}/consulta")
    opcoes = [{"cliente": "Padaria Pão Quente", "conta": "70123"}, {"cliente": "Padaria do Zé", "conta": "70999"}]
    rota.respond(200, json={"escolha": opcoes, "pergunta": "De qual destas contas de energia?"})
    r = await mf.minhafatura(ctx, {"consulta": "conta_de_energia", "argumentos": {"cliente": "padaria"}})
    assert r["escolha"] == opcoes and r["pergunta"] == "De qual destas contas de energia?"
    assert "pergunte à pessoa de qual" in r["instrucao"] and "Não escolha por ela" in r["instrucao"]
    rota.respond(200, json={"linhas": [], "aviso": "Nenhuma conta de energia com esse nome ao seu alcance."})
    r = await mf.minhafatura(ctx, {"consulta": "faturas", "argumentos": {"cliente": "xyz"}})
    assert r["aviso"].startswith("Nenhuma conta") and "Repasse o aviso" in r["instrucao"]


async def test_o_pdf_da_conta_vai_como_documento(db, porta, enviados):
    ctx = _ctx(db)
    rota = porta.post(f"{BOT}/consulta")
    conta = {"cliente": "Padaria Pão Quente", "conta": "70123", "mes": "2026-11", "total": 812.4, "linhas": []}
    baixa = porta.get(f"{B}/f/tok123/conta.pdf").respond(200, content=b"%PDF-1.7 conta")
    rota.respond(200, json={**conta, "pdf": f"{B}/f/tok123/conta.pdf"})
    r = await mf.minhafatura(ctx, {"consulta": "conta_de_energia", "argumentos": {"cliente": "padaria"}})
    assert baixa.call_count == 1 and r["pdf_enviado_no_chat"] is True and "pdf" not in r   # a IA não vê o endereço
    assert enviados == [{"telefone": ctx.telefone, "tipo": "document", "arquivo": b"%PDF-1.7 conta",
                         "mime": "application/pdf", "filename": "conta-de-energia-2026-11.pdf",
                         "texto": "📄 Conta de energia de 11/2026 · Padaria Pão Quente"}]
    assert ctx.enviados == ["📄 Conta de energia de 11/2026 · Padaria Pão Quente"] and r["total"] == 812.4
    # só endereço https do próprio minhaFatura é baixado; o que não é PDF não é mandado
    for url in ("https://outro.test/conta.pdf", "http://fatura.test/f/tok123/conta.pdf"):
        rota.respond(200, json={**conta, "pdf": url})
        r = await mf.minhafatura(ctx, {"consulta": "conta_de_energia"})
        assert r["pdf_enviado_no_chat"] is False and "Não consegui baixar" in r["pdf_erro"]
    porta.get(f"{B}/f/tok999/conta.pdf").respond(200, content=b"<html>nao e pdf</html>")
    rota.respond(200, json={**conta, "pdf": f"{B}/f/tok999/conta.pdf"})
    assert (await mf.minhafatura(ctx, {"consulta": "conta_de_energia"}))["pdf_enviado_no_chat"] is False
    assert len(enviados) == 1 and baixa.call_count == 1
    # a conta sem o arquivo guardado: dito, sem mandar nada
    rota.respond(200, json={**conta, "pdf": None})
    assert "não tem o PDF" in (await mf.minhafatura(ctx, {"consulta": "conta_de_energia"}))["pdf"]


async def test_o_link_vai_ao_pe_pelo_sistema_e_o_pix_numa_mensagem_so_dele(db, porta, enviados):
    ctx = _ctx(db)
    link, pix = f"{B}/f/tok123", "00020126580014br.gov.bcb.pix0136chave5204000053039865406310.505802BR6304ABCD"
    porta.post(f"{BOT}/consulta").respond(200, json={
        "cliente": "Padaria Pão Quente", "mes": "2026-11", "link": link, "a_pagar": 310.5, "vence": "2026-12-20",
        "pix_copia_e_cola": pix, "duvidas_com": {"nome": "Camila", "celular": "+5517997717012"}})
    r = await mf.minhafatura(ctx, {"consulta": "link_da_fatura", "argumentos": {"cliente": "padaria"}})
    assert "link" not in r and r["link_enviado_pelo_sistema"] is True and r["a_pagar"] == 310.5
    assert ctx.rodape == [f"🧾 Fatura da locação de 11/2026 · Padaria Pão Quente:\n{link}"]
    assert ctx.segredos == [link]                          # abre a fatura sem login: fora do Log do bot e do gateway
    assert enviados == [{"telefone": ctx.telefone, "tipo": "text", "texto": pix}] and pix not in json.dumps(r)
    assert assistente._sem_segredos(ctx.rodape[0], ctx.segredos).count(link) == 0


async def test_o_catalogo_vem_de_la_e_fica_guardado(db, porta):
    assert "não veio agora" in mf.prompt(["minhafatura"])  # antes de preparar, o prompt diz que a lista não veio
    assert [c["consulta"] for c in await mf.preparar()] == ["faturas", "conta_de_energia", "link_da_fatura"]
    await mf.preparar()
    assert porta.routes[0].call_count == 1                 # a 2ª leitura não foi ao minhaFatura
    texto = mf.prompt(["minhafatura", "conta_de_energia"])
    assert f"`faturas`: {REGRA_DE_LA}" in texto and "mes = um mês, AAAA-MM" in texto   # a descrição de lá, como veio
    assert "`duvida_de_fatura`" in texto and "Não é a `conta_de_energia`" in texto
    assert "Não é a `conta_de_energia`" not in mf.prompt(["minhafatura"])   # quem não a tem não ouve o nome dela
    # sem `consulta`, a ferramenta devolve a lista
    r = await mf.minhafatura(_ctx(db), {})
    assert r["consultas"] == CATALOGO and "Falta a consulta" in r["erro"]


async def test_sem_o_catalogo_a_ferramenta_diz_que_esta_fora(db):
    with respx.mock(assert_all_called=False) as r:
        r.get(f"{BOT}/catalogo").mock(side_effect=httpx.ConnectError("fora"))
        assert await mf.preparar() == []
        out = await mf.minhafatura(_ctx(db), {})
    assert out["erro"].startswith("O minhaFatura não respondeu agora.")


async def test_o_bot_recebe_as_ferramentas_e_o_catalogo_no_prompt(db, porta, monkeypatch):
    vistos = {}

    async def _llm(msgs, ferramentas=None, **k):
        vistos.update(sistema=msgs[0]["content"], ferramentas=[f["function"]["name"] for f in ferramentas])
        return {"content": "Oi."}

    monkeypatch.setattr(assistente, "_llm", _llm)
    ctx = _ctx(db)
    assert await assistente.responder(ctx, [{"role": "user", "content": "oi"}]) == "Oi."
    assert {"minhafatura", "duvida_de_fatura"} <= set(vistos["ferramentas"])
    assert "(minhaFatura)" in vistos["sistema"] and "`conta_de_energia`: A conta da concessionária" in vistos["sistema"]
    assert "as faturas da locação de usina e as contas de energia dos clientes (minhaFatura)" in vistos["sistema"]
    assert mf.VOCABULARIO in vistos["sistema"]


def test_e_locacao_de_usina_nunca_venda_de_energia():
    """Regra do dono (13/12/2026): por lei não se vende energia. A regra vai escrita ao modelo (os dois prompts e a
    descrição da ferramenta), e nenhuma frase fixa do módulo fala em fatura de energia, em pagar, comprar ou vender
    energia, nem em preço por kWh (fora da própria regra, que diz o que NÃO dizer)."""
    import ast
    import re
    from pathlib import Path

    for dito in ("ALUGA a usina", "CRÉDITO na conta de energia", "paga a LOCAÇÃO", "fatura da locação da usina",
                 "créditos da usina", "economia na conta de energia", "NUNCA diga", "preço por kWh"):
        assert dito in mf.VOCABULARIO, dito
    de_fora = mf.sistema_de_fora(mf.DeFora(telefone=DE_FORA, nome="Maria", perfil="cliente", empresa="Locadora Sol"))
    for texto in (mf.prompt(["minhafatura"]), de_fora, mf.FERRAMENTA["function"]["description"]):
        assert mf.VOCABULARIO in texto
    proibido = re.compile(r"(?i)fatura de energia|energia solar|(?:pag|compr|vend)\w* (?:a |de |pela )?energia|por kwh|"
                          r"pre[çc]o d[oa] kwh|tarifa")
    arvore = ast.parse(Path(mf.__file__).read_text(encoding="utf-8"))
    frases = [n.value for n in ast.walk(arvore) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert len(frases) > 40
    for frase in frases:
        sem_a_regra = frase.replace(mf.VOCABULARIO, "")
        if "por lei NÃO se vende energia" in frase or "NUNCA diga" in frase or "por lei não se vende" in frase:
            continue                                       # a regra (e a docstring que a conta) diz o que não dizer
        assert not proibido.search(sem_a_regra), frase[:120]
    # o que chega à pessoa sem passar pela IA fala de locação
    assert "fatura da locação" in mf.SO_TEXTO and "fatura da locação" in mf._contato({"nome": "C", "celular": "+5517997717012"})


# ── E · dúvida não é com o bot ──────────────────────────────────────────────
async def test_a_duvida_recebe_o_contato_e_nao_a_resposta(db, porta):
    ctx = _ctx(db)
    rota = porta.post(f"{BOT}/quem")
    rota.respond(200, json={"conhecido": True, "perfil": "gerente", "nome": "G", "empresa": "Locadora Sol",
                            "duvidas_com": {"nome": "Camila", "celular": "+5517997717012"}})
    r = await mf.duvida_de_fatura(ctx, {"assunto": "o desconto veio menor"})
    assert _corpo(rota)["gs"]["apelido"] == "gerente.mf"
    assert r["contato_enviado_pelo_sistema"] and "é com Camila" in r["instrucao"]
    assert ctx.rodape == ["👤 Para dúvidas sobre a fatura da locação, fale com Camila: (17) 9 9771-7012\n"
                          "https://wa.me/5517997717012"]
    # sem contato cadastrado: nada inventado, só que a equipe retorna
    ctx.rodape.clear()
    rota.respond(200, json={"conhecido": True, "perfil": "gerente", "nome": "G", "empresa": "Locadora Sol",
                            "duvidas_com": None})
    r = await mf.duvida_de_fatura(ctx, {})
    assert r["sem_contato_cadastrado"] and "equipe de Locadora Sol" in r["instrucao"] and "vai retornar" in r["instrucao"]
    assert ctx.rodape == []
    # o minhaFatura fora: o bot não responde a dúvida e diz que não pegou o contato
    rota.mock(side_effect=httpx.ConnectError("fora"))
    r = await mf.duvida_de_fatura(ctx, {})
    assert "não respondeu agora" in r["erro"] and "Não responda a dúvida" in r["erro"] and ctx.rodape == []


# ── D · o número que o GS não conhece ───────────────────────────────────────
def _turno(db, monkeypatch, llm):
    monkeypatch.setattr(assistente, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(assistente, "_llm", llm)
    monkeypatch.setattr(assistente.get_settings(), "deepseek_api_key", "x")


async def test_o_numero_que_so_o_minhafatura_conhece_e_atendido_so_com_as_faturas(db, porta, enviados, monkeypatch):
    quem = porta.post(f"{BOT}/quem").respond(200, json={
        "conhecido": True, "perfil": "cliente", "nome": "Maria da Padaria", "empresa": "Locadora Sol",
        "duvidas_com": {"nome": "Camila", "celular": "+5517997717012"}})
    consulta = porta.post(f"{BOT}/consulta").respond(200, json={
        "periodo": {"de": "2026-11", "ate": "2026-11"}, "contas": 1, "totais": {"cliente_paga_a_nos": 310.5},
        "linhas": [{"cliente": "Maria da Padaria", "mes": "2026-11", "cliente_paga_a_nos": 310.5, "vence": "2026-12-20"}]})
    vistos = []

    async def _llm(msgs, ferramentas=None, **k):
        vistos.append({"sistema": msgs[0]["content"], "ferramentas": [f["function"]["name"] for f in ferramentas]})
        if not [m for m in msgs if m.get("role") == "tool"]:
            return {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "minhafatura", "arguments": '{"consulta": "faturas", "argumentos": {"mes": "2026-11"}}'}}]}
        return {"content": "A fatura de novembro é de *R$ 310,50* e vence em 20/12."}

    _turno(db, monkeypatch, _llm)
    await assistente.atender({"telefone": DE_FORA, "tipo": "text", "texto": "quanto veio minha fatura?", "wamid": "w1", "id": 1})

    assert _corpo(quem) == {"telefone": DE_FORA}
    assert _corpo(consulta) == {"quem": {"telefone": DE_FORA}, "consulta": "faturas", "args": {"mes": "2026-11"}}
    # só as ferramentas do minhaFatura, e um prompt que não fala de usina
    assert vistos[0]["ferramentas"] == ["minhafatura", "duvida_de_fatura"]
    assert "Maria da Padaria, cliente de Locadora Sol" in vistos[0]["sistema"] and "usina_helper" not in vistos[0]["sistema"]
    assert mf.VOCABULARIO in vistos[0]["sistema"]
    textos = [e["texto"] for e in enviados]
    assert len(textos) == 1 and textos[0].startswith("A fatura de novembro é de *R$ 310,50* e vence em 20/12.")
    assert "_Fonte: minhaFatura, consultado às " in textos[0] and assistente.DESCONHECIDO not in textos
    linha = db.query(RegistroBot).one()
    assert (linha.resultado, linha.gs_user_id, linha.ferramentas) == ("respondeu", None, "minhafatura")
    conversa = db.query(ConversaWhatsapp).one()
    assert conversa.telefone == DE_FORA and conversa.gs_user_id is None
    assert [m["role"] for m in assistente._ler_conversa(conversa)[0]] == ["user", "assistant"]

    # a 2ª mensagem não pergunta de novo de quem é o número (guardado por 5 min), e leva a conversa de antes
    await assistente.atender({"telefone": DE_FORA, "tipo": "text", "texto": "e o vencimento?", "wamid": "w2", "id": 2})
    assert quem.call_count == 1 and len(assistente._ler_conversa(db.query(ConversaWhatsapp).one())[0]) == 4
    # áudio de quem não tem conta: o bot não transcreve (não há token do meuPlano) e diz que só entende texto
    await assistente.atender({"telefone": DE_FORA, "tipo": "audio", "texto": "", "wamid": "w3", "id": 3})
    assert enviados[-1]["texto"] == mf.SO_TEXTO


async def test_a_duvida_de_quem_e_de_fora_sai_com_o_contato_ao_pe(db, porta, enviados, monkeypatch):
    porta.post(f"{BOT}/quem").respond(200, json={
        "conhecido": True, "perfil": "cliente", "nome": "Maria", "empresa": "Locadora Sol",
        "duvidas_com": {"nome": "Camila", "celular": "+5517997717012"}})

    async def _llm(msgs, ferramentas=None, **k):
        if not [m for m in msgs if m.get("role") == "tool"]:
            return {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "duvida_de_fatura", "arguments": '{"assunto": "quero mais desconto"}'}}]}
        return {"content": "Esse assunto é com a Camila."}

    _turno(db, monkeypatch, _llm)
    await assistente.atender({"telefone": DE_FORA, "tipo": "text", "texto": "quero mais desconto", "wamid": "w1", "id": 1})
    assert len(enviados) == 1 and enviados[0]["texto"].startswith("Esse assunto é com a Camila.")
    assert "fale com Camila: (17) 9 9771-7012\nhttps://wa.me/5517997717012" in enviados[0]["texto"]


async def test_o_numero_desconhecido_de_verdade_segue_como_sempre(db, porta, enviados, monkeypatch):
    quem = porta.post(f"{BOT}/quem").respond(200, json={"conhecido": False})

    async def _llm(*a, **k):
        raise AssertionError("número desconhecido não vai à IA")

    _turno(db, monkeypatch, _llm)
    for i in (1, 2, 3):
        await assistente.atender({"telefone": "+5511900000000", "tipo": "text", "texto": "oi", "wamid": f"w{i}", "id": i})
    assert [e["texto"] for e in enviados] == [assistente.DESCONHECIDO] * 3
    assert quem.call_count == 1                            # o "não conheço" fica guardado: uma ida só ao minhaFatura
    assert [r.resultado for r in db.query(RegistroBot).all()] == ["sem_conta"] * 3
    assert db.query(ConversaWhatsapp).count() == 0


async def test_o_minhafatura_fora_do_ar_nao_derruba_o_bot(db, porta, enviados, monkeypatch):
    quem = porta.post(f"{BOT}/quem")

    async def _llm(*a, **k):
        raise AssertionError("sem saber quem é, não vai à IA")

    _turno(db, monkeypatch, _llm)
    for i, falha in enumerate((httpx.ConnectError("fora"), httpx.ReadTimeout("lento")), 1):
        mf._QUEM.clear()
        quem.mock(side_effect=falha)
        await assistente.atender({"telefone": "+5511900000000", "tipo": "text", "texto": "oi", "wamid": f"w{i}", "id": i})
    mf._QUEM.clear()
    quem.mock(return_value=httpx.Response(500))
    await assistente.atender({"telefone": "+5511900000000", "tipo": "text", "texto": "oi", "wamid": "w3", "id": 3})
    mf._QUEM.clear()
    quem.mock(return_value=httpx.Response(200, json=["torto"]))   # resposta fora do contrato: como desconhecido
    await assistente.atender({"telefone": "+5511900000000", "tipo": "text", "texto": "oi", "wamid": "w4", "id": 4})
    assert [e["texto"] for e in enviados] == [assistente.DESCONHECIDO] * 4
    # a falha fica guardada por pouco tempo: a mensagem seguinte não espera o minhaFatura de novo
    antes = quem.call_count
    await assistente.atender({"telefone": "+5511900000000", "tipo": "text", "texto": "oi", "wamid": "w5", "id": 5})
    assert quem.call_count == antes and len(enviados) == 5


async def test_sem_a_porta_configurada_o_gs_nem_pergunta(db, enviados, monkeypatch):
    monkeypatch.setattr(get_settings(), "minhafatura_chave_interna", "")
    with respx.mock(assert_all_called=False) as r:
        quem = r.post(f"{BOT}/quem").respond(200, json={"conhecido": True, "perfil": "cliente", "nome": "M", "empresa": "E"})
        _turno(db, monkeypatch, None)
        await assistente.atender({"telefone": DE_FORA, "tipo": "text", "texto": "oi", "wamid": "w1", "id": 1})
    assert quem.call_count == 0 and [e["texto"] for e in enviados] == [assistente.DESCONHECIDO]


async def test_a_conta_do_gs_vem_antes_do_minhafatura(db, porta, enviados, monkeypatch):
    """O número de uma conta do GS segue o caminho de sempre (aqui, sem o bot liberado): o minhaFatura nem é perguntado."""
    quem = porta.post(f"{BOT}/quem").respond(200, json={"conhecido": True, "perfil": "cliente", "nome": "M", "empresa": "E"})
    _conta(db, "sem.bot", Perfil.CLIENTE, DE_FORA)
    _turno(db, monkeypatch, None)
    await assistente.atender({"telefone": DE_FORA, "tipo": "text", "texto": "oi", "wamid": "w1", "id": 1})
    assert quem.call_count == 0 and [e["texto"] for e in enviados] == [assistente.NAO_LIBERADO]


# --------------------------------------------------------------------------- o comprovante de pagamento (15/12/2026)


async def test_o_comprovante_do_cliente_vai_ao_minhafatura_e_a_frase_de_la_volta(db, porta, enviados, monkeypatch):
    """A foto de quem não é da equipe vai à porta de lá; a frase e os botões voltam como vieram, sem passar pela IA."""
    async def _llm(*a, **k):
        raise AssertionError("o comprovante não vai à IA do bot")

    async def baixar(mensagem_id):
        return b"\xff\xd8\xff foto", "image/jpeg"

    _turno(db, monkeypatch, _llm)
    monkeypatch.setattr(assistente.whatsapp, "baixar_midia", baixar)
    mf._ARQUIVOS.clear()
    comp = porta.post(f"{BOT}/comprovante").respond(200, json={
        "atende": True, "texto": "O valor que você pagou foi R$ 1.010,00?", "espera": True,
        "botoes": [{"id": "mf:sim", "titulo": "Sim"}, {"id": "mf:nao", "titulo": "Não"}]})
    resp = porta.post(f"{BOT}/resposta").respond(200, json={"atende": True, "texto": "Obrigado. Alguém da nossa equipe vai entrar em contato."})
    await assistente.atender({"telefone": DE_FORA, "tipo": "image", "texto": "", "wamid": "w1", "id": 11, "midia": {"mime": "image/jpeg"}})
    import json as _json
    mandado = _json.loads(comp.calls.last.request.content)
    assert mandado["telefone"] == DE_FORA and mandado["arquivo_b64"] and "gs" not in mandado
    assert enviados[-1]["tipo"] == "botoes" and enviados[-1]["texto"] == "O valor que você pagou foi R$ 1.010,00?"
    assert [b["id"] for b in enviados[-1]["botoes"]] == ["mf:sim", "mf:nao"]
    await assistente.atender({"telefone": DE_FORA, "tipo": "interactive", "texto": "Sim", "botao": "mf:sim", "wamid": "w2", "id": 12})
    assert _json.loads(resp.calls.last.request.content)["botao"] == "mf:sim"
    assert enviados[-1]["texto"] == "Obrigado. Alguém da nossa equipe vai entrar em contato."
    linhas = db.query(RegistroBot).order_by(RegistroBot.id).all()
    assert [(x.resultado, x.ferramentas) for x in linhas] == [("respondeu", "minhafatura_comprovante")] * 2
    assert linhas[0].pergunta == "[comprovante]"


async def test_o_fecho_da_conversa_depois_do_comprovante_nao_ganha_resposta(db, porta, enviados, monkeypatch):
    """«Já salvei o contato», «obrigado»: o minhaFatura manda calar; nada sai, nem a IA é chamada, e o log diz que calou
    (em 20/12/2026 a IA respondeu ao fecho como se o pagamento não tivesse chegado)."""
    async def _llm(*a, **k):
        raise AssertionError("o fecho da conversa não vai à IA do bot")

    _turno(db, monkeypatch, _llm)
    porta.post(f"{BOT}/resposta").respond(200, json={"atende": True, "calar": True})
    await assistente.atender({"telefone": DE_FORA, "tipo": "text", "texto": "Já salvei o contato", "wamid": "w9", "id": 19})
    assert enviados == []
    assert [(x.resultado, x.resposta, x.ferramentas) for x in db.query(RegistroBot).all()] == [("calou", None, "minhafatura_comprovante")]


async def test_o_que_nao_e_comprovante_segue_o_fluxo_de_sempre(db, porta, enviados, monkeypatch):
    """`atende: false` (ou o minhaFatura fora do ar): o texto de quem é de fora vai à IA como antes e a foto recebe o
    aviso de sempre. E a foto de quem é da EQUIPE nem chega à porta de lá."""
    porta.post(f"{BOT}/quem").respond(200, json={"conhecido": True, "perfil": "cliente", "nome": "Maria", "empresa": "Locadora Sol"})
    resp = porta.post(f"{BOT}/resposta").respond(200, json={"atende": False})
    comp = porta.post(f"{BOT}/comprovante").respond(500)

    async def _llm(msgs, ferramentas=None, **k):
        return {"content": "A fatura vence dia 20."}

    async def baixar(mensagem_id):
        return b"\xff\xd8\xff foto", "image/jpeg"

    _turno(db, monkeypatch, _llm)
    monkeypatch.setattr(assistente.whatsapp, "baixar_midia", baixar)
    mf._ARQUIVOS.clear()
    await assistente.atender({"telefone": DE_FORA, "tipo": "text", "texto": "quando vence?", "wamid": "w1", "id": 1})
    assert resp.call_count == 1 and enviados[-1]["texto"].startswith("A fatura vence dia 20.")
    await assistente.atender({"telefone": DE_FORA, "tipo": "image", "texto": "", "wamid": "w2", "id": 2, "midia": {"mime": "image/jpeg"}})
    assert comp.call_count == 1 and enviados[-1]["texto"] == mf.SO_TEXTO
    # no máximo 6 arquivos por hora por número vão à leitura de lá
    for i in range(10):
        await mf.comprovante(db, {"tipo": "image", "id": 100 + i}, DE_FORA, None, "")
    assert comp.call_count == mf.COMPROVANTES_POR_HORA
    # da equipe: nada vai à porta do comprovante
    from app.models.user import Perfil
    equipe = type("U", (), {"perfil": Perfil.GESTOR_EMPRESA})()
    assert await mf.comprovante(db, {"tipo": "image", "id": 5}, "+5511911112222", equipe, "") is None and comp.call_count == mf.COMPROVANTES_POR_HORA
