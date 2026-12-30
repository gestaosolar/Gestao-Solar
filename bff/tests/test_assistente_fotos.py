"""Fotos do WhatsApp anexadas numa tarefa do meuPlano. Pedido do Renan (26/10/2026): "Quero poder enviar uma ou mais
fotos para qualquer tarefa em aberto para técnico, ou até mesmo em análise e/ou concluída para gestores". Antes o bot
respondia "por aqui eu não recebo anexos".
"""

import asyncio
import json
import re
from types import SimpleNamespace

import httpx
import pytest

from app.models.conversa_whatsapp import RegistroBot
from app.models.user import Perfil
from app.services import assistente
from app.services import assistente_fotos as fotos
from app.services import assistente_geracao as ger
from app.services import assistente_helper as h
from app.services import vinculos
from tests.test_assistente_whatsapp import _conta, bot_local  # noqa: F401 (bot_local é fixture)


@pytest.mark.parametrize("status,tecnico,gestor", [
    ("PREVISTA", True, True), ("PLANEJADA", True, True), ("PROGRAMADA", True, True), ("EM_ANDAMENTO", True, True),
    ("REALIZADA", False, True), ("APROVADA", False, True), ("CANCELADA", False, False), (None, False, False)])
def test_o_tecnico_anexa_na_tarefa_em_aberto_e_o_gestor_tambem_em_analise_e_concluida(status, tecnico, gestor):
    assert (fotos.recusa(SimpleNamespace(perfil=Perfil.TECNICO), status) is None) is tecnico
    assert (fotos.recusa(SimpleNamespace(perfil=Perfil.GESTOR_EMPRESA), status) is None) is gestor


def _erro(codigo, detalhe=""):
    req = httpx.Request("POST", "http://meuplano")
    return httpx.HTTPStatusError(str(codigo), request=req, response=httpx.Response(codigo, json={"detail": detalhe},
                                                                                   request=req))


class _MeuPlano:
    def __init__(self):
        self.tarefas = {t["id"]: t for t in (
            {"id": 9331, "name": "Roçagem embaixo dos módulos", "status": "EM_ANDAMENTO", "os_id": 1845,
             "plant_name": "UFV Pirapozinho"},
            {"id": 9332, "name": "Limpeza de módulos", "status": "APROVADA", "os_id": 1845, "plant_name": "UFV Pirapozinho"},
        )}
        self.anexos, self.recusa, self.destinos = [], None, []
        #: a ficha de cada tarefa (a 9332, aprovada, foi emitida: não recebe anexo); sem ficha, o meuPlano dá 400
        self.fichas = {9331: {"test_asset_id": 70, "session_id": 500, "session_status": "IN_PROGRESS"},
                       9332: {"test_asset_id": 71, "session_id": 501, "session_status": "FINALIZED"}}
        self.ordens = {1845: {"id": 1845, "name": "Roçagem e limpeza", "status": "EM_EXECUCAO",
                              "plant_name": "UFV Pirapozinho"}}

    async def ordem_servico(self, so_id):
        if so_id not in self.ordens:
            raise _erro(404)
        return self.ordens[so_id]

    async def anexar_na_os(self, so_id, nome, conteudo, tipo, descricao):
        self.anexos.append((so_id, nome, conteudo, tipo, descricao, None))
        self.destinos.append("anexos da OS")
        return {"id": len(self.anexos)}

    async def tarefa(self, tid):
        if tid not in self.tarefas:
            raise _erro(404)
        return self.tarefas[tid]

    async def tarefas_da_ordem(self, so_id):
        return [t for t in self.tarefas.values() if t["os_id"] == so_id]

    async def anexar_na_tarefa(self, tid, nome, conteudo, tipo, descricao, autor):
        if self.recusa:
            raise _erro(403, self.recusa)
        self.anexos.append((tid, nome, conteudo, tipo, descricao, autor))
        self.destinos.append("anexos da tarefa")
        return {"id": len(self.anexos)}

    async def abrir_ficha(self, tid, autor, equipment_id=None, apelido=None):
        if tid not in self.fichas:
            raise _erro(400, "Tarefa sem equipamento — sem formulário de ensaio.")
        return self.fichas[tid]

    async def anexar_na_ficha(self, ficha, nome, conteudo, tipo, descricao, autor):
        if self.recusa:
            raise _erro(403, self.recusa)
        tid = next(t for t, f in self.fichas.items() if f is ficha)
        self.anexos.append((tid, nome, conteudo, tipo, descricao, autor))
        self.destinos.append("ficha")
        return {"id": len(self.anexos)}


