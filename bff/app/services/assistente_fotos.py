"""Fotos e vídeos do WhatsApp anexados numa tarefa ou numa OS do meuPlano (pedido do Renan, 26/10/2026; vídeo e os
Anexos da OS em 06/11/2026: "Faça o bot aceitar vídeo para anexar nas tarefas e OS". O PDF de lá mostra a miniatura
do vídeo, que abre o vídeo no navegador).

A pessoa manda uma ou mais fotos (a legenda vale como texto). O álbum do WhatsApp chega como uma mensagem por foto, e o
bot responde uma vez só, na última (`e_a_ultima`). A IA chama `anexar_fotos` com a tarefa (ou a OS); o sistema confere a
situação da tarefa e o papel da pessoa e propõe "Anexar N foto(s) na tarefa #X", que ela confirma com Sim. Confirmada,
cada foto sai do gateway e entra na FICHA da tarefa (Fotos e anexos, a rota do app de campo), com o token DELA; tarefa
sem ficha recebe nos Anexos dela (`POST /tasks/{id}/attachments`).

Regra do dono: o técnico anexa só em tarefa EM ABERTO (prevista, planejada, programada, em andamento); o gestor da O&M
também na EM ANÁLISE (realizada, esperando a verificação) e na CONCLUÍDA (aprovada). Cancelada não recebe foto. Nos
Anexos da OS (`anexos_da_os`), a mesma régua com as situações da OS: aberta, programada e em execução; fechada e
aprovada só o gestor.

PDF e outros arquivos (planilha, Word, ZIP) também (o Kewyn, 30/12/2026: "O bot do WhatsApp é limitado… ensine ele a
anexar"; ele mandou o projeto de incêndio em PDF para a OS 2110 e só a foto tinha caminho). Ficam guardados como as
fotos, mas só o `anexar_fotos` os leva (`recebidas(com_arquivos=True)`): o álbum, o diário de obra, o wiki e o relatório
seguem só com foto e vídeo. Vão com o nome original aos Anexos da OS ou aos Anexos da tarefa, nunca à ficha (Fotos e
anexos é da foto de campo), e o resumo do Sim lista o nome de cada um.
"""

import asyncio
import logging
import re
from datetime import datetime
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.clients import whatsapp
from app.models.user import Perfil
from app.services import assistente_helper as helper

log = logging.getLogger(__name__)

#: As fotos de cada número ainda não anexadas: id da mensagem no gateway, legenda, quando chegou.
#: ponytail: em memória, como as ações esperando (`helper.PENDENTES`); o deploy esquece, e a pessoa manda de novo.
_RECEBIDAS: dict[str, list[dict]] = {}
VALIDADE_S = 30 * 60
#: 16/11/2026: as 2 fotos da roçagem de Tietê (14:01, nunca anexadas) entraram junto na tarefa de Pirapozinho (14:16).
NOVA_LEVA_S = 10 * 60
TETO = 20
#: O álbum chega como uma mensagem por foto, quase juntas: a última espera isto antes de responder.
JUNTAR_S = 4.0
PRAZO_S = 600

ABERTA = {"PREVISTA", "PLANEJADA", "PROGRAMADA", "EM_ANDAMENTO"}
DO_GESTOR = {"REALIZADA": "em análise", "APROVADA": "concluída"}
OS_ABERTA = {"ABERTA", "PROGRAMADA", "EM_EXECUCAO"}
OS_DO_GESTOR = {"FECHADA": "fechada", "APROVADA": "aprovada"}
#: A ficha que recebe anexo (a rota de lá recusa as outras com 409: emitida, aprovada, reprovada).
FICHA_RECEBE = {"IN_PROGRESS", "DRAFT"}


def _mime(evento: dict) -> str:
    return str((evento.get("midia") or {}).get("mime") or "")


def e_foto(evento: dict) -> bool:
    """Foto OU vídeo (o vídeo segue o mesmo caminho da foto: guardado, juntado ao álbum, anexado com o Sim)."""
    return evento.get("tipo") in ("image", "video") or (
        evento.get("tipo") == "document" and _mime(evento).startswith(("image/", "video/")))


