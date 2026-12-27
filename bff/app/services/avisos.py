"""Quem recebe aviso de usina parada, e o que o aviso diz.

O caminho tem três filtros, e os três são obrigatórios:

1. **Permissão concedida** — o gestor marcou `notificacao.usina_parada` para
   aquela pessoa. Sem isso, ninguém recebe nada.
2. **Escopo de usina** — a pessoa só é avisada das usinas que o gestor liberou
   para ela. Avisar sobre uma usina que ela não pode nem abrir seria vazamento:
   o nome da usina de outro cliente chegaria na tela de bloqueio do celular.
3. **Aparelho registrado** — alguém pode ter a permissão e nunca ter aberto o
   app no celular, ou ter negado o aviso no Android. Sem token não há entrega.

**Idempotência é responsabilidade de quem chama.** Este módulo envia o que lhe
pedirem; chamá-lo duas vezes para a mesma parada manda dois avisos. O controle
de "já avisei sobre esta parada" fica no chamador, que é quem sabe a janela de
tempo — e é por isso que `paradas_por_usuario` devolve a chave de cada parada.
"""

import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.plants import usinas_do_usuario
from app.models.integracao import Produto
from app.models.permissao import Dispositivo
from app.models.plant import PlantLink
from app.models.user import User
from app.core.datas import BRT, hoje as hoje_brt, hora_brt
from app.services import integracoes, permissoes, vinculos
from app.services.vocabulario_mw import causa_em_portugues

CATEGORIA = "notificacao"
SUBCATEGORIA = "usina_parada"


@dataclass
class AvisoDeParada:
    usuario: User
    usina: PlantLink
    #: Nome do inversor parado, como o meuWatt o chama. Na MICRO usina é o nome da
    #: estação no portal do fabricante, que é a unidade que aquele portal reporta.
    inversor: str
    #: `slot-N` — identifica a posição física, que sobrevive à troca do aparelho.
    #: Vazio na micro usina: o portal do fabricante não expõe posição, e inventar uma
    #: faria o toque na notificação abrir uma tela de equipamento que não existe.
    equipamento_id: str
    #: Chave estável desta parada, para o chamador não avisar duas vezes.
    chave: str
    #: O que o portal chamou o motivo ("equipamento fora"). Só na micro usina.
    motivo: str | None = None
    #: A causa que o detector do meuWatt deu, quando deu. Vira o CORPO do aviso
    #: agrupado: é o que a pessoa procura antes de decidir se vai à usina.
    causa: str | None = None
    #: Desde quando está parado, em hora de Brasília (`HH:MM`). Vai no corpo porque a
    #: primeira coisa que a equipe faz ao receber é conferir na tela — e sem a hora ela
    #: compara com o estado de AGORA, que pode já ter voltado.
    desde: str | None = None
    #: A energia que esta parada já custou, medida pelo meuWatt. É ela que decide se o
    #: aviso sai (`PERDA_MINIMA_KWH`) e é ela que diz ao dono o tamanho do problema.
    perda_kwh: float | None = None
    #: A hora do EVENTO, completa (o `down_since` do inversor, o `started_at` da micro usina), para a trava de
    #: horário: o `desde` acima é só o HH:MM do texto.
    evento_em: str | None = None


#: Abaixo desta perda, a parada não acorda ninguém.
#:
#: O tempo sozinho não separa parada de oscilação: um inversor que "para" ao amanhecer
#: não estava gerando nada, e vinte minutos assim custam zero. Medido no meuWatt em
#: 04/10/2026, com as paradas que o próprio detector gravou:
#:
#: | o que era                        | perda medida      |
#: |----------------------------------|-------------------|
#: | oscilação de 7 a 16 min          | 0,01 a 0,10 kWh   |
#: | parada real de 32 a 38 min       | 20 a 26 kWh       |
#: | parada aberta há 3,5 dias        | 4.635 kWh         |
#:
#: Um kWh fica dez vezes acima do maior ruído e vinte vezes abaixo da menor parada real —
#: folga nos dois lados. E a régua se calibra sozinha no amanhecer: enquanto não há sol,
#: não há perda, e não há urgência; quando o sol sobe, a perda passa do limiar e o aviso
#: sai. Nenhuma data de nascer do sol precisa ser calculada aqui.
PERDA_MINIMA_KWH = 1.0

#: Quanto tempo a parada precisa estar ABERTA para virar aviso.
#:
#: Sem isto o aviso saía na primeira volta em que o detector marcasse `down` — dez
#: minutos depois do início —, sem saber se aquilo ia durar sete minutos ou três horas.
#: Medido em Pirapozinho, 04/10/2026, com as paradas que o próprio detector registrou:
#:
#: | leva  | duração     | perda por inversor | o que era          |
#: |-------|-------------|--------------------|--------------------|
#: | 10:41 | 32 a 38 min | 20 a 26 kWh        | parada de verdade  |
#: | 11:38 | 7 a 16 min  | 0,01 a 0,10 kWh    | oscilação          |
#:
#: As duas viraram notificação, e a segunda foi a que a equipe em campo não reconheceu —
#: quando foram olhar, já tinha resolvido sozinha. Com vinte minutos de espera a primeira
#: ainda avisa (na volta seguinte) e a segunda não avisa nenhuma vez.
#:
#: **Esperar não é calar.** O custo é um atraso de no máximo uma volta no aviso
#: verdadeiro; o custo de não esperar é o alarme falso, que faz desligar a notificação
#: inteira — e aí o aviso verdadeiro da semana seguinte não chega em ninguém.
PERSISTENCIA_MINUTOS = 20

#: Parada mais velha que isto não gera aviso.
#:
#: Ao ligar o aviso pela primeira vez — ou ao conectar o meuWatt — a carteira pode ter
#: paradas abertas há semanas, e despejá-las todas na primeira volta é enxurrada de
#: notícia velha. Foi o que o dono recebeu em 30/09/2026. A régua é a mesma do meuPlano,
#: que já tinha pago esse preço.
JANELA_HORAS = 72


def _vale_avisar(inv: dict[str, Any], imediata: bool = False) -> bool:
    """A parada já persistiu o bastante, e ainda é notícia?

    Três perguntas, nesta ordem, e cada uma já custou um aviso errado:

    * **sem `down_since`, não se avisa.** Não dá para afirmar que persistiu o que não se
      sabe quando começou, e é esse mesmo campo que identifica a parada na memória — sem
      ele a chave já degrada para a data do dia. Em todas as paradas medidas no meuWatt o
      campo veio preenchido;
    * **jovem demais** não avisa: ver `PERSISTENCIA_MINUTOS`;
    * **velha demais** não avisa: ver `JANELA_HORAS`.

    `imediata`: o meuWatt acabou de CONFIRMAR parada nesta usina (webhook, `api/v1/meuwatt_webhook`). A
    confirmação é a régua dele (a falha de comunicação já esperou lá), então a persistência daqui não se soma.
    """
    aberta = _aberta_ha(inv)
    if aberta is None:
        return False
    return timedelta(minutes=0 if imediata else PERSISTENCIA_MINUTOS) <= aberta <= timedelta(hours=JANELA_HORAS)


