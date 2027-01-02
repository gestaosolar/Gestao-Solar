"""A caixa pessoal do WhatsApp (01/12/2026): só a dona lê, em todos os caminhos do BFF.

O gateway entra falso, guardando a caixa por id, como o de verdade (os testes dele provam o lado de lá). Aqui se prova
que o BFF só pede a caixa do id da SESSÃO: o gerente, o admin da plataforma e outra pessoa levam 404, sem a sessão do
passe também, e o aviso do gateway nunca chega ao bot. `test_o_teste_reprova_...` quebra de propósito e confere.
"""
import pytest

from app.clients import whatsapp as gateway
from app.core.security import criar_token_sistema
from app.models.caixa_pessoal import LigacaoDaCaixa
from app.models.integracao import Produto
from app.models.user import VinculoProduto
from tests.test_interno_sistemas import _h, cenario, db, http  # noqa: F401 — as fixtures de lá

SEGREDO = "o cadeado abre com 3262"
PN, WA = "1111", "5516988887777"
#: a chave do contato na caixa (o telefone normalizado): é por ela que a liberação e a ligação se acham
CONTATO = "+5516988887777"
BASE = "/api/v1/interno/caixa"


@pytest.fixture
def caixa(monkeypatch, cenario, db):
    """A caixa do gateway, por id: só a do dono tem mensagem."""
    dono = cenario["dono"]
    for u in (dono, cenario["gerente"], cenario["adm"]):
        db.add(VinculoProduto(gs_user_id=u.id, produto=Produto.MEUPLANO.value, usuario_remoto_id=str(100 + u.id)))
    db.commit()
    guardada = {dono.id: [{"id": 1, "wamid": "w1", "direcao": "entrada", "phone_number_id": PN, "wa_id": WA,
                           "texto": SEGREDO, "tipo": "text"}]}
    class Pedidos(list):
        """Os ids que o BFF pediu ao gateway, e (`liberacoes`) o que ele mandou liberar."""
    pedidos = Pedidos()

    async def conversas(uid):
        pedidos.append(uid)
        return [{"phone_number_id": PN, "wa_id": WA, "ultima": m} for m in guardada.get(uid, [])[-1:]]

    async def mensagens(uid, pn, wa, **k):
        pedidos.append(uid)
        return [m for m in guardada.get(uid, []) if (m["phone_number_id"], m["wa_id"]) == (pn, wa)]

    async def ler(uid, ids):
        pedidos.append(uid)
        dela = {m["id"]: m for m in guardada.get(uid, [])}
        if any(i not in dela for i in ids):
            raise gateway.GatewayIndisponivel("Mensagem não encontrada.", status=404)
        return [dela[i] for i in ids]

    async def enviar(uid, pn, wa, texto):
        pedidos.append(uid)
        if uid not in guardada:
            raise gateway.GatewayIndisponivel("Número não encontrado.", status=404)
        return {"status": "enviada"}

    async def midia(uid, mid):
        pedidos.append(uid)
        raise gateway.GatewayIndisponivel("Mensagem não encontrada.", status=404)

    async def contatos(uid):
        pedidos.append(uid)
        return ([{"phone_number_id": PN, "contato": CONTATO, "nome": "Fornecedor", "liberado": False},
                 {"phone_number_id": PN, "contato": "+5516977770000", "nome": None, "liberado": False}]
                if uid in guardada else [])

    async def liberar(uid, contato, liberado, phone_number_id=None):
        pedidos.append(uid)
        if uid not in guardada:                 # o número não é de quem pede: a mesma resposta de "não existe"
            raise gateway.GatewayIndisponivel("Contato não encontrado.", status=404)
        digitos = "".join(d for d in contato if d.isdigit())
        digitos = digitos if digitos.startswith("55") else "55" + digitos      # o de verdade normaliza (gateway `chave`)
        liberacoes.append((uid, "+" + digitos, liberado))
        return {"phone_number_id": PN, "contato": "+" + digitos, "liberado": liberado, "nome": "Fornecedor",
                "apagadas": 0 if liberado else 1}

    liberacoes = pedidos.liberacoes = []
    monkeypatch.setattr(gateway, "caixa_contatos", contatos)
    monkeypatch.setattr(gateway, "caixa_liberar", liberar)
    monkeypatch.setattr(gateway, "caixa_conversas", conversas)
    monkeypatch.setattr(gateway, "caixa_mensagens", mensagens)
    monkeypatch.setattr(gateway, "caixa_ler", ler)
    monkeypatch.setattr(gateway, "caixa_enviar", enviar)
    monkeypatch.setattr(gateway, "caixa_midia", midia)
    pedidos.guardada = guardada
    return pedidos


