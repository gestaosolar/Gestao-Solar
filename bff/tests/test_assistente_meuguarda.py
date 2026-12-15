"""As câmeras e os alarmes das usinas (meuGuarda) no bot do WhatsApp (pedido do dono, 11/11/2026: "integrar já, criar
rotina de teste e ligar para todos"). Especificação: `/root/DEVV/CFTV/docs/bot-gs.md`.

A parte `bot_meuguarda` não pede token: o meuGuarda confere a sessão do GS da própria pessoa.
"""
import pytest
from fastapi import HTTPException

from app.models.empresa import Empresa
from app.models.user import Perfil, User, VinculoProduto
from app.services import cadastro


def _conta(db, apelido="tecnico.um", perfil=Perfil.TECNICO, telefone="+5517997371111", **bot):
    emp = db.query(Empresa).filter_by(nome="O&M das câmeras").one_or_none() or Empresa(nome="O&M das câmeras")
    db.add(emp)
    db.commit()
    u = User(apelido=apelido, nome=apelido.title(), perfil=perfil, telefone=telefone, empresa_id=emp.id, **bot)
    db.add(u)
    db.commit()
    return u


def test_a_atuacao_pede_o_acesso_e_nenhum_token(db):
    conta = _conta(db)
    with pytest.raises(HTTPException) as e:                # sem o acesso ao meuGuarda, não há o que atuar
        cadastro.liberar_bot(conta, "bot_meuguarda", True)
    assert "Libere o meuGuarda" in e.value.detail
    cadastro.liberar_meuguarda(conta, True)
    cadastro.liberar_bot(conta, "bot_meuguarda", True)
    assert conta.bot_ativo == {"bot_meuguarda"} and conta.bot_liberado
    with pytest.raises(HTTPException):                     # a do meuPlano continua pedindo o token dela
        cadastro.liberar_bot(conta, "bot_meuplano", True)
    cadastro.liberar_meuguarda(conta, False)               # tirar o acesso tira a atuação junto
    assert not conta.bot_meuguarda and not conta.entra_no_meuguarda

    sem_celular = _conta(db, "sem.celular", telefone=None, meuguarda_liberado=True)
    with pytest.raises(HTTPException) as e:
        cadastro.liberar_bot(sem_celular, "bot_meuguarda", True)
    assert "celular" in e.value.detail


async def test_apagar_o_celular_desliga_as_cameras_junto(db):
    conta = _conta(db, bot_meuguarda=True, meuguarda_liberado=True)
    await cadastro.gravar(db, conta, conta.empresa_id, telefone="")
    assert not conta.bot_meuguarda and conta.bot_ativo == set()


async def test_o_gerente_liga_e_desliga_pela_tela_bot_do_whatsapp(db):
    from app.api.v1 import empresa as rotas

    gerente = _conta(db, "gerente.um", Perfil.GESTOR_EMPRESA, "+5517997372222")
    tecnico = _conta(db, bot_meuguarda=True, meuguarda_liberado=True)
    db.add(VinculoProduto(gs_user_id=tecnico.id, produto="meuwatt", usuario_remoto_id="1", token_cifrado="x"))
    db.commit()
    out = await rotas.editar_conta_da_empresa(tecnico.id, rotas.ContaPatch(bot_meuguarda=False), db, gerente)
    assert out.bot_meuguarda is False and out.meuguarda_liberado and not db.get(User, tecnico.id).bot_meuguarda
    # os dois juntos num pedido só: o acesso entra antes da atuação
    out = await rotas.editar_conta_da_empresa(
        tecnico.id, rotas.ContaPatch(meuguarda_liberado=False), db, gerente)
    assert not out.meuguarda_liberado
    out = await rotas.editar_conta_da_empresa(
        tecnico.id, rotas.ContaPatch(meuguarda_liberado=True, bot_meuguarda=True), db, gerente)
    assert out.meuguarda_liberado and out.bot_meuguarda


# ── as ferramentas, com o meuGuarda simulado ────────────────────────────────
import httpx  # noqa: E402

from app.services import assistente  # noqa: E402
from app.services import assistente_geracao as ger  # noqa: E402
from app.services import assistente_helper as helper  # noqa: E402
from app.services import assistente_meuguarda as mg  # noqa: E402

