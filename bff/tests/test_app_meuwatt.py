"""A aba IA do app GS meuWatt (`api/v1/app_meuwatt.py`): quem pergunta é quem o meuWatt diz, pela conta ligada aqui, e
a IA recebe SÓ as ferramentas de leitura."""

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.api.v1 import app_meuwatt
from app.core.config import get_settings
from app.core.db import get_db
from app.main import app
from app.models.empresa import Empresa
from app.models.user import Perfil, User, VinculoProduto
from app.services import assistente

ME = f"{get_settings().meuwatt_api_url}/auth/me"


@pytest.fixture
def cliente(db):
    app.dependency_overrides[get_db] = lambda: db
    app_meuwatt._feitas.clear()
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _conta(db, apelido="op.app", mw_id="77", bot=True):
    emp = Empresa(nome=f"O&M {apelido}")
    db.add(emp)
    db.commit()
    u = User(apelido=apelido, nome="Op", perfil=Perfil.GESTOR_EMPRESA, empresa_id=emp.id, bot_meuwatt=bot,
             telefone="+5517990000000")
    db.add(u)
    db.commit()
    db.add(VinculoProduto(gs_user_id=u.id, produto="meuwatt", usuario_remoto_id=mw_id, token_cifrado="x"))
    db.commit()
    return u


def _ia(monkeypatch, vistas: list):
    async def preparar(ctx):
        return None

    async def llm(msgs, ferramentas=None, **k):
        vistas.append({f["function"]["name"] for f in ferramentas or []})
        return {"content": "Ibitinga gerou 5 MWh hoje."}

    monkeypatch.setattr("app.services.assistente_geracao.preparar", preparar)
    monkeypatch.setattr(assistente, "_llm", llm)


@respx.mock
def test_pergunta_responde_so_com_ferramentas_de_leitura(db, cliente, monkeypatch):
    _conta(db)
    respx.get(ME).mock(return_value=httpx.Response(200, json={"id": 77}))
    vistas: list = []
    _ia(monkeypatch, vistas)
    r = cliente.post("/api/v1/app/meuwatt/perguntar", json={"pergunta": "quanto gerou Ibitinga?"},
                     headers={"Authorization": "Bearer mw-token"})
    assert r.status_code == 200, r.text
    assert r.json()["resposta"] == "Ibitinga gerou 5 MWh hoje."
    assert vistas and vistas[0] and vistas[0] <= app_meuwatt.LEITURA
    assert "marcar_strings" not in vistas[0] and "conta_de_energia" not in vistas[0]


@pytest.mark.asyncio
async def test_executar_recusa_ferramenta_fora_da_leitura(db):
    from app.services import assistente_geracao as ger
    u = _conta(db)
    ctx = ger.Contexto(db=db, user=u, telefone="", so_ler=app_meuwatt.LEITURA)
    out = await assistente._executar(ctx, {"function": {"name": "marcar_strings", "arguments": "{}"}})
    assert "não está liberada" in out["erro"]


@respx.mock
def test_sem_conta_ligada_ou_sem_bot_recusa(db, cliente, monkeypatch):
    _conta(db, apelido="sem.bot", mw_id="88", bot=False)
    _ia(monkeypatch, [])
    respx.get(ME).mock(return_value=httpx.Response(200, json={"id": 99}))
    r = cliente.post("/api/v1/app/meuwatt/perguntar", json={"pergunta": "oi"}, headers={"Authorization": "Bearer t"})
    assert r.status_code == 403 and "não está ligada" in r.json()["detail"]
    respx.get(ME).mock(return_value=httpx.Response(200, json={"id": 88}))
    r = cliente.post("/api/v1/app/meuwatt/perguntar", json={"pergunta": "oi"}, headers={"Authorization": "Bearer t"})
    assert r.status_code == 403 and "não está liberada" in r.json()["detail"]


@respx.mock
def test_sessao_do_meuwatt_vencida_e_sem_token(db, cliente):
    respx.get(ME).mock(return_value=httpx.Response(401, json={}))
    r = cliente.post("/api/v1/app/meuwatt/perguntar", json={"pergunta": "oi"}, headers={"Authorization": "Bearer t"})
    assert r.status_code == 401
    assert cliente.post("/api/v1/app/meuwatt/perguntar", json={"pergunta": "oi"}).status_code == 401