def _como(u, quem=None):
    """Cabeçalhos do meuPlano em nome de `u`, com a sessão do passe de `quem` (por padrão a própria)."""
    return {**_h(u, sistema="meuplano"), "X-Sessao-GS": criar_token_sistema((quem or u).id, "meuplano")}


def _caminhos():
    return [("GET", f"{BASE}/conversas", None),
            ("GET", f"{BASE}/conversas/{PN}/{WA}/mensagens", None),
            ("POST", f"{BASE}/publicar", {"mensagem_ids": [1], "assunto_id": "T-9"}),
            ("PUT", f"{BASE}/ligacoes", {"phone_number_id": PN, "wa_id": WA, "assunto_id": "T-9"}),
            ("POST", f"{BASE}/enviar", {"phone_number_id": PN, "wa_id": WA, "texto": "oi"}),
            ("GET", f"{BASE}/midia/1", None)]


def _nada_da_dona(r):
    return r.status_code in (404, 409) or (r.status_code == 200 and SEGREDO not in r.text)


def test_a_dona_le_publica_e_liga(http, cenario, caixa, db):
    dono = cenario["dono"]
    r = http.get(f"{BASE}/conversas", headers=_como(dono))
    assert r.status_code == 200 and SEGREDO in r.text
    r = http.post(f"{BASE}/publicar", headers=_como(dono), json={"mensagem_ids": [1], "assunto_id": "T-9"})
    assert r.status_code == 200 and r.json()[0]["texto"] == SEGREDO
    r = http.put(f"{BASE}/ligacoes", headers=_como(dono), json={"phone_number_id": PN, "wa_id": WA, "assunto_id": "T-9"})
    assert r.status_code == 200 and db.query(LigacaoDaCaixa).one().assunto_id == "T-9"
    assert http.delete(f"{BASE}/ligacoes/{PN}/{WA}", headers=_como(dono)).status_code == 204
    assert db.query(LigacaoDaCaixa).count() == 0


@pytest.mark.parametrize("quem", ["gerente", "adm"])
def test_gerente_e_admin_nao_leem_a_caixa_do_dono_em_nenhum_caminho(http, cenario, caixa, quem):
    dono, outro = cenario["dono"], cenario[quem]
    for metodo, url, corpo in _caminhos():
        # com a sessão DELE e o id dele: lê só a caixa dele (vazia)
        r = http.request(metodo, url, headers=_como(outro), json=corpo)
        assert _nada_da_dona(r), (quem, url, r.status_code, r.text)
        # com o id do dono mas a sessão dele: 404
        r = http.request(metodo, url, headers=_como(dono, quem=outro), json=corpo)
        assert r.status_code == 404, (quem, url, r.status_code)
    assert set(caixa) <= {outro.id}, "o BFF pediu ao gateway a caixa de quem não está na sessão"


def test_sem_a_sessao_do_passe_ninguem_le_nem_a_dona(http, cenario, caixa):
    dono = cenario["dono"]
    for metodo, url, corpo in _caminhos():
        assert http.request(metodo, url, headers=_h(dono, sistema="meuplano"), json=corpo).status_code == 404, url
    assert caixa == []


def test_a_chave_de_outro_sistema_nao_abre(http, cenario, caixa):
    dono = cenario["dono"]
    h = {**_h(dono, sistema="meuguarda"), "X-Sessao-GS": criar_token_sistema(dono.id, "meuguarda")}
    r = http.get(f"{BASE}/conversas", headers=h)
    assert r.status_code == 404 and caixa == []