@pytest.fixture
def cenario(db, bot_local, monkeypatch):
    """A IA de mentira: a foto com "tarefa N" ou "OS N" na legenda (ou o número depois) vira `anexar_fotos`; sem
    dizer onde, ela pergunta. O meuPlano e o gateway também de mentira."""
    mp = _MeuPlano()
    monkeypatch.setattr(vinculos, "cliente_meuplano", lambda db_, uid, so_proprio=False: mp)
    monkeypatch.setattr(fotos, "JUNTAR_S", 0)
    baixadas = []

    async def _baixar(mid):
        baixadas.append(mid)
        return (f"MP4{mid}".encode(), "video/mp4") if mid >= 100 else (f"JPG{mid}".encode(), "image/jpeg")

    async def _nada(*a, **k):
        return None

    async def _llm(msgs, ferramentas=None, obrigatoria=False, **k):
        if obrigatoria:                                    # o resto do pedido, depois do Sim: só as fotos
            return {"content": "", "tool_calls": [{"id": "r1", "type": "function", "function": {
                "name": "fim_do_pedido", "arguments": json.dumps({"situacao": "feito"})}}]}
        ultima = msgs[-1]
        if ultima["role"] == "tool":
            return {"content": json.loads(ultima["content"]).get("erro") or "Certo."}
        bot_local.llm.append(ultima["content"])
        if m := re.search(r"(tarefa|os)\s*(\d+)", ultima["content"], re.I):
            chave = "os" if m[1].lower() == "os" else "tarefa"
            args = {chave: int(m[2]), **({"anexos_da_os": True} if "anexos da os" in ultima["content"].lower() else {})}
            return {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "anexar_fotos", "arguments": json.dumps(args)}}]}
        return {"content": "Em qual tarefa ou OS eu anexo?"}

    monkeypatch.setattr(assistente.whatsapp, "baixar_midia", _baixar)
    monkeypatch.setattr(assistente, "_llm", _llm)
    monkeypatch.setattr(ger, "preparar", _nada)
    fotos._RECEBIDAS.clear()
    return SimpleNamespace(mp=mp, baixadas=baixadas, bot=bot_local)


def _pessoa(db, perfil=Perfil.TECNICO):
    p = _conta(db, "kewyn", "+5517997367733")
    p.perfil = perfil
    db.commit()
    return p


def _foto(p, n, legenda=""):
    return {"id": n, "telefone": p.telefone, "wa_id": "1", "tipo": "image", "texto": None,
            "midia": {"mime": "image/jpeg", "legenda": legenda}}


async def _sim(db, p, n):
    h.mostrada(p.id)
    await assistente.atender({"id": n, "telefone": p.telefone, "wa_id": "1", "tipo": "text", "texto": "Sim"})


async def test_o_album_vira_uma_resposta_e_as_fotos_entram_na_tarefa_com_o_sim(db, cenario):
    p = _pessoa(db)
    # o álbum: uma mensagem por foto, a legenda só na primeira, as três antes de a primeira ser atendida
    await asyncio.gather(*(assistente.atender(_foto(p, i, "tarefa 9331" if i == 1 else "")) for i in (1, 2, 3)))
    assert cenario.bot.llm == ["[📷 3 foto(s) recebida(s), ainda não anexada(s)] tarefa 9331"]   # a IA, uma vez
    assert h.PENDENTES[p.id].resumo == "Anexar 3 foto(s) na ficha da tarefa #9331 «Roçagem embaixo dos módulos»"
    assert h.PENDENTES[p.id].detalhes == ["OS 1845 · UFV Pirapozinho"] and cenario.mp.anexos == []   # nada antes do Sim
    await _sim(db, p, 4)
    assert cenario.bot.enviados[-1] == "✅ 3 foto(s) anexada(s) na ficha da tarefa #9331 (Fotos e anexos)."
    assert cenario.mp.destinos == ["ficha"] * 3          # onde a equipe procura a foto de campo (04/11/2026)
    assert [(t, c, d, a) for t, _, c, _, d, a in cenario.mp.anexos] == [
        (9331, b"JPG1", "tarefa 9331", "Kewyn"), (9331, b"JPG2", "Foto enviada pelo WhatsApp", "Kewyn"),
        (9331, b"JPG3", "Foto enviada pelo WhatsApp", "Kewyn")]
    assert fotos.recebidas(p.telefone) == []                                  # anexadas não voltam numa próxima vez
    log = [r.pergunta for r in db.query(RegistroBot).order_by(RegistroBot.id)]
    assert log[:2] == ["[📷 foto]", "[📷 foto]"] and log[2].startswith("[📷 3 foto(s)")


async def test_sem_dizer_onde_o_bot_pergunta_e_a_resposta_seguinte_anexa(db, cenario):
    p = _pessoa(db)
    await assistente.atender(_foto(p, 1))
    assert cenario.bot.enviados == ["Em qual tarefa ou OS eu anexo?"] and p.id not in h.PENDENTES
    await assistente.atender({"id": 2, "telefone": p.telefone, "wa_id": "1", "tipo": "text", "texto": "na OS 1845"})
    assert h.PENDENTES[p.id].resumo.startswith("Anexar 1 foto(s) na ficha da tarefa #9331")   # a única da OS que o técnico pode
    await _sim(db, p, 3)
    assert [a[0] for a in cenario.mp.anexos] == [9331]


async def test_o_tecnico_nao_anexa_na_tarefa_concluida_e_o_gestor_anexa(db, cenario):
    p = _pessoa(db)
    await assistente.atender(_foto(p, 1, "tarefa 9332"))
    assert "#9332 está concluída: nela só o gestor da O&M anexa." in cenario.bot.enviados[-1]
    assert p.id not in h.PENDENTES
    p.perfil = Perfil.GESTOR_EMPRESA
    db.commit()
    await assistente.atender(_foto(p, 2, "tarefa 9332"))
    assert h.PENDENTES[p.id].resumo.startswith("Anexar 2 foto(s) na ficha da tarefa #9332")


