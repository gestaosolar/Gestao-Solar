"""Bot: os dados da estação solarimétrica como ARQUIVO, uma coluna por grandeza (a exportação da aba Baixar dados do
meuWatt, só com o bloco da estação). Sem passo = por dia; o que a estação não mede não entra."""

from contextlib import asynccontextmanager
from datetime import date

import httpx

from app.services import assistente_geracao as ger

IB = {"ibitinga": {"id": 1, "nome": "Ibitinga", "slug": "ibitinga"}}


class Resp:
    async def aread(self):
        return b"PK-xlsx"


class MW:
    def __init__(self, colunas, recusa=None):
        self.colunas, self.recusa, self.pedidos = colunas, recusa, []

    async def export_options(self, slug):
        return {"estacao": {"disponivel": bool(self.colunas), "colunas": self.colunas, "temp_ambiente_rele": False}}

    @asynccontextmanager
    async def export_raw(self, slug, pedido):
        self.pedidos.append((slug, pedido.model_dump(mode="json", exclude_none=True)))
        if self.recusa:
            req = httpx.Request("POST", "http://x")
            raise httpx.HTTPStatusError("400", request=req, response=httpx.Response(400, json=self.recusa, request=req))
        yield Resp()


def _ctx(mw):
    return ger.Contexto(db=None, user=None, telefone="+5516999998888", mw=mw, usinas=IB)


async def test_sem_passo_e_por_dia_com_as_grandezas_que_a_estacao_mede(monkeypatch):
    enviados = []

    async def enviar(**kw):
        enviados.append(kw)
        return {"ok": True}

    monkeypatch.setattr("app.clients.whatsapp.enviar_conteudo", enviar)
    monkeypatch.setattr(ger, "hoje", lambda: date(2026, 12, 18))
    mw = MW({"poa": True, "ghi": True, "temp_modulo": True, "temp_ambiente": False, "vento": True, "umidade": True})
    r = await ger.excel_estacao(_ctx(mw), {"usina": "ibit", "inicio": "2026-11-01", "fim": "2026-11-30"})

    slug, p = mw.pedidos[0]
    assert slug == "ibitinga" and p["step"] == "1d" and (p["start_date"], p["end_date"]) == ("2026-11-01", "2026-11-30")
    assert p["estacao"]["variaveis"] == ["poa", "ghi", "temp_modulo", "vento"] and "inversores" not in p
    assert enviados[0]["tipo"] == "document" and enviados[0]["arquivo"] == b"PK-xlsx"
    assert enviados[0]["filename"].endswith(".xlsx") and r["enviado_no_chat"]


async def test_minuto_a_minuto_so_as_pedidas(monkeypatch):
    async def enviar(**kw):
        return {"ok": True}

    monkeypatch.setattr("app.clients.whatsapp.enviar_conteudo", enviar)
    monkeypatch.setattr(ger, "hoje", lambda: date(2026, 12, 18))
    mw = MW({"poa": True, "ghi": True})
    await ger.excel_estacao(_ctx(mw), {"inicio": "2026-12-10", "passo": "minuto", "grandezas": ["ghi"],
                                       "hora_inicio": "06:00", "hora_fim": "18:00"})
    p = mw.pedidos[0][1]
    assert p["step"] == "native" and p["estacao"]["variaveis"] == ["ghi"]
    await ger.excel_estacao(_ctx(mw), {"inicio": "2026-12-10", "passo": "10min"})
    assert mw.pedidos[1][1]["step"] == "10m"
    assert (p["start_time"], p["end_time"]) == ("06:00", "18:00")


async def test_usina_sem_estacao_e_recusa_do_teto_chegam_como_erro(monkeypatch):
    monkeypatch.setattr(ger, "hoje", lambda: date(2026, 12, 18))
    r = await ger.excel_estacao(_ctx(MW({})), {"inicio": "2026-12-01"})
    assert "não tem estação" in r["erro"]

    mw = MW({"poa": True}, recusa={"detail": {"motivo": "periodo_longo", "message": "Passo nativo: até 7 dias."}})
    r = await ger.excel_estacao(_ctx(mw), {"inicio": "2026-11-01", "fim": "2026-11-30", "passo": "minuto"})
    assert r["motivo"] == "periodo_longo" and "7 dias" in r["erro"]


def test_o_bot_conhece_a_ferramenta():
    from app.services import assistente

    assert "excel_estacao" in assistente.FERRAMENTAS
