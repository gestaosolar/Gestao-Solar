"""A sonda de rotas.

Ela existe para separar quatro coisas que, sem ela, chegam ao gestor como o mesmo silêncio:
a rota que respondeu, a que sumiu do produto, a que não pôde ser testada por falta de um
parâmetro, e a que decidimos não chamar. Confundir qualquer duas delas manda alguém
investigar a coisa errada — daí os testes serem, quase todos, sobre a classificação.
"""

from datetime import date

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app.core import cripto
from app.models.integracao import Integracao, IntegracaoEvento, Produto
from app.services import sonda

BASE = "https://api.meuwatt.test"
MW = "mw_pat_1xNq7BRe4VjtKjjVeAKiQDOPhoccF47X00gaAL"


@pytest.fixture(autouse=True)
def _chave_de_teste(monkeypatch):
    chave = Fernet.generate_key()
    monkeypatch.setattr(cripto, "_fernet", lambda: Fernet(chave))


#: A empresa com que se sonda: a plataforma não tem token (regra do dono, 23/10/2026).
EMPRESA = 1


@pytest.fixture
def conectado(db):
    """Uma ponte da EMPRESA com o meuWatt já conectada por token."""
    from app.models.empresa import Empresa

    db.add(Empresa(id=EMPRESA, nome="Empresa da sonda"))
    linha = Integracao(
        produto=Produto.MEUWATT,
        base_url=BASE,
        token_cifrado=cripto.cifrar(MW),
        token_prefixo="mw_pat_1xNq",
        ativa=True,
        empresa_id=EMPRESA,
    )
    db.add(linha)
    db.commit()
    return linha


#: A forma de `/reports/portal` como o meuWatt responde — medida em 05/09/2026: envelope
#: `{plants, reports}`, 7 fechamentos, e só 2 deles com arquivo publicado. O fechamento sem
#: `files` vem PRIMEIRO de propósito: é o estado real, e é o que prova que a conferência
#: procura um item que resolva o caminho em vez de julgar pelo primeiro da lista.
PORTAL_COMO_HOJE = {
    "plants": [{"slug": "porto-ferreira"}],
    "reports": [
        {
            "id": 33, "plant_slug": "porto-ferreira", "name": "Maio/2026",
            "period": "MENSAL", "date_from": "2026-05-01", "date_to": "2026-05-31",
            "sent_at": "2026-06-03T12:00:00Z", "files": [],
        },
        {
            "id": 35, "plant_slug": "porto-ferreira", "name": "Agosto/2026",
            "period": "MENSAL", "date_from": "2026-08-01", "date_to": "2026-08-31",
            "sent_at": "2026-09-05T12:00:00Z",
            "files": [
                {"kind": "geracao", "filename": "geracao.pdf", "size_bytes": 2686172,
                 "content_type": "application/pdf", "uploaded_at": "2026-09-05T11:00:00Z"},
            ],
        },
    ],
}


#: As opções de "Baixar dados" como o meuWatt as devolve — recortadas de Porto Ferreira em
#: 05/09/2026, com os três caminhos que a rota declara em `campos_exigidos`: a chave do
#: inversor (sem ela a tela abre sem ninguém para escolher), o orçamento de células (sem ele
#: a tela não impede o pedido grande demais) e a data a partir da qual o acervo fino existe.
OPCOES_COMO_HOJE = {
    "plant": {"id": 9378, "slug": "porto-ferreira", "name": "Porto Ferreira",
              "capacity_kwp": 7402.5},
    "skids": [{"id": 1, "name": "SKID-01", "capacity_kwp": 1500.2,
               "slots": [{"key": "slot:170", "label": "Inv 13",
                          "serial_number": "GR2579042017", "capacity_kwp": 375.06}]}],
    "estacao": {"disponivel": True, "colunas": {"poa": True}, "temp_ambiente_rele": True},
    "fronteira": {"leitores": [{"id": 14, "name": "Leitor SKID 1"}]},
    "sistema": {"pr": True, "produtividade": True},
    "retencao": {"snapshots_desde": "2026-03-06", "ssu_desde": "2024-09-05"},
    "limites": {"native": 7, "5m": 31, "15m": 92, "1h": 366, "1d": 366,
                "max_celulas": 2000000},
}