async def test_a_situacao_e_conferida_de_novo_no_sim_e_a_recusa_do_meuplano_chega_inteira(db, cenario):
    p = _pessoa(db)
    await assistente.atender(_foto(p, 1, "tarefa 9331"))
    cenario.mp.tarefas[9331]["status"] = "REALIZADA"                # o técnico concluiu enquanto esperava o Sim
    await _sim(db, p, 2)
    # (o 2º parágrafo é o resto do pedido, que não some calado)
    assert cenario.bot.enviados[-1].split("\n\n")[0] == ("❌ A tarefa #9331 está em análise: nela só o gestor da O&M "
                                                          "anexa. Nenhuma foto foi anexada.")
    cenario.mp.tarefas[9331]["status"] = "EM_ANDAMENTO"
    cenario.mp.recusa = "Sem permissão para editar tarefas"
    await assistente.atender(_foto(p, 3, "tarefa 9331"))
    await _sim(db, p, 4)
    assert cenario.bot.enviados[-1].split("\n\n")[0] == ("❌ O meuPlano recusou: Sem permissão para editar tarefas. "
                                                          "Nenhuma foto foi anexada.")
    assert len(fotos.recebidas(p.telefone)) == 2 and cenario.mp.anexos == []   # nada se perdeu: dá para tentar de novo


async def test_sem_a_parte_do_meuplano_a_ferramenta_nao_existe(db, cenario):
    p = _pessoa(db)
    p.bot_meuplano = False
    db.commit()
    assert "anexar_fotos" not in assistente.permitidas(p)
    db.refresh(p)
    p.bot_meuplano = True
    assert "anexar_fotos" in assistente.permitidas(p)


async def test_tarefa_sem_ficha_que_receba_vai_aos_anexos_e_o_fim_diz_onde(db, cenario):
    p = _pessoa(db, Perfil.GESTOR_EMPRESA)
    cenario.mp.tarefas[9333] = {"id": 9333, "name": "Visita", "status": "EM_ANDAMENTO", "os_id": 1846,
                                "plant_name": "UFV TIETE"}
    for n, tarefa in ((1, 9333), (3, 9332)):             # 9333 sem ficha (400); a da 9332 foi emitida ao cliente
        await assistente.atender(_foto(p, n, f"tarefa {tarefa}"))
        await _sim(db, p, n + 1)
        assert cenario.bot.enviados[-1] == f"✅ 1 foto(s) anexada(s) nos Anexos da tarefa #{tarefa}, não na ficha."
    assert cenario.mp.destinos == ["anexos da tarefa"] * 2


async def test_a_foto_e_o_texto_logo_depois_sao_um_pedido_so(db, cenario, monkeypatch):
    """04/11/2026: as fotos sem legenda e, 8 s depois, "anexe essas fotos na tarefa…": o bot respondia às fotos
    ("em qual tarefa?") e só depois ao texto, um turno atrás da pessoa."""
    p = _pessoa(db)
    monkeypatch.setattr(assistente, "ESPERA_FOTO_S", 1.0)
    vistas = []

    async def _llm(msgs, ferramentas=None, **k):
        vistas.append([m["content"] for m in msgs if m["role"] == "user"])
        return {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "anexar_fotos", "arguments": json.dumps({"tarefa": 9331})}}]} if len(vistas) == 1 else \
            {"content": "Certo."}

    monkeypatch.setattr(assistente, "_llm", _llm)
    texto = {"id": 9, "telefone": p.telefone, "wa_id": "1", "tipo": "text", "texto": "anexe na roçagem, tarefa 9331"}

    async def _depois():
        await asyncio.sleep(0.3)
        await assistente.atender(texto)

    await asyncio.gather(assistente.atender(_foto(p, 1)), _depois())
    assert vistas[0] == ["[📷 1 foto(s) recebida(s), ainda não anexada(s)]", texto["texto"]]   # uma volta, os dois
    assert "Em qual tarefa" not in " ".join(str(e) for e in cenario.bot.enviados)
    assert h.PENDENTES[p.id].pedido.endswith(texto["texto"])
    log = [(r.pergunta, r.resposta) for r in db.query(RegistroBot).order_by(RegistroBot.id)]
    assert log[0] == ("[📷 1 foto(s) recebida(s), ainda não anexada(s)]", assistente.JUNTADA)


def _video(p, n, legenda=""):
    return {"id": n, "telefone": p.telefone, "wa_id": "1", "tipo": "video", "texto": None,
            "midia": {"mime": "video/mp4", "legenda": legenda}}


async def test_o_video_entra_na_ficha_como_a_foto(db, cenario):
    """06/11/2026, pedido do dono: "Faça o bot aceitar vídeo para anexar nas tarefas e OS" (antes: "Imagem, vídeo e
    arquivo ainda não")."""
    p = _pessoa(db)
    await asyncio.gather(assistente.atender(_foto(p, 1, "tarefa 9331")), assistente.atender(_video(p, 100)))
    assert cenario.bot.llm == ["[📷 1 foto(s) e 1 vídeo(s) recebido(s), ainda não anexado(s)] tarefa 9331"]
    assert h.PENDENTES[p.id].resumo == "Anexar 1 foto(s) e 1 vídeo(s) na ficha da tarefa #9331 «Roçagem embaixo dos módulos»"
    await _sim(db, p, 2)
    assert cenario.bot.enviados[-1] == "✅ 1 foto(s) e 1 vídeo(s) anexado(s) na ficha da tarefa #9331 (Fotos e anexos)."
    assert [(n, c, t, d) for _, n, c, t, d, _ in cenario.mp.anexos] == [
        ("whatsapp-1.jpeg", b"JPG1", "image/jpeg", "tarefa 9331"),
        ("whatsapp-2.mp4", b"MP4100", "video/mp4", "Vídeo enviado pelo WhatsApp")]
    assert cenario.mp.destinos == ["ficha", "ficha"]


