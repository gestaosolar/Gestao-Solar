"""Push da regra «Religar quando a tensão voltar» do helper: só o desfecho (sucesso ou falha), uma vez por pessoa."""

from datetime import UTC, datetime, timedelta

import pytest

from app.api.v1 import avisos as rota_avisos
from app.core.datas import BRT
from app.core.security import gerar_hash_senha
from app.models.permissao import Dispositivo, Permissao
from app.models.plant import PlantLink
from app.models.user import Perfil, User
from app.services import avisos
import app.services.assistente_helper as ah


def test_instante_da_linha_hoje_ou_ontem():
    agora = datetime(2026, 12, 27, 0, 10, tzinfo=BRT)
    assert avisos.instante_da_linha("00:05:00", agora) == datetime(2026, 12, 27, 0, 5, tzinfo=BRT)
    assert avisos.instante_da_linha("23:50:00", agora) == datetime(2026, 12, 26, 23, 50, tzinfo=BRT)
    assert avisos.instante_da_linha("lixo", agora) is None


@pytest.fixture
def cenario(db, monkeypatch):
    p = User(apelido="renan.marquezini", nome="Renan", perfil=Perfil.CLIENTE, senha_hash=gerar_hash_senha("x-1234"))
    db.add(p)
    db.commit()
    db.add_all([PlantLink(id=3, nome="Tietê", mw_plant_slug="tiete", ativo=True),
                Dispositivo(user_id=p.id, token="ExponentPushToken[x]", visto_em=datetime.now(UTC)),
                Permissao(user_id=p.id, categoria="notificacao", subcategoria="usina_parada")])
    db.commit()
    monkeypatch.setattr(avisos.vinculos, "obter", lambda db_, uid, produto: object())
    monkeypatch.setattr(avisos, "usinas_do_usuario", lambda db_, u: [db.get(PlantLink, 3)])
    linhas = []

    class _H:
        async def chamar(self, rota, corpo, origem):
            return {"resposta": {"ocorrencia": linhas} if rota.endswith("_estado") else {}}

    monkeypatch.setattr(ah, "_cliente", lambda db_, u: _H())
    enviados = []

    async def _enviar(tokens, titulo, corpo, dados=None, *, evento_em):
        enviados.append((titulo, corpo, dados))
        return type("R", (), {"enviados": len(tokens), "erros": [], "invalidos": []})()

    monkeypatch.setattr(rota_avisos.push, "enviar", _enviar)
    return linhas, enviados


async def test_so_o_desfecho_e_uma_vez(db, cenario):
    linhas, enviados = cenario
    h = lambda m: (datetime.now(BRT) - timedelta(minutes=m)).strftime("%H:%M:%S")  # noqa: E731
    linhas += [{"hora": h(9), "texto": "tensão estável há 5:00 — religando"},
               {"hora": h(8), "texto": "religamento padrão: começou (job abc)"},
               {"hora": h(5), "texto": "religamento abc terminou: parcial — SKID 2 ligou e DESARMOU de novo"},
               {"hora": h(3), "texto": "(simulação) religamento x terminou: religado"},
               {"hora": h(1), "texto": "religamento def terminou: religado — monitor"}]
    await rota_avisos.disparar(db)
    assert [t for t, _, _ in enviados] == ["Tietê: religamento automático FALHOU", "Tietê religada"]
    assert enviados[0][2]["rota"] == "/hp?aba=religar&slug=tiete"
    await rota_avisos.disparar(db)
    assert len(enviados) == 2
