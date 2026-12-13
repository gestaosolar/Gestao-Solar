"""O minhaFatura manda a fatura ao cliente pelo WhatsApp do bot (`interno_minhafatura.py`): só com a chave dele, só a
quem tem o minhaFatura liberado e escreveu ao bot nas últimas 24 h, e nunca um "enviado" sem o gateway ter aceitado."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import interno_minhafatura as mf
from app.clients import whatsapp
from app.core.config import get_settings
from app.core.db import get_db
from app.main import app
from app.models.conversa_whatsapp import RegistroBot
from app.models.empresa import Empresa
from app.models.user import Perfil, User

URL = "/api/v1/interno/minhafatura/enviar"
H = {"X-Sistema": "minhafatura", "X-Chave-Interna": "chave-mf"}


@pytest.fixture
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.core.db import Base
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    try:
        yield sessao
    finally:
        sessao.close()
        Base.metadata.drop_all(engine)


@pytest.fixture
def mandados(monkeypatch):
    """O gateway simulado: guarda o que o GS pediu e responde o que o teste mandar."""
    pedidos, resposta = [], {"ok": True, "wamid": "w1"}

    async def enviar_conteudo(**kw):
        pedidos.append(kw)
        if isinstance(resposta.get("erro_de_rede"), Exception):
            raise resposta["erro_de_rede"]
        return resposta
    monkeypatch.setattr(whatsapp, "enviar_conteudo", enviar_conteudo)
    pedidos.append(resposta)                               # o 1º item é a resposta, para o teste trocar
    return pedidos


@pytest.fixture
def http(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "minhafatura_chave_interna", "chave-mf")
    monkeypatch.setattr(get_settings(), "meuguarda_chave_interna", "chave-mg")
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _cliente(db, apelido="cliente.um", **kw):
    e = db.query(Empresa).first() or Empresa(nome="Locadora Sol")
    db.add(e)
    db.commit()
    u = User(apelido=apelido, nome="Cliente", perfil=Perfil.CLIENTE, empresa_id=e.id,
             **{"telefone": "+5511999990001", "minhafatura_liberado": True, **kw})
    db.add(u)
    db.commit()
    return u


def _escreveu(db, u, ha=timedelta(hours=1), resultado="respondeu"):
    db.add(RegistroBot(telefone=u.telefone, gs_user_id=u.id, empresa_id=u.empresa_id, resultado=resultado,
                       em=datetime.now(UTC) - ha))
    db.commit()


def test_so_com_a_chave_do_minhafatura(http, db, mandados):
    u = _cliente(db)
    _escreveu(db, u)
    corpo = {"pessoa": u.apelido, "texto": "Sua fatura de novembro chegou."}
    for h in ({}, {"X-Sistema": "minhafatura", "X-Chave-Interna": "errada"},
              {"X-Sistema": "meuguarda", "X-Chave-Interna": "chave-mg"},       # a chave certa de OUTRO sistema
              {"X-Sistema": "minhafatura", "X-Chave-Interna": "chave-mg"}):
        assert http.post(URL, json=corpo, headers=h).status_code == 401, h
    assert len(mandados) == 1                                                  # nada saiu


def test_manda_o_texto_com_o_link_a_quem_escreveu_ao_bot_nas_ultimas_24_h(http, db, mandados):
    u = _cliente(db)
    _escreveu(db, u)
    r = http.post(URL, headers=H, json={"pessoa": " Cliente.UM ", "texto": "Sua fatura de novembro chegou.", "chave": "f-9",
                                        "link": {"url": "https://fatura.gestao.solar/f/abc", "titulo": "Ver a fatura"}})
    assert r.status_code == 200 and r.json() == {"enviado": True, "motivo": None}
    (p,) = mandados[1:]
    assert (p["telefone"], p["tipo"], p["origem"], p["idempotencia"]) == (u.telefone, "text", "minhafatura", "minhafatura:f-9")
    assert p["texto"] == "Sua fatura de novembro chegou.\n\nVer a fatura: https://fatura.gestao.solar/f/abc"
    assert datetime.now(UTC) - p["evento_em"] < timedelta(minutes=1)            # a trava de horário: o evento é o toque


def test_com_o_pdf_vai_um_documento_so_com_o_texto_na_legenda(http, db, mandados, monkeypatch):
    u = _cliente(db)
    _escreveu(db, u)
    baixados = []

    async def baixar(url):
        baixados.append(url)
        return b"%PDF-1.7 fatura"
    monkeypatch.setattr(mf, "_baixar", baixar)
    r = http.post(URL, headers=H, json={"pessoa": u.apelido, "texto": "Sua fatura.",
                                        "documento": {"url": "https://fatura.gestao.solar/f/abc.pdf", "nome": "fatura-11-2026.pdf"}})
    assert r.json()["enviado"] is True and baixados == ["https://fatura.gestao.solar/f/abc.pdf"]
    (p,) = mandados[1:]
    assert (p["tipo"], p["arquivo"], p["filename"], p["mime"], p["texto"]) == (
        "document", b"%PDF-1.7 fatura", "fatura-11-2026.pdf", "application/pdf", "Sua fatura.")

    async def nao_baixou(url):
        return None
    monkeypatch.setattr(mf, "_baixar", nao_baixou)                             # o PDF não veio: nada sai, e diz
    r = http.post(URL, headers=H, json={"pessoa": u.apelido, "texto": "Sua fatura.",
                                        "documento": {"url": "https://fatura.gestao.solar/f/abc.pdf", "nome": "f.pdf"}})
    assert r.json()["enviado"] is False and "PDF" in r.json()["motivo"] and len(mandados) == 2


def test_endereco_de_fora_do_minhafatura_e_recusado(http, db, mandados):
    u = _cliente(db)
    _escreveu(db, u)
    for url in ("https://outro.site/f.pdf", "http://fatura.gestao.solar/f.pdf", "https://fatura.gestao.solar.x.io/f",
                "https://169.254.169.254/latest"):
        for campo in ({"link": {"url": url, "titulo": "Ver"}}, {"documento": {"url": url, "nome": "f.pdf"}}):
            assert http.post(URL, headers=H, json={"pessoa": u.apelido, "texto": "x", **campo}).status_code == 400, url
    assert len(mandados) == 1


def test_o_que_nao_sai_volta_como_nao_enviado_com_o_motivo(http, db, mandados):
    corpo = lambda u: {"pessoa": u if isinstance(u, str) else u.apelido, "texto": "Sua fatura."}   # noqa: E731
    nao = lambda u: http.post(URL, headers=H, json=corpo(u)).json()                                 # noqa: E731
    assert nao("ninguem") == {"enviado": False, "motivo": mf.SEM_CONTA}
    assert nao(_cliente(db, "sem.liberar", minhafatura_liberado=False))["motivo"] == mf.SEM_CONTA
    assert nao(_cliente(db, "desligado", ativo=False))["motivo"] == mf.SEM_CONTA
    assert "celular" in nao(_cliente(db, "sem.celular", telefone=None))["motivo"]
    u = _cliente(db, "calado")
    assert nao(u) == {"enviado": False, "motivo": mf.FORA_DA_JANELA}           # nunca escreveu ao bot
    _escreveu(db, u, ha=timedelta(hours=25))
    assert nao(u)["motivo"] == mf.FORA_DA_JANELA                               # escreveu, mas há mais de 24 h
    _escreveu(db, u, ha=timedelta(minutes=5), resultado="automacao")
    assert nao(u)["motivo"] == mf.FORA_DA_JANELA                               # aviso automático não abre a janela
    assert len(mandados) == 1                                                  # até aqui o gateway nem foi chamado
    _escreveu(db, u)
    mandados[0].update(ok=False, erro="(#131047) Re-engagement message")       # a Meta recusou
    r = nao(u)
    assert r["enviado"] is False and "131047" in r["motivo"]
    mandados[0].update(ok=True, erro_de_rede=whatsapp.GatewayIndisponivel("gateway fora do ar"))
    r = nao(u)
    assert r["enviado"] is False and "gateway fora do ar" in r["motivo"]
    e = db.get(Empresa, u.empresa_id)                                          # a empresa desligada para de mandar
    e.ativa = False
    db.commit()
    mandados[0].pop("erro_de_rede")
    assert nao(u)["motivo"] == mf.SEM_CONTA


def test_o_download_so_aceita_pdf_e_ate_o_teto(monkeypatch):
    import asyncio

    import httpx

    def cliente(resposta):
        class C:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url):
                if isinstance(resposta, Exception):
                    raise resposta
                return resposta
        return lambda **kw: C()
    for resposta, bom in ((httpx.Response(200, content=b"%PDF-1.4 ok"), True),
                          (httpx.Response(200, content=b"<html>entre</html>"), False),
                          (httpx.Response(302, headers={"location": "https://outro.site/"}), False),
                          (httpx.Response(200, content=b"%PDF-" + b"0" * mf.TETO_PDF), False),
                          (httpx.ConnectError("fora"), False)):
        monkeypatch.setattr(mf.httpx, "AsyncClient", cliente(resposta))
        assert (asyncio.run(mf._baixar("https://fatura.gestao.solar/f.pdf")) is not None) is bom