def quantos(lista: list[dict]) -> str:
    """"3 foto(s)", "1 vídeo(s)", "2 foto(s) e 1 vídeo(s)", "1 foto(s), 1 vídeo(s) e 2 arquivo(s)"."""
    v, d = sum(1 for f in lista if f.get("video")), sum(1 for f in lista if f.get("doc"))
    partes = [p for p in (f"{len(lista) - v - d} foto(s)" if len(lista) > v + d else "", f"{v} vídeo(s)" if v else "",
                          f"{d} arquivo(s)" if d else "") if p]
    return " e ".join([", ".join(partes[:-1]), partes[-1]] if len(partes) > 2 else partes)


def recebidas(telefone: str, sem_video: bool = False, com_arquivos: bool = False) -> list[dict]:
    """`sem_video`: só as fotos (as Informações do relatório da OS levam imagem: a IA de lá lê a foto, não o vídeo).
    `com_arquivos`: com os PDFs e outros arquivos, que só o `anexar_fotos` leva."""
    agora = monotonic()
    return [f for f in _RECEBIDAS.get(telefone, []) if agora - f["em"] < VALIDADE_S
            and not (sem_video and f.get("video")) and (com_arquivos or not f.get("doc"))]


def guardar(telefone: str, evento: dict) -> None:
    """Na CHEGADA, antes da fila do número: a foto anterior do álbum precisa saber que veio outra. Uma leva nova mais de
    `NOVA_LEVA_S` depois da anterior começa do zero: as de antes, não anexadas, eram de outro assunto."""
    agora = monotonic()
    for velho in [t for t, fs in _RECEBIDAS.items() if not fs or agora - fs[-1]["em"] >= VALIDADE_S]:
        del _RECEBIDAS[velho]
    legenda = str((evento.get("midia") or {}).get("legenda") or "").strip()
    video = evento.get("tipo") == "video" or _mime(evento).startswith("video/")
    doc = (str((evento.get("midia") or {}).get("nome") or "").strip() or f"arquivo-{evento.get('id')}"
           if evento.get("tipo") == "document" and not e_foto(evento) else None)   # o nome original do arquivo
    antes = recebidas(telefone, com_arquivos=True)
    if antes and agora - antes[-1]["em"] > NOVA_LEVA_S:
        antes = []
    _RECEBIDAS[telefone] = [*antes, {"id": evento.get("id"), "legenda": legenda, "em": agora, "video": video,
                                     "doc": doc}][-TETO:]


async def e_a_ultima(telefone: str, mensagem_id: Any) -> bool:
    """Do álbum, só a última foto responde; as outras ficam guardadas, caladas."""
    for espera in (0, JUNTAR_S):
        await asyncio.sleep(espera)
        fotos = recebidas(telefone)
        if not fotos or fotos[-1]["id"] != mensagem_id:
            return False
    return True


def mensagem(telefone: str) -> str:
    """O que a IA lê no lugar da foto ou do vídeo (ela não vê nenhum dos dois)."""
    fotos = recebidas(telefone)
    legendas = "; ".join(dict.fromkeys(f["legenda"] for f in fotos if f["legenda"]))
    cabeca = (f"[📷 {quantos(fotos)} recebido(s), ainda não anexado(s)]" if any(f.get("video") for f in fotos)
              else f"[📷 {len(fotos)} foto(s) recebida(s), ainda não anexada(s)]")
    return cabeca + (f" {legendas}" if legendas else "")


def _tirar(telefone: str, mensagem_id: Any) -> None:
    _RECEBIDAS[telefone] = [f for f in _RECEBIDAS.get(telefone, []) if f["id"] != mensagem_id]


def recusa(user, status: str | None, na_os: bool = False) -> str | None:
    """Por que esta pessoa não anexa numa tarefa (ou na OS, `na_os`) nesta situação; `None` = pode."""
    aberta, do_gestor = (OS_ABERTA, OS_DO_GESTOR) if na_os else (ABERTA, DO_GESTOR)
    if status in aberta:
        return None
    if status in do_gestor:
        return None if user.perfil == Perfil.GESTOR_EMPRESA else (
            f"está {do_gestor[status]}: nela só o gestor da O&M anexa")
    return "está cancelada e não recebe anexo" if status == "CANCELADA" else f"está em {status} e não recebe anexo"