async def test_nos_anexos_da_os_e_a_regra_da_situacao_da_os(db, cenario):
    p = _pessoa(db)
    await assistente.atender(_video(p, 100, "nos anexos da OS 1845"))
    assert h.PENDENTES[p.id].resumo == "Anexar 1 vídeo(s) nos Anexos da OS #1845 «Roçagem e limpeza»"
    assert h.PENDENTES[p.id].detalhes == ["UFV Pirapozinho"]
    await _sim(db, p, 101)
    assert cenario.bot.enviados[-1] == "✅ 1 vídeo(s) anexado(s) nos Anexos da OS #1845."
    assert cenario.mp.destinos == ["anexos da OS"] and cenario.mp.anexos[0][:2] == (1845, "whatsapp-1.mp4")
    cenario.mp.ordens[1845]["status"] = "FECHADA"                 # fechada: só o gestor da O&M anexa
    await assistente.atender(_video(p, 102, "nos anexos da OS 1845"))
    assert "A OS #1845 está fechada: nela só o gestor da O&M anexa. Nada foi anexado." in cenario.bot.enviados[-1]
    assert p.id not in h.PENDENTES


def test_as_informacoes_do_relatorio_levam_so_as_fotos(db):
    fotos._RECEBIDAS.clear()
    fotos.guardar("+55", {"id": 1, "tipo": "image", "midia": {"mime": "image/jpeg"}})
    fotos.guardar("+55", {"id": 2, "tipo": "video", "midia": {"mime": "video/mp4"}})
    assert [f["id"] for f in fotos.recebidas("+55")] == [1, 2]
    assert [f["id"] for f in fotos.recebidas("+55", sem_video=True)] == [1]


def test_leva_nova_de_fotos_dez_minutos_depois_comeca_do_zero(monkeypatch):
    """16/11/2026: as 2 fotos da roçagem de Tietê (14:01, nunca anexadas) entraram na tarefa de Pirapozinho (14:16)."""
    from app.services import assistente_fotos as f

    agora = [1000.0]
    monkeypatch.setattr(f, "monotonic", lambda: agora[0])
    f.guardar("+5517997377626", {"id": 1, "tipo": "image"})
    agora[0] += 60
    f.guardar("+5517997377626", {"id": 2, "tipo": "image"})
    assert [x["id"] for x in f.recebidas("+5517997377626")] == [1, 2]
    agora[0] += f.NOVA_LEVA_S + 1
    f.guardar("+5517997377626", {"id": 3, "tipo": "image"})
    assert [x["id"] for x in f.recebidas("+5517997377626")] == [3]


# --------------------------------------------------------------------------- o zelador autônomo (07/12/2026)
def _zelador(db, mp_usina_id=39):
    from app.models.plant import PlantLink
    from app.models.user import UserPlantAccess
    p = _pessoa(db)
    u = PlantLink(mw_plant_slug="pirapozinho", mp_usina_id=mp_usina_id, nome="Pirapozinho")
    db.add(u)
    db.commit()
    db.add(UserPlantAccess(user_id=p.id, plant_link_id=u.id))
    db.commit()
    return p


def _botao(p, n, ident, titulo):
    return {"id": n, "telefone": p.telefone, "wa_id": "1", "tipo": "interactive", "texto": titulo, "botao": ident}


def _texto(p, n, t):
    return {"id": n, "telefone": p.telefone, "wa_id": "1", "tipo": "text", "texto": t}


@pytest.fixture
def zel(cenario, monkeypatch):
    """O meuPlano do zelador e a IA dele de mentira: `falas` guarda os FATOS que o código passou para a IA falar;
    `entende` é o que a IA "entende" do próximo texto livre; `ia_fora` derruba a IA."""
    from app.services import assistente_zelador as z
    st = SimpleNamespace(fotos=[], finalizar=[], falas=[], entende=[], ia_fora=False, abertas=[], botoes=[],
                         agora=z._agora())
    monkeypatch.setattr(z, "_agora", lambda: st.agora)

    async def _foto_do_zelador(usina, nome, conteudo, tipo, legenda, servico, momento):
        st.fotos.append((conteudo, servico, momento))
        return {"os_id": 1900, "criada": False}

    async def _eu():
        return {"zelador": True, "usinas": [{"id": 39, "nome": "Pirapozinho", "abertas": st.abertas}]}

    async def _finalizar(usina, servico):
        st.finalizar.append(servico)
        return {"fechadas": [{"os_id": 1900, "servico": "rocada"}, {"os_id": 1901, "servico": "veneno"}]
                if servico is None else [{"os_id": 1900, "servico": servico}]}

    cenario.mp.foto_do_zelador, cenario.mp.zelador_eu, cenario.mp.finalizar_do_zelador = _foto_do_zelador, _eu, _finalizar
    anterior = assistente._llm

    async def _llm(msgs, ferramentas=None, obrigatoria=False, **k):
        if "zelador" not in msgs[0]["content"]:
            return await anterior(msgs, ferramentas, obrigatoria, **k)
        if st.ia_fora:
            raise httpx.ConnectError("fora")
        if ferramentas:
            return {"content": "", "tool_calls": [{"id": "z", "type": "function", "function": {
                "name": "entender_zelador", "arguments": json.dumps(st.entende.pop(0))}}]}
        fatos = msgs[1]["content"].split("FATOS:\n")[1]
        st.falas.append(fatos)
        return {"content": "FALA " + fatos}

    monkeypatch.setattr(assistente, "_llm", _llm)
    real = assistente.whatsapp.enviar_conteudo

    async def _conteudo(**k):
        st.botoes.append([b["titulo"] for b in k.get("botoes") or []])
        return await real(**k)

    monkeypatch.setattr(assistente.whatsapp, "enviar_conteudo", _conteudo)
    return st


