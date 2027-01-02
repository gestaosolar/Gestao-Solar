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
    pedidos = []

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

    monkeypatch.setattr(gateway, "caixa_conversas", conversas)
    monkeypatch.setattr(gateway, "caixa_mensagens", mensagens)
    monkeypatch.setattr(gateway, "caixa_ler", ler)
    monkeypatch.setattr(gateway, "caixa_enviar", enviar)
    monkeypatch.setattr(gateway, "caixa_midia", midia)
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
    aviso = {"mensagens": [{"id": 1, "gs_user_id": dono.id, "phone_number_id": PN, "wa_id": WA}]}
    r = http.post("/api/v1/interno/whatsapp/caixa", json=aviso, headers={"X-Chave-Interna": "k"})
    assert r.json() == {"tratadas": [1]} and empurradas == [] and chamadas_ao_bot == []
    db.add(LigacaoDaCaixa(gs_user_id=dono.id, phone_number_id=PN, wa_id=WA, assunto_id="T-9"))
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
    db.add(LigacaoDaCaixa(gs_user_id=dono.id, phone_number_id=PN, wa_id=WA, assunto_id="T-9"))
    db.commit()
    aviso = {"mensagens": [{"id": 1, "gs_user_id": dono.id, "phone_number_id": PN, "wa_id": WA}]}
    assert http.post("/api/v1/interno/whatsapp/caixa", json=aviso, headers={"X-Chave-Interna": "k"}).json() == {
        "tratadas": [1]}
    assert db.query(LigacaoDaCaixa).count() == 0


def test_a_resposta_do_bot_que_leu_a_caixa_fica_fora_do_log():
    import inspect

    from app.services import assistente
    fonte = inspect.getsource(assistente)
    assert '"minha_caixa"} & set(ctx.ferramentas)' in fonte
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
    assert "tente pelo número" in (await bot.minha_caixa(ctx, {"contato": "ninguem"}))["nota"]
    r = await bot.minha_caixa(ctx, {"contato": "ninguem", "procurar": "cadeado"})   # sem o contato: a caixa inteira
    assert r["achados"] and "caixa INTEIRA" in r["aviso"] and pedidos[-1] == (7, "cadeado", "")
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
