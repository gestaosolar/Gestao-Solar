"""A caixa pessoal (01/12/2026): o WhatsApp de cada pessoa é só dela.

Cada teste prova um caminho por onde o conteúdo vazaria: o bot, o evento cru, a tela de saúde, a porta interna com o
id de outra pessoa, a chave de outra pessoa. Os que dizem "reprova" quebram de propósito e conferem que o teste pega.
"""

import json
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from gateway.api import interno
from gateway.core import cripto
from gateway.core.db import get_db
from gateway.meta import graph
from gateway.models.conta import Conta
from gateway.models.mensagem import ContatoDaCaixa, Mensagem
from gateway.services import caixa, notificacao_bff, recebimento

PESSOAL = "1111222233334444"
DO_BOT = "1352387357947608"
DONA, OUTRA = 41, 42
SEGREDO = "o cadeado abre com 3262"
CHAVE = {"X-Chave-Interna": "chave-interna-de-teste"}


@pytest.fixture
def conta(db):
    c = Conta(phone_number_id=PESSOAL, waba_id="w1", gs_user_id=DONA, empresa_id=1,
              token_cifrado=cripto.cifrar("EAA-token-do-numero"), estado="conectada")
    db.add(c)
    db.commit()
    caixa.liberar(db, DONA, PESSOAL, "5516988887777", True)   # o contato dos testes: a dona liberou (02/01/2027)
    return c


@pytest.fixture
def cliente(db):
    app = FastAPI()
    app.include_router(interno.router)
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def _chega(db, numero=PESSOAL, wamid="wamid.P1", texto=SEGREDO, quando=None):
    corpo = {"entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": numero},
        "contacts": [{"wa_id": "5516988887777", "profile": {"name": "Fornecedor"}}],
        "messages": [{"from": "5516988887777", "id": wamid, "timestamp": str(int((quando or datetime.now(UTC)).timestamp())),
                      "type": "text", "text": {"body": texto}}]}}]}]}
    evento = recebimento.guardar(db, corpo)
    recebimento.processar(db, evento)
    return evento


def test_a_mensagem_do_numero_pessoal_fica_cifrada_e_fora_do_evento_cru(db, conta):
    evento = _chega(db)
    m = db.scalar(select(Mensagem))
    assert m.gs_user_id == DONA and m.texto is None and m.nome_perfil is None
    assert SEGREDO not in (m.conteudo_cifrado or "")
    db.refresh(evento)
    assert SEGREDO not in json.dumps(evento.corpo) and "Fornecedor" not in json.dumps(evento.corpo)
    assert caixa.ler(db, DONA, [m.id])[0]["texto"] == SEGREDO


def test_a_chave_de_outra_pessoa_nao_abre(db, conta):
    _chega(db)
    m = db.scalar(select(Mensagem))
    with pytest.raises(cripto.SegredoInvalido):
        cripto.decifrar_da_pessoa(OUTRA, m.conteudo_cifrado)


def test_o_numero_do_bot_continua_em_claro_e_vai_ao_bot(db, conta):
    _chega(db, numero=DO_BOT, wamid="wamid.B1", texto="oi bot")
    m = db.scalar(select(Mensagem))
    assert m.gs_user_id is None and m.texto == "oi bot"


async def test_a_caixa_nunca_vai_ao_bot(db, conta, monkeypatch):
    _chega(db)
    _chega(db, numero=DO_BOT, wamid="wamid.B1", texto="oi bot")
    enviados = []

    class Cliente:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, json, headers):
            enviados.append((url, json))
            class R:
                status_code = 200
                def raise_for_status(self): pass
                def json(self_): return {"tratadas": [m["id"] for m in json.get("mensagens", [])]}
            return R()

    monkeypatch.setattr(notificacao_bff.httpx, "AsyncClient", Cliente)
    monkeypatch.setattr(notificacao_bff, "get_settings",
                        lambda: type("S", (), {"bff_url": "http://bff", "whatsapp_chave_interna": "k"})())
    await notificacao_bff.avisar_pendentes(db)
    await notificacao_bff.avisar_caixa_pendentes(db)
    ao_bot = [c for u, c in enviados if u.endswith("/evento")]
    a_caixa = [c for u, c in enviados if u.endswith("/caixa")]
    assert [c["texto"] for c in ao_bot] == ["oi bot"]
    assert a_caixa and SEGREDO not in json.dumps(a_caixa), "o aviso da caixa leva só o fato, nunca o conteúdo"
    assert a_caixa[0]["mensagens"][0]["gs_user_id"] == DONA