#: `/shadow-breakdowns/queue` como o meuWatt respondeu em 24/10/2026 (Porto Ferreira,
#: 21–23/10), recortado a uma linha.
FILA_COMO_HOJE = {
    "run": {"run_id": 89, "plant_id": 9378, "plant_slug": "porto-ferreira",
            "window_start": "2026-02-01T03:00:00Z", "window_end": "2026-10-24T14:16:46Z",
            "detector_version": "v12", "status": "ok"},
    "rows": [{"id": 127275, "plant_id": 9378, "slot_id": 170, "slot_label": "Inv 23",
              "stopped_at": "2026-10-23T11:30:00Z", "resolved_at": "2026-10-23T11:36:00Z",
              "resolution_reason": "production_resumed", "cause": "zero_active_power",
              "materiality": "material", "off_minutes": 6, "shadow_loss_kwh": 1.2,
              "loss_method": "peer", "group_id": 7}],
    "groups": [],
    "fleet_by_transformer": {},
}


def _tudo_responde(mock):
    """O caminho feliz: as duas rotas de descoberta e o resto em cima do slug achado."""
    mock.get(f"{BASE}/auth/me").respond(
        200, json={"name": "Fulano", "email": "fulano@empresa.com.br"}
    )
    mock.get(f"{BASE}/plants").respond(200, json=[{"slug": "porto-ferreira", "name": "Porto", "id": 9378}])
    # A lista de slots antes do curinga (o respx casa na ordem de registro): é dela que
    # sai o `slot_id` da rota de detalhe — sem um item com `id`, a dependente fica pulada.
    mock.get(f"{BASE}/plants/porto-ferreira/slots").respond(
        200, json=[{"id": 1, "label": "INV-01"}]
    )
    # Também antes do curinga, e pelo mesmo motivo: a rota de opções declara `campos_exigidos`,
    # então `{"total_generation_kwh": …}` a pintaria de VERMELHO por culpa do teste — e o
    # caminho feliz deixaria de ser feliz sem que nada estivesse errado no produto.
    mock.get(f"{BASE}/plants/porto-ferreira/exports/raw/options").respond(
        200, json=OPCOES_COMO_HOJE
    )
    # O balanço de energia (o do bot) também declara `campos_exigidos`: a forma de 17/11/2026.
    mock.get(f"{BASE}/plants/porto-ferreira/energy-balance").respond(200, json={
        "skids": [{"skid": "SKID-02", "inversores_kwh": 0.0, "medidor_kwh": 7704.9}], "total": {"skid": "Total"},
        "parecer": [{"tom": "problema", "texto": "SKID-02: o skid GEROU sem comunicar"}]})
    # E o cabeçalho da usina, que declara o `id` (o detector de paradas pede o id numérico).
    mock.get(f"{BASE}/plants/porto-ferreira").respond(
        200, json={"id": 9378, "slug": "porto-ferreira", "name": "Porto Ferreira"}
    )
    mock.route(url__startswith=f"{BASE}/plants/porto-ferreira").respond(
        200, json={"total_generation_kwh": 120.5}
    )
    # As empresas de O&M de lá — a forma medida em 28/09/2026, direto na produção.
    mock.get(f"{BASE}/enterprises").respond(
        200,
        json=[{"id": 1, "name": "SplendorOEM", "cnpj": "09.220.001/0001-16",
               "active": True, "third_party": False, "plants_count": 6,
               "employees_count": 20}],
    )
    mock.get(f"{BASE}/admin/users").respond(200, json=[{"id": 1, "email": "a@b.com"}])
    mock.get(f"{BASE}/admin/user-plants").respond(200, json=[{"user_id": 1, "plant_id": 1}])
    mock.get(f"{BASE}/reports/portal").respond(200, json=PORTAL_COMO_HOJE)
    # O assistente do WhatsApp: irradiação diária.
    mock.get(f"{BASE}/grandezas/series").respond(200, json={"timestamps": [], "series": []})
    # A fila do detector de paradas — a forma medida em Porto Ferreira em 24/10/2026.
    mock.get(f"{BASE}/shadow-breakdowns/queue").respond(200, json=FILA_COMO_HOJE)
    # A classificação de paradas pelo bot: o par detector × ao vivo e a cascata de opções.
    mock.get(f"{BASE}/shadow-breakdowns/compare").respond(200, json={"pairs": [], "live_suppressed_rows": []})
    mock.get(f"{BASE}/breakdown-options").respond(200, json={
        "motivo": [{"id": 1, "label": "Falta de rede", "parent_ids": [], "is_external": True}],
        "origem": [{"id": 10, "label": "Concessionária", "parent_ids": [1], "is_external": False}],
        "causa": [], "causa_raiz": []})
    # MICRO: a forma medida em 28/09/2026 — envelope `{plants, errors}` no catálogo e lista
    # na raiz nos alertas (vazia é o normal: nenhuma micro usina parada).
    mock.get(f"{BASE}/micro/plants").respond(
        200, json={"plants": [{"id": 1, "name": "UFV Sitio", "stations": []}], "errors": []}
    )
    mock.get(f"{BASE}/micro/alerts").respond(200, json=[])


