"""Usina "somente monitoramento" no meuWatt (`monitoring_only`): acompanhada, sem contrato. O bot responde quando
perguntado e avisa quando ela para, mas ela não entra nos rankings, nos resumos da frota nem em "a classificar".
"""

from datetime import timedelta

import httpx
import pytest

from app.models.plant import PlantLink
from app.services import assistente_geracao as ger
from app.services import assistente_paradas as par
from app.services import automacoes as auto
from tests.test_assistente_paradas import MeuWattFalso, dono  # noqa: F401 — fixture
from tests.test_automacoes import T0, _disparos, _janela, _mon, mundo  # noqa: F401 — fixture


# ── perguntas ao bot ────────────────────────────────────────────────────────
class _Carteira(MeuWattFalso):
    marcadas = {"tiete"}

    async def usinas(self, token=None):
        return [{**u, "total_capacity_kwp": {"pereiras": 16220.0, "tiete": 1500.0}.get(u["slug"]),
                 "monitoring_only": u["slug"] in self.marcadas} for u in await super().usinas()]


@pytest.fixture
async def ctx(db, dono, monkeypatch):  # noqa: F811
    async def montar(marcadas=("tiete",), slugs=("pereiras", "tiete")):
        from app.services import vinculos

        mw = _Carteira()
        mw.marcadas = set(marcadas)
        nomes = {"pereiras": "UFV Pereiras", "tiete": "UFV Tietê"}
        monkeypatch.setattr(vinculos, "cliente_meuwatt", lambda *a, **k: mw)
        monkeypatch.setattr(ger, "usinas_do_bot",
                            lambda db, user: [PlantLink(mw_plant_slug=s, nome=nomes[s]) for s in slugs])
        ger._USINAS_MW.clear()
        c = ger.Contexto(db=db, user=dono, telefone=dono.telefone)
        await ger.preparar(c)
        return c

    async def _range(ctx, u, ini, fim, c=None):
        return {"total_generation_kwh": 100.0, "productivity": 4.0, "total_capacity_kwp": 25.0}

    async def _irr(ctx, slugs, ini, fim):
        return [], {}

    monkeypatch.setattr(ger, "_range", _range)
    monkeypatch.setattr(ger, "_irradiacao", _irr)
    yield montar
    ger._USINAS_MW.clear()


ONTEM = {"inicio": (ger.hoje() - timedelta(days=1)).isoformat(), "fim": (ger.hoje() - timedelta(days=1)).isoformat()}


async def test_a_lista_mostra_a_usina_e_diz_que_e_so_monitoramento(ctx):
    r = await ger.listar_usinas(await ctx(), {})
    assert {u["nome"]: u["somente_monitoramento"] for u in r["usinas"]} == {"UFV Pereiras": False, "UFV Tietê": True}


async def test_o_total_da_carteira_vem_pronto_sem_a_marcada(ctx):
    """"Quantos MW nós temos?": o modelo somava a lista, com a marcada dentro. O total vem feito, e diz quem ficou fora."""
    r = await ger.listar_usinas(await ctx(), {})
    assert r["total"] == {"usinas": 1, "potencia_kwp": 16220.0}
    assert r["fora_somente_monitoramento"] == ["UFV Tietê"]
    so_marcada = await ger.listar_usinas(await ctx(slugs=("tiete",)), {})
    assert so_marcada["total"] == {"usinas": 1, "potencia_kwp": 1500.0}
    assert "fora_somente_monitoramento" not in so_marcada


async def test_o_grafico_das_usinas_diz_quem_ficou_fora(ctx, monkeypatch):
    from app.clients import whatsapp

    async def enviar(**k):
        return {"ok": True}

    monkeypatch.setattr(whatsapp, "enviar_conteudo", enviar)
    monkeypatch.setattr(ger, "_desenhar", lambda *a: b"png")
    r = await ger.grafico(await ctx(), {"tipo": "usinas", **ONTEM})
    assert r["maior"][0] == "UFV Pereiras"
    assert r["fora_somente_monitoramento"] == ["UFV Tietê"]


async def test_perguntada_pelo_nome_ela_responde(ctx):
    assert ger._usina(await ctx(), "Tietê")["slug"] == "tiete"


async def test_o_ranking_e_so_dos_clientes_e_diz_quem_ficou_fora(ctx):
    r = await ger.comparar_usinas(await ctx(), ONTEM)
    assert [x["usina"] for x in r["usinas"]] == ["UFV Pereiras"]
    assert r["fora_somente_monitoramento"] == ["UFV Tietê"]


async def test_quem_so_tem_usina_marcada_compara_a_dela(ctx):
    r = await ger.comparar_usinas(await ctx(slugs=("tiete",)), ONTEM)
    assert [x["usina"] for x in r["usinas"]] == ["UFV Tietê"] and "fora_somente_monitoramento" not in r


async def test_meuwatt_antigo_sem_o_campo_nao_muda_nada(ctx):
    r = await ger.comparar_usinas(await ctx(marcadas=()), ONTEM)
    assert len(r["usinas"]) == 2 and "fora_somente_monitoramento" not in r