async def test_sem_contexto_pergunta_servico_e_momento_e_salva_o_album(db, cenario, zel):
    p = _zelador(db)
    await asyncio.gather(*(assistente.atender(_foto(p, i)) for i in (1, 2, 3)))
    assert zel.fotos == [] and zel.botoes[-1] == ["Roçada", "Veneno"]   # nada salvo antes de saber o serviço
    await assistente.atender(_botao(p, 4, "zl:rocada", "Roçada"))
    assert zel.botoes[-1] == ["Antes", "Durante", "Depois"]
    await assistente.atender(_botao(p, 5, "zl:antes", "Antes"))
    assert zel.fotos == [(b"JPG1", "rocada", "antes"), (b"JPG2", "rocada", "antes"), (b"JPG3", "rocada", "antes")]
    assert "3 foto(s) salva(s) como roçada, antes" in zel.falas[-1] and cenario.bot.llm == []
    await assistente.atender(_botao(p, 6, "zl:antes", "Antes"))           # botão velho: não salva de novo
    assert len(zel.fotos) == 3 and "já foram salvas" in cenario.bot.enviados[-1]


async def test_o_contexto_segue_e_de_vez_em_quando_confere_se_mudou(db, cenario, zel):
    from datetime import timedelta
    p = _zelador(db)
    zel.abertas = [{"servico": "rocada", "os_id": 2079, "aberta_em": zel.agora.isoformat(),
                    "ultima_foto_em": zel.agora.isoformat(), "ultimo_momento": "antes"}]
    await assistente.atender(_foto(p, 1))                                 # o meuPlano diz: roçada, antes
    assert zel.fotos == [(b"JPG1", "rocada", "antes")] and zel.botoes[-1] == []   # salvou sem perguntar
    zel.agora += timedelta(minutes=50)
    await assistente.atender(_foto(p, 2))
    assert zel.fotos[-1] == (b"JPG2", "rocada", "antes")                  # salva com o de agora E confere
    assert zel.botoes[-1] == ["Ainda antes", "Durante", "Depois"]
    await assistente.atender(_botao(p, 3, "zl:durante", "Durante"))
    assert "as próximas fotos vão como roçada, durante" in zel.falas[-1]
    await assistente.atender(_foto(p, 4))
    assert zel.fotos[-1] == (b"JPG4", "rocada", "durante") and zel.botoes[-1] == []


async def test_o_texto_livre_e_entendido_pela_ia_e_outro_assunto_vai_ao_bot(db, cenario, zel):
    p = _zelador(db)
    await assistente.atender(_foto(p, 1))
    zel.entende.append({"servico": "rocada", "momento": "durante", "outro_assunto": False})
    await assistente.atender(_texto(p, 2, "to no meio do servico aqui"))
    assert zel.fotos == [(b"JPG1", "rocada", "durante")]
    zel.entende.append({"outro_assunto": True})
    await assistente.atender(_texto(p, 3, "quanto a usina gerou hoje?"))
    assert cenario.bot.llm[-1] == "quanto a usina gerou hoje?"           # a pergunta seguiu para o bot de sempre


async def test_acabei_fecha_o_que_estiver_aberto_e_o_servico_dito(db, cenario, zel):
    p = _zelador(db)
    await assistente.atender(_texto(p, 1, "Acabei usina"))
    assert zel.finalizar == [None] and "finalizado e registrado hoje: roçada e veneno" in zel.falas[-1]
    await assistente.atender(_texto(p, 2, "terminei a roçada"))
    await assistente.atender(_texto(p, 3, "acabei o veneno e a roçagem"))
    assert zel.finalizar == [None, "rocada", None] and cenario.bot.llm == []


async def test_sem_a_ia_a_foto_e_salva_e_vai_a_frase_fixa(db, cenario, zel):
    p = _zelador(db)
    zel.ia_fora = True
    await assistente.atender(_foto(p, 1, "veneno"))
    assert zel.fotos == [(b"JPG1", "veneno", None)] and cenario.bot.enviados[-1] == "📷 Foto salva."


async def test_quem_o_meuplano_nao_reconhece_como_zelador_segue_o_caminho_de_sempre(db, cenario, zel):
    p = _zelador(db)

    async def _recusa(*a):
        raise _erro(403, "Você não é zelador desta usina.")

    cenario.mp.foto_do_zelador = _recusa
    await assistente.atender(_foto(p, 1, "roçada depois tarefa 9331"))
    assert cenario.bot.llm == ["[📷 1 foto(s) recebida(s), ainda não anexada(s)] roçada depois tarefa 9331"]
    assert h.PENDENTES[p.id].resumo.startswith("Anexar 1 foto(s)")