@respx.mock
async def test_caminho_feliz_exercita_todas_e_passa(db, conectado):
    _tudo_responde(respx.mock)

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    assert v.ok
    assert all(r.situacao == "ok" for r in v.rotas if r.situacao not in ("nao_sondada",))
    # Nenhuma pulada: `/plants` entregou o slug para as que dependem dele.
    assert not [r for r in v.rotas if r.situacao == "pulada"]


@respx.mock
async def test_o_slug_descoberto_alimenta_as_rotas_seguintes(db, conectado):
    """A ordem do catálogo é funcional, não estética: `/plants` precisa vir antes."""
    _tudo_responde(respx.mock)

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    detalhe = next(r for r in v.rotas if r.chave == "mw.slots")
    assert "porto-ferreira" in detalhe.caminho and "{slug}" not in detalhe.caminho


@respx.mock
async def test_sem_slug_as_dependentes_ficam_puladas_e_nao_falhadas(db, conectado):
    """Uma lista vazia de usinas não é falha das rotas de usina — elas não chegaram a ser
    chamadas. Reportá-las como vermelhas mandaria investigar doze rotas saudáveis."""
    respx.mock.get(f"{BASE}/auth/me").respond(200, json={"email": "f@e.com"})
    respx.mock.get(f"{BASE}/plants").respond(200, json=[])
    respx.mock.get(f"{BASE}/admin/users").respond(200, json=[])
    respx.mock.get(f"{BASE}/admin/user-plants").respond(200, json=[])
    # O portal não depende do slug — ele é exercitado mesmo sem usina nenhuma, e responde
    # o acervo vazio, que é o estado coerente com esta conta.
    respx.mock.get(f"{BASE}/reports/portal").respond(200, json={"plants": [], "reports": []})
    # O MICRO também não depende de slug: catálogo vazio e nenhum alerta, coerente com a conta.
    respx.mock.get(f"{BASE}/micro/plants").respond(200, json={"plants": [], "errors": []})
    respx.mock.get(f"{BASE}/micro/alerts").respond(200, json=[])
    # Nem as empresas de O&M: elas existem antes de qualquer usina, e é justamente isso
    # que uma conta nova enxerga primeiro.
    respx.mock.get(f"{BASE}/enterprises").respond(200, json=[])
    # Nem a cascata de classificação de paradas: é o vocabulário da plataforma, não de uma usina.
    respx.mock.get(f"{BASE}/breakdown-options").respond(200, json={"motivo": [], "origem": [], "causa": [],
                                                                     "causa_raiz": []})

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    dependente = next(r for r in v.rotas if r.chave == "mw.slots")
    assert dependente.situacao == "pulada"
    assert "slug" in dependente.detalhe

    # E a lista vazia aparece escrita, porque é a causa comum de tela vazia sem erro.
    plants = next(r for r in v.rotas if r.chave == "mw.plants")
    assert plants.situacao == "ok" and "sem nenhum item" in plants.detalhe