def test_o_teste_reprova_quando_a_porta_le_o_id_do_cabecalho_sem_a_sessao(http, cenario, caixa, monkeypatch):
    """Quebra de propósito: sem conferir a sessão, o admin leria a caixa do dono, e a asserção pega."""
    from app.api.v1 import interno_caixa
    from app.main import app

    app.dependency_overrides[interno_caixa.dona] = lambda: cenario["dono"]
    try:
        r = http.get(f"{BASE}/conversas", headers=_como(cenario["dono"], quem=cenario["adm"]))
        with pytest.raises(AssertionError):
            assert r.status_code == 404
    finally:
        app.dependency_overrides.pop(interno_caixa.dona, None)


def test_o_aviso_da_caixa_nunca_vai_ao_bot_e_so_a_conversa_ligada_vai_ao_meuplano(http, cenario, caixa, db,
                                                                                    monkeypatch):
    from app.core.config import get_settings
    from app.services import assistente, caixa_pessoal

    dono = cenario["dono"]
    monkeypatch.setattr(get_settings(), "whatsapp_chave_interna", "k")
    chamadas_ao_bot, empurradas = [], []
    monkeypatch.setattr(assistente, "atender", lambda *a, **k: chamadas_ao_bot.append(a))

    async def empurrar(cliente, assunto, uid, mensagem):
        empurradas.append((assunto, uid, mensagem["texto"]))
        return 201

    monkeypatch.setattr(caixa_pessoal, "_empurrar", empurrar)
    monkeypatch.setattr(get_settings(), "meuplano_chave_interna", "chave-mp")
    # a Meta entrega o contato sem o nono dígito; a ligação é pela CHAVE (o telefone normalizado) que o gateway manda
    aviso = {"mensagens": [{"id": 1, "gs_user_id": dono.id, "phone_number_id": PN, "wa_id": "551688887777",
                            "contato": CONTATO}]}
    r = http.post("/api/v1/interno/whatsapp/caixa", json=aviso, headers={"X-Chave-Interna": "k"})
    assert r.json() == {"tratadas": [1]} and empurradas == [] and chamadas_ao_bot == []
    db.add(LigacaoDaCaixa(gs_user_id=dono.id, phone_number_id=PN, wa_id=CONTATO, assunto_id="T-9"))
    db.commit()
    r = http.post("/api/v1/interno/whatsapp/caixa", json=aviso, headers={"X-Chave-Interna": "k"})
    assert r.json() == {"tratadas": [1]} and empurradas == [("T-9", dono.id, SEGREDO)] and chamadas_ao_bot == []
    assert http.post("/api/v1/interno/whatsapp/caixa", json=aviso).status_code == 401


def test_assunto_apagado_no_meuplano_desliga_a_conversa(http, cenario, caixa, db, monkeypatch):
    from app.core.config import get_settings
    from app.services import caixa_pessoal

    dono = cenario["dono"]
    monkeypatch.setattr(get_settings(), "whatsapp_chave_interna", "k")
    monkeypatch.setattr(get_settings(), "meuplano_chave_interna", "chave-mp")

    async def some(cliente, assunto, uid, mensagem):
        return 404

    monkeypatch.setattr(caixa_pessoal, "_empurrar", some)
    db.add(LigacaoDaCaixa(gs_user_id=dono.id, phone_number_id=PN, wa_id=CONTATO, assunto_id="T-9"))
    db.commit()
    aviso = {"mensagens": [{"id": 1, "gs_user_id": dono.id, "phone_number_id": PN, "wa_id": WA, "contato": CONTATO}]}
    assert http.post("/api/v1/interno/whatsapp/caixa", json=aviso, headers={"X-Chave-Interna": "k"}).json() == {
        "tratadas": [1]}
    assert db.query(LigacaoDaCaixa).count() == 0
    assert caixa.liberacoes == [(dono.id, CONTATO, False)], "o assunto sumiu: a liberação do contato cai junto"


# ── a pessoa diz o que o sistema lê: a tela Meu WhatsApp e o bot (02/01/2027) ──────────

ASSUNTOS = [{"id": 12, "numero": 7, "tipo": "Garantia", "titulo": "Inversor 3 sem comunicação", "usina": "UFV Tietê",
             "aberto": True, "rotulo": "Garantia #7 · Inversor 3 sem comunicação (UFV Tietê)"},
            {"id": 13, "numero": 8, "tipo": "Pendência", "titulo": "Cerca caída", "usina": "UFV Pereiras",
             "aberto": True, "rotulo": "Pendência #8 · Cerca caída (UFV Pereiras)"}]