def test_porta_interna_com_o_id_de_outra_pessoa_e_404_em_todos_os_caminhos(db, conta, cliente):
    _chega(db)
    m = db.scalar(select(Mensagem))
    assert cliente.get(f"/interno/caixa/{OUTRA}/conversas", headers=CHAVE).json() == []
    assert cliente.get(f"/interno/caixa/{OUTRA}/conversas/{PESSOAL}/5516988887777", headers=CHAVE).json() == []
    assert cliente.post(f"/interno/caixa/{OUTRA}/ler", json={"ids": [m.id]}, headers=CHAVE).status_code == 404
    assert cliente.get(f"/interno/caixa/{OUTRA}/midia/{m.id}", headers=CHAVE).status_code == 404
    r = cliente.post(f"/interno/caixa/{OUTRA}/enviar", headers=CHAVE,
                     json={"phone_number_id": PESSOAL, "wa_id": "5516988887777", "texto": "x"})
    assert r.status_code == 404
    # a mensagem antiga (o caminho do bot) também não entrega o texto
    assert cliente.get(f"/interno/mensagens/{m.id}", headers=CHAVE).json()["texto"] is None
    # e a dona lê
    dela = cliente.get(f"/interno/caixa/{DONA}/conversas", headers=CHAVE).json()
    assert dela[0]["ultima"]["texto"] == SEGREDO
    assert cliente.post(f"/interno/caixa/{DONA}/ler", json={"ids": [m.id]}, headers=CHAVE).status_code == 200
    # sem a chave interna, nada
    assert cliente.get(f"/interno/caixa/{DONA}/conversas").status_code == 401


def test_pedir_uma_dela_e_uma_de_outra_nao_entrega_nenhuma(db, conta, cliente):
    _chega(db)
    db.add(Conta(phone_number_id="9999", waba_id="w2", gs_user_id=OUTRA, estado="conectada"))
    db.commit()
    caixa.liberar(db, OUTRA, "9999", "5516988887777", True)
    _chega(db, numero="9999", wamid="wamid.O1", texto="da outra")
    ids = [m.id for m in db.scalars(select(Mensagem))]
    assert cliente.post(f"/interno/caixa/{DONA}/ler", json={"ids": ids}, headers=CHAVE).status_code == 404


def test_o_teste_de_vazamento_reprova_quando_a_caixa_nao_lacra(db, conta, monkeypatch):
    """A prova de que o primeiro teste pega: sem lacrar, o texto fica em claro e a asserção cai."""
    monkeypatch.setattr(caixa, "lacrar", lambda m, dona: setattr(m, "gs_user_id", dona))
    _chega(db)
    m = db.scalar(select(Mensagem))
    with pytest.raises(AssertionError):
        assert m.texto is None


def test_historico_do_celular_entra_so_na_caixa_e_com_a_direcao_certa(db, conta):
    corpo = {"entry": [{"changes": [{"field": "history", "value": {
        "metadata": {"phone_number_id": PESSOAL},
        "history": [{"metadata": {"phase": 0}, "threads": [{"id": "5516988887777", "messages": [
            {"from": "5516988887777", "id": "wamid.H1", "timestamp": "1789000000", "type": "text",
             "text": {"body": "pergunta antiga"}},
            {"from": "5516999990001", "id": "wamid.H2", "timestamp": "1789000100", "type": "text",
             "text": {"body": "resposta antiga"}},
        ]}]}]}}]}]}
    evento = recebimento.guardar(db, corpo)
    recebimento.processar(db, evento)
    recebimento.processar(db, evento)  # reentrega
    lidas = caixa.da_conversa(db, DONA, PESSOAL, "5516988887777")
    assert [(m["direcao"], m["texto"]) for m in lidas] == [("entrada", "pergunta antiga"), ("saida", "resposta antiga")]
    db.refresh(evento)
    assert "antiga" not in json.dumps(evento.corpo)