_NOMES = ["Dome SKID 01", "Perímetro 01", "Perímetro 03", "Térmica 01", "Térmica 02", "Térmica 11"]
USINA = {"id": 1, "nome": "UFV Pereiras", "gs_usina_id": 2, "com_sinal": True, "cameras": 6, "cameras_online": 5,
         "alarmes_abertos": 2}


def _recusa(st, frase):
    pedido = httpx.Request("POST", "https://mg.test/x")
    return httpx.HTTPStatusError("x", request=pedido, response=httpx.Response(st, json={"detail": frase}, request=pedido))


class _MeuGuarda:
    def __init__(self):
        self.permissoes = ["cameras.ver", "cameras.aovivo.ver", "alarmes.ver", "alarmes.tratar"]
        self.cams = [{"id": i, "nome": n, "tipo": "camera", "canais": 2 if "Térmica" in n else 1, "online": i != 5,
                      "deteccao_desligada_ate": None, "alarmes_abertos": 0, "ultimo_evento": None}
                     for i, n in enumerate(_NOMES, 1)] + [{"id": 99, "nome": "NVR", "tipo": "nvr", "canais": 32}]
        self.deteccoes, self.foto_falha = [], None

    async def eu(self):
        return {"permissoes": self.permissoes, "usinas": [1]}

    async def usinas(self):
        return [USINA]

    async def cameras(self, usina_id):
        return self.cams

    async def alarmes(self):
        return [{"usina": "UFV Pereiras", "camera": "Perímetro 01", "tipo": "veiculo", "prioridade": 1,
                 "aberto_em": "2026-11-11T20:21:01+00:00"}]

    async def link(self, camera_id, canal=1):
        return {"url": f"https://mg.test/ver/tok-{camera_id}-{canal}", "expira_em": "2026-11-11T20:40:00+00:00",
                "camera": "x"}

    async def foto(self, camera_id, canal=1):
        if self.foto_falha:
            raise self.foto_falha
        return b"\xff\xd8jpeg", "isapi"

    async def deteccao(self, usina_id, ligada, camera_ids, minutos, motivo):
        self.deteccoes.append((usina_id, ligada, camera_ids, minutos, motivo))
        return {"ok": True, "cameras": len(camera_ids), "desligada_ate": "2099-01-01T21:00:00+00:00"}


@pytest.fixture
def meuguarda(monkeypatch):
    falso = _MeuGuarda()
    monkeypatch.setattr(mg, "cliente", lambda user: falso)
    return falso


def _ctx(db, **bot):
    u = _conta(db, bot_meuguarda=True, meuguarda_liberado=True, **bot)
    return ger.Contexto(db=db, user=u, telefone=u.telefone)


def test_o_nome_falado_casa_sem_inventar():
    ks = [{"nome": n} for n in [*_NOMES, "Térmica 03"]]
    acha = lambda t: (mg.escolher(ks, t)[0] or {}).get("nome")  # noqa: E731
    assert acha("perímetro 3") == "Perímetro 03" and acha("a câmera da termica 2") == "Térmica 02"
    assert acha("Térmica 1") == "Térmica 01" and acha("dome 1") == "Dome SKID 01" and acha("TERMICA 11") == "Térmica 11"
    assert acha("3") is None and acha("perímetro") is None and acha("câmera 99") is None   # ambíguo ou inexistente
    assert {k["nome"] for k in mg.escolher(ks, "perímetro")[1]} == {"Perímetro 01", "Perímetro 03"}


def test_consultar_vem_com_o_acesso_e_atuar_com_a_caixa_do_gs(db):
    prompt = lambda u: assistente._sistema(ger.Contexto(db=db, user=u, telefone="x"))  # noqa: E731
    tudo = _conta(db, bot_meuguarda=True, meuguarda_liberado=True)
    assert set(mg.FERRAMENTAS) <= set(assistente.permitidas(tudo)) and "câmeras de segurança" in prompt(tudo)

    so_ler = _conta(db, "so.ler", telefone="+5517997375555", meuguarda_liberado=True)
    nomes = set(assistente.permitidas(so_ler))
    assert set(mg.LEITURA) <= nomes and not set(mg.ATUACAO) & nomes
    # sem a atuação, a IA não ouve o nome das ferramentas de atuação (chamaria fora da lista)
    assert "alarme_cameras" not in prompt(so_ler) and "não estão liberados para esta pessoa" in prompt(so_ler)

    sem = _conta(db, "sem.cameras", telefone="+5517997373333")
    assert not set(mg.FERRAMENTAS) & set(assistente.permitidas(sem))
    assert "foto_camera" not in prompt(sem) and "não está liberada para esta pessoa" in prompt(sem)
    # a plataforma não usa o bot: sem portão no meuGuarda, sem ferramenta
    adm = _conta(db, "adm.um", Perfil.ADMINISTRADOR, "+5517997374444", bot_meuguarda=True, meuguarda_liberado=True)
    assert not set(mg.FERRAMENTAS) & set(assistente.permitidas(adm))