@respx.mock
async def test_rota_que_sumiu_e_falha_essencial(db, conectado):
    """404 numa rota essencial é o caso que a sonda existe para pegar: token válido,
    conexão verde, e uma tela do app que abriria vazia."""
    _tudo_responde(respx.mock)
    # Mesmo padrão já registrado em `_tudo_responde`: o respx SUBSTITUI a rota no lugar
    # (mantendo a posição antes do curinga) em vez de acrescentar outra — é o que deixa
    # este 404 valer sem que o curinga de `/plants/porto-ferreira*` o engula.
    respx.mock.get(f"{BASE}/plants/porto-ferreira/slots").respond(404, json={"detail": "sumiu"})

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    alvo = next(r for r in v.rotas if r.chave == "mw.slots")
    assert alvo.situacao == "falhou" and alvo.status == 404
    # A frase do produto é repassada, não reescrita.
    assert alvo.detalhe == "sumiu"
    assert not v.ok


@respx.mock
async def test_falha_secundaria_nao_derruba_a_ponte(db, conectado):
    """Faturas fora do ar é um recurso a menos, não uma ponte quebrada — e a diferença
    muda o que o gestor faz a seguir."""
    respx.mock.get(f"{BASE}/plants/porto-ferreira/utility-bills").respond(500)
    _tudo_responde(respx.mock)

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    assert v.ok
    assert "secundárias" in v.detalhe


@respx.mock
async def test_a_fronteira_esta_no_catalogo_e_e_exercitada_com_o_ano(db, conectado):
    """`ssu-readers/monthly-totals` sustenta o 'medido na fronteira', a perda até o ponto
    de entrega e a conciliação com a conta de energia. Sem linha aqui, ela sumiria num
    deploy do meuWatt e o Painel abriria com três blocos escondidos, sem ninguém saber
    por quê. É secundária de propósito: usina sem medidor é estado normal."""
    fronteira = respx.mock.get(f"{BASE}/plants/porto-ferreira/ssu-readers/monthly-totals")
    fronteira.respond(200, json={"year": 2026, "by_month": {"8": 158.1}})
    _tudo_responde(respx.mock)

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    alvo = next(r for r in v.rotas if r.chave == "mw.ssu_mensal")
    assert alvo.situacao == "ok" and not alvo.essencial
    # O ano vem do contexto da varredura, como as datas das outras rotas.
    assert fronteira.calls.last.request.url.params["year"] == str(date.today().year)


@respx.mock
async def test_a_fila_de_paradas_vigia_o_que_a_tela_de_paradas_le(db, conectado):
    """Um `materiality` renomeado não dá erro nenhum na tela: ela passaria a dizer "nenhuma
    parada". A sonda é que tem de ficar vermelha, com o nome do campo."""
    sem_classe = {**FILA_COMO_HOJE, "rows": [
        {k: v for k, v in FILA_COMO_HOJE["rows"][0].items() if k != "materiality"}
    ]}
    _tudo_responde(respx.mock)
    # Depois de `_tudo_responde`: o respx substitui a rota de mesmo padrão no lugar.
    respx.mock.get(f"{BASE}/shadow-breakdowns/queue").respond(200, json=sem_classe)

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    fila = next(r for r in v.rotas if r.chave == "mw.shadow_queue")
    assert fila.situacao == "falhou" and "rows[].materiality" in fila.detalhe
    assert fila.essencial and not v.ok


@respx.mock
async def test_semana_sem_parada_nao_sai_verde_na_fila(db, conectado):
    """Semana sem parada é normal — mas a rodada não conferiu a forma de linha nenhuma."""
    _tudo_responde(respx.mock)
    respx.mock.get(f"{BASE}/shadow-breakdowns/queue").respond(
        200, json={**FILA_COMO_HOJE, "rows": []}
    )

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    assert next(r for r in v.rotas if r.chave == "mw.shadow_queue").situacao == "parcial"