@pytest.fixture
def helpdesk(monkeypatch):
    """Os assuntos que o meuPlano lista com o token de CADA pessoa: só o dono enxerga os dois."""
    from app.services import caixa_pessoal
    vistos = {}

    async def assuntos(db, uid):
        return list(vistos.get(uid, [])), None

    monkeypatch.setattr(caixa_pessoal, "assuntos", assuntos)
    return vistos


def _sessao(u):
    from app.core.security import criar_token, criar_token_empresa
    from app.models.user import Perfil
    token = (criar_token_empresa(u.id, u.empresa_id)[0] if u.perfil == Perfil.GESTOR_EMPRESA else criar_token(u.id)[0])
    return {"Authorization": f"Bearer {token}"}


def test_a_tela_lista_os_contatos_dela_e_libera_para_um_assunto_que_ela_enxerga(http, cenario, caixa, helpdesk, db):
    from app.models.acesso import AcessoGS
    g = cenario["gerente"]
    caixa_do_gerente = {"id": 2, "wamid": "w2", "direcao": "entrada", "phone_number_id": PN, "wa_id": WA,
                        "texto": "do gerente", "tipo": "text"}
    helpdesk[g.id] = ASSUNTOS
    # sem número conectado a lista é vazia (o gateway falso só conhece quem tem caixa)
    assert http.get("/api/tecnico/whatsapp/contatos", headers=_sessao(g)).json() == []
    # a partir daqui o gerente é quem tem a caixa
    _da_a_caixa(caixa, g.id, caixa_do_gerente)
    lista = http.get("/api/tecnico/whatsapp/contatos", headers=_sessao(g)).json()
    assert [(c["nome"], c["numero"], c["assunto_id"]) for c in lista] == [
        ("Fornecedor", "+55 16 98888-7777", None), (None, "+55 16 97777-0000", None)]
    assert [a["rotulo"] for a in http.get("/api/tecnico/whatsapp/assuntos", headers=_sessao(g)).json()["assuntos"]] == [
        a["rotulo"] for a in ASSUNTOS]
    # um assunto que ela NÃO enxerga no meuPlano: recusado, e nada é liberado
    r = http.put("/api/tecnico/whatsapp/contatos", headers=_sessao(g), json={"contato": CONTATO, "assunto_id": "999"})
    assert r.status_code == 409 and caixa.liberacoes == [] and db.query(LigacaoDaCaixa).count() == 0
    r = http.put("/api/tecnico/whatsapp/contatos", headers=_sessao(g), json={"contato": "(16) 98888-7777", "assunto_id": "12"})
    assert r.status_code == 200 and r.json()["assunto_id"] == "12" and r.json()["numero"] == "+55 16 98888-7777"
    assert caixa.liberacoes == [(g.id, CONTATO, True)]
    l = db.query(LigacaoDaCaixa).one()
    assert (l.gs_user_id, l.wa_id, l.assunto_id) == (g.id, CONTATO, "12")
    assert http.get("/api/tecnico/whatsapp/contatos", headers=_sessao(g)).json()[0]["assunto_id"] == "12"
    assert "liberou o contato +55 16 98888-7777 para Garantia #7" in db.query(AcessoGS).order_by(AcessoGS.id.desc()).first().motivo
    # tirar: o gateway apaga o que guardava e a ligação sai
    r = http.put("/api/tecnico/whatsapp/contatos", headers=_sessao(g), json={"contato": CONTATO, "assunto_id": None})
    assert r.status_code == 200 and caixa.liberacoes[-1] == (g.id, CONTATO, False) and db.query(LigacaoDaCaixa).count() == 0
    assert set(caixa) == {g.id}, "a tela pediu ao gateway a caixa de quem não está na sessão"


def _da_a_caixa(caixa, uid, mensagem):
    """Faz o gateway falso conhecer a caixa de mais uma pessoa (a lista `guardada` da fixture é fechada nela)."""
    caixa.guardada[uid] = [mensagem]
    return True


