"""Aviso que insiste (o dono, 26/12/2026): o app GS meuWatt recebe de novo a cada 30 min até reconhecer ou a falha
acabar, só com leitura fresca, só nos aparelhos do app meuWatt, um toque por usina."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.security import gerar_hash_senha
from app.models.permissao import AvisoInsistente, Dispositivo
from app.models.user import Perfil, User
from app.services import insistencia

AGORA = datetime.now(UTC)


def test_ativa_parada():
    leitura = {"inverters": [{"id": "slot-118", "down": True, "down_since": "T1", "status": "fault"}]}
    assert insistencia.ativa("parada", "slot-118|T1", leitura) is True
    assert insistencia.ativa("parada", "slot-118|T0", leitura) is False          # parou de novo: outra parada
    assert insistencia.ativa("parada", "slot-118|T1", {"inverters": [{"id": "slot-118", "status": "normal"}]}) is False
    assert insistencia.ativa("parada", "slot-118|T1", {"inverters": [{"id": "slot-118", "status": "bedtime"}]}) is None
    assert insistencia.ativa("parada", "slot-118|T1", {"inverters": []}) is None


def test_ativa_desarme_e_string():
    assert insistencia.ativa("desarme", "7", [{"id": 7, "situacao": "desarmado"}]) is True
    assert insistencia.ativa("desarme", "7", [{"id": 7, "situacao": "religado"}]) is False
    assert insistencia.ativa("desarme", "7", []) is None
    assert insistencia.ativa("string", "s1", {"open_stops": [{"stop_id": "s1"}]}) is True
    assert insistencia.ativa("string", "s1", {"open_stops": []}) is False
    assert insistencia.ativa("string", "s1", {}) is None


def test_texto():
    av = AvisoInsistente(titulo="Ouro Fino · Inv 21", tipo="parada", desde=AGORA - timedelta(hours=26, minutes=5))
    assert insistencia.texto(av, AGORA) == ("Ouro Fino · Inv 21", "Ainda parado · há 26 h 05 min · toque para reconhecer")


class _MW:
    def __init__(self, leitura):
        self.leitura, self.acks = leitura, []

    async def monitoramento_atual(self, slug):
        if self.leitura is None:
            raise RuntimeError("fora")
        return self.leitura

    async def _enviar(self, metodo, path, **kw):
        self.acks.append(path)


@pytest.fixture
def cenario(db, monkeypatch):
    p = User(apelido="renan.marquezini", nome="Renan", perfil=Perfil.CLIENTE, senha_hash=gerar_hash_senha("x-1234"))
    db.add(p)
    db.commit()
    db.add_all([Dispositivo(user_id=p.id, token="ExponentPushToken[app]", versao_app="meuwatt 1.1.0", visto_em=AGORA),
                Dispositivo(user_id=p.id, token="ExponentPushToken[gs]", versao_app="0.1.0", visto_em=AGORA)])
    db.commit()
    mw = _MW({"inverters": [{"id": "slot-118", "down": True, "down_since": "T1"},
                            {"id": "slot-119", "down": True, "down_since": "T1"}]})
    monkeypatch.setattr(insistencia.vinculos, "cliente_meuwatt", lambda db_, uid: mw)
    enviados = []

    async def _enviar(tokens, titulo, corpo, dados=None, *, evento_em, categoria=None):
        enviados.append((tokens, titulo, corpo, dados, categoria))
        return type("R", (), {"enviados": len(tokens), "erros": [], "invalidos": []})()

    monkeypatch.setattr(insistencia.push, "enviar", _enviar)
    for slot in ("slot-118", "slot-119"):
        insistencia.abrir(db, p.id, f"1:{slot}:T1", "parada", "ouro-fino", f"{slot}|T1", f"Ouro Fino · {slot}",
                          "/mw/inversor", AGORA - timedelta(hours=2))
    # `abrir` carimba o último toque com o relógio de verdade, e AGORA é a hora em que o arquivo foi carregado: na
    # suíte inteira o teste roda minutos depois, e "31 min depois de AGORA" deixava de ser 30 min depois do toque.
    db.commit()
    for a in db.scalars(select(AvisoInsistente)):
        a.ultimo_em = AGORA
    db.commit()
    return p, mw, enviados


async def test_repete_agrupado_so_no_app_e_espera_30_min(db, cenario):
    p, mw, enviados = cenario
    assert await insistencia.repetir(db, agora=AGORA) == 0        # acabou de abrir
    assert await insistencia.repetir(db, agora=AGORA + timedelta(minutes=31)) == 1
    tokens, titulo, corpo, dados, cat = enviados[0]
    assert tokens == ["ExponentPushToken[app]"] and cat == "insistente"
    assert titulo == "Ouro Fino: 2 inversores parados" and corpo.startswith("Ainda parados · há 2 h")
    assert dados["rota"] == "/mw/paradas" and dados["aviso"].startswith("i:")
    assert await insistencia.repetir(db, agora=AGORA + timedelta(minutes=45)) == 0   # ainda não deu 30 min


async def test_sem_leitura_nao_repete_nem_encerra(db, cenario):
    p, mw, enviados = cenario
    mw.leitura = None
    assert await insistencia.repetir(db, agora=AGORA + timedelta(minutes=31)) == 0
    assert all(a.encerrado_em is None for a in db.scalars(select(AvisoInsistente)))


async def test_volta_encerra_e_reconhecer_para(db, cenario):
    p, mw, enviados = cenario
    mw.leitura = {"inverters": [{"id": "slot-118", "status": "normal"}, {"id": "slot-119", "down": True, "down_since": "T1"}]}
    assert await insistencia.repetir(db, agora=AGORA + timedelta(minutes=31)) == 1
    assert enviados[-1][1] == "Ouro Fino · slot-119"
    lista = await insistencia.reconhecer(db, p.id, "1:slot-119:T1")
    assert lista[0].reconhecido_por == p.id
    assert await insistencia.repetir(db, agora=AGORA + timedelta(minutes=70)) == 0