def test_agenda_do_celular_nao_fica_em_claro_no_evento_cru(db, conta):
    # `smb_app_state_sync`: a caixa não guarda a agenda, e o evento cru também não pode guardar (lista positiva)
    corpo = {"entry": [{"changes": [{"field": "smb_app_state_sync", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": PESSOAL},
        "state_sync": [{"type": "contact", "action": "add",
                        "contact": {"full_name": "Fornecedor Sigiloso", "phone_number": "5516977776666"}}]}}]}]}
    evento = recebimento.guardar(db, corpo)
    recebimento.processar(db, evento)
    db.refresh(evento)
    assert "Sigiloso" not in json.dumps(evento.corpo) and "5516977776666" not in json.dumps(evento.corpo)
    assert evento.corpo["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] == PESSOAL


def test_historico_de_numero_que_nao_e_pessoal_e_descartado(db):
    corpo = {"entry": [{"changes": [{"field": "history", "value": {
        "metadata": {"phone_number_id": DO_BOT},
        "history": [{"threads": [{"id": "55", "messages": [
            {"from": "55", "id": "wamid.H9", "timestamp": "1789000000", "type": "text", "text": {"body": "x"}}]}]}]}}]}]}
    recebimento.processar(db, recebimento.guardar(db, corpo))
    assert db.scalar(select(Mensagem)) is None


async def test_enviar_pelo_token_do_numero_dela_e_so_na_janela(db, conta, cliente, monkeypatch):
    chamadas = []

    async def enviar_conteudo(**k):
        chamadas.append(k)
        return graph.Resposta(ok=True, wamid="wamid.S1")

    monkeypatch.setattr(graph, "enviar_conteudo", enviar_conteudo)
    corpo = {"phone_number_id": PESSOAL, "wa_id": "5516988887777", "texto": "respondo já"}
    r = cliente.post(f"/interno/caixa/{DONA}/enviar", json=corpo, headers=CHAVE)
    assert r.status_code == 409 and "24 h" in r.json()["detail"] and not chamadas
    _chega(db)
    r = cliente.post(f"/interno/caixa/{DONA}/enviar", json=corpo, headers=CHAVE)
    assert r.status_code == 200 and r.json()["status"] == "enviada"
    assert chamadas[0]["token"] == "EAA-token-do-numero" and chamadas[0]["phone_number_id"] == PESSOAL
    saida = db.scalar(select(Mensagem).where(Mensagem.wamid == "wamid.S1"))
    assert saida.gs_user_id == DONA and saida.texto is None


def test_a_saude_nao_conta_a_caixa(db, conta, cliente):
    _chega(db)
    assert cliente.get("/interno/saude", headers=CHAVE).json()["ultima_recebida_em"] is None


def test_a_conversa_traz_o_nome_do_contato_mesmo_com_a_ultima_sendo_a_saida(db, conta):
    _chega(db)
    eco = {"entry": [{"changes": [{"field": "smb_message_echoes", "value": {
        "metadata": {"phone_number_id": PESSOAL},
        "message_echoes": [{"from": "5516999990001", "to": "5516988887777", "id": "wamid.E1",
                            "timestamp": str(int(datetime.now(UTC).timestamp()) + 5), "type": "text",
                            "text": {"body": "respondi pelo celular"}}]}}]}]}
    recebimento.processar(db, recebimento.guardar(db, eco))
    c = caixa.conversas(db, DONA)
    assert len(c) == 1 and c[0]["nome"] == "Fornecedor" and c[0]["ultima"]["texto"] == "respondi pelo celular"


# ── a agenda do celular e a busca na caixa inteira (02/01/2027) ─────────────


def _agenda(db, itens, numero=PESSOAL):
    corpo = {"entry": [{"changes": [{"field": "smb_app_state_sync", "value": {
        "metadata": {"phone_number_id": numero},
        "state_sync": [{"type": "contact", "action": acao, "metadata": {"timestamp": str(ts)},
                        "contact": {"phone_number": fone, **({"full_name": nome} if nome else {})}}
                       for fone, nome, acao, ts in itens]}}]}]}
    evento = recebimento.guardar(db, corpo)
    recebimento.processar(db, evento)
    return evento


def _historico(db, contato, textos, numero=PESSOAL):
    corpo = {"entry": [{"changes": [{"field": "history", "value": {
        "metadata": {"phone_number_id": numero},
        "history": [{"threads": [{"id": contato, "messages": [
            {"from": contato, "id": f"wamid.H{contato}{i}", "timestamp": str(1_790_000_000 + i), "type": "text",
             "text": {"body": t}} for i, t in enumerate(textos)]}]}]}}]}]}
    recebimento.processar(db, recebimento.guardar(db, corpo))


def test_a_agenda_da_nome_a_conversa_do_historico_e_fica_cifrada(db, conta):
    _historico(db, "551688887777", ["o inversor chegou"])   # a Meta manda o número sem o 9
    assert caixa.conversas(db, DONA)[0]["nome"] is None      # o histórico vem sem nome
    evento = _agenda(db, [("5516988887777", "Zé da Huawei", "add", 100), ("5516988887777", "Zé da Huawei", "add", 100)])
    assert evento.erro is None                               # o mesmo contato duas vezes no evento não derruba
    assert caixa.conversas(db, DONA)[0]["nome"] == "Zé da Huawei"
    guardado = db.scalar(select(ContatoDaCaixa))
    assert "Huawei" not in guardado.nome_cifrado
    db.refresh(evento)
    assert "Huawei" not in json.dumps(evento.corpo)
    assert caixa.conversas(db, OUTRA) == []


def test_a_agenda_edita_apaga_e_ignora_o_evento_atrasado(db, conta):
    da_agenda = select(ContatoDaCaixa).where(ContatoDaCaixa.contato == "+5516955554444")
    _agenda(db, [("5516955554444", "Zé", "add", 100)])
    _agenda(db, [("5516955554444", "José Fornecedor", "add", 200)])
    _agenda(db, [("5516955554444", "Nome velho", "add", 150)])       # chegou atrasado: não desfaz
    assert cripto.decifrar_da_pessoa(DONA, db.scalar(da_agenda).nome_cifrado) == "José Fornecedor"
    assert not db.scalar(da_agenda).liberado                           # estar na agenda não libera nada
    _agenda(db, [("5516955554444", None, "remove", 300)])
    assert db.scalar(da_agenda) is None


def test_a_agenda_de_um_numero_que_nao_e_pessoal_e_descartada(db, conta):
    _agenda(db, [("5516955554444", "Zé", "add", 100)], numero=DO_BOT)
    assert db.scalar(select(ContatoDaCaixa).where(ContatoDaCaixa.contato == "+5516955554444")) is None


def test_a_busca_olha_a_caixa_inteira_e_so_a_da_dona(db, conta, cliente):
    for i in range(35):                                              # mais conversas que as 30 que o bot olhava
        caixa.liberar(db, DONA, PESSOAL, f"55169888800{i:02d}", True)
        _historico(db, f"55169888800{i:02d}", ["bom dia", "segue o Protocolo 7781" if i == 0 else "tudo certo"])
    _agenda(db, [("5516988880000", "Zé da Huawei", "add", 100)])
    r = cliente.get(f"/interno/caixa/{DONA}/buscar", params={"palavras": "protocolo 7781"}, headers=CHAVE).json()
    assert [a["nome"] for a in r["achados"]] == ["Zé da Huawei"] and r["mensagens_olhadas"] == 70 and not r["tem_mais"]
    # pelo nome da agenda (sem acento) e por um pedaço do número
    assert cliente.get(f"/interno/caixa/{DONA}/buscar", params={"contato": "ze da hua"}, headers=CHAVE).json()["total_de_conversas"] == 1
    assert cliente.get(f"/interno/caixa/{DONA}/buscar", params={"contato": "(16) 98888-0007"}, headers=CHAVE).json()["total_de_conversas"] == 1
    r = cliente.get(f"/interno/caixa/{DONA}/buscar", params={"palavras": "bom dia", "contato": "huawei"}, headers=CHAVE).json()
    assert len(r["achados"]) == 1 and r["mensagens_olhadas"] == 2
    # o limite cortou: diz que tem mais
    r = cliente.get(f"/interno/caixa/{DONA}/buscar", params={"palavras": "bom dia", "limite": 5}, headers=CHAVE).json()
    assert len(r["achados"]) == 5 and r["tem_mais"]
    # a caixa de outra pessoa: nada, a mesma resposta de caixa vazia
    assert cliente.get(f"/interno/caixa/{OUTRA}/buscar", params={"palavras": "protocolo"}, headers=CHAVE).json()["total_de_conversas"] == 0
    assert cliente.get(f"/interno/caixa/{DONA}/buscar", params={"palavras": "protocolo"}).status_code in (401, 403)


# ── por padrão o sistema não lê nada: só o contato que a dona liberou (02/01/2027) ──────────

OUTRO_CONTATO = "5516977770000"
SO_DELA = "isto é conversa minha, ninguém liberou"


def _de(contato, texto, wamid, nome="Amigo"):
    return {"entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": PESSOAL},
        "contacts": [{"wa_id": contato, "profile": {"name": nome}}],
        "messages": [{"from": contato, "id": wamid, "timestamp": "1790000000", "type": "text",
                      "text": {"body": texto}}]}}]}]}