async def os_atual(db, user, mp) -> dict | None:
    """A tarefa aberta mais recente em que a pessoa é o técnico em campo, já com OS, sem as marcadas para depois de
    hoje (Brasília). A "OS do dia" de quem manda foto ou relato sem dizer a OS; a pessoa confirma ou diz outra."""
    from app.models.integracao import Produto
    from app.services.vinculos import obter
    v = obter(db, user.id, Produto.MEUPLANO)
    if v is None or not (v.usuario_remoto_id or "").isdigit():
        return None
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date().isoformat()
    abertas = [t for t in await mp.tarefas_em_campo(int(v.usuario_remoto_id))
               if t.get("os_id") and t.get("status") in ABERTA and (t.get("scheduled_date") or "") <= hoje]
    return max(abertas, key=lambda t: (t.get("scheduled_date") or "", t["os_id"], t.get("created_at") or ""),
               default=None)


FERRAMENTA_OS_ATUAL = {"type": "function", "function": {
    "name": "minha_os_atual",
    "description": ("A OS do dia de quem fala: a tarefa aberta mais recente em que ela é o técnico em campo. Use quando "
                    "ela relata o serviço (o que fez, o que achou) sem dizer a OS, e passe a OS a `manutencao` junto "
                    "com o relato. Ela pode dizer outra OS (relato de dias atrás)."),
    "parameters": {"type": "object", "properties": {}}}}


async def minha_os_atual(ctx, a: dict) -> dict:
    from app.services.vinculos import SemConexao, cliente_meuplano
    try:
        mp = cliente_meuplano(ctx.db, ctx.user.id, so_proprio=True)
    except SemConexao as e:
        return {"erro": f"Manutenção indisponível: {e}"}
    ctx.db.commit()
    t = await os_atual(ctx.db, ctx.user, mp)
    if t is None:
        return {"erro": "Nenhuma tarefa aberta em que a pessoa é técnico em campo: pergunte a OS."}
    return {"os": t["os_id"], "tarefa": t["id"], "nome": t.get("name"), "usina": t.get("plant_name"),
            "data": t.get("scheduled_date"), "situacao": t.get("status")}


_GENERICAS = {"foto", "fotos", "video", "do", "da", "de", "no", "na", "o", "a", "rele", "reles", "protecao", "e"}


def _palavras(texto: str) -> list[str]:
    import unicodedata
    t = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z]+|\d+", t)


def alvo_dito(texto: str, alvos: list[dict]) -> dict | None:
    """O alvo da tarefa coletiva que a pessoa disse ("relé geral", "relé 2", "UC3"), pelo NOME do equipamento, nunca
    pelo `node_code`: o número do código não é o do relé (REL1.2 é o Geral; o meuPlano, 08/12/2026). Todo número dito
    está no nome; sem número, uma palavra do nome. Só um que bata; nenhum ou dois = `None` (pergunte)."""
    texto = re.sub(r"(?i)\b(tarefa|os|ordem)\W*\d+", " ", texto or "")     # o número da tarefa/OS não é o do relé
    ditas = [w for w in _palavras(texto) if w not in _GENERICAS]
    nums = {w for w in ditas if w.isdigit()}

    def bate(a: dict) -> bool:
        nome = set(_palavras(a.get("equipment_name") or "")) - _GENERICAS
        return nums <= nome if nums else any(w in nome for w in ditas)

    # o apelido que o meuPlano aprendeu ("relé 3" = UC3) vale antes do nome, por igualdade
    pelo_apelido = [a for a in alvos if ditas and any(
        [w for w in _palavras(x) if w not in _GENERICAS] == ditas for x in (a.get("apelidos") or []))]
    achados = pelo_apelido or [a for a in alvos if ditas and bate(a)]
    return achados[0] if len(achados) == 1 else None


