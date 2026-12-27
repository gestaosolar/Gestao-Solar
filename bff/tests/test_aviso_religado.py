"""Push do desarme com a rota do Religar e o push "religado" (contrato de religamentos, 26/12/2026): uma vez por
desarme, só para quem recebeu o desarme, e só com o meuWatt dizendo situacao == "religado"."""

from datetime import UTC, datetime, timedelta

import pytest

from app.api.v1 import avisos as rota_avisos
from app.core.security import gerar_hash_senha
from app.models.permissao import AvisoEnviado, Dispositivo, Permissao
from app.models.plant import PlantLink
from app.models.user import Perfil, User
from app.services import avisos

AGORA = datetime.now(UTC)


def _iso(min_atras):
    return (AGORA - timedelta(minutes=min_atras)).isoformat()


def test_casar_desarme_pelo_rele():
    itens = [{"id": 9, "situacao": "religado", "disparou_em": _iso(20), "reles": []},
             {"id": 7, "situacao": "desarmado", "disparou_em": _iso(21),
              "reles": [{"disparou_em": _iso(21)}, {"disparou_em": _iso(20)}]}]
    assert avisos.casar_desarme(itens, AGORA - timedelta(minutes=20)) == 7
    assert avisos.casar_desarme(itens, AGORA - timedelta(minutes=40)) is None


class _MW:
    def __init__(self):
        self.itens = []

    async def religamentos(self, slug, inicio=None):
        return self.itens


@pytest.fixture
def cenario(db, monkeypatch):
    p = User(apelido="renan.marquezini", nome="Renan", perfil=Perfil.CLIENTE, senha_hash=gerar_hash_senha("x-1234"))
    db.add(p)
    db.commit()
    tiete = PlantLink(id=3, nome="Tietê", mw_plant_slug="tiete", ativo=True)
    db.add_all([tiete, Dispositivo(user_id=p.id, token="ExponentPushToken[x]", visto_em=AGORA),
                Permissao(user_id=p.id, categoria="notificacao", subcategoria="usina_parada")])
    db.commit()
    mw = _MW()
    monkeypatch.setattr(avisos.vinculos, "obter", lambda db_, uid, produto: object())
    monkeypatch.setattr(avisos.vinculos, "cliente_meuwatt", lambda db_, uid: mw)
    enviados = []

    async def _enviar(tokens, titulo, corpo, dados=None, *, evento_em):
        enviados.append((titulo, corpo, dados))
        return type("R", (), {"enviados": len(tokens), "erros": [], "invalidos": []})()

    monkeypatch.setattr(rota_avisos.push, "enviar", _enviar)
    return p, tiete, mw, enviados


async def test_religado_so_com_a_prova_e_uma_vez(db, cenario):
    p, tiete, mw, enviados = cenario
    db.add(AvisoEnviado(user_id=p.id, chave="desarme:tiete:7"))
    db.commit()
    saida = rota_avisos.DisparoOut()
    mw.itens = [{"id": 7, "situacao": "desarmado", "religado_em": None}]
    await rota_avisos._religados(db, False, saida)
    assert enviados == []                                  # sem "religado" do meuWatt, nada sai

    mw.itens = [{"id": 7, "situacao": "religado", "religado_em": _iso(5), "religado_canal": "helper",
                 "religado_por": {"quem": "Kewyn", "canal": "helper"}},
                {"id": 8, "situacao": "religado", "religado_em": _iso(5)}]       # o 8 ninguém recebeu
    await rota_avisos._religados(db, False, saida)
    [(t, c, d)] = enviados
    assert t == "Tietê religada" and c.startswith("Religado por Kewyn às ") and c.endswith("(helper)")
    assert d == {"tipo": "religado", "usina_id": 3, "slug": "tiete", "desarme_id": 7,
                 "rota": "/religamento?slug=tiete&id=7"}
    await rota_avisos._religados(db, False, saida)
    assert len(enviados) == 1                              # uma vez por desarme


async def test_religado_sem_autor_nao_inventa(db, cenario):
    p, tiete, mw, enviados = cenario
    db.add(AvisoEnviado(user_id=p.id, chave="desarme:tiete:7"))
    db.commit()
    mw.itens = [{"id": 7, "situacao": "religado", "religado_em": _iso(5), "religado_por": None,
                 "religado_canal": "no local (fora do helper)"}]
    await rota_avisos._religados(db, False, rota_avisos.DisparoOut())
    assert enviados[0][1].endswith("(sem registro de quem)") and "Religado no local às " in enviados[0][1]


async def test_desarme_leva_rota_e_grava_a_trava_da_volta(db, cenario, monkeypatch):
    p, tiete, mw, enviados = cenario

    class _A:
        titulo, chave, usina, skids, evento_em = avisos.DESARMADO, "diag:tiete:x", "Tietê", ["Skid 1"], AGORA

        def push(self):
            return "Tietê · Skid 1: skid DESARMADO agora", "trip."

    async def _cands(db_):
        return [avisos.AvisoDeDiagnostico(p, tiete, _A(), 7)]

    monkeypatch.setattr(avisos, "diagnosticos_por_usuario", _cands)
    monkeypatch.setattr(avisos, "na_janela_do_whatsapp", lambda db_, u: False)
    await rota_avisos._diagnosticos(db, False, rota_avisos.DisparoOut())
    assert enviados[0][2] == {"tipo": "desarme", "usina_id": 3, "slug": "tiete", "desarme_id": 7,
                              "rota": "/hp?aba=religar&slug=tiete", "aviso": "desarme:tiete:7"}
    assert db.query(AvisoEnviado).filter_by(user_id=p.id, chave="desarme:tiete:7").count() == 1


async def test_religado_pela_automacao(db, cenario):
    """27/12, Tietê: a Central do helper religou e o push dizia "sem registro de quem"."""
    p, tiete, mw, enviados = cenario
    db.add(AvisoEnviado(user_id=p.id, chave="desarme:tiete:7"))
    db.commit()
    mw.itens = [{"id": 7, "situacao": "religado", "religado_em": _iso(5), "religado_canal": "automação do helper",
                 "religado_por": {"quem": "monitor-rede@meuwatt.com.br", "canal": "automação do helper"}}]
    await rota_avisos._religados(db, False, rota_avisos.DisparoOut())
    assert enviados[0][1].startswith("Religado pela automação do sistema às ")