@pytest.fixture
def mg(monkeypatch):
    """O meuGuarda de mentira (a regra "Entrada na usina" de lá): guarda as chamadas e responde como ele."""
    from app.services import assistente_meuguarda as mgs
    st = SimpleNamespace(chamadas=[], valendo=False)

    class _MG:
        async def entrada(self, acao, motivo=None, resposta=None, ref=None):
            st.chamadas.append((acao, motivo, resposta))
            st.refs = getattr(st, "refs", []) + [ref]
            if acao == "entrou":
                nova, st.valendo = not st.valendo, True
                return {"texto": "Pode trabalhar, Fulano. Em Pirapozinho: os avisos das câmeras desligados até 15:00." if nova
                        else "Já está valendo.", "execucao_id": 7, "nova": nova}
            if acao == "saiu" or resposta == "nao":
                st.valendo = False
                return {"texto": "Pronto: câmeras ativadas em Pirapozinho.", "execucao_id": 7, "nova": False}
            return {"texto": "Beleza, sigo de olho.", "execucao_id": 7, "nova": False}

    monkeypatch.setattr(mgs, "disponivel", lambda user: True)
    monkeypatch.setattr(mgs, "cliente", lambda user: _MG())
    return st


async def test_a_foto_da_rocagem_desliga_os_alarmes_e_o_acabei_ativa(db, cenario, zel, mg):
    """Central de automação do meuGuarda (08/12/2026): a 1ª foto salva avisa a entrada (o texto de lá só na 1ª vez); o
    «acabei» ativa; o "ainda está na usina?" é respondido pelo botão ou por "sim" escrito."""
    from app.services import assistente_zelador as z
    p = _zelador(db)
    await assistente.atender(_foto(p, 1, "roçada antes"))
    assert mg.chamadas[-1][0] == "entrou" and "roçada, antes" in mg.chamadas[-1][1]
    assert "Pode trabalhar" in cenario.bot.enviados[-1]
    await assistente.atender(_foto(p, 2, "roçada durante"))
    assert len(mg.chamadas) == 2 and "Pode trabalhar" not in cenario.bot.enviados[-1]   # já valendo: não repete
    assert await z.pergunta_mg(p, "p7", "Você ainda está na usina?")
    assert zel.botoes[-1] == ["Sim, estou", "Não, já saí"]
    await assistente.atender(_botao(p, 3, "zl:mg:sim:p7", "Sim, estou"))
    assert mg.chamadas[-1] == ("resposta", None, "sim") and mg.refs[-1] == "p7" and "sigo de olho" in cenario.bot.enviados[-1]
    assert await z.pergunta_mg(p, "p8", "Chegando: desligar os alarmes?", [("sim", "Sim, desligar"), ("nao", "Não")])
    assert zel.botoes[-1] == ["Sim, desligar", "Não"]
    await assistente.atender(_texto(p, 4, "Não, já saí"))                  # escrito, sem o botão
    assert mg.chamadas[-1] == ("resposta", None, "nao") and mg.refs[-1] == "p8" and "ativadas" in cenario.bot.enviados[-1]
    await assistente.atender(_foto(p, 5, "veneno"))
    await assistente.atender(_texto(p, 6, "Acabei usina"))
    assert mg.chamadas[-1][0] == "saiu" and "ativadas" in cenario.bot.enviados[-1]


async def test_sem_dizer_onde_o_sistema_propoe_a_os_mais_recente_do_tecnico_em_campo(db, cenario, monkeypatch):
    """O Renan (08/12/2026): a foto do Cristiano vai, por regra, à OS mais atual dele; ele confirma ou diz outra."""
    from datetime import date, timedelta
    from app.models.user import VinculoProduto
    p = _pessoa(db)
    v = db.query(VinculoProduto).filter_by(gs_user_id=p.id, produto="meuplano").one()
    v.usuario_remoto_id = "638"
    db.commit()
    hoje = date.today()
    cenario.mp.tarefas[9400] = {"id": 9400, "name": "Reaperto", "status": "PROGRAMADA", "os_id": 1990,
                                "plant_name": "UFV Tietê", "scheduled_date": hoje.isoformat()}
    pedidos = []

    async def _em_campo(campo_id):
        pedidos.append(campo_id)
        return [*cenario.mp.tarefas.values(),
                {"id": 9401, "name": "Futura", "status": "PROGRAMADA", "os_id": 1999,
                 "scheduled_date": (hoje + timedelta(days=3)).isoformat()},           # marcada para depois: não
                {"id": 9402, "name": "Velha", "status": "PROGRAMADA", "os_id": 1700,
                 "scheduled_date": (hoje - timedelta(days=9)).isoformat()}]            # mais antiga: não
    cenario.mp.tarefas_em_campo = _em_campo
    ctx = ger.Contexto(db=db, user=p, telefone=p.telefone)
    ctx.historico, ctx.pedido = [], "[📷 1 foto(s)]"
    fotos.guardar(p.telefone, _foto(p, 1))
    r = await fotos.anexar_fotos(ctx, {})
    assert pedidos == [638] and "erro" not in r
    assert h.PENDENTES[p.id].resumo == "Anexar 1 foto(s) na ficha da tarefa #9400 «Reaperto»"
    assert h.PENDENTES[p.id].detalhes == ["OS 1990 · UFV Tietê · a sua OS mais recente; se for outra, diga o número"]
    assert (await fotos.minha_os_atual(ctx, {}))["os"] == 1990