def test_a_sessao_e_a_da_propria_pessoa_no_portao_do_perfil(db):
    from jose import jwt

    from app.core.config import get_settings

    for perfil, portao, escopo in ((Perfil.GESTOR_EMPRESA, "empresa", "empresa"), (Perfil.TECNICO, "tecnico", "tecnico"),
                                   (Perfil.CLIENTE, "cliente", None)):
        u = _conta(db, f"p.{portao}", perfil, None)
        c = mg.cliente(u)
        token = c._cabecalhos["Authorization"].removeprefix("Bearer ")
        dados = jwt.decode(token, get_settings().gs_jwt_secret, algorithms=["HS256"])
        assert c._cabecalhos["X-Portao"] == portao and dados["sub"] == str(u.id) and dados.get("escopo") == escopo


async def test_estado_das_cameras(db, meuguarda):
    r = await mg.cameras(_ctx(db), {"usina": "pereiras"})
    assert r["usina"] == "UFV Pereiras" and len(r["cameras"]) == 6            # o NVR não é câmera
    meuguarda.cams[1]["deteccao_desligada_ate"] = "2099-01-01T21:00:00+00:00"
    meuguarda.cams[1]["deteccao_por"], meuguarda.cams[1]["deteccao_motivo"] = "Renan", "roçagem"
    r = await mg.cameras(_ctx(db, apelido="t2", telefone="+5517997375555"), {})
    assert r["cameras"][1]["alarme"] == "desligado até 01/01 18:00 por Renan (roçagem)"
    assert r["alarmes_abertos"]["total"] == 1 and r["alarmes_abertos"]["por_tipo"] == {"veiculo": 1}


async def test_o_link_vai_pelo_sistema_e_fica_fora_do_log(db, meuguarda):
    ctx = _ctx(db)
    r = await mg.ver_camera(ctx, {"camera": "perimetro 3"})
    assert r["link_enviado_pelo_sistema"] and "url" not in r and "https" not in str(r)
    assert ctx.rodape and "https://mg.test/ver/tok-3-1" in ctx.rodape[0]
    assert "tok-3-1" not in assistente._sem_segredos("\n\n".join(ctx.rodape), ctx.segredos)
    # ambígua: pergunta, não escolhe
    r = await mg.ver_camera(ctx, {"camera": "térmica"})
    assert "ambígua" in r["erro"] and len(r["opcoes"]) == 3


async def test_a_foto_chega_no_chat_e_a_demora_do_pc_e_dita(db, meuguarda, monkeypatch):
    enviados = []

    async def _enviar(**k):
        enviados.append(k)
        return {"ok": True}

    monkeypatch.setattr(mg.whatsapp, "enviar_conteudo", _enviar)
    ctx = _ctx(db)
    r = await mg.foto_camera(ctx, {"camera": "Térmica 02", "canal": 2})
    assert r["enviado_no_chat"] and enviados[0]["tipo"] == "image" and enviados[0]["arquivo"] == b"\xff\xd8jpeg"
    meuguarda.foto_falha = _recusa(504, "O PC da usina não respondeu a tempo. Tente de novo em instantes.")
    r = await mg.foto_camera(ctx, {"camera": "Térmica 02"})
    assert "PC da usina não respondeu" in r["erro"]
    meuguarda.foto_falha = _recusa(403, "Seu papel não permite: ver ao vivo")
    assert (await mg.foto_camera(ctx, {"camera": "Térmica 02"}))["erro"] == \
        "O meuGuarda recusou: Seu papel não permite: ver ao vivo."