def _aberta_ha(inv: dict[str, Any]) -> timedelta | None:
    """Há quanto tempo esta parada está aberta — ou `None` quando não se sabe."""
    quando = inv.get("down_since")
    if not quando:
        return None
    try:
        inicio = datetime.fromisoformat(str(quando).replace("Z", "+00:00"))
    except ValueError:
        return None
    if inicio.tzinfo is None:
        inicio = inicio.replace(tzinfo=UTC)
    return datetime.now(UTC) - inicio


async def _so_as_materiais(
    cliente: Any, slug: str, candidatos: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Das paradas que já persistiram, as que o detector confirma e que custam energia.

    Duas perguntas são respondidas por esta única leitura (`alerts?status=active`, uma
    página, ~1 s):

    1. **o detector ainda considera esta parada aberta?** O `down` do `monitoring/current`
       e a fila de paradas podem discordar por alguns minutos — e avisar o que já fechou é
       o alarme que a equipe em campo nega, porque quando ela abre a tela está tudo normal;
    2. **já custou energia?** `estimated_loss_kwh` é o que separa parada de oscilação, e é
       um número que o meuWatt calcula; dduzi-lo aqui seria inventar.

    **Falhar aqui não cala ninguém.** Sem resposta do upstream, os candidatos passam como
    antes: "não consegui conferir" não é "não é material", e o filtro de persistência já
    tirou o ruído mais barato. Só a resposta POSITIVA — a parada não está na fila, ou está
    com perda abaixo do limiar — descarta o aviso.
    """
    if not candidatos:
        return []
    try:
        pagina = await cliente.alertas(slug, status="active", limit=200)
    except Exception:  # noqa: BLE001
        return candidatos
    ativos = pagina.get("alerts") if isinstance(pagina, dict) else pagina
    if not isinstance(ativos, list):
        return candidatos

    # O casamento é pelo número de SÉRIE: do lado do monitoramento ele é `serial_number`,
    # do lado da fila é `sn`. O `id` não serve — lá é `slot-143`, aqui é `inverter_id: 143`.
    perda_por_sn: dict[str, float] = {}
    for a in ativos:
        if not isinstance(a, dict) or a.get("kind") != "stop":
            continue
        sn = str(a.get("sn") or "").strip()
        if not sn:
            continue
        try:
            perda = float(a.get("estimated_loss_kwh") or 0)
        except (TypeError, ValueError):
            perda = 0.0
        perda_por_sn[sn] = max(perda_por_sn.get(sn, 0.0), perda)

    materiais = []
    for inv in candidatos:
        sn = str(inv.get("serial_number") or "").strip()
        perda = perda_por_sn.get(sn)
        if perda is None:
            # O detector não tem esta parada aberta: ou já fechou, ou nunca entrou na
            # fila. Sem número de série, também não há como conferir — e um candidato que
            # não se confirma não acorda ninguém.
            continue
        if perda < PERDA_MINIMA_KWH:
            continue
        inv["perda_kwh"] = perda
        materiais.append(inv)
    return materiais


def _parados(monitoramento: Any, imediata: bool = False) -> list[dict[str, Any]]:
    """Inversores em falha material, pela mesma régua das telas.

    `down` é o detector do mw-api afirmando parada aberta, e vence o `status`, que
    pode ainda dizer `normal`. Inversor ignorado pelo operador fica de fora: silenciá-lo
    foi decisão de quem opera, e acordar o dono de madrugada por causa dele seria
    discutir com essa decisão.
    """
    if not isinstance(monitoramento, dict):
        return []
    saida = []
    for inv in monitoramento.get("inverters") or []:
        if not isinstance(inv, dict) or inv.get("ignored"):
            continue
        estado = str(inv.get("status") or "").strip().lower()
        # `bedtime` é a usina dormindo — noite não é parada.
        if estado == "bedtime":
            continue
        # Parada jovem ou velha demais não entra: ver `_vale_avisar`.
        if (inv.get("down") is True or estado == "fault") and _vale_avisar(inv, imediata):
            saida.append(inv)
    return saida


def _leitores(db: Session, pessoas: list[User], escopos: dict[int, list[PlantLink]]) -> dict[int, int]:
    """Quem lê cada usina: a primeira pessoa com o meuWatt conectado que a enxerga (`paradas_por_usuario` diz por quê)."""
    leitor_da_usina: dict[int, int] = {}
    for pessoa in pessoas:
        if vinculos.obter(db, pessoa.id, Produto.MEUWATT) is None:
            continue
        for u in escopos.get(pessoa.id, []):
            leitor_da_usina.setdefault(u.id, pessoa.id)
    return leitor_da_usina


async def paradas_por_usuario(db: Session, imediatas: frozenset[str] = frozenset()) -> list[AvisoDeParada]:
    """Todos os avisos que caberiam agora, um por (pessoa, inversor parado).

    Consulta o monitoramento UMA vez por usina, mesmo quando dez pessoas têm acesso
    a ela: a leitura é a mesma, e repeti-la por pessoa multiplicaria a carga no
    meuWatt pelo número de clientes.
    """
    from app.services import automacoes

    # Quem tem uma regra de usina parada LIGADA recebe por ela ("todas menos a usina X", o dono, 26/11/2026): o aviso
    # antigo sairia em dobro das outras e avisaria justo da que a pessoa tirou.
    pessoas = [p for p in permissoes.usuarios_com_permissao(db, CATEGORIA, SUBCATEGORIA)
               if not automacoes.tem_regra_de_parada_ligada(db, p.id)]
    if not pessoas:
        return []

    # Escopo de cada pessoa, e o conjunto de usinas que precisamos consultar.
    escopos: dict[int, list[PlantLink]] = {p.id: usinas_do_usuario(db, p) for p in pessoas}
    alvos: dict[int, PlantLink] = {
        u.id: u for lista in escopos.values() for u in lista if u.mw_plant_slug
    }
    micro: dict[int, PlantLink] = {
        u.id: u for lista in escopos.values() for u in lista if u.so_micro
    }
    if not alvos and not micro:
        return []

    # Cada usina é lida com o token de ALGUÉM que tem acesso a ela — e uma vez só.
    #
    # Não existe mais credencial de serviço: quem lê o meuWatt é sempre uma pessoa. Mas a
    # propriedade que esta função protege continua valendo, e é a razão de ela existir
    # assim: a leitura de uma usina é a MESMA para todo mundo que a enxerga, então repeti-la
    # por pessoa multiplicaria a carga no meuWatt pelo número de clientes sem trazer um dado
    # novo. Basta um leitor por usina, e ele tem de ser alguém que legitimamente a vê.
    #
    # Usina cujos donos ainda não conectaram o meuWatt fica de fora, sem aviso. É o certo:
    # não temos como saber o estado dela, e calar é melhor do que inventar.
    leitor_da_usina = _leitores(db, pessoas, escopos)

    clientes: dict[int, Any] = {}
    estado: dict[int, list[dict[str, Any]]] = {}
    for link in alvos.values():
        dono = leitor_da_usina.get(link.id)
        if dono is None:
            continue
        try:
            if dono not in clientes:
                clientes[dono] = vinculos.cliente_meuwatt(db, dono)
            resposta = await clientes[dono].monitoramento_atual(link.mw_plant_slug)
        except Exception:  # noqa: BLE001
            # Usina fora do ar não gera aviso e não derruba as outras. Silêncio aqui é
            # correto: "não consegui ler" não é "parou".
            continue
        # Primeiro a régua local (persistência e janela), que é de graça; só o que
        # sobreviver a ela custa a ida à fila de paradas.
        estado[link.id] = await _so_as_materiais(
            clientes[dono], link.mw_plant_slug, _parados(resposta, link.mw_plant_slug in imediatas)
        )

    # ── as MICRO usinas, que o laço acima não alcança ──────────────────────────
    #
    # Elas não têm `mw_plant_slug`: quem as mede é o portal do fabricante (Solis,
    # Canadian, TSUN), e o meuWatt as expõe pelo MICRO. Ficavam de fora deste coletor, e
    # o dono de uma usina que só existe lá nunca recebia aviso de parada — enquanto o app
    # mostrava a potência dela na lista, vinda da mesma origem.
    #
    # **A leitura é com a conta da EMPRESA dona da usina, e essa é a exceção do MICRO:** ele
    # não é escopado por usina no meuWatt, só administrador o lê, então nenhum token de
    # cliente o enxerga. É a mesma exceção que `motor._coletar_parada_micro` já declara.
    paradas_micro: dict[int, list[dict[str, Any]]] = {}
    if micro:
        # MICRO fora não derruba o aviso das outras: a falha só deixa a micro sem aviso.
        paradas_micro, _falhas = await integracoes.micro_alertas_das_usinas(db, micro.values())

    avisos: list[AvisoDeParada] = []
    for pessoa in pessoas:
        for link in escopos[pessoa.id]:
            for alerta in paradas_micro.get(link.id, []):
                episodio = alerta.get("key") or alerta.get("id")
                if episodio is None:
                    continue
                avisos.append(
                    AvisoDeParada(
                        usuario=pessoa,
                        usina=link,
                        inversor=str(alerta.get("station_name") or "Estação"),
                        equipamento_id="",
                        # A chave do EPISÓDIO no meuWatt é estável: a mesma parada não
                        # avisa duas vezes, e uma nova, depois de resolvida, avisa.
                        chave=f"{link.id}:{episodio}",
                        motivo=str(alerta.get("kind_label") or "parada").lower(),
                        evento_em=alerta.get("started_at"),
                    )
                )
            for inv in estado.get(link.id, []):
                equipamento_id = str(inv.get("id") or "")
                nome = str(inv.get("name") or inv.get("serial_number") or "Inversor")
                avisos.append(
                    AvisoDeParada(
                        usuario=pessoa,
                        usina=link,
                        inversor=nome,
                        equipamento_id=equipamento_id,
                        # `down_since` entra na chave: o mesmo inversor parando de novo
                        # depois de voltar é um evento NOVO e merece aviso novo.
                        chave=f"{link.id}:{equipamento_id}:{inv.get('down_since') or ''}",
                        # Traduzida já aqui: o código cru do detector
                        # ("zero_active_power") foi o corpo da notificação que o dono
                        # recebeu em 30/09/2026.
                        causa=causa_em_portugues(inv.get("down_cause")),
                        desde=hora_brt(inv.get("down_since")),
                        perda_kwh=inv.get("perda_kwh"),
                        evento_em=inv.get("down_since"),
                    )
                )
    return avisos


# ── usina sem comunicação ───────────────────────────────────────────────────────────────────
#
# Parada é o que o detector afirma (`down`); sem DADO ele não afirma nada, e a usina inteira calada não avisava ninguém
# (Pereiras, 25/10/2026: sem dado desde as 02:28, com sol e os 12 inversores em "erro de comunicação", e nenhum app
# tocou). Pode ser a comunicação ou a usina sem energia: o aviso diz as duas. A PRÓPRIA pessoa liga, no aplicativo, se
# o gestor já lhe deu o aviso de usina parada (`permissoes.AUTOATENDIMENTO`).

SUBCATEGORIA_SEM_DADO = "usina_sem_comunicacao"
#: Com sol, a usina que passa disto sem mandar dado está sem comunicação. O meuWatt lê as usinas também à noite (em
#: 25/10/2026 as outras cinco tinham dado de 1 a 3 minutos), então o amanhecer não dispara o aviso sozinho.
SEM_DADO_MINUTOS = 30


@dataclass
class AvisoSemComunicacao:
    usuario: User
    usina: PlantLink
    #: O último dado da usina (o `data_at` do meuWatt). Entra na chave: a mesma queda avisa uma vez só, e a próxima,
    #: depois de o dado voltar, avisa de novo.
    desde: str
    chave: str
    #: A hora do EVENTO para a trava de horário: a usina ficou muda COM SOL (o último dado, ou a 1ª volta do dia que a
    #: viu na janela solar, o que vier depois: ao nascer do sol, o último dado é da véspera).
    evento_em: datetime | None = None


#: {usina: (dia, a 1ª volta deste processo que a viu na janela solar)}. ponytail: na memória; depois de um deploy, a
#: 1ª volta com sol vale como o começo do dia (trocar pelo início da janela solar quando o meuWatt o mandar).
_ACORDOU: dict[int, tuple[Any, datetime]] = {}


def _acordou(usina_id: int, monitoramento: Any, agora: datetime | None = None) -> datetime | None:
    if not isinstance(monitoramento, dict) or monitoramento.get("in_solar_window") is not True:
        return None
    agora = agora or datetime.now(UTC)
    dia, quando = _ACORDOU.get(usina_id, (None, agora))
    if dia != hoje_brt():
        dia, quando = hoje_brt(), agora
        _ACORDOU[usina_id] = (dia, quando)
    return quando


def sem_dado_desde(monitoramento: Any, agora: datetime | None = None) -> str | None:
    """O último dado da usina quando, com sol, ela está há `SEM_DADO_MINUTOS` ou mais sem mandar dado; `None` se está
    mandando, se é noite, se o meuWatt não diz, ou se a queda é mais velha que `JANELA_HORAS` (histórico, não notícia)."""
    if not isinstance(monitoramento, dict) or monitoramento.get("in_solar_window") is not True:
        return None
    quando = monitoramento.get("data_at")
    try:
        inicio = datetime.fromisoformat(str(quando).replace("Z", "+00:00")) if quando else None
    except ValueError:
        return None
    if inicio is None:
        return None
    inicio = inicio if inicio.tzinfo else inicio.replace(tzinfo=UTC)
    idade = (agora or datetime.now(UTC)) - inicio
    return str(quando) if timedelta(minutes=SEM_DADO_MINUTOS) <= idade <= timedelta(hours=JANELA_HORAS) else None


async def sem_comunicacao_por_usuario(db: Session) -> list[AvisoSemComunicacao]:
    """Os avisos de usina sem comunicação que cabem agora, um por (pessoa, usina). Só para quem ligou a escolha E tem
    o aviso de parada do gestor; a usina é lida uma vez, com o token de alguém que a enxerga."""
    pessoas = [p for p in permissoes.usuarios_com_permissao(db, CATEGORIA, SUBCATEGORIA_SEM_DADO)
               if permissoes.tem_permissao(db, p, CATEGORIA, SUBCATEGORIA)]
    escopos = {p.id: [u for u in usinas_do_usuario(db, p) if u.mw_plant_slug] for p in pessoas}
    leitor_da_usina = _leitores(db, pessoas, escopos)
    alvos = {u.id: u for lista in escopos.values() for u in lista}
    clientes: dict[int, Any] = {}
    desde: dict[int, str] = {}
    evento: dict[int, datetime | None] = {}
    for link in alvos.values():
        dono = leitor_da_usina.get(link.id)
        if dono is None:
            continue
        try:
            if dono not in clientes:
                clientes[dono] = vinculos.cliente_meuwatt(db, dono)
            mon = await clientes[dono].monitoramento_atual(link.mw_plant_slug)
            quando = sem_dado_desde(mon)
        except Exception:  # noqa: BLE001 (meuWatt fora não é usina sem comunicação)
            continue
        acordou = _acordou(link.id, mon)
        if quando:
            desde[link.id] = quando
            horas = [t for t in (_instante(quando), acordou) if t]
            evento[link.id] = max(horas) if horas else None
    return [AvisoSemComunicacao(usuario=p, usina=link, desde=desde[link.id],
                                chave=f"{link.id}:sem_dado:{desde[link.id]}", evento_em=evento[link.id])
            for p in pessoas for link in escopos[p.id] if link.id in desde]


def texto_sem_comunicacao(aviso: AvisoSemComunicacao) -> tuple[str, str, dict[str, Any]]:
    return (f"{aviso.usina.nome} · sem comunicação",
            f"Sem dado desde {hora_brt(aviso.desde)}. Pode ser a comunicação ou falta de energia na usina.",
            {"tipo": SUBCATEGORIA_SEM_DADO, "usina_id": aviso.usina.id})


# ── tracker travado ─────────────────────────────────────────────────────────────────────────
#
# O meuWatt detecta e guarda os travamentos (o bit de falha do controlador ligado 10 min seguidos) e os comandos do
# helper (mw-api 4b9fadb, 08/11/2026). Daqui sai o push de quem o gestor deu o aviso: travou, o reset não destravou
# ("agir manualmente") e a volta. Pedido do dono, 08/11/2026; hoje só Ibitinga tem trackers.

SUBCATEGORIA_TRACKER = "tracker_travado"
#: A volta e o "não voltou" são notícia por um dia; depois é histórico (a tela do meuWatt tem).
VOLTA_HORAS = 24


@dataclass
class AvisoDeTracker:
    usuario: User
    usina: PlantLink
    chave: str
    titulo: str
    corpo: str
    #: A volta só sai para quem recebeu o "travou" (ou quando falta classificar): a volta automática de um travamento
    #: que ninguém viu não acorda ninguém.
    depois_de: str | None = None
    #: A hora do EVENTO para a trava de horário: travou, voltou, ou o comando que não destravou.
    evento_em: datetime | None = None


def _instante(iso: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00")) if iso else None
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=UTC)) if t else None


def _duracao(minutos: Any) -> str:
    m = int(minutos or 0)
    return f"{m // 60}h{m % 60:02d}" if m >= 60 else f"{m} min"


def avisos_de_tracker(usina_id: int, nome: str, incidentes: Any, eventos: Any,
                      agora: datetime | None = None) -> list[tuple[str, str, str, str | None, datetime | None]]:
    """(chave, título, corpo, depois_de, hora do evento) dos travamentos de UMA usina, pela leitura do meuWatt
    (`trackers/incidents` e `trackers/events`). Puro."""
    agora = agora or datetime.now(UTC)
    saida: list[tuple[str, str, str, str | None, datetime | None]] = []
    lista = incidentes.get("incidents") if isinstance(incidentes, dict) else None
    abertos: list[dict[str, Any]] = []
    for i in lista or []:
        if not isinstance(i, dict) or i.get("id") is None:
            continue
        rotulo, base = str(i.get("label") or "Tracker"), f"{usina_id}:tracker:{i['id']}"
        inicio, fim = _instante(i.get("started_at")), _instante(i.get("ended_at"))
        if fim is None:
            if inicio is None or agora - inicio > timedelta(hours=JANELA_HORAS):
                continue                                  # aberto há dias: histórico, não notícia
            abertos.append(i)
            ang = i.get("angle_start")
            a = f" a {ang:.1f}°".replace(".", ",") if isinstance(ang, (int, float)) else ""
            saida.append((f"{base}:travado", f"{nome} · tracker travado",
                          f"{rotulo} em falha{a} desde {hora_brt(i.get('started_at'))}.", None, inicio))
            continue
        if agora - fim > timedelta(hours=VOLTA_HORAS):
            continue
        situacao, ev, dur = i.get("situacao"), i.get("evento") or {}, _duracao(i.get("duration_min"))
        if situacao == "automatico":
            corpo = f"{rotulo} destravado automático pelo helper às {hora_brt(ev.get('enviado_em'))}; ficou travado {dur}."
        elif situacao == "helper_manual":
            quem = f" por {ev['por']}" if ev.get("por") else ""
            corpo = f"{rotulo} destravado pelo helper{quem} às {hora_brt(ev.get('enviado_em'))}; ficou travado {dur}."
        elif situacao == "pendente":
            corpo = (f"{rotulo} voltou sem comando do helper depois de {dur} travado. "
                     "Falta classificar no meuWatt (Trackers › Travamentos).")
        else:                                             # classificado | rocagem
            corpo = f"{rotulo} voltou depois de {dur} travado."
        titulo = f"{nome} · tracker {'voltou' if situacao not in ('automatico', 'helper_manual') else 'destravado'}"
        saida.append((f"{base}:volta", titulo, corpo, None if situacao == "pendente" else f"{base}:travado", fim))

    # "Não voltou": o comando do helper não destravou. Só do que AINDA está travado (a volta já conta o resto).
    evs = eventos.get("events") if isinstance(eventos, dict) else None
    for e in evs or []:
        if not isinstance(e, dict) or e.get("acao") != "nao_voltou" or e.get("id") is None:
            continue
        quando = _instante(e.get("enviado_em"))
        if quando is None or agora - quando > timedelta(hours=VOLTA_HORAS):
            continue
        dele = next((i for i in abertos if i.get("slave_id") == e.get("slave_id")
                     and (e.get("row") is None or i.get("row") == e.get("row"))
                     and (_instante(i.get("started_at")) or quando) <= quando), None)
        if dele is None:
            continue
        saida.append((f"{usina_id}:tracker_evento:{e['id']}:nao_voltou", f"{nome} · tracker não voltou",
                      f"{dele.get('label') or 'Tracker'}: o comando do helper não destravou. Agir manualmente.", None,
                      quando))
    return saida


async def trackers_por_usuario(db: Session) -> list[AvisoDeTracker]:
    """Os avisos de tracker que cabem agora, um por (pessoa, aviso). Cada usina é lida uma vez, com o token de alguém
    que a enxerga; os comandos do helper só quando há tracker travado."""
    pessoas = permissoes.usuarios_com_permissao(db, CATEGORIA, SUBCATEGORIA_TRACKER)
    escopos = {p.id: [u for u in usinas_do_usuario(db, p) if u.mw_plant_slug] for p in pessoas}
    leitor_da_usina = _leitores(db, pessoas, escopos)
    alvos = {u.id: u for lista in escopos.values() for u in lista}
    ontem, hoje = (hoje_brt() - timedelta(days=1)).isoformat(), hoje_brt().isoformat()
    clientes: dict[int, Any] = {}
    da_usina: dict[int, list[tuple[str, str, str, str | None, datetime | None]]] = {}
    for link in alvos.values():
        dono = leitor_da_usina.get(link.id)
        if dono is None:
            continue
        try:
            if dono not in clientes:
                clientes[dono] = vinculos.cliente_meuwatt(db, dono)
            incidentes = await clientes[dono].trackers_travamentos(link.mw_plant_slug, ontem, hoje)
            eventos = (await clientes[dono].trackers_comandos(link.mw_plant_slug, ontem, hoje)
                       if isinstance(incidentes, dict) and incidentes.get("travados") else None)
        except Exception:  # noqa: BLE001 (meuWatt fora, ou usina sem tracker: sem aviso)
            continue
        da_usina[link.id] = avisos_de_tracker(link.id, link.nome, incidentes, eventos)
    return [AvisoDeTracker(usuario=p, usina=link, chave=c, titulo=t, corpo=b, depois_de=d, evento_em=q)
            for p in pessoas for link in escopos[p.id] for c, t, b, d, q in da_usina.get(link.id, [])]


# ── string parada ───────────────────────────────────────────────────────────────────────────
#
# O dono, 26/12/2026: "se uma string para zero e as demais não, então não é sol, é parada". O meuWatt julga (Detector
# de Strings: sem corrente com o inversor gerando e as irmãs com corrente, ≥ 45 min; rodadas das 9h, 12h e 21h) e
# manda as paradas de string em curso com a perda desde o início. Vai a quem tem o aviso de parada, uma vez por parada.


@dataclass
class AvisoDeString:
    usuario: User
    usina: PlantLink
    chave: str
    titulo: str
    corpo: str
    dados: dict[str, Any]
    evento_em: datetime | None = None


def avisos_de_string(usina_id: int, nome: str, slug: str, perdas: Any,
                     agora: datetime | None = None) -> list[tuple[str, str, str, dict[str, Any], datetime | None]]:
    """(chave, título, corpo, dados do push, hora do evento) das strings paradas AGORA de uma usina, pela leitura do
    meuWatt (`strings/losses`). Parada que começou há mais de `JANELA_HORAS` é histórico, não notícia. A hora do evento
    (trava de horário) é a última vez que o meuWatt a viu parada (`last_seen_at`): o detector confirma às 9h, 12h e 21h,
    e a parada das 7h confirmada às 9h ainda é notícia. Puro."""
    agora = agora or datetime.now(UTC)
    saida = []
    paradas = perdas.get("open_stops") if isinstance(perdas, dict) else None
    for s in paradas or []:
        if not isinstance(s, dict) or not s.get("stop_id"):
            continue
        inicio = _instante(s.get("since"))
        if inicio is None or agora - inicio > timedelta(hours=JANELA_HORAS):
            continue
        kwh = s.get("loss_kwh")
        perda = (f" Perda até agora: {_kwh(float(kwh))}." if isinstance(kwh, (int, float))
                 else " Perda ainda sem conta (sem leitura fechada).")
        inversor = s.get("inverter") or f"Inversor {s.get('inverter_id')}"
        corpo = (f"{inversor} · string {s.get('tag') or s.get('string_number')} sem corrente desde "
                 f"{hora_brt(s.get('since'))}, com o inversor gerando e as outras strings com corrente.{perda}")
        saida.append((f"{usina_id}:string:{s['stop_id']}", f"{nome} · string parada", corpo,
                      {"tipo": "string_parada", "usina_id": usina_id, "rota": f"/mw/usina?slug={slug}",
                       "aviso": f"{usina_id}:string:{s['stop_id']}"},
                      _instante(s.get("last_seen_at"))))
    return saida


async def strings_por_usuario(db: Session) -> list[AvisoDeString]:
    """Os avisos de string parada que cabem agora, um por (pessoa, parada), para quem tem o aviso de parada. Cada usina
    é lida uma vez, com o token de alguém que a enxerga."""
    pessoas = permissoes.usuarios_com_permissao(db, CATEGORIA, SUBCATEGORIA)
    escopos = {p.id: [u for u in usinas_do_usuario(db, p) if u.mw_plant_slug] for p in pessoas}
    leitor_da_usina = _leitores(db, pessoas, escopos)
    alvos = {u.id: u for lista in escopos.values() for u in lista}
    clientes: dict[int, Any] = {}
    da_usina: dict[int, list] = {}
    for link in alvos.values():
        dono = leitor_da_usina.get(link.id)
        if dono is None:
            continue
        try:
            if dono not in clientes:
                clientes[dono] = vinculos.cliente_meuwatt(db, dono)
            perdas = await clientes[dono].perda_strings(link.mw_plant_slug)
        except Exception:  # noqa: BLE001 (meuWatt fora: sem aviso, nunca "nenhuma string parada")
            continue
        da_usina[link.id] = avisos_de_string(link.id, link.nome, link.mw_plant_slug, perdas)
    return [AvisoDeString(usuario=p, usina=link, chave=c, titulo=t, corpo=b, dados=d, evento_em=q)
            for p in pessoas for link in escopos[p.id] for c, t, b, d, q in da_usina.get(link.id, [])]


# ── diagnóstico: a CAUSA do que parou (a matriz de trips) ───────────────────────────────────────────────────────────
#
# O dono, 13/11/2026 (Pirapozinho: 47 e 27 de madrugada, oito inversores sem ligar, e o aviso das 07:28 dizia só
# "parado"): "uma criação de varredura de rotina … uma matriz". Vai a quem o gestor deu "Usina parada"; a régua é
# `services/diagnostico.py`.

#: O aviso de algo que JÁ VOLTOU só sai se voltou há pouco; depois disso é histórico, e o bot mostra se perguntarem (o
#: dono, 02/12/2026: "quero comprovação que o bot NUNCA irá enviar informações antigas como aconteceu hoje em Porto
#: Ferreira"; o evento das 19:12 de 01/12 ainda gerava avisos às 21:44).
VOLTA_RECENTE = timedelta(minutes=30)


#: Paradas que começam até isto uma da outra são o MESMO evento (a mesma régua do `diagnostico.JUNTOS`).
MESMO_EVENTO = timedelta(minutes=15)


def _evento(a: Any) -> datetime | None:
    """O instante em que a parada começou (o aviso que nasceu de uma parada); `None` = estado sem começo (relé mudo)."""
    return a.desde if getattr(a, "de_parada", False) and a.desde else None


def _evento_da_chave(chave: str) -> datetime | None:
    """O começo da parada no fim da chave de um aviso já mandado (`diag:…:2026-12-02T12:17`); `None` = não é de parada."""
    try:
        return datetime.strptime(chave[-16:], "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)
    except ValueError:
        return None


def um_por_evento(achados: list) -> list:
    """Os achados de uma usina com UM por evento: os que começaram juntos (MESMO_EVENTO) viram o primeiro (o mais
    grave, a ordem do diagnóstico), com os outros numa linha dele. Porto Ferreira, 02/12/2026: o evento da rede das
    09:17 saiu em quatro mensagens na mesma volta, uma por skid."""
    saida: list = []
    for a in achados:
        quando = _evento(a)
        par = next((b for b in saida if quando and _evento(b) and abs(_evento(b) - quando) <= MESMO_EVENTO), None)
        if par is None:
            saida.append(a)
        else:
            par.evidencias.append(f"No mesmo evento, {' e '.join(a.skids)}: {a.titulo}"
                                  + (f" ({a.quando})" if getattr(a, "quando", "") else "") + ".")
    return saida


@dataclass
class AvisoDeDiagnostico:
    usuario: User
    usina: PlantLink
    achado: Any            # diagnostico.Achado
    desarme_id: int | None = None   # o desarme do meuWatt (`/religamentos`) do "skid DESARMADO agora"


DESARMADO = "skid DESARMADO agora"
RELIGADO_JANELA = timedelta(days=3)


def _iso(v: str | None) -> datetime | None:
    try:
        d = datetime.fromisoformat(v) if v else None
    except ValueError:
        return None
    return d if d is None or d.tzinfo else d.replace(tzinfo=UTC)


def casar_desarme(itens: list[dict], desde: datetime | None) -> int | None:
    """O desarme ainda aberto do meuWatt que tem um relé que disparou a até 1 min do trip do achado."""
    if desde is None:
        return None
    desde = desde if desde.tzinfo else desde.replace(tzinfo=UTC)
    for it in itens:
        if it.get("situacao") != "desarmado":
            continue
        horas = [_iso(r.get("disparou_em")) for r in it.get("reles") or []] + [_iso(it.get("disparou_em"))]
        if any(h and abs(h - desde) <= timedelta(minutes=1) for h in horas):
            return it.get("id")
    return None


@dataclass
class AvisoDeReligado:
    usuario: User
    usina: PlantLink
    item: dict             # o item de `/plants/{slug}/religamentos`, já com situacao == "religado"

    @property
    def chave(self) -> str:
        return f"religado:{self.usina.mw_plant_slug}:{self.item['id']}"

    def texto(self) -> tuple[str, str]:
        hora = hora_brt(self.item["religado_em"])
        por = self.item.get("religado_por") or {}
        canal = self.item.get("religado_canal") or por.get("canal")
        if (canal or "").startswith("automação"):  # a automação aprovada (Central do helper), não uma pessoa
            corpo = f"Religado pela automação do sistema às {hora}"
        elif por.get("quem"):
            corpo = f"Religado por {por['quem']} às {hora}" + (f" ({canal})" if canal else "")
        else:
            corpo = f"Religado no local às {hora} (sem registro de quem)"
        return f"{self.usina.nome} religada", corpo

    def dados(self) -> dict:
        slug = self.usina.mw_plant_slug
        return {"tipo": "religado", "usina_id": self.usina.id, "slug": slug, "desarme_id": self.item["id"],
                "rota": f"/religamento?slug={slug}&id={self.item['id']}"}


async def religados_por_usuario(db: Session) -> list[AvisoDeReligado]:
    """A volta de cada desarme avisado: só para quem recebeu o push do desarme (chave `desarme:<slug>:<id>`) e ainda
    tem a permissão, e só com o meuWatt dizendo `situacao == "religado"` (nunca "voltou" sem a prova, 16/11/2026)."""
    from app.models.permissao import AvisoEnviado

    desde = datetime.now(UTC) - RELIGADO_JANELA
    pessoas = {p.id: p for p in permissoes.usuarios_com_permissao(db, CATEGORIA, SUBCATEGORIA)}
    linhas = db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
        AvisoEnviado.chave.like("desarme:%"), AvisoEnviado.enviado_em >= desde)).all()
    if not linhas:
        return []
    ja = set(db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
        AvisoEnviado.chave.like("religado:%"))).all())
    por_slug: dict[str, dict[int, list[User]]] = {}
    for uid, chave in linhas:
        _, slug, did = chave.split(":", 2)
        if uid in pessoas and (uid, f"religado:{slug}:{did}") not in ja and did.isdigit():
            por_slug.setdefault(slug, {}).setdefault(int(did), []).append(pessoas[uid])
    saida: list[AvisoDeReligado] = []
    for slug, desarmes in por_slug.items():
        link = db.scalar(select(PlantLink).where(PlantLink.mw_plant_slug == slug))
        leitor = next((p.id for ps in desarmes.values() for p in ps
                       if vinculos.obter(db, p.id, Produto.MEUWATT) is not None), None)
        if link is None or leitor is None:
            continue
        try:
            itens = await vinculos.cliente_meuwatt(db, leitor).religamentos(slug, inicio=desde.date().isoformat())
        except Exception:  # noqa: BLE001 (meuWatt fora: nada sai, e tenta de novo na próxima volta)
            continue
        for it in itens:
            if it.get("situacao") == "religado" and it.get("religado_em") and it.get("id") in desarmes:
                saida += [AvisoDeReligado(p, link, it) for p in desarmes[it["id"]]]
    return saida


@dataclass
class AvisoDeReligaTensao:
    """Só o DESFECHO (sucesso ou falha; o Renan, 27/12/2026: "a cada passo não, somente sucesso ou falha") de cada
    religamento da regra «Religar quando a tensão voltar» do helper (a linha «religamento … terminou: …» da
    `ocorrencia` dele). O helper não tem canal para o GS: o motor lê `religa_tensao_estado` pela porta do bot."""
    usuario: User
    usina: PlantLink
    texto_linha: str
    em: datetime

    @property
    def chave(self) -> str:
        return f"autotensao:{self.usina.mw_plant_slug}:{self.em.isoformat()}:{zlib.crc32(self.texto_linha.encode())}"

    @property
    def sucesso(self) -> bool:
        return self.texto_linha.split("terminou:", 1)[1].strip().startswith("religado")

    def texto(self) -> tuple[str, str]:
        hora, fim = hora_brt(self.em), self.texto_linha.split("terminou:", 1)[1].strip()
        if self.sucesso:
            return f"{self.usina.nome} religada", f"Religada pela automação «Religar quando a tensão voltar» às {hora}."
        return f"{self.usina.nome}: religamento automático FALHOU", f"Às {hora}: {fim}"

    def dados(self) -> dict:
        slug = self.usina.mw_plant_slug
        return {"tipo": "religa_tensao", "usina_id": self.usina.id, "slug": slug, "rota": f"/hp?aba=religar&slug={slug}"}


def instante_da_linha(hora: str, agora: datetime) -> datetime | None:
    """A linha do helper traz só "HH:MM:SS" de Brasília: é de hoje, ou de ontem se cairia no futuro."""
    try:
        h = datetime.strptime(hora, "%H:%M:%S").time()
    except (TypeError, ValueError):
        return None
    local = agora.astimezone(BRT)
    d = datetime.combine(local.date(), h, tzinfo=BRT)
    return d - timedelta(days=1) if d > local + timedelta(minutes=1) else d


async def religa_tensao_por_usuario(db: Session) -> list[AvisoDeReligaTensao]:
    from app.models.permissao import AvisoEnviado
    from app.services.assistente_helper import _cliente as cliente_helper

    pessoas = permissoes.usuarios_com_permissao(db, CATEGORIA, SUBCATEGORIA)
    escopos = {p.id: [u for u in usinas_do_usuario(db, p) if u.mw_plant_slug] for p in pessoas}
    alvos = {u.id: u for us in escopos.values() for u in us}
    leitor_da_usina = _leitores(db, pessoas, escopos)
    agora = datetime.now(UTC)
    liberados: set[int] = set()
    saida: list[AvisoDeReligaTensao] = []
    for link in alvos.values():
        dono = leitor_da_usina.get(link.id)
        if dono is None:
            continue
        try:
            helper = cliente_helper(db, db.get(User, dono))
            if dono not in liberados:      # libera as usinas da conta para as outras rotas
                await helper.chamar("/api/registry/plants", {}, "aviso:religa_tensao")
                liberados.add(dono)
            r = await helper.chamar("/api/automacao/religa_tensao_estado", {"slug": link.mw_plant_slug},
                                    "aviso:religa_tensao")
        except Exception:  # noqa: BLE001 (helper fora: nada sai, e tenta de novo na próxima volta)
            continue
        linhas = ((r.get("resposta") or {}).get("ocorrencia") or []) if isinstance(r, dict) else []
        novos = [(t, em) for ln in linhas if isinstance(ln, dict) and (t := ln.get("texto"))
                 and t.startswith("religamento ") and "terminou:" in t   # o desfecho; simulação fica de fora
                 and (em := instante_da_linha(ln.get("hora"), agora)) and agora - em <= timedelta(hours=1)]
        if not novos:
            continue
        quem = [p for p in pessoas if any(u.id == link.id for u in escopos[p.id])]
        candidatos = [AvisoDeReligaTensao(p, link, t, em) for t, em in novos for p in quem]
        ja = set(db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
            AvisoEnviado.chave.in_([c.chave for c in candidatos]))).all())
        saida += [c for c in candidatos if (c.usuario.id, c.chave) not in ja]
    return saida


async def diagnosticos_por_usuario(db: Session) -> list[AvisoDeDiagnostico]:
    """Os achados de HOJE que ainda não foram a cada pessoa. Cada usina é lida uma vez, com o token de alguém que a
    enxerga; o helper (a parte cara, ~1 s por equipamento) só é perguntado quando há achado novo."""
    from app.api.v1.paradas import ParadasOut, _id_no_meuwatt, ler_do_detector
    from app.models.permissao import AvisoEnviado
    from app.services import diagnostico
    from app.services.assistente_helper import _cliente as cliente_helper

    pessoas = permissoes.usuarios_com_permissao(db, CATEGORIA, SUBCATEGORIA)
    escopos = {p.id: {u.id for u in usinas_do_usuario(db, p) if u.mw_plant_slug} for p in pessoas}
    alvos = {u.id: u for p in pessoas for u in usinas_do_usuario(db, p) if u.mw_plant_slug}
    leitor_da_usina = _leitores(db, pessoas, {p.id: [alvos[i] for i in escopos[p.id]] for p in pessoas})
    dia = hoje_brt().isoformat()
    saida: list[AvisoDeDiagnostico] = []
    for link in alvos.values():
        dono = leitor_da_usina.get(link.id)
        if dono is None:
            continue
        try:
            mw = vinculos.cliente_meuwatt(db, dono)
            linhas = await ler_do_detector(mw, await _id_no_meuwatt(mw, link.mw_plant_slug),
                                           ParadasOut(recorte="dia", inicio=dia, fim=dia))
            achados = await diagnostico.diagnosticar(mw, {"slug": link.mw_plant_slug, "nome": link.nome}, linhas)
            agora_utc = datetime.now(UTC)
            achados = [a for a in achados if not a.conhecido     # o X "já sei" da tela Leituras do meuWatt cala
                       and (a.resolvido_em is None or agora_utc - a.resolvido_em <= VOLTA_RECENTE)]
        except Exception:  # noqa: BLE001 (meuWatt fora: sem diagnóstico, que não é "tudo bem")
            continue
        quem = [p for p in pessoas if link.id in escopos[p.id]]
        ja = set(db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
            AvisoEnviado.chave.in_([a.chave for a in achados]))).all()) if achados else set()
        # UM aviso por evento: a parada que já foi avisada (com qualquer código, em qualquer junção de skids) não
        # volta a sair quando os trips que chegam depois mudam a causa (01/12 e 02/12/2026 em Porto Ferreira: dez
        # mensagens para o mesmo evento das 09:17, a última 27 min depois).
        if any(_evento(a) for a in achados):
            de_hoje = db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
                AvisoEnviado.chave.like(f"diag:{link.mw_plant_slug}:%"),
                AvisoEnviado.enviado_em >= datetime.now(UTC) - timedelta(days=1))).all()
            ja |= {(uid, a.chave) for a in achados if (q := _evento(a))
                   for uid, chave in de_hoje if (e := _evento_da_chave(chave)) and abs(e - q) <= MESMO_EVENTO}
        novos = [a for a in achados if any((p.id, a.chave) not in ja for p in quem)]
        if not novos:
            continue
        try:
            await diagnostico.com_helper(cliente_helper(db, db.get(User, dono)), link.mw_plant_slug, novos)
        except Exception:  # noqa: BLE001 (sem o helper o aviso sai com o que o meuWatt disse)
            pass
        # TRAVA: "parado" contradito por leitura fresca (relé gerando, helper em Grid-On) nunca sai (02/12/2026).
        novos = um_por_evento([a for a in novos if not a.contradito])
        desarme: dict[int, int | None] = {}
        if any(a.titulo == DESARMADO for a in novos):
            try:
                itens = await mw.religamentos(link.mw_plant_slug)
            except Exception:  # noqa: BLE001 (sem o id o push do desarme sai igual, só sem a volta)
                itens = []
            desarme = {id(a): casar_desarme(itens, a.desde) for a in novos if a.titulo == DESARMADO}
        saida += [AvisoDeDiagnostico(p, link, a, desarme.get(id(a))) for a in novos for p in quem
                  if (p.id, a.chave) not in ja]
    return saida


def na_janela_do_whatsapp(db: Session, usuario: User) -> bool:
    """A Meta só aceita texto livre até 24 h depois da última mensagem DA PESSOA; depois, só template aprovado (que o
    diagnóstico ainda não tem). Cada mensagem recebida é uma linha do Log do bot."""
    from sqlalchemy import func

    from app.models.conversa_whatsapp import RegistroBot

    if not usuario.telefone or "bot_meuwatt" not in usuario.bot_ativo:
        return False
    # o aviso de uma automação também vira linha do Log, mas não é mensagem DA PESSOA: não abre a janela
    ultima = db.scalar(select(func.max(RegistroBot.em)).where(RegistroBot.gs_user_id == usuario.id,
                                                             RegistroBot.resultado != "automacao"))
    if ultima is None:
        return False
    ultima = ultima if ultima.tzinfo else ultima.replace(tzinfo=UTC)
    return datetime.now(UTC) - ultima < timedelta(hours=23, minutes=50)


def tokens_do_usuario(db: Session, usuario: User) -> list[str]:
    return list(
        db.scalars(select(Dispositivo.token).where(Dispositivo.user_id == usuario.id)).all()
    )


def texto_do_grupo(grupo: list[AvisoDeParada]) -> tuple[str, str, dict[str, Any]]:
    """UM aviso para todas as paradas da MESMA usina na mesma volta.

    Cinco inversores do mesmo skid caem juntos — é um evento, não cinco. Em 30/09/2026 o
    dono recebeu vinte toques seguidos, um por inversor de Porto Ferreira, e comparou com
    o meuPlano, que mandou um só: "20 inversores pararam". Ele tem razão, e a régua
    replicada aqui é a de lá (`meuPlano/backend/app/services/meuacesso/paradas_notify.py`):

    - **o título conta**, porque é o que aparece na tela bloqueada e é a diferença entre
      "um inversor" e "a usina inteira";
    - **o corpo traz a causa** quando o detector a tem; senão os nomes, que é o que a
      pessoa procura ao chegar na usina. Três cabem na tarja; o resto vira contagem;
    - **o toque leva ao lugar certo**: com UM parado, à tela daquele equipamento; com
      vários, à usina — uma tela de equipamento não responde "quais são os outros".

    A trava de repetição continua sendo POR PARADA (`gs_avisos_enviados`, uma linha por
    chave): agrupar é só a entrega. Um sexto inversor que cair depois gera aviso novo, e
    os cinco já avisados não voltam nele.
    """
    primeiro = grupo[0]
    usina = primeiro.usina
    n = len(grupo)
    nomes = [a.inversor for a in grupo]

    if usina.so_micro:
        # O portal do fabricante reporta ESTAÇÃO, não inversor, e não tem `slot-N`.
        titulo = f"{usina.nome} · parada" if n == 1 else f"{usina.nome}: {n} estações pararam"
        corpo = (
            f"{nomes[0]}: {primeiro.motivo or 'parada'}. Toque para ver a usina."
            if n == 1
            else _lista(nomes, n)
        )
    elif n == 1:
        titulo = f"{usina.nome} · inversor parado"
        corpo = (
            f"{nomes[0]} parou de gerar{_desde(primeiro)}{_custo(grupo)}. "
            "Toque para ver o equipamento."
        )
    else:
        titulo = f"{usina.nome}: {n} inversores pararam"
        causa = next((a.causa for a in grupo if a.causa), None)
        # A hora vem SEMPRE, com causa ou sem: a primeira coisa que a equipe faz ao
        # receber é abrir a tela, e lá ela vê o estado de AGORA — que pode já ter
        # voltado. Sem "desde quando", ela conclui que o aviso estava errado.
        corpo = f"{causa or _lista(nomes, n)}{_desde(primeiro)}{_custo(grupo)}."

    return (
        titulo,
        corpo,
        {
            "tipo": "usina_parada",
            "usina_id": usina.id,
            # Com vários, o toque vai para a USINA: a tela de um equipamento não diz
            # quais são os outros, que é a pergunta de quem acabou de ser avisado.
            "equipamento_id": primeiro.equipamento_id if n == 1 else "",
            "quantidade": n,
            # o app GS meuWatt: o toque abre o inversor (ou as paradas) e o "Reconhecer" para a repetição de 30 min
            **({"rota": rota_da_parada(primeiro) if n == 1 else "/mw/paradas",
                "aviso": primeiro.chave if n == 1 else ""} if usina.mw_plant_slug else {}),
        },
    )


def rota_da_parada(aviso: AvisoDeParada) -> str:
    from urllib.parse import quote

    return f"/mw/inversor?slug={aviso.usina.mw_plant_slug}&nome={quote(aviso.inversor)}"


def _kwh(total: float) -> str:
    """Energia em pt-BR: "240 kWh", "4.635 kWh", "2,4 kWh".

    Uma decimal só abaixo de dez, porque "1,0 kWh" e "1 kWh" dizem o mesmo e o espaço na
    tarja da notificação é curto. Ponto de milhar e vírgula decimal, como manda a casa.
    """
    if total < 10:
        return f"{total:.1f}".replace(".", ",") + " kWh"
    return f"{total:,.0f}".replace(",", ".") + " kWh"


def _custo(grupo: list["AvisoDeParada"]) -> str:
    """" · 240 kWh perdidos", ou nada quando o detector não mediu.

    É o número que diz o TAMANHO do problema, e sem ele "8 inversores pararam" é igual
    numa oscilação e numa parada de três dias.
    """
    total = sum(a.perda_kwh or 0 for a in grupo)
    return f" · {_kwh(total)} perdidos" if total > 0 else ""


def _desde(aviso: AvisoDeParada) -> str:
    """" desde 08:41", ou nada quando não se sabe."""
    return f" desde {aviso.desde}" if aviso.desde and aviso.desde != "—" else ""


def _lista(nomes: list[str], n: int) -> str:
    """Três nomes cabem na tarja da notificação; o resto vira contagem."""
    return ", ".join(nomes[:3]) + (f" e outros {n - 3}" if n > 3 else "")


def texto_do_aviso(aviso: AvisoDeParada) -> tuple[str, str, dict[str, Any]]:
    """Título, corpo e a carga que o toque na notificação usa para abrir a tela certa.

    O nome da usina vai no TÍTULO porque é o que aparece na tela bloqueada quando o
    sistema corta o texto — quem tem sete usinas precisa saber qual antes de decidir
    se levanta da cama.
    """
    if aviso.usina.so_micro:
        # Sem "inversor" e sem equipamento: o portal do fabricante reporta a ESTAÇÃO, e
        # mandar tocar num equipamento que não existe abriria uma tela vazia.
        titulo = f"{aviso.usina.nome} · parada"
        corpo = f"{aviso.inversor}: {aviso.motivo or 'parada'}. Toque para ver a usina."
    else:
        titulo = f"{aviso.usina.nome} · inversor parado"
        corpo = f"{aviso.inversor} parou de gerar. Toque para ver o equipamento."
    dados = {
        "tipo": "usina_parada",
        "usina_id": aviso.usina.id,
        "equipamento_id": aviso.equipamento_id,
    }
    return titulo, corpo, dados
