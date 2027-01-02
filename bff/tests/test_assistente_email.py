"""O e-mail a pedido, pelo bot (02/01/2027): só com o Sim, só a equipe, com o nome de quem pediu e a resposta para ela."""
from types import SimpleNamespace

import pytest

from app.models.empresa import Empresa
from app.models.user import Perfil, User
from app.services import assistente_email as bot
from app.services import assistente_fotos as fotos
from app.services.central import canais

TEL = "+5517999990000"


@pytest.fixture
def mundo(db, monkeypatch):
    a, b = Empresa(nome="Splendor O&M"), Empresa(nome="Outra O&M")
    db.add_all([a, b])
    db.commit()
    renan = User(apelido="renan", nome="Renan Marquezini", perfil=Perfil.GESTOR_EMPRESA, empresa_id=a.id,
                 email="renan@splendor.test", ativo=True)
    kewyn = User(apelido="kewyn", nome="Kewyn Silva", perfil=Perfil.TECNICO, empresa_id=a.id, email="kewyn@splendor.test",
                 ativo=True)
    de_fora = User(apelido="kewyn.b", nome="Kewyn de Fora", perfil=Perfil.TECNICO, empresa_id=b.id, email="k@outra.test",
                   ativo=True)
    dono = User(apelido="dono", nome="Dono", perfil=Perfil.CLIENTE, empresa_id=a.id, ativo=True)
    db.add_all([renan, kewyn, de_fora, dono])
    db.commit()
    enviados, propostas = [], []

    async def mandar_email(para, assunto, texto, chave, **k):
        enviados.append({"para": para, "assunto": assunto, "texto": texto, "chave": chave, **k})
        return canais.Saida(mundo_saida["resultado"], mundo_saida["erro"])

    mundo_saida = {"resultado": "aceita", "erro": None}
    monkeypatch.setattr(canais, "mandar_email", mandar_email)
    monkeypatch.setattr(bot.helper, "propor", lambda ctx, resumo, prazo, executar, linhas, **k: propostas.append(
        (resumo, executar, linhas, k)) or {"proposta_pendente": resumo})
    bot._ENVIADOS.clear()
    fotos._RECEBIDAS.pop(TEL, None)
    ctx = SimpleNamespace(user=renan, db=db, telefone=TEL, automacao=False)
    return SimpleNamespace(db=db, renan=renan, dono=dono, ctx=ctx, enviados=enviados, propostas=propostas,
                           saida=mundo_saida)


def test_os_enderecos_sao_os_que_a_pessoa_disse_e_o_colega_e_so_da_mesma_empresa(mundo):
    e = lambda ditos: bot._enderecos(mundo.db, mundo.renan, ditos)   # noqa: E731
    assert e(["Cliente <joao@cliente.com>", "joao@cliente.com", " maria@x.com.br; "]) == (["joao@cliente.com", "maria@x.com.br"], None)
    assert e(["kewyn"]) == (["kewyn@splendor.test"], None)           # o colega da MESMA empresa; o da outra não entra
    assert "não é um endereço" in e(["joao@cliente"])[1] and "não é um endereço" in e(["a b@x.com"])[1]
    assert "Não achei o e-mail" in e(["Beltrano"])[1] and "Falta o destinatário" in e([])[1]
    assert "o teto é 10" in e([f"p{i}@x.com" for i in range(11)])[1]


async def test_o_email_so_sai_com_o_sim_com_o_nome_dela_e_a_resposta_para_ela(mundo):
    r = await bot.enviar_email(mundo.ctx, {"para": ["joao@cliente.com", "kewyn"], "assunto": "Visita  de amanhã",
                                           "texto": "Bom dia.\nA visita é amanhã às 9h."})
    assert r == {"proposta_pendente": "Enviar e-mail para joao@cliente.com, kewyn@splendor.test"} and mundo.enviados == []
    resumo, executar, linhas, k = mundo.propostas[0]
    assert k["confirmacao"] == "sim" and k["parte"] is None
    # o resumo do SISTEMA traz o assunto e o texto INTEIRO, e diz para onde vai a resposta
    assert linhas[0] == "Assunto: Visita de amanhã" and linhas[1] == "Texto:\nBom dia.\nA visita é amanhã às 9h."
    assert "a resposta chega no seu e-mail, renan@splendor.test" in linhas[-1]
    feito = await executar(mundo.db, mundo.renan, TEL)
    assert feito == "✅ E-mail enviado para joao@cliente.com, kewyn@splendor.test. Assunto: Visita de amanhã."
    m = mundo.enviados[0]
    assert m["para"] == ["joao@cliente.com", "kewyn@splendor.test"] and m["responder_para"] == "renan@splendor.test"
    assert m["de_nome"] == "Renan Marquezini (Gestão Solar)" and m["anexos"] == []
    assert m["texto"].endswith("-- \nEnviado por Renan Marquezini, Splendor O&M, pelo assistente do Gestão Solar.")
    assert m["texto"].startswith("Bom dia.\nA visita é amanhã às 9h.")


async def test_o_que_falta_a_ia_pergunta_e_nada_e_proposto(mundo):
    for a, trecho in (({"para": [], "assunto": "x", "texto": "y"}, "Falta o destinatário"),
                      ({"para": ["joao@cliente.com"], "assunto": "", "texto": "y"}, "Falta o assunto ou o texto"),
                      ({"para": ["joao@cliente.com"], "assunto": "x", "texto": "y", "anexar": True}, "Não há arquivo recebido")):
        assert trecho in (await bot.enviar_email(mundo.ctx, a))["erro"]
    assert mundo.propostas == [] and mundo.enviados == []