def apelido_novo(legenda: str, alvos: list[dict]) -> str | None:
    """A legenda curta que NÃO casou ("relé 3"): depois que a pessoa diz qual é, vira apelido do equipamento no meuPlano
    (o Renan: "tem que ter um lance de apelido que o sistema aprende"). Frase longa não vira apelido."""
    t = re.sub(r"(?i)^\s*(foto|v[ií]deo)s?\s+d[oae]s?\s+", "", legenda or "").strip(" .,;")
    if not t or len(t.split()) > 3 or alvo_dito(t, alvos) is not None:
        return None
    return t


FERRAMENTA = {"type": "function", "function": {
    "name": "anexar_fotos",
    "description": ("Anexa as fotos, os vídeos e os arquivos (PDF, planilha, Word, ZIP) que a pessoa mandou por aqui e "
                    "ainda não foram anexados (a mensagem dela aparece como «[📷 N foto(s)…]», «[📷 … vídeo(s)…]», "
                    "«[📄 PDF recebido…]» ou «[📎 arquivo … recebido…]») numa tarefa do meuPlano (a foto e o vídeo na "
                    "FICHA, em Fotos e anexos; o arquivo nos Anexos da tarefa) ou, quando ela pede NA OS e não numa "
                    "tarefa, nos Anexos da OS (`anexos_da_os`). PDF e arquivo só se anexam quando a pessoa pede: chegou sem "
                    "pedido, pergunte o que ela quer (anexar numa OS ou tarefa, assinar com `assinar_pdf`, lançar a "
                    "conta de energia). "
                    "Vira uma ação que ela confirma no botão Sim. Passe a tarefa (o número dela) ou, se a pessoa só "
                    "disse a OS, a OS. Se ela disse a usina e o serviço (\"a roçagem de Tietê\"), ache a tarefa com "
                    "`manutencao` e chame esta ferramenta NA MESMA mensagem, sem perguntar Sim/Não em texto. Sem saber "
                    "onde, chame SEM tarefa e SEM OS: o sistema propõe a OS mais recente em que ela é o técnico em "
                    "campo, e ela confirma no Sim ou diz outra OS (vale foto de dias atrás)."),
    "parameters": {"type": "object", "properties": {
        "tarefa": {"type": "integer", "description": "número da tarefa"},
        "os": {"type": "integer", "description": "número da OS, quando a pessoa não disse a tarefa"},
        "equipamento": {"type": "string", "description": ("na tarefa com vários equipamentos (seções), o que a pessoa "
                                                          "disse de qual é a foto, como ela disse (\"relé geral\", "
                                                          "\"relé 2\", \"UC3\"); cada foto com legenda vale a dela")},
        "anexos_da_os": {"type": "boolean", "description": ("true: nos Anexos da própria OS (não na ficha de uma "
                                                            "tarefa), quando a pessoa pediu na OS; precisa de `os`")}}}}}