@respx.mock
async def test_o_id_da_usina_que_o_detector_pede_e_vigiado(db, conectado):
    _tudo_responde(respx.mock)
    respx.mock.get(f"{BASE}/plants/porto-ferreira").respond(200, json={"slug": "porto-ferreira"})

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    usina = next(r for r in v.rotas if r.chave == "mw.plant")
    assert usina.situacao == "falhou" and "id" in usina.detalhe


@respx.mock
async def test_as_rotas_fora_da_varredura_nao_sao_chamadas(db, conectado):
    """Declaradas e não exercitadas, com o motivo. Omiti-las daria a impressão de que a
    lista está completa.

    O exemplo era `mw.portal` até 05/09/2026, quando ela voltou para a varredura (vigiando
    forma). O exemplo passa a ser `mw.portal_arquivo`, que fica fora pela razão que não
    mudou: é o PDF de um cliente, baixado inteiro a cada varredura. Rota com efeito
    colateral de verdade é `mw.login`, que é POST — e também está aqui.
    """
    _tudo_responde(respx.mock)

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    arquivo = next(r for r in v.rotas if r.chave == "mw.portal_arquivo")
    assert arquivo.situacao == "nao_sondada" and arquivo.detalhe
    login = next(r for r in v.rotas if r.chave == "mw.login")
    assert login.situacao == "nao_sondada" and login.detalhe
    # A prova é o que NÃO foi para a rede.
    chamadas = [str(c.request.url) for c in respx.mock.calls]
    assert all("/files/" not in u for u in chamadas)
    assert all("/auth/login" not in u for u in chamadas)


@respx.mock
async def test_a_forma_da_resposta_e_registrada_sem_o_conteudo(db, conectado):
    """Os campos aparecem; os valores, não. A sonda é ferramenta de infraestrutura — não
    tem por que despejar dado de geração de cliente na tela."""
    _tudo_responde(respx.mock)

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    plants = next(r for r in v.rotas if r.chave == "mw.plants")
    assert set(plants.campos) == {"slug", "name", "id"}
    assert plants.itens == 1
    assert "porto-ferreira" not in str(plants.campos)


async def test_sem_conexao_a_sonda_explica_em_vez_de_falhar(db):
    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    assert not v.ok and not v.rotas
    assert "ainda não conectou" in v.detalhe and "Conexões" in v.detalhe


async def test_conexao_por_senha_pede_token(db):
    """O caminho antigo não serve aqui: a sonda usa o token direto, sem sessão a renovar."""
    from app.models.empresa import Empresa

    db.add(Empresa(id=EMPRESA, nome="Empresa da sonda"))
    db.add(
        Integracao(
            produto=Produto.MEUPLANO,
            base_url=BASE,
            usuario_servico="servico@empresa.com",
            senha_cifrada=cripto.cifrar("segredo"),
            ativa=True,
            empresa_id=EMPRESA,
        )
    )
    db.commit()

    v = await sonda.varrer(db, Produto.MEUPLANO, EMPRESA)

    assert not v.ok and "token pessoal" in v.detalhe


@respx.mock
async def test_produto_fora_do_ar_nao_derruba_a_varredura(db, conectado):
    """Uma varredura que estoura na primeira recusa não diria quantas rotas estão fora."""
    respx.mock.route(host="api.meuwatt.test").mock(
        side_effect=httpx.ConnectError("sem rota para o host")
    )

    v = await sonda.varrer(db, Produto.MEUWATT, EMPRESA)

    exercitadas = [r for r in v.rotas if r.situacao in ("ok", "falhou", "pulada")]
    assert exercitadas and not v.ok
    # As duas de descoberta falham de verdade; as dependentes ficam puladas por falta do
    # slug — nunca uma exceção subindo e apagando o relatório inteiro.
    assert next(r for r in v.rotas if r.chave == "mw.plants").situacao == "falhou"


