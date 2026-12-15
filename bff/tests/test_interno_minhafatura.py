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
    assert r.status_code == 200 and {"enviado": True, "motivo": None}.items() <= r.json().items()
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
    assert {"enviado": False, "motivo": mf.SEM_CONTA}.items() <= nao("ninguem").items()
    assert nao(_cliente(db, "sem.liberar", minhafatura_liberado=False))["motivo"] == mf.SEM_CONTA
    assert nao(_cliente(db, "desligado", ativo=False))["motivo"] == mf.SEM_CONTA
    assert "celular" in nao(_cliente(db, "sem.celular", telefone=None))["motivo"]
    u = _cliente(db, "calado")
    assert {"enviado": False, "motivo": mf.FORA_DA_JANELA}.items() <= nao(u).items()           # nunca escreveu ao bot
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


# ---------- o acesso criado pela ficha do minhaFatura ----------
ACESSO = "/api/v1/interno/minhafatura/acesso"


def _gerente(db):
    g = _cliente(db, "gerente.um", telefone="+5511999990009")
    g.perfil = Perfil.GESTOR_EMPRESA
    db.commit()
    return g


def test_acesso_cria_a_conta_com_a_senha_padrao_e_a_troca_obrigatoria(http, db, monkeypatch):
    from app.core.security import conferir_senha
    monkeypatch.setattr(get_settings(), "minhafatura_senha_provisoria", "provisoria-1#")
    g = _gerente(db)
    corpo = {"nome": "João da Padaria Ávila", "celular": "(11) 98888-0001", "por": "gerente.um"}
    assert http.post(ACESSO, json=corpo).status_code == 401                       # sem a chave do minhaFatura
    r = http.post(ACESSO, json=corpo, headers=H)
    assert r.status_code == 200 and r.json() == {"apelido": "joao.avila", "criada": True}, r.text
    u = db.query(User).filter_by(apelido="joao.avila").one()
    assert (u.perfil, u.empresa_id, u.telefone, u.minhafatura_liberado, u.trocar_senha, u.bot_minhafatura) == (
        Perfil.CLIENTE, g.empresa_id, "+5511988880001", True, True, True)
    assert conferir_senha("provisoria-1#", u.senha_hash)
    # de novo com o mesmo celular: a mesma conta, nada criado; homônimo com outro celular ganha número
    assert http.post(ACESSO, json=corpo, headers=H).json() == {"apelido": "joao.avila", "criada": False}
    r = http.post(ACESSO, json={**corpo, "celular": "11988880002"}, headers=H)
    assert r.json() == {"apelido": "joao.avila2", "criada": True}, r.text


def test_acesso_recusa_sem_senha_padrao_quem_nao_e_gerente_e_celular_de_outra_empresa(http, db, monkeypatch):
    _gerente(db)
    corpo = {"nome": "Maria Souza", "celular": "11988880003", "por": "gerente.um"}
    assert http.post(ACESSO, json=corpo, headers=H).status_code == 503            # sem a senha configurada
    monkeypatch.setattr(get_settings(), "minhafatura_senha_provisoria", "provisoria-1#")
    _cliente(db, "cliente.um")
    assert http.post(ACESSO, json={**corpo, "por": "cliente.um"}, headers=H).status_code == 403
    assert http.post(ACESSO, json={**corpo, "por": "ninguem"}, headers=H).status_code == 403
    outra = Empresa(nome="Outra Locadora")
    db.add(outra)
    db.commit()
    db.add(User(apelido="de.fora", nome="De Fora", perfil=Perfil.CLIENTE, empresa_id=outra.id, telefone="+5511988880003"))
    db.commit()
    r = http.post(ACESSO, json=corpo, headers=H)
    assert r.status_code == 409 and "de.fora" not in r.text, r.text
    assert db.query(User).filter_by(apelido="maria.souza").first() is None


def test_a_senha_provisoria_nao_recebe_o_passe_do_minhafatura_antes_de_ser_trocada(http, db, monkeypatch):
    from app.core.security import conferir_senha, gerar_hash_senha
    from app.services import login_externo
    monkeypatch.setattr(login_externo, "assinar_login", lambda *a, **k: "passe")
    u = _cliente(db, "joao.avila", senha_hash=gerar_hash_senha("provisoria-1#"), trocar_senha=True)
    url, volta = "/api/sessao/minhafatura/com-senha", get_settings().minhafatura_web_url + "/"
    corpo = {"apelido": "joao.avila", "senha": "provisoria-1#", "volta": volta}
    r = http.post(url, json=corpo)
    assert r.status_code == 200 and r.json()["trocar_senha"] is True and r.json()["url"] == "", r.text
    assert http.post(url, json={**corpo, "senha_nova": "curta"}).status_code == 400
    assert http.post(url, json={**corpo, "senha_nova": "provisoria-1#"}).status_code == 400
    r = http.post(url, json={**corpo, "senha_nova": "so-minha-123"})
    assert r.status_code == 200 and r.json()["url"].endswith("#assercao=passe"), r.text
    db.refresh(u)
    assert u.trocar_senha is False and conferir_senha("so-minha-123", u.senha_hash)
    assert http.post(url, json=corpo).status_code == 401                          # a provisória morreu