def test_a_mensagem_de_contato_nao_liberado_nao_toca_o_banco(db, conta):
    evento = recebimento.guardar(db, _de(OUTRO_CONTATO, SO_DELA, "wamid.N1"))
    # já no primeiro INSERT do evento cru, ANTES de processar: nem o texto, nem o nome, nem o número do contato
    db.refresh(evento)
    cru = json.dumps(evento.corpo, ensure_ascii=False)
    assert SO_DELA not in cru and "Amigo" not in cru and OUTRO_CONTATO not in cru
    recebimento.processar(db, evento)
    assert db.scalar(select(Mensagem)) is None
    assert caixa.conversas(db, DONA) == []
    # fica o contato na lista dela, com o nome do perfil cifrado, não liberado
    c = db.scalar(select(ContatoDaCaixa).where(ContatoDaCaixa.contato == "+5516977770000"))
    assert c.gs_user_id == DONA and not c.liberado and "Amigo" not in (c.nome_cifrado or "")
    assert [(x["nome"], x["liberado"]) for x in caixa.contatos(db, DONA) if x["contato"] == "+5516977770000"] == [("Amigo", False)]


def test_liberar_vale_dali_em_diante_e_tirar_apaga_o_que_estava_guardado(db, conta, cliente):
    recebimento.processar(db, recebimento.guardar(db, _de(OUTRO_CONTATO, "antes de liberar", "wamid.A1")))
    r = cliente.put(f"/interno/caixa/{DONA}/contatos", json={"contato": "(16) 97777-0000", "liberado": True}, headers=CHAVE)
    assert r.status_code == 200 and r.json()["contato"] == "+5516977770000" and r.json()["phone_number_id"] == PESSOAL
    recebimento.processar(db, recebimento.guardar(db, _de(OUTRO_CONTATO, "depois de liberar", "wamid.A2")))
    lidas = caixa.da_conversa(db, DONA, PESSOAL, OUTRO_CONTATO)
    assert [m["texto"] for m in lidas] == ["depois de liberar"]            # o de antes não existe
    r = cliente.put(f"/interno/caixa/{DONA}/contatos", json={"contato": OUTRO_CONTATO, "liberado": False}, headers=CHAVE)
    assert r.json()["apagadas"] == 1 and caixa.da_conversa(db, DONA, PESSOAL, OUTRO_CONTATO) == []
    recebimento.processar(db, recebimento.guardar(db, _de(OUTRO_CONTATO, "depois de tirar", "wamid.A3")))
    assert caixa.da_conversa(db, DONA, PESSOAL, OUTRO_CONTATO) == []
    assert caixa.da_conversa(db, DONA, PESSOAL, "5516988887777") == []     # a do outro contato liberado não foi tocada