async def anexar_fotos(ctx, a: dict) -> dict:
    from app.services.vinculos import SemConexao, cliente_meuplano
    fotos = recebidas(ctx.telefone, com_arquivos=True)
    if not fotos:
        return {"erro": "Não há foto, vídeo nem arquivo recebido para anexar (cada um fica guardado 30 min). Peça que a "
                        "pessoa mande de novo."}
    try:
        mp = cliente_meuplano(ctx.db, ctx.user.id, so_proprio=True)
    except SemConexao as e:
        return {"erro": f"Manutenção indisponível: {e}"}
    ctx.db.commit()                                       # solta a conexão enquanto o meuPlano responde
    na_os = bool(a.get("anexos_da_os"))
    tarefa_id, escolhida = a.get("tarefa"), False
    try:
        if na_os:
            if not a.get("os"):
                return {"erro": "Falta o número da OS: pergunte à pessoa em qual OS anexar."}
            alvo = await mp.ordem_servico(int(a["os"]))
        else:
            if not tarefa_id and not a.get("os"):
                atual = await os_atual(ctx.db, ctx.user, mp)
                if atual is None:
                    return {"erro": "A pessoa não é técnico em campo de nenhuma tarefa aberta no meuPlano: pergunte "
                                    "em qual OS anexar."}
                tarefa_id, escolhida = atual["id"], True
            if not tarefa_id:
                tarefas = await mp.tarefas_da_ordem(int(a["os"]))
                cabem = [t for t in tarefas if recusa(ctx.user, t.get("status")) is None]
                if len(cabem) != 1:
                    return {"erro": f"A OS {a['os']} tem {len(cabem)} tarefa(s) que podem receber anexo desta pessoa: "
                                    "pergunte em qual, ou se vai nos Anexos da própria OS (anexos_da_os).",
                            "tarefas": [{"tarefa": t.get("id"), "nome": t.get("name"), "situacao": t.get("status")}
                                        for t in tarefas]}
                tarefa_id = cabem[0]["id"]
            alvo = await mp.tarefa(int(tarefa_id))
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (403, 404):
            return {"erro": f"A tarefa ou OS não foi encontrada no meuPlano para esta pessoa ({e.response.status_code})."}
        raise
    aid, n = int(alvo["id"]), len(fotos)
    nome_alvo = f"OS #{aid}" if na_os else f"tarefa #{aid}"
    if motivo := recusa(ctx.user, alvo.get("status"), na_os):
        return {"erro": f"A {nome_alvo} {motivo}. Nada foi anexado."}
    # Tarefa coletiva (uma seção por equipamento): cada foto vai à seção do equipamento dela, pela legenda da foto
    # ou pelo que a pessoa disse (`equipamento`); sem saber de alguma, pergunta (o Renan, 08/12/2026).
    alvos = [] if na_os else [t for t in (alvo.get("targets") or []) if t.get("equipment_id")]
    secao: dict[Any, dict] = {}
    apelidos: dict[int, str] = {}
    if len(alvos) > 1:
        for f in fotos:
            if f.get("doc"):                              # o arquivo vai aos Anexos da tarefa, não a uma seção
                continue
            if (achado := alvo_dito(f["legenda"], alvos) or alvo_dito(a.get("equipamento") or "", alvos)) is None:
                return {"erro": "A tarefa tem uma seção por equipamento: pergunte de qual é cada foto (pelo nome).",
                        "equipamentos": [t.get("equipment_name") for t in alvos]}
            secao[f["id"]] = achado
            if apelido := apelido_novo(f["legenda"], alvos):
                apelidos[achado["equipment_id"]] = apelido
    titulo = alvo.get("name")                             # a OS também chama o nome dela de `name`
    tem_arquivo = any(f.get("doc") for f in fotos)
    na_tarefa = ("nos Anexos da" if all(f.get("doc") for f in fotos) else "na") if tem_arquivo else "na ficha da"
    resumo = (f"Anexar {quantos(fotos)} nos Anexos da OS #{aid}" + (f" «{titulo}»" if titulo else "") if na_os
              else f"Anexar {quantos(fotos)} {na_tarefa} tarefa #{aid} «{titulo or 'sem nome'}»")
    lugar = " · ".join(x for x in ("" if na_os else f"OS {alvo['os_id']}" if alvo.get("os_id") else "",
                                   alvo.get("plant_name") or "") if x)
    if secao:
        contagem: dict[str, int] = {}
        for t in secao.values():
            contagem[t["equipment_name"]] = contagem.get(t["equipment_name"], 0) + 1
        lugar = " · ".join([lugar, *(f"{n}: {q} foto(s)" for n, q in contagem.items())]).lstrip(" ·")
    if escolhida:
        lugar = " · ".join(x for x in (lugar, "a sua OS mais recente; se for outra, diga o número") if x)
    so_fotos = not any(f.get("video") or f.get("doc") for f in fotos)
    so_arquivos = all(f.get("doc") for f in fotos)
    nada = "Nenhuma foto foi anexada." if so_fotos else "Nada foi anexado."

    async def executar(db, user, telefone: str) -> str:
        from app.services.integracoes import detalhe_do_upstream
        try:
            mp = cliente_meuplano(db, user.id, so_proprio=True)
            db.commit()
            # pode ter mudado enquanto esperava o Sim
            situacao = (await (mp.ordem_servico(aid) if na_os else mp.tarefa(aid))).get("status")
        except SemConexao as e:
            return f"❌ Não executado: {e}"
        except httpx.HTTPError:
            return f"❌ Não consegui conferir a {nome_alvo} no meuPlano agora. {nada}"
        if motivo := recusa(user, situacao, na_os):
            return f"❌ A {nome_alvo} {motivo}. {nada}"
        # A foto de campo vai à FICHA (Fotos e anexos), onde a equipe a procura: nos Anexos da tarefa, que é outra
        # janela, ela parecia perdida (04/11/2026). Tarefa sem ficha (coletiva, sem equipamento) ou com a ficha
        # travada (emitida ao cliente) recebe nos Anexos, e o fim diz onde ficou.
        async def _ficha(equipment_id=None):
            try:
                f_ = await mp.abrir_ficha(aid, user.nome, equipment_id, apelidos.get(equipment_id))
            except httpx.HTTPError:
                return None
            return f_ if f_.get("session_status") in FICHA_RECEBE else None

        ficha = None if na_os or secao or so_arquivos else await _ficha()
        fichas = {t["equipment_id"]: await _ficha(t["equipment_id"])
                  for t in {t["equipment_id"]: t for t in secao.values()}.values()}
        onde = (f"nos Anexos da OS #{aid}" if na_os
                else (f"na seção de cada equipamento da tarefa #{aid}" if all(fichas.values()) else
                      f"na tarefa #{aid}: na seção do equipamento quando ela abriu, senão nos Anexos da tarefa")
                if secao else f"na ficha da tarefa #{aid} (Fotos e anexos)"
                if ficha is not None else f"nos Anexos da tarefa #{aid}, não na ficha")
        if not na_os and so_arquivos:
            onde = f"nos Anexos da tarefa #{aid}"
        elif not na_os and any(f.get("doc") for f in fotos):
            onde += ", e o(s) arquivo(s) nos Anexos da tarefa"
        feitas, falhas = [], []
        for i, f in enumerate(fotos, 1):
            qual = f"{'arquivo' if f.get('doc') else 'vídeo' if f.get('video') else 'foto'} {i}"
            try:
                conteudo, tipo = await whatsapp.baixar_midia(f["id"])
                tipo = tipo or ("application/octet-stream" if f.get("doc") else "video/mp4" if f.get("video")
                                else "image/jpeg")
                nome = f.get("doc") or f"whatsapp-{i}.{tipo.split('/')[-1].split(';')[0]}"
                descricao = f["legenda"] or ("Arquivo enviado pelo WhatsApp" if f.get("doc") else
                                             "Vídeo enviado pelo WhatsApp" if f.get("video") else "Foto enviada pelo WhatsApp")
                if na_os:
                    await mp.anexar_na_os(aid, nome, conteudo, tipo, descricao)
                elif f.get("doc"):
                    await mp.anexar_na_tarefa(aid, nome, conteudo, tipo, descricao, user.nome)
                elif f["id"] in secao and fichas.get(secao[f["id"]]["equipment_id"]) is not None:
                    await mp.anexar_na_ficha(fichas[secao[f["id"]]["equipment_id"]], nome, conteudo, tipo, descricao,
                                             user.nome)
                elif ficha is not None:
                    await mp.anexar_na_ficha(ficha, nome, conteudo, tipo, descricao, user.nome)
                else:
                    await mp.anexar_na_tarefa(aid, nome, conteudo, tipo, descricao, user.nome)
            except whatsapp.GatewayIndisponivel:
                falhas.append(f"{qual}: não consegui baixar do WhatsApp")
                continue
            except httpx.HTTPStatusError as e:
                if e.response.status_code < 500 and not feitas:
                    motivo = str(detalhe_do_upstream(e.response) or e.response.status_code).rstrip(". ")
                    return f"❌ O meuPlano recusou: {motivo}. {nada}"
                falhas.append(f"{qual}: o meuPlano deu erro {e.response.status_code}")
                continue
            except httpx.HTTPError:
                falhas.append(f"{qual}: o meuPlano não respondeu a tempo (pode ter entrado: confira)")
                continue
            feitas.append(f)
            _tirar(telefone, f["id"])
        motivos = "".join(f"\n• {m}" for m in falhas)
        if not feitas:
            return f"❌ {nada[:-1]} na {nome_alvo}:{motivos}"
        if falhas:
            return f"⚠️ Anexei {quantos(feitas)} de {n} {onde}:{motivos}"
        anexadas = "anexada(s)" if so_fotos else "anexado(s)"
        return f"✅ {quantos(feitas)} {anexadas} {onde}."

    from app.services.assistente import HISTORICO_MEUPLANO
    # `conversa`: depois do Sim, o resto do pedido ("…e lança ontem e hoje para o Thiago") segue no meuPlano
    detalhes = [*([lugar] if lugar else []), *(f"📎 {f['doc']}" for f in fotos if f.get("doc"))]
    return helper.propor(ctx, resumo, PRAZO_S, executar, detalhes, parte="bot_meuplano",
                         confirmacao="sim",
                         conversa=[*ctx.historico[-HISTORICO_MEUPLANO:], {"role": "user", "content": ctx.pedido}])