# ---------- o aviso da operação ao gerente (15/12/2026): push do aplicativo e, na janela, WhatsApp ----------
def test_o_aviso_sai_pelo_push_do_aplicativo_e_pelo_whatsapp_na_janela(http, db, mandados, monkeypatch):
    from app.models.permissao import Dispositivo
    from app.services import push

    pushes = []

    async def enviar(tokens, titulo, corpo, dados=None, *, evento_em):
        pushes.append((tokens, titulo, corpo, dados))
        return push.Resultado(enviados=len(tokens), invalidos=["ExponentPushToken[morto]"])
    monkeypatch.setattr(push, "enviar", enviar)
    u = _cliente(db, "gerente.um")
    corpo = {"pessoa": u.apelido, "titulo": "Comprovante para conferir", "texto": "Maria: valor diferente da fatura.",
             "link": {"url": "https://fatura.gestao.solar/funil?funil=pagamentos", "titulo": "Abrir o funil"}}
    A = "/api/v1/interno/minhafatura/avisar"
    assert http.post(A, json=corpo, headers={"X-Sistema": "minhafatura", "X-Chave-Interna": "errada"}).status_code == 401
    # sem aparelho e fora da janela: nada sai, e a resposta diz por quê (nunca "avisado" sem ter saído)
    r = http.post(A, json=corpo, headers=H).json()
    assert (r["push"], r["whatsapp"]) == (0, False) and "sem aparelho" in r["motivo"] and len(mandados) == 1
    # com o aplicativo: o push sai mesmo fora da janela, e o token morto é apagado
    db.add_all([Dispositivo(user_id=u.id, token="ExponentPushToken[vivo]"), Dispositivo(user_id=u.id, token="ExponentPushToken[morto]")])
    db.commit()
    r = http.post(A, json=corpo, headers=H).json()
    assert r == {"push": 2, "whatsapp": False, "motivo": None} and pushes[0][1:3] == ("Comprovante para conferir", "Maria: valor diferente da fatura.")
    assert pushes[0][3] == {"tipo": "minhafatura", "url": "https://fatura.gestao.solar/funil?funil=pagamentos"}
    assert [d.token for d in db.query(Dispositivo)] == ["ExponentPushToken[vivo]"]
    # na janela de 24 h: sai também pelo WhatsApp, com o link
    _escreveu(db, u)
    r = http.post(A, json=corpo, headers=H).json()
    assert r["whatsapp"] is True and mandados[-1]["texto"].endswith("Abrir o funil: https://fatura.gestao.solar/funil?funil=pagamentos")
    assert http.post(A, json={**corpo, "pessoa": "ninguem"}, headers=H).json()["motivo"] == mf.SEM_CONTA
    assert http.post(A, json={**corpo, "link": {"url": "https://outro.site/x", "titulo": "x"}}, headers=H).status_code == 400


def test_fora_da_janela_sai_o_modelo_aprovado_na_meta(http, db, mandados, monkeypatch):
    modelos = []
    monkeypatch.setitem(mf._MODELO_2, "de_novo_em", float("inf"))          # aqui, o modelo só de texto (o com imagem tem o teste dele)

    async def enviar_template(**kw):
        modelos.append(kw)
        return mandados[0]
    monkeypatch.setattr(whatsapp, "enviar_template", enviar_template)
    u = _cliente(db, "calado")
    link = "https://fatura.gestao.solar/f/abc"
    corpo = {"pessoa": u.apelido, "texto": "Sua fatura.",
             "modelo": {"nome": "gs_fatura_do_mes", "parametros": ["Padaria\n Central", "dezembro", "R$ 1.250,00", "15/12", link]}}
    assert {"enviado": True, "motivo": None}.items() <= http.post(URL, headers=H, json=corpo).json().items()
    assert len(mandados) == 1 and modelos[0]["template"] == "gs_fatura_do_mes" and modelos[0]["telefone"] == u.telefone
    assert modelos[0]["parametros"] == ["Padaria Central", "dezembro", "R$ 1.250,00", "15/12", link]
    assert modelos[0]["evento_em"] and modelos[0]["origem"] == "minhafatura"
    mandados[0].update(ok=False, erro="(#131042) pagamento")                   # a Meta recusou: nunca "enviado"
    r = http.post(URL, headers=H, json=corpo).json()
    assert r["enviado"] is False and "131042" in r["motivo"]
    mandados[0].update(ok=True)
    # modelo de fora da lista, link de fora e campo vazio: 400, nada sai
    for troca in ({"nome": "gs_aviso"}, {"parametros": ["a", "b", "c", "d", "https://outro.site/x"]}, {"parametros": ["a", " ", "c", "d", link]}):
        assert http.post(URL, headers=H, json={**corpo, "modelo": {**corpo["modelo"], **troca}}).status_code == 400
    assert len(modelos) == 2
    _escreveu(db, u)                                                           # na janela vai o texto, não o modelo
    assert http.post(URL, headers=H, json=corpo).json()["enviado"] is True
    assert len(modelos) == 2 and mandados[-1]["tipo"] == "text"
    # a Meta aceitou e recusou um segundo depois (forma de pagamento): a resposta espera e diz que não saiu
    db.query(RegistroBot).delete()
    db.commit()

    async def _req(metodo, caminho, **kw):
        assert caminho == "/interno/mensagens/77"
        return {"status": "falhou", "erro_codigo": "131042", "erro_detalhe": "payment issue"}

    async def sem_espera(_):
        return None
    monkeypatch.setattr(whatsapp, "_req", _req)
    monkeypatch.setattr(mf.asyncio, "sleep", sem_espera)
    mandados[0].update(id=77)
    r = http.post(URL, headers=H, json=corpo).json()
    assert r["enviado"] is False and "131042" in r["motivo"]