def test_o_catalogo_cobre_o_que_os_clientes_chamam():
    """Uma rota usada em `clients/` e ausente do catálogo é um ponto cego: ela quebraria
    sem a sonda dizer nada. Este teste é o alarme quando alguém adiciona uma e esquece."""
    import inspect

    from app.clients import helper_bot, meuguarda, meuplano, meuwatt, minhafatura

    for modulo, catalogo in (
        (meuwatt, sonda.MEUWATT),
        (meuplano, sonda.MEUPLANO),
        (helper_bot, sonda.HELPER),
        (meuguarda, sonda.MEUGUARDA),
        (minhafatura, sonda.MINHAFATURA),
    ):
        fonte = inspect.getsource(modulo)
        # Só os caminhos fixos: os montados com f-string variável não dão para casar por
        # texto, e é justamente por isso que o catálogo é escrito à mão.
        for rota in catalogo:
            raiz = rota.caminho.split("{")[0].rstrip("/")
            assert raiz in fonte, f"{rota.caminho} não aparece em {modulo.__name__}"


# ----------------------------------------------------------------- o sentido inverso
#
# O teste acima confere catálogo → cliente e passa por PREFIXO: `/api/v1/meuacesso/tasks`
# casa com o fonte mesmo quando o cliente já chama `/tasks/{id}/ficha`, `/tasks/{id}/
# fotos/{fid}` e `/tasks/{id}/pdf/view` sem nenhuma delas constar. Foi assim que cinco
# rotas do meuPlano e uma do meuWatt viveram meses fora da sonda com o alarme "verde".
# Daí o inverso: todo caminho que o cliente monta tem de existir no catálogo.


def _caminhos_do_cliente(modulo) -> set[str]:
    """Os caminhos que o módulo monta, como MOLDES: `{...}` vira `{}`.

    Lidos da árvore sintática, não do texto: string constante que começa com `/` e
    f-string que começa com `/` ou com `{self.base_url}/`. Docstrings e comentários não
    entram — nenhum começa com barra —, então um exemplo citado numa explicação não vira
    falso positivo.
    """
    import ast
    import inspect
    import re

    def molde(no: ast.AST) -> str | None:
        if isinstance(no, ast.Constant) and isinstance(no.value, str):
            return no.value
        if isinstance(no, ast.JoinedStr):
            partes = []
            for pedaco in no.values:
                if isinstance(pedaco, ast.Constant):
                    partes.append(str(pedaco.value))
                else:
                    partes.append("{}")
            return "".join(partes)
        return None

    achados: set[str] = set()

    def visitar(no: ast.AST) -> None:
        texto = molde(no)
        if texto is not None:
            if texto.startswith("{}/"):
                texto = texto[2:]
            if re.match(r"^/[a-z]", texto):
                achados.add(re.sub(r"\{[^}]*\}", "{}", texto))
            # Uma f-string é um caminho só: descer nos pedaços dela renderia "/alerts"
            # e "/slots/" soltos, que não são rota nenhuma.
            return
        for filho in ast.iter_child_nodes(no):
            visitar(filho)

    visitar(ast.parse(inspect.getsource(modulo)))
    return achados


def _moldes_do_catalogo(catalogo) -> set[str]:
    import re

    return {re.sub(r"\{[^}]*\}", "{}", r.caminho) for r in catalogo}


def _fora_do_catalogo(modulo, catalogo) -> set[str]:
    return _caminhos_do_cliente(modulo) - _moldes_do_catalogo(catalogo)


def test_todo_caminho_do_cliente_esta_no_catalogo():
    """Cliente → catálogo, molde a molde. Uma rota nova no cliente sem linha aqui falha
    na hora, com o caminho escrito — não meses depois, na tela do cliente."""
    from app.clients import meuguarda, meuplano, meuwatt

    assert _fora_do_catalogo(meuwatt, sonda.MEUWATT) == set()
    assert _fora_do_catalogo(meuplano, sonda.MEUPLANO) == set()
    assert _fora_do_catalogo(meuguarda, sonda.MEUGUARDA) == set()


def test_a_porta_do_minhafatura_esta_no_catalogo():
    """A porta do bot no minhaFatura, nos dois sentidos (num teste só dela: o de cima para no 1º cliente que falha)."""
    from app.clients import minhafatura

    assert _caminhos_do_cliente(minhafatura) == _moldes_do_catalogo(sonda.MINHAFATURA)