async def test_so_a_equipe_e_nunca_a_automacao(mundo):
    assert bot.permitidas(mundo.renan) == ["enviar_email"] and bot.permitidas(mundo.dono) == []
    a = {"para": ["joao@cliente.com"], "assunto": "x", "texto": "y"}
    with pytest.raises(bot.Recusa):
        await bot.enviar_email(SimpleNamespace(user=mundo.dono, db=mundo.db, telefone=TEL, automacao=False), a)
    with pytest.raises(bot.Recusa):
        await bot.enviar_email(SimpleNamespace(user=mundo.renan, db=mundo.db, telefone=TEL, automacao=True), a)


async def test_os_arquivos_do_chat_vao_anexados_e_o_que_nao_cabe_nao_sai_pela_metade(mundo, monkeypatch):
    fotos.guardar(TEL, {"id": 11, "tipo": "image", "midia": {"mime": "image/jpeg"}})
    fotos.guardar(TEL, {"id": 12, "tipo": "document", "midia": {"mime": "application/pdf", "nome": "Laudo do inversor.pdf"}})
    tamanho = {11: 2000, 12: 3000}

    async def baixar(mid):
        return b"x" * tamanho[mid], ("image/jpeg" if mid == 11 else "application/pdf")

    monkeypatch.setattr(bot.whatsapp, "baixar_midia", baixar)
    a = {"para": ["joao@cliente.com"], "assunto": "Laudo", "texto": "Segue o laudo.", "anexar": True}
    await bot.enviar_email(mundo.ctx, a)
    _, executar, linhas, _ = mundo.propostas[0]
    assert "Anexos (2): uma foto, Laudo do inversor.pdf" in linhas
    assert (await executar(mundo.db, mundo.renan, TEL)).endswith("Assunto: Laudo. Anexos: 2.")
    assert [(n, len(c), t) for n, c, t in mundo.enviados[0]["anexos"]] == [
        ("foto-1.jpg", 2000, "image/jpeg"), ("Laudo do inversor.pdf", 3000, "application/pdf")]
    # acima do teto: nada sai (nem o e-mail sem o anexo), e a frase diz o tamanho
    monkeypatch.setattr(bot, "TETO_DOS_ANEXOS", 4000)
    feito = await executar(mundo.db, mundo.renan, TEL)
    assert feito.startswith("❌ Não enviei: os anexos somam") and len(mundo.enviados) == 1


async def test_o_desfecho_e_o_do_servidor_de_email_e_o_teto_do_dia_conta_so_o_que_saiu(mundo, monkeypatch):
    a = {"para": ["joao@cliente.com"], "assunto": "x", "texto": "y"}
    await bot.enviar_email(mundo.ctx, a)
    executar = mundo.propostas[0][1]
    mundo.saida.update(resultado="erro_permanente", erro="o servidor de e-mail recusou o endereço")
    assert await executar(mundo.db, mundo.renan, TEL) == "❌ O e-mail para joao@cliente.com NÃO saiu: o servidor de e-mail recusou o endereço."
    mundo.saida.update(resultado="incerta", erro="e-mail: TimeoutError (PODE ter saído)")
    assert "PODE ter saído" in await executar(mundo.db, mundo.renan, TEL)
    assert bot._ENVIADOS == {}                                   # nenhum dos dois conta no teto
    monkeypatch.setattr(bot, "POR_DIA", 1)
    mundo.saida.update(resultado="aceita", erro=None)
    assert (await executar(mundo.db, mundo.renan, TEL)).startswith("✅")
    assert "teto do dia" in (await bot.enviar_email(mundo.ctx, a))["erro"]


async def test_a_mensagem_leva_o_nome_a_resposta_e_o_anexo(monkeypatch):
    from app.core.config import get_settings
    import smtplib
    s = get_settings()
    for k, v in (("gs_smtp_host", "smtp.test"), ("gs_smtp_porta", 587), ("gs_smtp_usuario", ""),
                 ("gs_smtp_remetente", "Gestão Solar <bot@gestao.solar>")):
        monkeypatch.setattr(s, k, v)
    saiu = []

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self): pass
        def send_message(self, m): saiu.append(m)

    monkeypatch.setattr(smtplib, "SMTP", Smtp)
    r = await canais.mandar_email(["a@x.com", "b@y.com"], "Laudo", "Segue.", "bot.1.abc", responder_para="renan@s.test",
                                  de_nome="Renan (Gestão Solar)", anexos=[("Laudo.pdf", b"%PDF-1.4", "application/pdf")])
    m = saiu[0]
    assert r.resultado == "aceita" and m["To"] == "a@x.com, b@y.com" and m["Reply-To"] == "renan@s.test"
    assert m["From"] == "\"Renan (Gestão Solar)\" <bot@gestao.solar>"
    anexo = next(m.iter_attachments())
    assert anexo.get_filename() == "Laudo.pdf" and anexo.get_content_type() == "application/pdf" and anexo.get_content() == b"%PDF-1.4"
    # o tipo que o WhatsApp manda com parâmetro, o de texto e o que falta também viram anexo
    await canais.mandar_email("a@x.com", "x", "y", "bot.1.d", anexos=[
        ("a.csv", b"a;b", "text/csv; charset=utf-8"), ("b.bin", b"1", None)])
    assert [x.get_content_type() for x in saiu.pop().iter_attachments()] == ["text/csv", "application/octet-stream"]
    # como antes, para a Central e as automações: um endereço, sem nome nem resposta
    await canais.mandar_email("c@z.com", "Aviso", "Texto", "auto.1.2")
    assert saiu[1]["To"] == "c@z.com" and saiu[1]["From"] == "Gestão Solar <bot@gestao.solar>" and saiu[1]["Reply-To"] is None
