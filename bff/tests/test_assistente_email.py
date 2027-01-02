"""O e-mail a pedido, pelo bot (02/01/2027): só com o Sim, só a equipe, e SEMPRE pela
conta de e-mail da própria pessoa no meuPlano, nunca pela caixa do sistema."""
from types import SimpleNamespace

import httpx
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
    saida = {"conta": {"configured": True, "from_addr": "renan@caixa.test"}, "erro": None}

    class MeuPlano:
        async def conta_de_email(self):
            return saida["conta"]

        async def enviar_email(self, para, assunto, texto, anexos):
            saida["chamadas"] = saida.get("chamadas", 0) + 1
            if saida["erro"] and saida["chamadas"] > saida.get("volta_em", 99):
                saida["erro"] = None
            if saida["erro"]:
                raise saida["erro"]
            enviados.append({"para": para, "assunto": assunto, "texto": texto, "anexos": anexos})
            return {"from_addr": saida["conta"]["from_addr"]}

    def cliente(db, user_id, so_proprio=False):
        assert so_proprio and user_id == renan.id                # o token DELA, nunca o da empresa
        return MeuPlano()

    async def caixa_do_sistema(*a, **k):
        raise AssertionError("o e-mail a pedido nunca sai pela caixa do sistema")

    monkeypatch.setattr(bot, "cliente_meuplano", cliente)
    monkeypatch.setattr(canais, "mandar_email", caixa_do_sistema)
    monkeypatch.setattr(bot.helper, "propor", lambda ctx, resumo, prazo, executar, linhas, **k: propostas.append(
        (resumo, executar, linhas, k)) or {"proposta_pendente": resumo})
    bot._ENVIADOS.clear()
    fotos._RECEBIDAS.pop(TEL, None)
    ctx = SimpleNamespace(user=renan, db=db, telefone=TEL, automacao=False)
    return SimpleNamespace(db=db, renan=renan, dono=dono, ctx=ctx, enviados=enviados, propostas=propostas,
                           saida=saida)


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
    # o resumo do SISTEMA diz de QUAL endereço sai, o assunto e o texto INTEIRO
    assert linhas == ["De: renan@caixa.test", "Assunto: Visita de amanhã", "Texto:\nBom dia.\nA visita é amanhã às 9h."]
    feito = await executar(mundo.db, mundo.renan, TEL)
    assert feito == ("✅ E-mail enviado de renan@caixa.test para joao@cliente.com, kewyn@splendor.test. "
                     "Assunto: Visita de amanhã.")
    assert mundo.enviados == [{"para": ["joao@cliente.com", "kewyn@splendor.test"], "assunto": "Visita de amanhã",
                               "texto": "Bom dia.\nA visita é amanhã às 9h.", "anexos": []}]


async def test_sem_a_conta_dela_ligada_nao_ha_proposta_nem_outro_remetente(mundo):
    a = {"para": ["joao@cliente.com"], "assunto": "x", "texto": "y"}
    mundo.saida["conta"] = {"configured": False, "from_addr": None}
    r = await bot.enviar_email(mundo.ctx, a)
    assert "Minha conta" in r["erro"] and mundo.propostas == []
    # trocou a conta enquanto esperava o Sim: o resumo que ela leu não vale mais
    mundo.saida["conta"] = {"configured": True, "from_addr": "renan@caixa.test"}
    await bot.enviar_email(mundo.ctx, a)
    mundo.saida["conta"] = {"configured": True, "from_addr": "outra@caixa.test"}
    assert (await mundo.propostas[0][1](mundo.db, mundo.renan, TEL)).startswith("❌ Não enviei") and mundo.enviados == []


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


async def test_o_desfecho_e_o_do_meuplano_e_o_teto_do_dia_conta_so_o_que_saiu(mundo, monkeypatch):
    a = {"para": ["joao@cliente.com"], "assunto": "x", "texto": "y"}
    await bot.enviar_email(mundo.ctx, a)
    executar = mundo.propostas[0][1]
    pedido = httpx.Request("POST", "http://mp.test")

    def recusa(codigo, frase):
        return httpx.HTTPStatusError("x", request=pedido, response=httpx.Response(codigo, json={"detail": frase}))

    mundo.saida["erro"] = recusa(400, "E-mail inválido em Para.")
    assert await executar(mundo.db, mundo.renan, TEL) == "❌ O e-mail para joao@cliente.com NÃO saiu: E-mail inválido em Para."
    for erro in (recusa(502, "Falha ao enviar: Tempo esgotado"), httpx.ReadTimeout("x", request=pedido)):
        mundo.saida["erro"] = erro
        assert "PODE ter saído" in await executar(mundo.db, mundo.renan, TEL)
    mundo.saida["erro"] = httpx.ConnectError("x", request=pedido)
    assert "NÃO saiu" in await executar(mundo.db, mundo.renan, TEL)
    # a rede do servidor falhou ANTES do envio (o DNS da KingHost): tenta de novo, e sem volta diz que NÃO saiu
    monkeypatch.setattr(bot, "ESPERA_S", 0)
    mundo.saida.update(erro=recusa(502, "Falha ao enviar: Rede indisponível para alcançar o servidor SMTP."), chamadas=0)
    assert "NÃO saiu" in await executar(mundo.db, mundo.renan, TEL) and mundo.saida["chamadas"] == bot.TENTATIVAS
    assert bot._ENVIADOS == {} and mundo.enviados == []
    mundo.saida.update(chamadas=0, volta_em=2)
    assert (await executar(mundo.db, mundo.renan, TEL)).startswith("✅") and len(mundo.enviados) == 1
    bot._ENVIADOS.clear()
    mundo.saida.update(erro=recusa(502, "Falha ao enviar: Tempo esgotado"), chamadas=0, volta_em=99)
    assert "PODE ter saído" in await executar(mundo.db, mundo.renan, TEL) and mundo.saida["chamadas"] == 1   # nunca em dobro
    assert bot._ENVIADOS == {}                                   # só conta no teto o que saiu
    monkeypatch.setattr(bot, "POR_DIA", 1)
    mundo.saida["erro"] = None
    assert (await executar(mundo.db, mundo.renan, TEL)).startswith("✅")
    assert "teto do dia" in (await bot.enviar_email(mundo.ctx, a))["erro"]