def test_historico_e_eco_so_entram_do_contato_liberado(db, conta):
    corpo = {"entry": [{"changes": [
        {"field": "history", "value": {"metadata": {"phone_number_id": PESSOAL}, "history": [{"threads": [
            {"id": "5516988887777", "messages": [{"from": "5516988887777", "id": "wamid.L1", "timestamp": "1789000000",
                                                  "type": "text", "text": {"body": "da garantia"}}]},
            {"id": OUTRO_CONTATO, "messages": [{"from": OUTRO_CONTATO, "id": "wamid.L2", "timestamp": "1789000000",
                                                "type": "text", "text": {"body": SO_DELA}}]}]}]}},
        {"field": "smb_message_echoes", "value": {"metadata": {"phone_number_id": PESSOAL}, "message_echoes": [
            {"from": "5516999990001", "to": OUTRO_CONTATO, "id": "wamid.L3", "timestamp": "1789000001",
             "type": "text", "text": {"body": SO_DELA}}]}}]}]}
    evento = recebimento.guardar(db, corpo)
    db.refresh(evento)
    cru = json.dumps(evento.corpo, ensure_ascii=False)
    assert SO_DELA not in cru and "da garantia" in cru          # o liberado segue até o processamento, que o cifra
    recebimento.processar(db, evento)
    assert [m.wamid for m in db.scalars(select(Mensagem))] == ["wamid.L1"]
    assert any(c["contato"] == "+5516977770000" and not c["liberado"] for c in caixa.contatos(db, DONA))