async def test_desligar_o_alarme_pede_o_motivo_e_o_sim(db, meuguarda):
    ctx = _ctx(db)
    r = await mg.alarme_cameras(ctx, {"ligar": False, "cameras": ["perímetro 1", "perímetro 3"], "horas": 4})
    assert "motivo" in r["erro"] and ctx.proposta is None and not meuguarda.deteccoes
    r = await mg.alarme_cameras(ctx, {"ligar": False, "cameras": ["perímetro 1", "perímetro 3"], "horas": 4,
                                      "motivo": "tem gente roçando"})
    p = ctx.proposta
    assert r["proposta_pendente"] == "Desligar o alarme de 2 câmeras de UFV Pereiras, por 4 h"
    assert p.confirmacao == "sim" and p.parte == "bot_meuguarda" and not meuguarda.deteccoes
    assert p.detalhes == ["Perímetro 01, Perímetro 03", "Motivo: tem gente roçando"]
    assert helper.e_sim("Sim", p.resumo) and helper.e_sim("Pode desligar", p.resumo)
    assert not helper.e_sim("Pode ligar", p.resumo)
    feito = await helper._rodar(p, db, ctx.user, ctx.telefone)
    assert meuguarda.deteccoes == [(1, False, [2, 3], 240, "tem gente roçando")]
    assert feito.startswith("✅ Alarme de 2 câmeras de UFV Pereiras desligado até 01/01 18:00")


async def test_ate_as_18h_e_a_hora_do_servidor_em_brasilia(db, meuguarda, monkeypatch):
    """12/11/2026, 13:57: "Pessoal trabalhando. Até as 18hr." e o bot respondeu que as 18h já tinham passado (o prompt
    só tinha a data). Regra do Renan: vale a hora do nosso servidor, em Brasília, e a conta é do servidor, na hora do Sim."""
    from app.core import datas
    agora = datas.agora().replace(hour=13, minute=57, second=0, microsecond=0)
    monkeypatch.setattr(mg, "agora", lambda: agora)
    monkeypatch.setattr(assistente, "agora", lambda: agora)
    assert "agora são 13:57 (America/Sao_Paulo" in assistente._sistema(_ctx(db, telefone="+5517997372222", apelido="t2"))
    ctx = _ctx(db)
    r = await mg.alarme_cameras(ctx, {"ligar": False, "cameras": ["todas"], "ate": "18h", "motivo": "pessoal trabalhando"})
    assert r["proposta_pendente"] == "Desligar o alarme de 6 câmeras de UFV Pereiras, até 18:00"
    agora = agora.replace(hour=14, minute=3, second=40)   # o Sim veio 6 min depois: continua até as 18:00
    await helper._rodar(ctx.proposta, db, ctx.user, ctx.telefone)
    assert meuguarda.deteccoes[-1][3] == 237              # 3 h 56 min 20 s, para cima
    r = await mg.alarme_cameras(_ctx(db, telefone="+5517997373333", apelido="t3"),
                                {"ligar": False, "cameras": ["todas"], "ate": "13:00", "motivo": "pessoal trabalhando"})
    assert r["erro"].startswith("13:00 já passou: agora são 14:03")


def test_desligado_sem_prazo_no_app_vira_sem_prazo():
    """O app do meuGuarda desliga "sem prazo" gravando 31/12/9999: o bot não pode dizer "até 31/12 21:00"."""
    assert mg._ate("9999-12-31T00:00:00+00:00") == "sem prazo"
    assert mg._ate("2020-01-01T00:00:00+00:00") is None


async def test_a_parte_desligada_no_meio_nao_executa(db, meuguarda):
    ctx = _ctx(db)
    await mg.alarme_cameras(ctx, {"ligar": True, "cameras": ["todas"]})
    assert ctx.proposta.resumo == "Ligar de novo o alarme de 6 câmeras de UFV Pereiras"
    ctx.user.bot_meuguarda = False                        # o gerente desligou enquanto a ação esperava
    assert await helper._rodar(ctx.proposta, db, ctx.user, ctx.telefone) == helper.PARTE_DESLIGADA
    assert meuguarda.deteccoes == []


async def test_sem_a_permissao_de_la_nem_propoe(db, meuguarda):
    meuguarda.permissoes = ["cameras.ver"]
    ctx = _ctx(db)
    r = await mg.alarme_cameras(ctx, {"ligar": False, "cameras": ["Térmica 01"], "motivo": "manutenção na câmera"})
    assert "não liga nem desliga alarme" in r["erro"] and ctx.proposta is None
    r = await mg.alarme_cameras(ctx, {"ligar": False, "cameras": ["Câmera 99"], "motivo": "manutenção na câmera"})
    assert ctx.proposta is None