async def test_na_tarefa_coletiva_cada_foto_vai_a_secao_do_rele_dela_pelo_nome(db, cenario):
    """O Renan (08/12/2026): "foto do relé geral", "foto do relé 2" na seção certa. Pelo NOME do equipamento: o código
    REL1.2 é o Geral, e "relé 2" é o UC2 (o meuPlano)."""
    p = _pessoa(db)
    alvos = [{"equipment_id": 1058, "equipment_name": "Relé de proteção Geral", "node_code": "REL1.2"},
             {"equipment_id": 1057, "equipment_name": "Relé de proteção UC1", "node_code": "REL1.5"},
             {"equipment_id": 1055, "equipment_name": "Relé de proteção UC2", "node_code": "REL1.7"}]
    cenario.mp.tarefas[11456] = {"id": 11456, "name": "Supressores – relés de proteção", "status": "PROGRAMADA",
                                 "os_id": 2090, "plant_name": "UFV Pirapozinho", "targets": alvos}
    abertas = []

    async def _abrir(tid, autor, equipment_id=None, apelido=None):
        abertas.append(equipment_id)
        if equipment_id is None:
            raise _erro(400, "Tarefa coletiva: informe o equipamento (alvo) a responder.")
        return {"test_asset_id": equipment_id, "session_id": equipment_id * 10, "session_status": "IN_PROGRESS"}

    async def _na_ficha(ficha, nome, conteudo, tipo, descricao, autor):
        cenario.mp.anexos.append((ficha["test_asset_id"], conteudo))
    cenario.mp.abrir_ficha, cenario.mp.anexar_na_ficha = _abrir, _na_ficha
    await asyncio.gather(*(assistente.atender(_foto(p, i, leg)) for i, leg in
                           ((1, "tarefa 11456 relé geral"), (2, "relé 2"))))
    assert h.PENDENTES[p.id].detalhes == [
        "OS 2090 · UFV Pirapozinho · Relé de proteção Geral: 1 foto(s) · Relé de proteção UC2: 1 foto(s)"]
    await _sim(db, p, 3)
    assert sorted(cenario.mp.anexos) == [(1055, b"JPG2"), (1058, b"JPG1")]
    assert cenario.bot.enviados[-1] == "✅ 2 foto(s) anexada(s) na seção de cada equipamento da tarefa #11456."


async def test_na_tarefa_coletiva_sem_saber_o_rele_pergunta(db, cenario):
    p = _pessoa(db)
    cenario.mp.tarefas[11456] = {"id": 11456, "name": "Supressores", "status": "PROGRAMADA", "os_id": 2090,
                                 "targets": [{"equipment_id": 1, "equipment_name": "Relé de proteção UC1"},
                                             {"equipment_id": 2, "equipment_name": "Relé de proteção UC2"}]}
    await assistente.atender(_foto(p, 1, "tarefa 11456"))
    assert p.id not in h.PENDENTES and "seção por equipamento" in cenario.bot.enviados[-1]


def test_o_apelido_aprendido_casa_e_a_legenda_que_nao_casou_vira_apelido():
    alvos = [{"equipment_id": 1055, "equipment_name": "Relé de proteção UC2", "apelidos": ["relé 3"]},
             {"equipment_id": 1056, "equipment_name": "Relé de proteção UC3"}]
    assert fotos.alvo_dito("foto do relé 3", alvos)["equipment_id"] == 1055      # o apelido vence o número do nome
    assert fotos.alvo_dito("UC3", alvos)["equipment_id"] == 1056
    assert fotos.apelido_novo("foto do relé do trafo", alvos) == "relé do trafo"
    assert fotos.apelido_novo("UC3", alvos) is None                           # já casa: não é apelido novo
    assert fotos.apelido_novo("foto tirada depois de apertar tudo", alvos) is None


def test_marca_nova_de_foto_tira_as_de_antes_do_mesmo_pedido():
    """Diário de Pantano Grande (11/12/2026): «2 fotos» + «12 fotos e 2 vídeos» do mesmo álbum viraram 2 fotos a mais."""
    from app.services.assistente import _sem_fotos_de_antes
    h = [{"role": "user", "content": "[📷 2 foto(s) recebida(s), ainda não anexada(s)]"},
         {"role": "assistant", "content": "ok"},
         {"role": "user", "content": "[📷 2 foto(s) recebida(s), ainda não anexada(s)]"},
         {"role": "user", "content": "outra coisa"}]
    _sem_fotos_de_antes(h, {"role": "user", "content": "[📷 12 foto(s) e 2 vídeo(s) recebido(s), ainda não anexado(s)]"})
    assert [m["content"] for m in h] == ["[📷 2 foto(s) recebida(s), ainda não anexada(s)]", "ok", "outra coisa"]
    _sem_fotos_de_antes(h, {"role": "user", "content": "texto"})       # texto não mexe em nada
    assert len(h) == 3


def _arquivo(p, n, nome, mime="application/pdf", legenda=""):
    return {"id": n, "telefone": p.telefone, "wa_id": "1", "tipo": "document", "texto": None,
            "midia": {"mime": mime, "nome": nome, "legenda": legenda}}