def test_o_numero_sai_como_se_le():
    from app.services.caixa_pessoal import numero_legivel
    assert numero_legivel("+5516988887777") == "+55 16 98888-7777"
    assert numero_legivel("+551121103001") == "+55 11 2110-3001"        # fixo
    assert numero_legivel("14155550100") == "+14155550100"               # de outro país: como veio


def test_sem_sessao_ou_com_a_sessao_de_cliente_a_tela_nao_abre(http, cenario, caixa, helpdesk):
    for caminho in ("/api/tecnico/whatsapp/contatos", "/api/tecnico/whatsapp/assuntos"):
        assert http.get(caminho).status_code in (401, 403)
        assert http.get(caminho, headers=_sessao(cenario["dono"])).status_code in (401, 403)
    assert http.put("/api/tecnico/whatsapp/contatos", json={"contato": CONTATO, "assunto_id": "12"}).status_code in (401, 403)
    assert list(caixa) == []


async def test_o_bot_propoe_liberar_o_contato_para_o_help_desk_e_so_faz_com_o_sim(cenario, caixa, helpdesk, db, monkeypatch):
    from types import SimpleNamespace

    from app.services import assistente_caixa as bot
    g = cenario["gerente"]
    _da_a_caixa(caixa, g.id, {"id": 2})
    helpdesk[g.id] = ASSUNTOS

    async def contas(uid):
        return [{"estado": "conectada"}] if uid == g.id else []

    monkeypatch.setattr(gateway, "contas_de", contas)
    propostas = []
    monkeypatch.setattr(bot.helper, "propor", lambda ctx, resumo, prazo, executar, linhas, **k: propostas.append(
        (resumo, executar, k)) or {"proposta_pendente": resumo})
    ctx = SimpleNamespace(user=g, db=db, automacao=False)
    # falta o help-desk, o contato não existe, o assunto é ambíguo: a IA pergunta, nada é proposto
    assert "Falta o help-desk" in (await bot.liberar_conversa(ctx, {"contato": "Fornecedor"}))["erro"]
    assert "NÚMERO" in (await bot.liberar_conversa(ctx, {"contato": "Beltrano", "assunto": "garantia 7"}))["erro"]
    r = await bot.liberar_conversa(ctx, {"contato": "Fornecedor", "assunto": "help-desk"})
    assert "pergunte qual" in r["erro"] and len(r["opcoes"]) == 2 and not propostas and caixa.liberacoes == []
    # o pedido do dono: "as mensagens do fulano tal devem ingressar o help-desk xyz"
    r = await bot.liberar_conversa(ctx, {"contato": "fornecedor", "assunto": "garantia do inversor"})
    resumo, executar, k = propostas[0]
    assert resumo == ("Liberar as mensagens de Fornecedor (+55 16 98888-7777) para o help-desk: "
                      "Garantia #7 · Inversor 3 sem comunicação (UFV Tietê)")
    assert k["confirmacao"] == "sim" and caixa.liberacoes == [], "nada roda antes do Sim"
    feito = await executar(db, g, "+5516999990000")
    assert feito.startswith("✅ Liberado") and caixa.liberacoes == [(g.id, CONTATO, True)]
    assert db.query(LigacaoDaCaixa).one().assunto_id == "12"
    # um número que não está na lista entra pelo número; e tirar
    await bot.liberar_conversa(ctx, {"contato": "16 95555-4444", "assunto": "cerca"})
    assert "Pendência #8" in propostas[1][0]
    await bot.liberar_conversa(ctx, {"contato": "Fornecedor", "tirar": True})
    assert propostas[2][0].startswith("Parar de ler as mensagens de Fornecedor")
    assert (await propostas[2][1](db, g, "x")).startswith("✅ O sistema parou de ler")
    assert caixa.liberacoes[-1] == (g.id, CONTATO, False) and db.query(LigacaoDaCaixa).count() == 0
    # a automação não mexe, e quem não tem número conectado ouve isso
    with pytest.raises(bot.Recusa):
        await bot.liberar_conversa(SimpleNamespace(user=g, db=db, automacao=True), {"contato": "x"})
    sem = SimpleNamespace(user=cenario["dono"], db=db, automacao=False)
    assert "não tem WhatsApp pessoal conectado" in (await bot.liberar_conversa(sem, {"contato": "x", "assunto": "y"}))["erro"]