# ── classificar os eventos em massa ─────────────────────────────────────────
@pytest.fixture
def com_eventos(meuguarda):
    meuguarda.contagens, meuguarda.lotes = [], []

    async def contar(filtro):
        meuguarda.contagens.append(filtro)
        return {"total": 257, "por_camera": [{"nome": "Perímetro 01", "n": 171}, {"nome": "Térmica 03", "n": 84},
                                             {"nome": "Dome SKID 02", "n": 2}],
                "por_tipo": [{"tipo": "pessoa", "n": 252}, {"tipo": "veiculo", "n": 5}]}

    async def classificar_lote(filtro, classificacao, motivo):
        meuguarda.lotes.append((filtro, classificacao, motivo))
        return {"classificados": 257, "cameras": 3}

    meuguarda.contar, meuguarda.classificar_lote = contar, classificar_lote
    return meuguarda


async def test_classificar_em_massa_mostra_quantos_e_espera_o_sim(db, com_eventos, monkeypatch):
    from datetime import date

    monkeypatch.setattr("app.core.datas.hoje", lambda: date(2026, 11, 11))
    ctx = _ctx(db)
    r = await mg.classificar_eventos(ctx, {"classificacao": "manutencao", "motivo": "pessoa trabalhando",
                                           "usina": "Pereiras"})
    assert r["proposta_pendente"] == "Classificar 257 eventos de UFV Pereiras como equipe/manutenção"
    p = ctx.proposta
    assert p.detalhes == ["Câmeras: Perímetro 01 (171), Térmica 03 (84), Dome SKID 02 (2)",
                          "Tipos: pessoa (252), veiculo (5)", "Período: 11/11", "Motivo: pessoa trabalhando"]
    # o filtro do dia inteiro de Brasília, só os sem classificação, e nada gravado antes do Sim
    assert com_eventos.contagens == [{"usina_id": 1, "de": "2026-11-11T00:00:00-03:00",
                                      "ate": "2026-11-12T00:00:00-03:00", "so_sem_classificacao": True}]
    assert com_eventos.lotes == [] and p.parte == "bot_meuguarda" and p.confirmacao == "sim"
    assert helper.e_sim("Sim", p.resumo) and helper.e_sim("Pode desclassificar", p.resumo)
    feito = await helper._rodar(p, db, ctx.user, ctx.telefone)
    assert com_eventos.lotes == [(com_eventos.contagens[0], "manutencao", "pessoa trabalhando")]
    assert feito == "✅ 257 eventos de UFV Pereiras classificados como equipe/manutenção. Motivo: pessoa trabalhando."


async def test_classificar_por_camera_tipo_e_periodo(db, com_eventos):
    ctx = _ctx(db)
    await mg.classificar_eventos(ctx, {"classificacao": "falso", "motivo": "vento nas árvores", "cameras": ["perímetro 1"],
                                       "tipos": ["veiculo"], "de": "2026-11-09", "ate": "2026-11-10"})
    assert com_eventos.contagens[0] == {"usina_id": 1, "de": "2026-11-09T00:00:00-03:00",
                                        "ate": "2026-11-11T00:00:00-03:00", "so_sem_classificacao": True,
                                        "camera_ids": [2], "tipos": ["veiculo"]}
    assert ctx.proposta.detalhes[2] == "Período: 09/11 a 10/11"


async def test_classificar_sem_motivo_sem_classe_ou_sem_evento_nao_propoe(db, com_eventos):
    ctx = _ctx(db)
    assert "motivo" in (await mg.classificar_eventos(ctx, {"classificacao": "falso", "motivo": ""}))["erro"]
    assert "classificação" in (await mg.classificar_eventos(ctx, {"classificacao": "x", "motivo": "vento forte"}))["erro"]

    async def nada(filtro):
        return {"total": 0, "por_camera": [], "por_tipo": []}

    com_eventos.contar = nada
    r = await mg.classificar_eventos(ctx, {"classificacao": "falso", "motivo": "vento forte"})
    assert r["nenhum_evento"] and ctx.proposta is None and com_eventos.lotes == []
    com_eventos.permissoes = ["alarmes.ver"]
    r = await mg.classificar_eventos(ctx, {"classificacao": "falso", "motivo": "vento forte"})
    assert "não classifica eventos" in r["erro"]


