"""Banco em memória e clientes-fantasia dos upstreams.

Nenhum teste bate na API real: além de lento e frágil, um teste que depende de rede passa
ou falha por motivo errado. Os upstreams entram por substituição do módulo `integracoes`.
"""

import os

# ANTES de qualquer `app.*`: o `.env` desta máquina aponta para o banco de PRODUÇÃO, e o que
# abre `SessionLocal` por conta própria (a tarefa de fundo do bot, por exemplo) escrevia lá.
# Em 10/2026 cada rodada da suíte deixava um "oi" do +5516999998888 no Log do bot. Banco
# vazio em memória: o que escapar do `db` abaixo quebra o teste, em vez de gravar em produção.
os.environ["DATABASE_URL"] = "sqlite://"
# A chave de cifra também é DA SUÍTE, gerada a cada rodada: com a do `.env` (a de produção), três
# testes do bot só passavam nesta máquina — e o teste não tem por que tocar segredo de produção.
from cryptography.fernet import Fernet  # noqa: E402

os.environ["GS_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
# E o resto do que o `.env` traz de produção (avaliação 20): a chave que assina as sessões — a de
# lá, com que um token de teste valeria na API real — e os endereços do meuWatt e do meuPlano: um
# teste que esqueça de substituir o cliente bate numa porta fechada desta máquina, não na produção.
import secrets  # noqa: E402

os.environ["GS_JWT_SECRET"] = secrets.token_urlsafe(32)
os.environ["MEUWATT_API_URL"] = os.environ["MEUPLANO_API_URL"] = "http://127.0.0.1:9"
# A verificação em duas etapas (R12) fica DESLIGADA na suíte: os testes de login conferem o portão, o token e a
# asserção; os da própria verificação (`test_sessoes_e_duas_etapas.py`) a ligam de volta.
os.environ["GS_2FA_DESLIGADA"] = "1"

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.core.db import Base  # noqa: E402
from app.core.db import engine as _engine  # noqa: E402

assert _engine.url.get_backend_name() == "sqlite", "a suíte abriria o banco do .env (produção)"
from app.core.config import get_settings  # noqa: E402

assert get_settings().meuplano_api_url == "http://127.0.0.1:9", "a suíte leria o .env (produção)"
from app.core.security import gerar_hash_senha  # noqa: E402
from app.models.plant import PlantLink  # noqa: E402
from app.models.user import Perfil, User  # noqa: E402


@pytest.fixture(autouse=True)
def _gateway_sem_espera(monkeypatch):
    """Nos testes, o gateway de WhatsApp não existe: tentar de novo sem esperar de verdade
    (em produção, `ESPERAS_S` cobre a falha passageira de DNS)."""
    from app.clients import whatsapp

    monkeypatch.setattr(whatsapp, "ESPERAS_S", (0.0, 0.0))


@pytest.fixture(autouse=True)
def _memoria_do_bot_limpa():
    """O bot guarda em memória (por id de conta) a ação esperando senha, as senhas erradas e
    a lista de usinas do meuWatt. Cada teste tem banco novo e os ids recomeçam: sem limpar,
    o que um teste deixou valeria para a conta de mesmo id do seguinte."""
    from app.services import assistente, assistente_catalogo, assistente_fotos, assistente_geracao, assistente_helper, assistente_pdf
    from app.services import assistente_minhafatura, assistente_series, assistente_zelador

    for guardado in (assistente_fotos._RECEBIDAS, assistente_pdf._ESPERANDO, assistente_pdf._ZONA_ATE, assistente_pdf._AVISAR, assistente_pdf._RECEBIDOS,
                     assistente_helper.PENDENTES, assistente_helper._ERROS, assistente_helper._BLOQUEIO,
                     assistente_helper._CONFERENCIAS, assistente_helper._CONFIRMADAS, assistente_helper._CANCELADAS,
                     assistente_geracao._USINAS_MW, assistente._ATENDIDAS, assistente._ESPERAM_A_VEZ, assistente._SOLTAS,
                     # a trava por número presa ao laço de eventos do teste anterior estoura no seguinte
                     assistente._TRAVAS, assistente_catalogo._CACHE, assistente_series._APELIDOS,
                     assistente_series._GRANDEZAS, assistente_series._STRINGS, assistente_series._COMUNICACAO,
                     assistente_series._GERACAO, assistente_zelador._PERGUNTA, assistente_zelador._DITO,
                     assistente_zelador._CONFERIDO, assistente_minhafatura._CATALOGO, assistente_minhafatura._QUEM):
        guardado.clear()
    assistente_helper._VPN = None                     # a VPN conferida num teste não vale no seguinte
    yield


@pytest.fixture(autouse=True)
def _id_das_usinas_esquecido():
    """`api/v1/paradas` guarda o id do meuWatt por slug, em memória. Cada teste tem os seus
    upstreams de mentira: o id que um deixou não vale para o seguinte."""
    from app.api.v1 import paradas

    paradas._ID_NO_MEUWATT.clear()
    yield


@pytest.fixture
def db():
    # UMA conexão para todas as threads (o TestClient roda a rota em outra): sem o StaticPool, um commit no meio da
    # requisição (a guarda grava o uso da sessão, R4) devolvia a conexão e a consulta seguinte caía num banco vazio
    from sqlalchemy.pool import StaticPool
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    try:
        yield sessao
    finally:
        sessao.close()
        Base.metadata.drop_all(engine)


@pytest.fixture
def administrador(db):
    u = User(
        apelido="admin",
        email="admin@gestaosolar.local",
        nome="Admin",
        perfil=Perfil.ADMINISTRADOR,
        senha_hash=gerar_hash_senha("admin-1234"),
    )
    db.add(u)
    db.commit()
    return u


@pytest.fixture
def atendente(db):
    u = User(
        apelido="atendimento",
        email="atendimento@gestaosolar.local",
        nome="Atendimento",
        perfil=Perfil.ATENDIMENTO,
        senha_hash=gerar_hash_senha("atende-1234"),
    )
    db.add(u)
    db.commit()
    return u


@pytest.fixture
def usinas(db):
    """Duas usinas conciliadas, para testar a regra de dono único."""
    a = PlantLink(mw_plant_slug="porto-ferreira", mp_usina_id=1, nome="Porto Ferreira")
    b = PlantLink(mw_plant_slug="ribeirao-bonito", mp_usina_id=2, nome="Ribeirão Bonito")
    db.add_all([a, b])
    db.commit()
    return a, b