async def test_a_classificar_pula_a_marcada_mas_com_o_nome_dela_classifica(ctx):
    c, h = await ctx(), ger.hoje()
    todas, extras = await par._ler(c, h, h)
    assert {u["usina"] for u in todas} == {"pereiras"} and set(extras) == {"pereiras"}
    todas, _ = await par._ler(c, h, h, "tiete")
    assert {u["usina"] for u in todas} == {"tiete"}


async def test_a_contagem_diz_quem_ficou_fora_e_nunca_cobra_a_unica_marcada(ctx):
    hoje = {"inicio": ger.hoje().isoformat(), "fim": ger.hoje().isoformat()}
    r = await par.paradas_a_classificar(await ctx(), hoje)
    assert [x["usina"] for x in r["usinas"]] == ["UFV Pereiras"] and r["fora_somente_monitoramento"] == ["UFV Tietê"]
    r = await par.paradas_a_classificar(await ctx(slugs=("tiete",)), hoje)
    assert r["usinas"] == [] and r["fora_somente_monitoramento"] == ["UFV Tietê"]
    r = await par.paradas_a_classificar(await ctx(), {**hoje, "usina": "Tietê"})
    assert [x["usina"] for x in r["usinas"]] == ["UFV Tietê"] and "fora_somente_monitoramento" not in r


# ── regras (automações) ─────────────────────────────────────────────────────
def _resumo(m, escopo):
    return auto.criar(m["db"], m["renan"], nome="Resumo", gatilho={"tipo": "horario", "hora": "19:00"},
                      acao={"tipo": "resumo_geracao"}, escopo=escopo, agora=T0)


@pytest.fixture
def frota(mundo):  # noqa: F811
    mundo["mw"].mon = {"pirapozinho": _mon(T0, energy_today_kwh=1000.0, monitoring_only=False),
                       "tiete": _mon(T0, energy_today_kwh=500.0, monitoring_only=True)}
    return mundo


async def _texto(m, regra):
    return await auto.texto_da_acao(m["db"], regra, m["renan"], auto._Volta(agora=T0))


async def test_o_resumo_de_todas_sai_sem_a_marcada_e_o_dela_sai_se_ela_foi_escolhida(frota):
    texto = await _texto(frota, _resumo(frota, {"todas": True}))
    assert "Pirapozinho" in texto and "Tiete" not in texto
    texto = await _texto(frota, _resumo(frota, {"usinas": [frota["tiete"].id]}))
    assert "Tiete: 500 kWh" in texto


async def test_o_resumo_de_quem_so_tem_marcada_traz_a_dela(frota):
    texto = await _texto(frota, _resumo(frota, {"todas": True, "menos": [frota["piraz"].id]}))
    assert "Tiete: 500 kWh" in texto


async def test_sem_leitura_a_usina_fica_no_resumo_sem_dados(frota, monkeypatch):
    async def fora(slug):
        if slug == "tiete":
            raise httpx.ReadTimeout("x")
        return frota["mw"].mon[slug]

    monkeypatch.setattr(frota["mw"], "monitoramento_atual", fora)
    texto = await _texto(frota, _resumo(frota, {"todas": True}))
    assert "Pirapozinho: 1.000 kWh" in texto and "Tiete: sem dados" in texto


async def test_a_analise_da_ia_em_todas_tambem_e_so_dos_clientes(frota, monkeypatch):
    vistas = []

    async def _ia(db, regra, dono, usinas, teste=False):  # noqa: F811
        vistas.append([u.nome for u in usinas])
        return "ok"

    monkeypatch.setattr(auto, "_rodar_ia", _ia)
    regra = auto.criar(frota["db"], frota["renan"], nome="IA", gatilho={"tipo": "horario", "hora": "19:00"},
                       acao={"tipo": "ia", "prompt": "analisa"}, escopo={"todas": True}, agora=T0)
    await _texto(frota, regra)
    assert vistas == [["Pirapozinho"]]


async def test_o_aviso_de_parada_de_todas_continua_valendo_para_ela(frota):
    db, renan, mw = frota["db"], frota["renan"], frota["mw"]
    _janela(db, renan, T0)
    regra = auto.criar(db, renan, nome="Paradas", agora=T0, gatilho={"tipo": "leitura", "grandeza": "usina_parada"},
                       acao={"tipo": "mensagem"}, escopo={"todas": True})
    mw.ativos = [{"kind": "stop", "sn": "SN13", "estimated_loss_kwh": 30}]
    desde = (auto.datetime.now(auto.UTC) - timedelta(minutes=40)).isoformat()
    mw.mon["tiete"] = _mon(T0, monitoring_only=True, inverters=[
        {"id": "slot-13", "name": "Inv 13", "serial_number": "SN13", "down": True, "down_since": desde, "status": "fault"}])
    await auto.rodar_tique(db, T0)
    assert any("Tiete" in d.texto and "Inv 13" in d.texto for d in _disparos(db, regra))