def test_acesso_com_a_conta_da_ficha_troca_o_celular_dela_e_so_de_cliente_da_empresa(http, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "minhafatura_senha_provisoria", "provisoria-1#")
    g = _gerente(db)
    u = _cliente(db, "loja.um", telefone="+5511988880001")
    u.empresa_id = g.empresa_id
    db.commit()
    corpo = {"nome": "Loja Um", "celular": "(17) 99111-0002", "por": "gerente.um", "apelido": "loja.um"}
    assert http.post(ACESSO, json=corpo, headers=H).json() == {"apelido": "loja.um", "criada": False}
    db.refresh(u)
    assert u.telefone == "+5517991110002"
    # o celular de outra conta e a conta que não é de cliente: 409, nada muda
    assert http.post(ACESSO, json={**corpo, "celular": g.telefone}, headers=H).status_code == 409
    assert http.post(ACESSO, json={**corpo, "apelido": "gerente.um"}, headers=H).status_code == 409


def test_o_envio_devolve_o_numero_e_o_id_e_as_mensagens_dizem_o_estado(http, db, mandados, monkeypatch):
    u = _cliente(db, "rastreado")
    _escreveu(db, u)
    r = http.post(URL, headers=H, json={"pessoa": u.apelido, "texto": "Sua fatura."}).json()
    assert r["enviado"] is True and r["telefone"] == u.telefone and r["como"] == "mensagem de texto"

    async def _req(metodo, caminho, **kw):
        return {"direcao": "saida", "status": "lida", "status_em": "2026-12-15T16:36:00+00:00", "wamid": "wamid.X", "tipo": "text"}
    monkeypatch.setattr(whatsapp, "_req", _req)
    assert http.get("/api/v1/interno/minhafatura/mensagens?ids=7,x", headers=H).json() == [
        {"id": 7, "status": "lida", "status_em": "2026-12-15T16:36:00Z", "erro": None, "wamid": "wamid.X"}]


def test_a_fatura_do_mes_sai_pelo_modelo_com_imagem_e_botao_e_cai_no_de_texto_se_a_meta_recusar(http, db, mandados, monkeypatch):
    pedidos = []

    async def enviar_template(**kw):
        pedidos.append(kw)
        return {"ok": kw["template"] != mf.MODELO_2 or aprovado, "id": len(pedidos), "erro": None if aprovado else "(#132001) não existe"}
    monkeypatch.setattr(whatsapp, "enviar_template", enviar_template)
    monkeypatch.setitem(mf._MODELO_2, "de_novo_em", 0.0)
    u = _cliente(db, "novo.modelo")
    link = "https://fatura.gestao.solar/f/abc123"
    corpo = {"pessoa": u.apelido, "texto": "Sua fatura.", "modelo": {"nome": "gs_fatura_do_mes", "parametros": ["Padaria", "dezembro", "R$ 1,00", "15/12", link]}}
    aprovado = True
    r = http.post(URL, headers=H, json=corpo).json()
    assert r["enviado"] and r["como"] == "modelo gs_fatura_do_mes_2" and len(pedidos) == 1
    assert pedidos[0]["botao_url"] == "abc123" and pedidos[0]["parametros"] == ["Padaria", "dezembro", "R$ 1,00", "15/12"] and pedidos[0]["imagem"].endswith("/img/economia.png")
    aprovado = False                                      # a Meta recusa o novo: sai o de texto, e o novo descansa meia hora
    r = http.post(URL, headers=H, json=corpo).json()
    assert r["enviado"] and r["como"] == "modelo gs_fatura_do_mes" and [p["template"] for p in pedidos[1:]] == [mf.MODELO_2, "gs_fatura_do_mes"]
    http.post(URL, headers=H, json=corpo)
    assert pedidos[-1]["template"] == "gs_fatura_do_mes" and len(pedidos) == 4