def test_a_resposta_do_bot_que_leu_a_caixa_fica_fora_do_log():
    import inspect

    from app.services import assistente
    fonte = inspect.getsource(assistente)
    assert '"minha_caixa", "liberar_conversa"} & set(ctx.ferramentas)' in fonte
    assert "minha_caixa" in assistente.FERRAMENTAS


async def test_o_bot_procura_na_caixa_inteira_so_a_de_quem_fala_e_diz_quando_ha_mais(monkeypatch):
    from types import SimpleNamespace

    from app.services import assistente_caixa as bot
    pedidos = []
    conversa = {"phone_number_id": PN, "wa_id": WA, "telefone": "+5516988887777", "nome": "Zé da Huawei",
                "ultima": {"id": 9, "texto": "até amanhã", "direcao": "entrada"}}

    async def buscar(uid, *, palavras="", contato="", limite=40):
        pedidos.append((uid, palavras, contato))
        if contato == "ninguem":
            return {"conversas": [], "total_de_conversas": 0, "tem_mais": False}
        if palavras:
            return {"achados": [{"id": 1, "texto": SEGREDO, "direcao": "entrada", "nome": "Zé da Huawei"}],
                    "mensagens_olhadas": 64000, "total_de_conversas": 458, "tem_mais": True}
        return {"conversas": [conversa] if contato else [conversa, {**conversa, "wa_id": "x", "nome": None}],
                "total_de_conversas": 1 if contato else 2, "tem_mais": False}

    async def mensagens(uid, pn, wa, **k):
        pedidos.append((uid, pn, wa))
        return [{"id": 8, "texto": "oi", "direcao": "saida"}, conversa["ultima"]]

    monkeypatch.setattr(gateway, "caixa_buscar", buscar)
    monkeypatch.setattr(gateway, "caixa_mensagens", mensagens)
    ctx = SimpleNamespace(user=SimpleNamespace(id=7), automacao=False)
    r = await bot.minha_caixa(ctx, {"procurar": "cadeado"})
    assert r["achados"][0]["contato"] == "Zé da Huawei" and "64000" in r["procurou_em"] and "Há mais" in r["nota"]
    r = await bot.minha_caixa(ctx, {"contato": "huawei"})          # um contato só: as últimas mensagens dele
    assert [m["texto"] for m in r["ultimas_mensagens"]] == ["oi", "até amanhã"] and r["contato"] == "Zé da Huawei"
    assert len((await bot.minha_caixa(ctx, {}))["conversas"]) == 2
    assert "Nenhuma conversa LIBERADA" in (await bot.minha_caixa(ctx, {"contato": "ninguem"}))["nota"]
    r = await bot.minha_caixa(ctx, {"contato": "ninguem", "procurar": "cadeado"})   # sem o contato: a caixa inteira
    assert r["achados"] and "TODAS as conversas que a pessoa liberou" in r["aviso"] and pedidos[-1] == (7, "cadeado", "")
    assert {p[0] for p in pedidos} == {7}, "o bot pediu ao gateway a caixa de outra pessoa"
    with pytest.raises(bot.Recusa):
        await bot.minha_caixa(SimpleNamespace(user=ctx.user, automacao=True), {"procurar": "cadeado"})


async def test_o_empurrao_leva_o_arquivo_em_base64_e_sem_ele_acima_do_teto(monkeypatch):
    import base64

    from app.services import caixa_pessoal

    async def midia(uid, mid):
        return b"foto", "image/jpeg"

    monkeypatch.setattr(gateway, "caixa_midia", midia)
    m = {"id": 1, "midia": {"mime": "image/jpeg", "legenda": "placa"}}
    assert base64.b64decode((await caixa_pessoal._com_arquivo(7, m))["midia"]["conteudo_b64"]) == b"foto"
    monkeypatch.setattr(caixa_pessoal, "TETO_DO_ARQUIVO", 2)
    assert "conteudo_b64" not in (await caixa_pessoal._com_arquivo(7, m))["midia"]
    assert await caixa_pessoal._com_arquivo(7, {"id": 2, "texto": "oi"}) == {"id": 2, "texto": "oi"}