async def test_a_tela_usuarios_le_o_que_cada_pessoa_tem_no_meuguarda(db, meuguarda):
    from app.api.v1 import empresa as rotas

    async def pessoas():
        return [{"apelido": "kewyn", "papel": "Gestor", "usinas": [], "telegram": True,
                 "ultimo_acesso": "2026-11-11T20:00:00+00:00"},
                {"apelido": "camila", "papel": "Cliente", "usinas": [1], "telegram": False, "ultimo_acesso": None},
                {"apelido": "vigia", "papel": "Cliente", "usinas": [], "telegram": False, "ultimo_acesso": None}]

    async def papeis():
        return {"papeis": [{"nome": "Gestor", "permissoes": ["cameras.ver", "alarmes.tratar"]},
                           {"nome": "Cliente", "permissoes": ["cameras.ver"]}],
                "catalogo": {"cameras.ver": "Ver câmeras e mapa", "alarmes.tratar": "Tratar alarme"}}

    meuguarda.pessoas, meuguarda.papeis = pessoas, papeis
    gerente = _conta(db, "gerente.mg", Perfil.GESTOR_EMPRESA, "+5517997376666")
    r = (await rotas.meuguarda_da_empresa(gerente)).pessoas
    assert r["kewyn"].usinas is None and r["kewyn"].pode == ["Ver câmeras e mapa", "Tratar alarme"] and r["kewyn"].telegram
    assert r["camila"].usinas == ["UFV Pereiras"] and r["camila"].ultimo_acesso is None
    assert r["vigia"].usinas == []                         # Cliente sem usina liberada não vê nada (não é "todas")

    async def recusa():
        raise _recusa(403, "Seu papel não permite: Gerenciar clientes, pessoas e acessos")

    meuguarda.pessoas = recusa
    out = await rotas.meuguarda_da_empresa(gerente)
    assert out.erro == "O meuGuarda recusou: Seu papel não permite: Gerenciar clientes, pessoas e acessos." and not out.pessoas


async def test_a_tela_diz_pronto_se_o_bot_consulta_cameras(db):
    from app.api.v1 import empresa as rotas

    gerente = _conta(db, "gerente.cam", Perfil.GESTOR_EMPRESA, "+5517997377777")
    so_celular = _conta(db, "so.celular", telefone="+5517997378888", meuguarda_liberado=True)
    atua = _conta(db, "atua.um", telefone="+5517997379999", meuguarda_liberado=True, bot_meuguarda=True)
    sem_acesso = _conta(db, "sem.acesso", telefone="+5517997370000")
    falta = {u.apelido: u.cameras_no_whatsapp_falta for u in await rotas.usuarios_detalhados(db, gerente)}
    # o acesso sozinho não faz o bot responder a quem não usa o WhatsApp (o bot só atende quem tem uma parte ligada)
    assert falta["so.celular"] == "ligar uma chave do WhatsApp (geração, manutenção, helper ou atuar)"
    assert falta["atua.um"] is None and falta["sem.acesso"] == "o acesso ao meuGuarda"
    # e é a mesma régua do bot
    assert ("cameras" in assistente.permitidas(atua)) and atua.bot_liberado
    assert not so_celular.bot_liberado and sem_acesso.meuguarda_liberado is False


async def test_tirar_o_acesso_derruba_as_sessoes_no_meuguarda_na_hora(db, meuguarda):
    from app.api.v1 import empresa as rotas

    encerradas = []

    async def encerrar(apelido):
        encerradas.append(apelido)
        if apelido == "nunca.entrou":
            raise _recusa(404, "Pessoa não encontrada")
        return {"encerradas": 2}

    meuguarda.encerrar_sessoes = encerrar
    gerente = _conta(db, "gerente.tira", Perfil.GESTOR_EMPRESA, "+5517997371212")
    tecnico = _conta(db, "tecnico.tira", meuguarda_liberado=True, telefone="+5517997371313")
    novato = _conta(db, "nunca.entrou", meuguarda_liberado=True, telefone="+5517997371414")
    await rotas.editar_conta_da_empresa(tecnico.id, rotas.ContaPatch(meuguarda_liberado=False), db, gerente)
    await rotas.editar_conta_da_empresa(novato.id, rotas.ContaPatch(meuguarda_liberado=False), db, gerente)   # 404 calado
    await rotas.editar_conta_da_empresa(tecnico.id, rotas.ContaPatch(meuguarda_liberado=False), db, gerente)  # já fora
    await rotas.editar_conta_da_empresa(tecnico.id, rotas.ContaPatch(meuguarda_liberado=True), db, gerente)   # ligar não
    assert encerradas == ["tecnico.tira", "nunca.entrou"]