async def subir_no_diario(mp, dados: dict, lista: list[dict], telefone: str, etapa: str | None) -> str:
    """Depois do Sim do DIÁRIO DE OBRA (`anotar_diario_de_obra` / `lancar_dia_de_obra` do meuPlano): cada foto e vídeo
    da conversa sobe no diário onde o meuPlano mandou (`midia_para`: o diário, a anotação/problema — herda a etapa
    dela — ou a etapa), com o token DA PESSOA (`mp`). Devolve o que dizer: nunca "subiu" do que não subiu."""
    from app.services.integracoes import detalhe_do_upstream
    alvo = dados.get("midia_para") or dados
    rdo, reg, ativ = alvo.get("rdo_id"), alvo.get("registro_id"), alvo.get("atividade_id")
    etapa = alvo.get("etapa") or etapa
    if not rdo:
        return (f"⚠️ A anotação foi gravada, mas o meuPlano não devolveu o diário: {quantos(lista)} NÃO subiram. "
                "Anexe pela tela do diário da obra.")
    feitas, falhas = [], []
    for i, f in enumerate(lista, 1):
        qual = f"{'vídeo' if f.get('video') else 'foto'} {i}"
        try:
            conteudo, tipo = await whatsapp.baixar_midia(f["id"])
            tipo = tipo or ("video/mp4" if f.get("video") else "image/jpeg")
            await mp.foto_no_diario(int(rdo), reg, f"whatsapp-{i}.{tipo.split('/')[-1].split(';')[0]}", conteudo,
                                    tipo, f["legenda"], atividade_id=ativ)
        except whatsapp.GatewayIndisponivel:
            falhas.append(f"{qual}: não consegui baixar do WhatsApp")
            continue
        except httpx.HTTPStatusError as e:
            falhas.append(f"{qual}: o meuPlano recusou "
                          f"({str(detalhe_do_upstream(e.response) or e.response.status_code).rstrip('. ')})")
            continue
        except httpx.HTTPError:
            falhas.append(f"{qual}: o meuPlano não respondeu a tempo (pode ter entrado: confira)")
            continue
        feitas.append(f)
        _tirar(telefone, f["id"])
    onde = f"à etapa {etapa}" if etapa else ("à anotação do dia" if reg else "ao diário do dia")
    motivos = "".join(f"\n• {m}" for m in falhas)
    if not feitas:
        return f"❌ Nenhuma das {quantos(lista)} subiu ao diário:{motivos}"
    if falhas:
        return f"⚠️ {quantos(feitas)} de {len(lista)} ligada(s) {onde}; NÃO subiram:{motivos}"
    return f"📷 {quantos(feitas)} ligada(s) {onde}."