def test_o_inverso_reprova_quando_uma_rota_some_do_catalogo():
    """A prova de que o teste acima pega o esquecimento: tirar UMA linha do catálogo faz
    exatamente o molde dela aparecer como fora."""
    from app.clients import meuplano

    alvo = next(r for r in sonda.MEUPLANO if r.chave == "mp.tarefa_ficha")
    sem_ela = [r for r in sonda.MEUPLANO if r is not alvo]

    assert _fora_do_catalogo(meuplano, sem_ela) == {"/api/v1/meuacesso/tasks/{}/ficha"}


# ── o cronograma do cliente na sonda ────────────────────────────────────────

MP_BASE = "https://api.meuplano.test"
MP = "mp_pat_1xNq7BRe4VjtKjjVeAKiQDOPhoccF47X00gaAL"


@pytest.fixture
def meuplano_conectado(db):
    from app.models.empresa import Empresa

    db.add(Empresa(id=EMPRESA, nome="Empresa da sonda"))
    linha = Integracao(
        produto=Produto.MEUPLANO,
        base_url=MP_BASE,
        token_cifrado=cripto.cifrar(MP),
        token_prefixo="mp_pat_1xNq",
        ativa=True,
        empresa_id=EMPRESA,
    )
    db.add(linha)
    db.commit()
    return linha


@respx.mock
async def test_o_cronograma_sondado_e_o_do_contrato_consolidado(db, meuplano_conectado):
    """A rota de cliente responde 404 para contrato só em rascunho. A sonda tem de escolher
    um contrato COM versão consolidada — senão o vermelho seria culpa da sonda, não do
    produto. Aqui o primeiro contrato da lista é rascunho de propósito."""
    respx.mock.get(f"{MP_BASE}/api/v1/meuacesso/usinas/").respond(
        200, json=[{"id": 7, "name": "Porto Ferreira"}]
    )
    respx.mock.get(f"{MP_BASE}/api/v1/meuacesso/visao-cliente/usinas/7/contratos").respond(
        200,
        json=[
            {"id": 30, "numero": 300, "versao_consolidada": None},
            {"id": 20, "numero": 200, "versao_consolidada": 2},
        ],
    )
    cronograma = respx.mock.get(
        f"{MP_BASE}/api/v1/meuacesso/visao-cliente/usinas/7/cronograma"
    ).respond(200, json={"status": "CONSOLIDATED", "rows": []})
    # o resto do catálogo responde vazio — registrado por ÚLTIMO: o respx casa na ordem
    respx.mock.route(host="api.meuplano.test").respond(200, json={})

    v = await sonda.varrer(db, Produto.MEUPLANO, EMPRESA)

    r = next(r for r in v.rotas if r.chave == "mp.cronograma")
    assert r.situacao == "ok", r.detalhe
    assert cronograma.calls.last.request.url.params["container_id"] == "20"
    # o PDF não é sondado, mas o caminho declarado já é o da visão do cliente
    pdf = next(r for r in v.rotas if r.chave == "mp.pdf_cronograma")
    assert pdf.situacao == "nao_sondada" and "visao-cliente" in pdf.caminho


@respx.mock
async def test_sem_contrato_consolidado_o_cronograma_fica_pulado(db, meuplano_conectado):
    respx.mock.get(f"{MP_BASE}/api/v1/meuacesso/usinas/").respond(200, json=[{"id": 7}])
    respx.mock.get(f"{MP_BASE}/api/v1/meuacesso/visao-cliente/usinas/7/contratos").respond(
        200, json=[{"id": 30, "numero": 300, "versao_consolidada": None}]
    )
    respx.mock.route(host="api.meuplano.test").respond(200, json={})

    v = await sonda.varrer(db, Produto.MEUPLANO, EMPRESA)

    r = next(r for r in v.rotas if r.chave == "mp.cronograma")
    assert r.situacao == "pulada" and "vc_container_id" in (r.detalhe or "")


