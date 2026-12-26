"""O bot sabe quem religou (26/12/2026): `manobras` lê o histórico do meuWatt e traduz para gente."""
import asyncio
from types import SimpleNamespace

from app.services import assistente_geracao as g
from app.services.assistente import FERRAMENTAS


def test_manobras_traduz_e_diz_a_fonte(monkeypatch):
    class MW:
        async def manobras(self, slug, inicio=None, fim=None):
            assert slug == "porto-ferreira"
            return {"inicio": "2026-12-25", "fim": "2026-12-25", "cortado": False, "manobras": [
                {"quando": "2026-12-25T20:27:46+00:00", "quem": "donva@meuwatt.com.br", "canal": "helper",
                 "acao": "operate_bo", "equipamento": "7SR10 Geral", "alvo": "10.1.150.2:5025/1", "ok": 1,
                 "resultado": None, "motivo": None}]}

    monkeypatch.setattr(g, "_usina", lambda ctx, n: {"slug": "porto-ferreira", "nome": "Porto Ferreira"})
    out = asyncio.run(g.manobras(SimpleNamespace(mw=MW()), {"usina": "porto ferreira"}))
    m = out["manobras"][0]
    assert m["quando"] == "25/12 17:27:46" and m["quem"] == "donva@meuwatt.com.br"
    assert m["equipamento"] == "7SR10 Geral" and m["deu_certo"] is True and "motivo" not in m
    assert out["periodo"].startswith("25/12") and "em campo" in out["nota"]


def test_manobras_esta_no_bot():
    assert "manobras" in FERRAMENTAS