def test_o_contato_liberado_sem_nome_na_agenda_ganha_o_nome_do_perfil(db, conta):
    _chega(db)                                   # o contato liberado da fixture escreve: perfil "Fornecedor"
    assert [(c["nome"], c["liberado"]) for c in caixa.contatos(db, DONA)] == [("Fornecedor", True)]
    _agenda(db, [("5516988887777", "Zé da Huawei", "add", 100)])
    assert caixa.contatos(db, DONA)[0]["nome"] == "Zé da Huawei"     # o nome que ELA deu vale mais


def test_a_liberacao_tirada_entre_a_chegada_e_o_processamento_nao_guarda(db, conta):
    evento = recebimento.guardar(db, _de("5516988887777", "chegou liberado", "wamid.T1"))
    caixa.liberar(db, DONA, PESSOAL, "5516988887777", False)
    recebimento.processar(db, evento)
    assert db.scalar(select(Mensagem)) is None


def test_se_o_filtro_falha_nada_do_numero_pessoal_e_guardado(db, conta, monkeypatch):
    def quebrado(*a, **k):
        raise RuntimeError("filtro quebrado")
    monkeypatch.setattr(caixa, "_so_o_liberado", quebrado)
    evento = recebimento.guardar(db, _de(OUTRO_CONTATO, SO_DELA, "wamid.F1"))
    db.refresh(evento)
    assert SO_DELA not in json.dumps(evento.corpo, ensure_ascii=False)
    recebimento.processar(db, evento)
    assert db.scalar(select(Mensagem)) is None


def test_o_numero_do_bot_nao_passa_pelo_filtro(db, conta):
    _chega(db, numero=DO_BOT, wamid="wamid.B7", texto="geração de ibitinga")
    assert db.scalar(select(Mensagem)).texto == "geração de ibitinga" and db.scalar(select(ContatoDaCaixa).where(
        ContatoDaCaixa.phone_number_id == DO_BOT)) is None


def test_a_lista_e_a_liberacao_sao_so_da_dona(db, conta, cliente):
    recebimento.processar(db, recebimento.guardar(db, _de(OUTRO_CONTATO, SO_DELA, "wamid.D1")))
    assert cliente.get(f"/interno/caixa/{OUTRA}/contatos", headers=CHAVE).json() == []
    # outra pessoa não libera contato no número da dona (nem sabe que ele existe)
    r = cliente.put(f"/interno/caixa/{OUTRA}/contatos", headers=CHAVE,
                    json={"phone_number_id": PESSOAL, "contato": OUTRO_CONTATO, "liberado": True})
    assert r.status_code == 404
    assert cliente.put(f"/interno/caixa/{OUTRA}/contatos", json={"contato": OUTRO_CONTATO, "liberado": True}, headers=CHAVE).status_code == 404
    assert not db.scalar(select(ContatoDaCaixa).where(ContatoDaCaixa.contato == "+5516977770000")).liberado
    assert cliente.put(f"/interno/caixa/{DONA}/contatos", json={"contato": "abc", "liberado": True}, headers=CHAVE).status_code == 404
    assert cliente.get(f"/interno/caixa/{DONA}/contatos").status_code == 401
    dela = cliente.get(f"/interno/caixa/{DONA}/contatos", headers=CHAVE).json()
    assert [c["liberado"] for c in dela] == [True, False]                  # os liberados primeiro


def test_o_contato_liberado_que_sai_da_agenda_segue_liberado(db, conta):
    _agenda(db, [("5516988887777", "Zé da Huawei", "add", 100)])
    _agenda(db, [("5516988887777", None, "remove", 200)])
    c = db.scalar(select(ContatoDaCaixa).where(ContatoDaCaixa.contato == "+5516988887777"))
    assert c.liberado and c.nome_cifrado is None


async def test_o_aviso_ao_bff_leva_a_chave_do_contato(db, conta, monkeypatch):
    recebimento.processar(db, recebimento.guardar(db, _de("551688887777", "sem o nono dígito", "wamid.K1")))
    enviados = []

    class Cliente:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, json, headers):
            enviados.append(json)
            class R:
                def raise_for_status(self): pass
                def json(self_): return {"tratadas": []}
            return R()

    monkeypatch.setattr(notificacao_bff.httpx, "AsyncClient", Cliente)
    monkeypatch.setattr(notificacao_bff, "get_settings",
                        lambda: type("S", (), {"bff_url": "http://bff", "whatsapp_chave_interna": "k"})())
    await notificacao_bff.avisar_caixa_pendentes(db)
    assert enviados[0]["mensagens"][0]["contato"] == "+5516988887777" and enviados[0]["mensagens"][0]["wa_id"] == "551688887777"