@respx.mock
async def test_a_lista_de_relatorios_mensais_vazia_nao_sai_verde(db, meuplano_conectado):
    """O DEFEITO: a linha que vigia o relatório mensal não vigiava nada, e dizia `ok`.

    A sonda pergunta pela PRIMEIRA usina do produto, e das 22 do meuPlano só uma tinha
    documento liberado (medido em 06/09/2026 — a primeira da lista é um resto de teste,
    `__E2E_PACOTE_FICHAS__`). Com a lista vazia, os cinco `campos_exigidos` não são olhados:
    um rename de `itens[].id` passaria em verde para sempre, e a aba abriria vazia sem
    ninguém ter sido avisado. Agora a rodada diz que não conferiu.
    """
    respx.mock.get(f"{MP_BASE}/api/v1/meuacesso/usinas/").respond(200, json=[{"id": 7}])
    respx.mock.get(
        f"{MP_BASE}/api/v1/meuacesso/visao-cliente/usinas/7/relatorios-mensais"
    ).respond(200, json={"itens": []})
    respx.mock.route(host="api.meuplano.test").respond(200, json={})

    v = await sonda.varrer(db, Produto.MEUPLANO, EMPRESA)

    r = next(r for r in v.rotas if r.chave == "mp.vc_relatorios_mensais")
    assert r.situacao == "parcial", r.detalhe
    assert "NÃO conferiu a forma" in (r.detalhe or "")
    # nem falha (o produto respondeu 200) nem passe: fora da conta das exercitadas, e a
    # varredura DIZ que houve rodada sem vigilância.
    assert v.ok is True
    assert "não foi conferida nesta rodada" in v.detalhe
    # e o detalhe segue mandando na rota seguinte: sem id colhido, ela fica pulada.
    seguinte = next(r for r in v.rotas if r.chave == "mp.vc_relatorio_mensal")
    assert seguinte.situacao == "pulada"


@respx.mock
async def test_com_um_relatorio_liberado_a_forma_e_conferida_de_verdade(db, meuplano_conectado):
    """E quando vem item, a linha volta a ser vigilância: os cinco campos são conferidos e o
    id colhido é o de um documento LIBERADO (`captura_exige='liberado_em'`)."""
    respx.mock.get(f"{MP_BASE}/api/v1/meuacesso/usinas/").respond(200, json=[{"id": 7}])
    respx.mock.get(
        f"{MP_BASE}/api/v1/meuacesso/visao-cliente/usinas/7/relatorios-mensais"
    ).respond(
        200,
        json={"itens": [{"id": 61, "usina_id": 19, "competencia": "2026-08",
                         "tipo": "executivo", "liberado_em": "2026-09-06T16:18:46"}]},
    )
    detalhe = respx.mock.get(
        f"{MP_BASE}/api/v1/meuacesso/visao-cliente/relatorios-mensais/61"
    ).respond(200, json={"dados": {"cabecalho": {"usina": "Porto Ferreira"},
                                   "cronograma": None, "pareceres": {}, "problemas": {},
                                   "pendencias": []}, "texto": "..."})
    respx.mock.route(host="api.meuplano.test").respond(200, json={})

    v = await sonda.varrer(db, Produto.MEUPLANO, EMPRESA)

    r = next(r for r in v.rotas if r.chave == "mp.vc_relatorios_mensais")
    assert r.situacao == "ok" and "5 campos" in (r.detalhe or "")
    assert detalhe.called
    # a prova de que a linha VIGIA: renomear um campo do item pinta vermelho com o nome.
    respx.mock.get(
        f"{MP_BASE}/api/v1/meuacesso/visao-cliente/usinas/7/relatorios-mensais"
    ).respond(
        200,
        json={"itens": [{"id": 61, "usina_id": 19, "mes": "2026-08",
                         "tipo": "executivo", "liberado_em": "2026-09-06T16:18:46"}]},
    )
    v2 = await sonda.varrer(db, Produto.MEUPLANO, EMPRESA)
    r2 = next(r for r in v2.rotas if r.chave == "mp.vc_relatorios_mensais")
    assert r2.situacao == "falhou" and "itens[].competencia" in (r2.detalhe or "")