async def test_entrada_na_usina_vai_ao_controle_de_acesso_com_a_os(db, meuguarda, monkeypatch):
    """O Renan, 15/12/2026 (pelo terminal CFTV): avisar pelo WhatsApp que vai entrar numa usina fica no Controle de
    acesso do meuGuarda e a central é avisada; com OS aberta no meuPlano para a usina, o número vai junto."""
    from app.models.plant import PlantLink

    chamadas = []

    async def entrada(acao, motivo=None, resposta=None, ref=None, origem="bot", usina_gs_id=None, usina_id=None,
                      os=None):
        chamadas.append((acao, motivo, origem, usina_id, os))
        return {"texto": "Anotado: entrada registrada. A central foi avisada.", "execucao_id": 7}

    meuguarda.entrada = entrada
    ctx = _ctx(db)
    so_leitura = _conta(db, "so.ve", telefone="+5517997376666", meuguarda_liberado=True)
    assert "entrada_na_usina" in assistente.permitidas(so_leitura)     # vem com o acesso, sem a atuação

    r = await mg.entrada_na_usina(ctx, {"acao": "entrou", "usina": "pereiras", "motivo": "vou trocar o fusível"})
    assert r["texto"].startswith("Anotado") and "os" not in r
    assert chamadas[-1] == ("entrou", "vou trocar o fusível", "bot", 1, None)

    db.add(PlantLink(id=2, nome="UFV Pereiras", mp_usina_id=50))
    db.commit()

    async def os_aberta(c, gs):
        return "1638" if gs == 2 else None

    monkeypatch.setattr(mg, "_os_aberta", os_aberta)
    r = await mg.entrada_na_usina(ctx, {"acao": "entrou", "usina": "pereiras"})
    assert r["os"] == "1638" and chamadas[-1][4] == "1638"
    await mg.entrada_na_usina(ctx, {"acao": "entrou", "usina": "pereiras", "os": "OS 1700"})
    assert chamadas[-1][4] == "1700"                       # a que a pessoa disse vence
    await mg.entrada_na_usina(ctx, {"acao": "saiu", "usina": "pereiras"})
    assert chamadas[-1][0] == "saiu" and chamadas[-1][4] is None

    async def recusa(*a, **k):
        raise _recusa(403, "Você não está autorizado nesta usina")

    meuguarda.entrada = recusa
    r = await mg.entrada_na_usina(ctx, {"acao": "entrou", "usina": "pereiras"})
    assert "não está autorizado" in r["erro"]


async def test_a_os_aberta_e_a_da_usina_e_da_pessoa(db, monkeypatch):
    from app.models.plant import PlantLink
    from app.services import vinculos

    ctx = _ctx(db)
    db.add(PlantLink(id=2, nome="UFV Pereiras", mp_usina_id=50))
    db.add(VinculoProduto(gs_user_id=ctx.user.id, produto="meuplano", usuario_remoto_id="92", token_cifrado="x"))
    db.commit()

    class MP:
        async def tarefas_em_campo(self, campo_id):
            assert campo_id == 92
            return [{"os_id": 1, "plant_id": 50, "status": "APROVADA", "scheduled_date": "2026-12-01"},
                    {"os_id": 2, "plant_id": 51, "status": "PROGRAMADA", "scheduled_date": "2026-12-01"},
                    {"os_id": 3, "plant_id": 50, "status": "PROGRAMADA", "scheduled_date": "2099-01-01"},
                    {"os_id": 4, "plant_id": 50, "status": "EM_ANDAMENTO", "scheduled_date": "2026-12-02"}]

    monkeypatch.setattr(vinculos, "cliente_meuplano", lambda db, uid, so_proprio=False: MP())
    assert await mg._os_aberta(ctx, 2) == "4"              # aberta, desta usina, de hoje para trás
    assert await mg._os_aberta(ctx, 3) is None             # usina sem link no GS