def _baixar_arquivos(cenario, monkeypatch):
    async def _baixar(mid):
        cenario.baixadas.append(mid)
        if mid >= 200:
            return f"DOC{mid}".encode(), "application/pdf" if mid < 300 else "application/vnd.ms-excel"
        return f"JPG{mid}".encode(), "image/jpeg"
    monkeypatch.setattr(assistente.whatsapp, "baixar_midia", _baixar)


async def test_pdf_vai_aos_anexos_da_os_com_o_nome_original(db, cenario, monkeypatch):
    """O Kewyn, 30/12/2026: a foto e os 2 PDFs do projeto de incêndio para a OS 2110; o bot só sabia anexar a foto."""
    _baixar_arquivos(cenario, monkeypatch)
    p = _pessoa(db, Perfil.GESTOR_EMPRESA)
    await assistente.atender(_foto(p, 1))
    await assistente.atender(_arquivo(p, 201, "P183-DE.pdf"))
    await assistente.atender(_arquivo(p, 202, "P183-LM.pdf"))
    assert fotos.recebidas(p.telefone) == [fotos.recebidas(p.telefone, com_arquivos=True)[0]]   # o álbum segue só foto
    await assistente.atender({"id": 3, "telefone": p.telefone, "wa_id": "1", "tipo": "text",
                              "texto": "nos anexos da OS 1845"})
    assert h.PENDENTES[p.id].resumo == "Anexar 1 foto(s) e 2 arquivo(s) nos Anexos da OS #1845 «Roçagem e limpeza»"
    assert h.PENDENTES[p.id].detalhes == ["UFV Pirapozinho", "📎 P183-DE.pdf", "📎 P183-LM.pdf"]
    await _sim(db, p, 4)
    assert cenario.bot.enviados[-1].split("\n\n")[0] == "✅ 1 foto(s) e 2 arquivo(s) anexado(s) nos Anexos da OS #1845."
    assert [(o, n, c, t, d) for o, n, c, t, d, _ in cenario.mp.anexos] == [
        (1845, "whatsapp-1.jpeg", b"JPG1", "image/jpeg", "Foto enviada pelo WhatsApp"),
        (1845, "P183-DE.pdf", b"DOC201", "application/pdf", "Arquivo enviado pelo WhatsApp"),
        (1845, "P183-LM.pdf", b"DOC202", "application/pdf", "Arquivo enviado pelo WhatsApp")]
    assert fotos.recebidas(p.telefone, com_arquivos=True) == []


async def test_na_tarefa_a_foto_vai_a_ficha_e_o_pdf_aos_anexos_da_tarefa(db, cenario, monkeypatch):
    _baixar_arquivos(cenario, monkeypatch)
    p = _pessoa(db)
    await assistente.atender(_arquivo(p, 201, "laudo.pdf"))
    await assistente.atender(_foto(p, 2, "tarefa 9331"))
    assert h.PENDENTES[p.id].resumo == "Anexar 1 foto(s) e 1 arquivo(s) na tarefa #9331 «Roçagem embaixo dos módulos»"
    assert h.PENDENTES[p.id].detalhes == ["OS 1845 · UFV Pirapozinho", "📎 laudo.pdf"]
    await _sim(db, p, 3)
    assert cenario.bot.enviados[-1].split("\n\n")[0] == (
        "✅ 1 foto(s) e 1 arquivo(s) anexado(s) na ficha da tarefa #9331 (Fotos e anexos), e o(s) arquivo(s) nos "
        "Anexos da tarefa.")
    assert cenario.mp.destinos == ["anexos da tarefa", "ficha"]
    assert [a[1] for a in cenario.mp.anexos] == ["laudo.pdf", "whatsapp-2.jpeg"]


async def test_planilha_sem_legenda_o_wiki_pergunta_e_a_resposta_anexa_na_tarefa(db, cenario, monkeypatch):
    _baixar_arquivos(cenario, monkeypatch)
    p = _pessoa(db)
    await assistente.atender(_arquivo(p, 301, "lista.xls", mime="application/vnd.ms-excel"))
    assert "Se é para anexar numa OS ou tarefa, diga qual." in cenario.bot.enviados[-1]
    await assistente.atender({"id": 2, "telefone": p.telefone, "wa_id": "1", "tipo": "text", "texto": "na tarefa 9331"})
    assert "chame `anexar_fotos`" in cenario.bot.llm[-1]
    assert h.PENDENTES[p.id].resumo == "Anexar 1 arquivo(s) nos Anexos da tarefa #9331 «Roçagem embaixo dos módulos»"
    await _sim(db, p, 3)
    assert cenario.bot.enviados[-1].split("\n\n")[0] == "✅ 1 arquivo(s) anexado(s) nos Anexos da tarefa #9331."
    assert cenario.mp.destinos == ["anexos da tarefa"] and cenario.mp.anexos[0][1:4] == (
        "lista.xls", b"DOC301", "application/vnd.ms-excel")


def test_quantos_com_arquivo():
    assert fotos.quantos([{"video": True}, {"doc": "a.pdf"}, {}]) == "1 foto(s), 1 vídeo(s) e 1 arquivo(s)"
    assert fotos.quantos([{}, {"video": True}]) == "1 foto(s) e 1 vídeo(s)" and fotos.quantos([]) == ""
