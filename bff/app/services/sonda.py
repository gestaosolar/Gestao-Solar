"""O catálogo das rotas que o Gestão Solar consome, e a máquina que exercita cada uma.

O teste da tela de Conexões responde *"o token vale?"* — bate em duas rotas e volta. Esta
sonda responde outra pergunta, que só aparece quando o app já está de pé: **quais das
rotas de que dependemos ainda respondem, e com que forma?**

A diferença aparece no caso concreto: um token perfeitamente válido, uma conexão verde na
tela de Conexões, e a aba de Financeiro vazia porque `/plants/{slug}/utility-bills` mudou
de lugar num deploy do meuWatt. Sem o catálogo, isso é descoberto pelo cliente. Com ele,
a linha fica vermelha aqui.

Três decisões que valem ser ditas:

- **Só leitura.** Nenhuma rota da sonda cria, altera ou apaga coisa alguma no produto de
  origem. As que teriam efeito colateral (gerar PDF, abrir uma conversa com o assistente)
  estão no catálogo com `sonda=False` e o motivo — declaradas e não exercitadas é honesto;
  omitidas dariam a impressão de que a lista está completa.
- **As rotas com parâmetro esperam por quem os descobre.** `/plants/{slug}` não tem slug
  nenhum antes de `/plants` responder. A sonda roda em duas ondas por isso, e uma rota
  cujo parâmetro não apareceu é reportada como *pulada*, com a razão — nunca como falha,
  porque ela não falhou.
- **A forma da resposta é registrada.** Junto do status vai a lista de campos que voltaram.
  É o que faz aparecer a mudança silenciosa: a rota responde 200, o app quebra, e o
  motivo é que `total_generation_kwh` virou outra coisa. Onde o que interessa mora
  **dentro** de um envelope, registrar não basta — aí a rota declara `campos_exigidos` e a
  falta de um deles vira vermelho com o nome escrito.
- **Rodada que não conferiu nada não sai verde.** Quando a forma declarada vive dentro de
  uma lista e a lista veio vazia — estado normal em vários produtos —, a rota marcada com
  `exige_itens` sai como *parcial*: respondeu, mas não vigiou. Verde ali seria a pior das
  respostas, porque é a que ninguém investiga.
"""

import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.cripto import SegredoInvalido, decifrar
from app.core.tokens_produto import NOME
from app.models.integracao import Produto
from app.services import integracoes


@dataclass(frozen=True)
class Rota:
    """Uma rota do produto de origem e o que ela sustenta deste lado.

    `alimenta` não é documentação decorativa: é o que transforma "GET /plants/{slug}/slots
    falhou" em "a tela de Equipamentos vai abrir vazia", que é a frase que faz alguém agir.
    """

    chave: str
    metodo: str
    caminho: str
    alimenta: str
    #: Sem ela o produto é inútil para nós. Uma rota não essencial que falha é um recurso
    #: a menos, não uma ponte quebrada — e a tela precisa mostrar essa diferença.
    essencial: bool = True
    #: Parâmetros de query, com os mesmos marcadores do caminho.
    params: dict[str, str] = field(default_factory=dict)
    #: O que esta rota descobre para as seguintes: `{nome_do_marcador: campo_na_resposta}`.
    #: Vários de uma vez, e do **mesmo item**, porque às vezes os valores só valem
    #: juntos — o cronograma precisa de uma usina e de um contrato *daquela* usina, e
    #: capturá-los de respostas diferentes produziria um par que não existe.
    captura: dict[str, str] = field(default_factory=dict)
    #: Só considera itens em que este campo tem valor. Serve para pular os itens
    #: incompletos de uma lista — um contrato sem usina não ajuda ninguém.
    captura_exige: str | None = None
    #: A FORMA de que este lado depende, campo a campo, como caminho dentro da resposta:
    #: `reports[].files[].size_bytes` = dentro da lista `reports`, dentro da lista `files`
    #: de um item, o campo `size_bytes`. Faltar um deles pinta a rota de VERMELHO com o
    #: nome escrito.
    #:
    #: Serve para a família de rotas cujo modo de falha não é sumir: é responder 200 com
    #: um campo renomeado, e a tela abrir vazia sem erro nenhum. `_resumir` sozinho não
    #: pega isso quando o que interessa está DENTRO de um envelope — em `/reports/portal`
    #: ele registraria `["reports"]` e nada mais.
    #:
    #: É **presença de chave**, nunca valor: a sonda vigia forma, e valor de cliente não
    #: tem por que aparecer numa tela de infraestrutura.
    campos_exigidos: tuple[str, ...] = ()
    #: Quando a forma declarada mora DENTRO de uma lista que pode vir vazia, e a lista vazia
    #: é resposta normal do produto, a rodada não conferiu campo nenhum — e pintar isso de
    #: VERDE é pior que não ter a linha: dá a impressão de vigilância que não houve. Com esta
    #: marca, a rota sai como `parcial` (nem falha, nem passou) dizendo por quê.
    #:
    #: O caso que a criou: `mp.vc_relatorios_mensais` é sondada na PRIMEIRA usina do produto,
    #: e das 22 do meuPlano só uma tinha documento liberado em 06/09/2026. A linha respondia
    #: `ok` sem ter olhado um único campo — um rename de `itens[].id` passaria para sempre.
    exige_itens: bool = False
    #: Motivo de não exercitar. Preenchido = a rota entra na lista e sai da execução.
    sonda: bool = True
    nao_sondada_porque: str | None = None


#: Rotas da mw-api. Os caminhos são montados na raiz — a API não tem prefixo de versão.
MEUWATT: list[Rota] = [
    Rota("mw.me", "GET", "/auth/me", "De quem é o token — o nome que aparece em Conexões",
         captura={"email": "email"}),
    Rota("mw.plants", "GET", "/plants", "A lista de usinas do app",
         captura={"slug": "slug", "mw_plant_id": "id"}),
    # O `id` é o que o detector de paradas pede (o vínculo guarda o slug).
    Rota("mw.plant", "GET", "/plants/{slug}",
         "Cabeçalho da tela da usina, e o id numérico que a tela de Paradas pede",
         campos_exigidos=("id",)),
    Rota("mw.enterprises", "GET", "/enterprises",
         "As empresas de O&M de lá, para casar com as daqui"),
    Rota("mw.monitoring", "GET", "/plants/{slug}/monitoring/current",
         "Potência agora, no cartão do Início"),
    Rota("mw.daily", "GET", "/plants/{slug}/generation/daily",
         "Geração do dia e disponibilidade", params={"date": "{hoje}"}),
    Rota("mw.range", "GET", "/plants/{slug}/generation/range",
         "Gráfico do mês e do ano", params={"start": "{semana_passada}", "end": "{hoje}"}),
    Rota("mw.pvsyst", "GET", "/plants/{slug}/pvsyst",
         "A meta do projeto (diária) — o 'esperado' do portal do dono de usina",
         essencial=False, params={"start": "{semana_passada}", "end": "{hoje}"}),
    Rota("mw.pvsyst_manual", "GET", "/plants/{slug}/pvsyst/manual/{ano}",
         "A meta do projeto (mensal, digitada) — segunda fonte do 'esperado'",
         essencial=False),
    Rota("mw.intraday", "GET", "/plants/{slug}/charts/intraday",
         "Curva de potência do dia, no detalhe do inversor", params={"date": "{hoje}"}),
    Rota("mw.intraday_strings", "GET", "/plants/{slug}/charts/intraday/strings",
         "Corrente por string, no detalhe do inversor", params={"date": "{hoje}"}),
    Rota("mw.intraday_rele", "GET", "/plants/{slug}/charts/intraday/relay",
         "Tensão e corrente por fase, no relé de proteção", params={"date": "{hoje}"}),
    Rota("mw.intraday_temperatura", "GET", "/plants/{slug}/charts/intraday/temperature",
         "Temperatura das bobinas, no relé de temperatura", params={"date": "{hoje}"}),
    Rota("mw.trackers_incidents", "GET", "/plants/{slug}/trackers/incidents",
         "O aviso de tracker travado (push)", essencial=False,
         params={"start": "{semana_passada}", "end": "{hoje}"}),
    Rota("mw.trackers_events", "GET", "/plants/{slug}/trackers/events",
         "O aviso de tracker que não voltou com o comando do helper (push)", essencial=False,
         params={"start": "{semana_passada}", "end": "{hoje}"}),
    Rota("mw.alerts", "GET", "/plants/{slug}/alerts", "Alertas ativos da usina",
         params={"status": "active"}),
    Rota("mw.alerts_historico", "GET", "/plants/{slug}/alerts",
         "As paradas classificadas (motivo, causa externa) do fechamento do mês, na aba "
         "Relatório do painel de energia",
         essencial=False, params={"status": "all", "limit": "50", "offset": "0"}),
    # O detector NOVO de paradas — o da tela de Paradas do meuWatt. O coletor antigo
    # (`/plants/{slug}/breakdowns/range`) saiu do catálogo em 24/10/2026: respondia 500 em
    # todas as usinas, e a regra da casa é nunca usá-lo. A forma exigida é o que
    # `api/v1/paradas.py` lê: um `materiality` renomeado não daria erro nenhum — a tela
    # passaria a dizer "nenhuma parada".
    Rota("mw.shadow_queue", "GET", "/shadow-breakdowns/queue",
         "As paradas da usina: tela de Paradas do portal, Visão geral e o bot do WhatsApp",
         params={"plantId": "{mw_plant_id}", "start": "{semana_passada}", "end": "{hoje}"},
         campos_exigidos=(
             "run.window_start",
             "run.window_end",
             "rows[].id",
             "rows[].stopped_at",
             "rows[].resolved_at",
             "rows[].materiality",
             "rows[].off_minutes",
             "rows[].shadow_loss_kwh",
             "rows[].loss_method",
         ),
         exige_itens=True),
    # O veredito da matriz do meuWatt (R0–R9) de cada parada do detector: só "parada" vira aviso no WhatsApp
    # (`services/diagnostico.py`, regra 0; o dono, 23/11/2026).
    Rota("mw.shadow_verification", "GET", "/shadow-breakdowns/verification",
         "O que é parada de verdade (a matriz do meuWatt) no aviso do WhatsApp e no diagnóstico do bot", essencial=False,
         sonda=False, nao_sondada_porque="Pede uma parada do detector (groupId ou rowId) e custa 2–5 s lá: roda na varredura "
         "quando há parada. Resposta sem um `kind` conhecido vale como \"não conferida\", e o aviso sai como antes."),
    # A classificação de paradas pelo bot do WhatsApp (`assistente_paradas`): o par detector × ao vivo diz o que
    # ainda falta classificar e em QUAL parada ao vivo gravar (`live_id`); a cascata vem do vocabulário de lá.
    Rota("mw.shadow_compare", "GET", "/shadow-breakdowns/compare",
         "O que falta classificar e onde gravar, na classificação de paradas pelo bot do WhatsApp",
         essencial=False,
         params={"plantId": "{mw_plant_id}", "start": "{semana_passada}", "end": "{hoje}"},
         campos_exigidos=("pairs", "live_suppressed_rows")),
    Rota("mw.breakdown_options", "GET", "/breakdown-options",
         "As opções da cascata (motivo, origem, causa, causa raiz) na classificação de paradas pelo bot",
         essencial=False,
         campos_exigidos=("motivo[].id", "motivo[].label", "motivo[].is_external", "origem[].parent_ids")),
    Rota("mw.classificar_paradas", "POST", "/breakdowns/classify-bulk",
         "Grava a classificação das paradas que a pessoa confirmou pelo bot do WhatsApp", essencial=False,
         sonda=False, nao_sondada_porque="Escreve: a sonda só lê. Roda só com o Confirmar de quem classifica."),
    # o MAPA ÚNICO (gestao.solar/mapa): a camada do monitoramento, editada como a pessoa, e a cor pelo estado
    Rota("mw.mapa", "GET", "/plants/{slug}/mapa", "O mapa da usina (voo e objetos), para conferir o objeto antes de editar",
         essencial=False, sonda=False,
         nao_sondada_porque="Lido com o token de quem edita o mapa único: só roda quando alguém edita."),
    Rota("mw.mapa_estado", "GET", "/plants/{slug}/mapa/estado",
         "O estado de cada objeto do mapa único (alarme, string com problema, sem dado): a cor de cada um",
         essencial=False, sonda=False,
         nao_sondada_porque="Lido com o token de quem abre o mapa único: só roda quando alguém abre."),
    Rota("mw.strings_por_vaga", "GET", "/plants/{slug}/readings/strings",
         "As vagas de inversor e as strings de cada uma, para ligar o desenho do mapa único ao equipamento",
         essencial=False, sonda=False,
         nao_sondada_porque="Lido com o token de quem liga o desenho: só roda quando alguém liga."),
    Rota("mw.mapa_equipamentos", "GET", "/plants/{slug}/mapa/equipamentos",
         "Os trafos, as vagas com as strings e os relés de proteção da usina: os itens que o TermoVision põe no mapa",
         essencial=False, sonda=False,
         nao_sondada_porque="Lido com o token de quem abre os itens do mapa no TermoVision: só roda quando alguém abre."),
    Rota("mw.mapa_cabos", "GET", "/plants/{slug}/mapa/cabos",
         "O comprimento dos cabos de cada string, que o TermoVision mede", essencial=False, sonda=False,
         nao_sondada_porque="Lido com o token de quem abre os cabos no TermoVision: só roda quando alguém abre."),
    Rota("mw.mapa_gravar_cabos", "PUT", "/plants/{slug}/mapa/cabos",
         "Grava o comprimento dos cabos das strings medido pelo TermoVision", essencial=False, sonda=False,
         nao_sondada_porque="Grava: nunca é sondada."),
    Rota("mw.mapa_criar", "POST", "/plants/{slug}/mapa/objetos",
         "Um objeto novo desenhado no mapa único (string, inversor, trafo…) pela O&M", essencial=False, sonda=False,
         nao_sondada_porque="Escreve: a sonda só lê. Roda só quando a O&M desenha."),
    Rota("mw.mapa_alterar", "PATCH", "/plants/{slug}/mapa/objetos/{objeto_id}",
         "O nome ou a posição de um objeto do mapa único, pela O&M", essencial=False, sonda=False,
         nao_sondada_porque="Escreve: a sonda só lê. Roda só quando a O&M edita."),
    Rota("mw.mapa_apagar", "DELETE", "/plants/{slug}/mapa/objetos/{objeto_id}",
         "Um objeto apagado do mapa único, pela O&M (com a confirmação)", essencial=False, sonda=False,
         nao_sondada_porque="Escreve: a sonda só lê. Roda só quando a O&M apaga."),
    Rota("mw.desclassificar_parada", "POST", "/plants/{slug}/alerts/{alert_id}/suppress",
         "\"Não foi parada\" pelo bot do WhatsApp (desclassifica a parada ao vivo)", essencial=False,
         sonda=False, nao_sondada_porque="Escreve: a sonda só lê. Roda só com o Confirmar de quem classifica."),
    # As duas seções do fechamento do mês (`/energia/usinas/{id}/relatorio-mes`): as
    # considerações escritas pela operação e a timeline curada das paradas. Mês sem
    # curadoria responde 200 com `show_in_report=false` — estado normal, não erro: a seção
    # simplesmente não aparece naquele mês, então nenhuma das duas é essencial.
    Rota("mw.observations", "GET", "/plants/{slug}/observations",
         "As considerações gerais do mês, na aba Relatório do painel de energia",
         essencial=False,
         params={"period": "MENSAL", "date_from": "{primeiro_do_mes}"}),
    Rota("mw.paradas_timeline", "GET", "/plants/{slug}/paradas-timeline",
         "A timeline curada das paradas do mês, na aba Relatório do painel de energia",
         essencial=False, params={"year": "{ano}", "month": "{mes_numero}"}),
    Rota("mw.trip_events", "GET", "/plants/{slug}/relays/{relay_id}/trip-events",
         "Histórico de flags do relé de proteção, na tela de Equipamentos",
         essencial=False, sonda=False,
         nao_sondada_porque="O id do relé só aparece dentro de `monitoring/current`, "
                            "como `relay-{id}` no meio dos equipamentos — não há campo "
                            "de topo para a sonda colher. A tela de Equipamentos "
                            "exercita este caminho com o relé escolhido."),
    Rota("mw.readings", "GET", "/plants/{slug}/readings",
         "As leituras dos relés e o \"já sei\" de cada uma: o diagnóstico da varredura e o bot", essencial=False),
    Rota("mw.manobras", "GET", "/plants/{slug}/manobras",
         "O histórico de manobras (quem religou, quando, por quê): o bot do WhatsApp", essencial=False),
    Rota("mw.religamentos", "GET", "/plants/{slug}/religamentos",
         "Os desarmes da usina e a volta de cada um: o aviso de \"religado\" e o aviso que insiste", essencial=False),
    Rota("mw.perda_strings", "GET", "/plants/{slug}/strings/losses",
         "As strings paradas em curso e a perda delas: o aviso de string parada e o aviso que insiste", essencial=False),
    Rota("mw.reading_marks", "PUT", "/plants/{slug}/readings/marks",
         "O X (\"já sei\") e a observação de uma leitura, pelo bot do WhatsApp", essencial=False,
         sonda=False, nao_sondada_porque="Escreve: a sonda só lê. Roda só com o Sim de quem opera a usina."),
    Rota("mw.slots", "GET", "/plants/{slug}/slots", "Inversores da tela de Equipamentos",
         captura={"slot_id": "id"}),
    Rota("mw.balanco", "GET", "/plants/{slug}/energy-balance",
         "O balanço de energia por skid (inversores × medidor × conta, as perdas e o parecer) que o bot manda",
         essencial=False, params={"inicio": "{primeiro_do_mes}", "fim": "{hoje}", "fabricante": "false"},
         campos_exigidos=("skids", "total", "parecer")),
    Rota("mw.mcp", "POST", "/mcp", "O conector do Claude: o meuWatt pelo conector único do Gestão Solar",
         essencial=False, sonda=False,
         nao_sondada_porque="JSON-RPC com o token PESSOAL de quem conectou o Claude; a sonda lê com o da empresa."),
    # Achada pelo teste inverso da sonda: o cliente chamava `/slots/{id}` há meses sem
    # linha aqui — a versão por prefixo do teste antigo nunca reclamou.
    Rota("mw.slot", "GET", "/plants/{slug}/slots/{slot_id}",
         "A ficha de um inversor (slot), no detalhe do equipamento", essencial=False),
    # A fronteira é MEDIÇÃO de outro aparelho, não uma conta derivada da geração: sem ela
    # o Painel esconde o "medido na fronteira", a perda até o ponto de entrega e a
    # conciliação com a conta de energia — três blocos a menos, não uma ponte quebrada.
    # Usina sem medidor responde 200 com o mapa vazio, e isso é estado normal.
    Rota("mw.ssu_mensal", "GET", "/plants/{slug}/ssu-readers/monthly-totals",
         "A energia medida na fronteira, mês a mês — o 'medido na fronteira' do Painel "
         "e a conciliação com a conta de energia",
         essencial=False, params={"year": "{ano}"}),
    Rota("mw.bills", "GET", "/plants/{slug}/utility-bills",
         "Faturas da concessionária — o MWh faturado por UC, na conciliação do Painel",
         essencial=False, params={"year": "{ano}"}),
    # A conta de energia pelo bot do WhatsApp (`assistente_conta`): o PDF que a pessoa mandou, lido, provado e gravado
    # com o Sim dela, com o token dela.
    Rota("mw.bill_salvar", "POST", "/plants/{slug}/utility-bills",
         "Grava a conta de energia (UC × mês, com o PDF) que a pessoa confirmou pelo bot", essencial=False,
         sonda=False, nao_sondada_porque="Escreve: a sonda só lê. Roda só com o Sim de quem administra a usina."),
    # A aba "Baixar dados" do portal do dono de usina: as opções dizem o que ESTA usina tem
    # (inversores, colunas da estação, leitores da fronteira, PR, retenção e tetos), e é
    # o que permite a tela desabilitar o impossível com o motivo escrito em vez de
    # oferecer e devolver 400 depois da espera. Secundária: é uma aba a menos, não uma
    # ponte quebrada — e ela é o LADO BARATO do par (1,2 s medidos contra os 35,6 a 37,9 s
    # da geração do arquivo).
    #
    # ⚠ Com FORMA exigida, e não só "respondeu 200". O modo de falha desta família não é
    # sumir: é responder 200 com um campo renomeado, e a tela abrir sem inversor nenhum
    # para escolher, sem teto para impedir o pedido grande demais e sem a data a partir da
    # qual o acervo existe — três defeitos calados, porque `_resumir` sozinho registraria
    # `["plant", "skids", …]` e ficaria verde. Os três caminhos abaixo são exatamente os
    # que `exportacao._opcoes` lê e a tela consome.
    Rota("mw.export_options", "GET", "/plants/{slug}/exports/raw/options",
         "O que a aba Baixar dados pode oferecer nesta usina", essencial=False,
         campos_exigidos=(
             "skids[].slots[].key",
             "limites.max_celulas",
             "retencao.snapshots_desde",
         )),
    Rota("mw.energia_diaria", "GET", "/plants/{slug}/exports/energia-diaria",
         "O Excel de energia diária por inversor que o bot manda no WhatsApp", essencial=False,
         sonda=False,
         nao_sondada_porque="Cada chamada consulta a Huawei (cota por conta, compartilhada "
                            "com a correção mensal) e gasta uma das 10 vagas por minuto do "
                            "meuWatt. O bot exercita sob demanda, com o pedido real."),
    Rota("mw.export_raw", "POST", "/plants/{slug}/exports/raw",
         "O .xlsx com os dados brutos da usina, na aba Baixar dados", essencial=False,
         sonda=False,
         nao_sondada_porque="Dois motivos, e os dois medidos. O executor da sonda chama "
                            "`request(metodo, url, params=...)` e NUNCA envia corpo JSON: "
                            "um POST sem corpo responde 422 e apareceria como vermelho "
                            "por culpa da sonda, que é exatamente o falso alarme que ela "
                            "existe para não produzir. E cada sondagem queimaria uma das "
                            "10 vagas por minuto do limite (que é por IP: todo o portal "
                            "sai pelo mesmo endereço) e até 37,9 s do worker único do "
                            "meuWatt. A tela exercita sob demanda, com a seleção real."),
    # MICRO — micro usinas dos portais dos fabricantes. Lidas com a credencial de serviço
    # (o MICRO só é legível por administrador no meuWatt): se a conta de serviço não for
    # admin lá, as duas ficam vermelhas com 403 e o aviso de parada das micro usinas para.
    Rota("mw.micro_plants", "GET", "/micro/plants",
         "Micro usinas para casar no vínculo (Painel → Usinas)", essencial=False,
         params={"live": "false"}, campos_exigidos=("plants[].id", "plants[].name")),
    Rota("mw.micro_alerts", "GET", "/micro/alerts",
         "Aviso de usina parada das micro usinas (motor, tipo parada)", essencial=False,
         params={"active": "true"}),
    Rota("mw.users", "GET", "/admin/users",
         "Achar a conta do dono de usina para vincular (o meuWatt não tem busca por e-mail)"),
    Rota("mw.user_plants", "GET", "/admin/user-plants",
         "Quais usinas cada conta enxerga — as sugestões de concessão"),
    # ⚠ A razão escrita aqui até 05/09/2026 era FALSA — dizia que a rota é restrita a
    # `plant_owner` e que "um 403 com o token de serviço seria o comportamento correto".
    # Não é: a mw-api aceita administrador explicitamente (ver `portal_relatorios` em
    # `clients/meuwatt.py`), e a chamada real com o token de serviço devolve 200 com os
    # fechamentos de TODAS as usinas. Medido no dia em que esta linha foi corrigida.
    #
    # ⚠ E ela ficou FORA da varredura por causa disso — decisão certa pela razão certa, com
    # a consequência errada: a rota que sustenta a aba de Relatórios inteira nunca era
    # exercitada, e o modo de falha desta família é justamente o que passa por baixo do
    # alarme (200, `files[].kind` vira outra coisa, a aba esvazia e nada acende). Ela volta
    # a ser sondada, mas vigiando **forma**: os campos abaixo são exatamente o que
    # `api/v1/documents.py` lê de cada fechamento.
    #
    # O que o verde aqui prova: a resposta ainda tem a forma de que o BFF depende.
    # O que ele NÃO prova: que o cliente enxerga os relatórios DELE — com o token de
    # serviço (administrador) a rota devolve a pré-visualização do gestor, com os
    # fechamentos de todas as usinas. Esse recorte é do BFF, por `mw_plant_slug`, e é o
    # `documents.py` que o faz. Secundária de propósito: forma quebrada é alarme, não
    # ponte caída.
    # ── assistente do WhatsApp (services/assistente_geracao.py) ──────────────
    Rota("mw.grandezas", "GET", "/grandezas/series",
         "Irradiação diária (estação e satélite) no bot do WhatsApp", essencial=False,
         params={"plants": "{slug}", "grandezas": "irradiacao_ghi_sat_dia", "start": "{semana_passada}",
                 "end": "{hoje}", "step": "1d"}),
    Rota("mw.report_existing", "GET", "/reports/existing",
         "O PDF do relatório mensal que o bot do WhatsApp manda", essencial=False,
         sonda=False, nao_sondada_porque="Precisa de um mês com relatório emitido; um mês qualquer "
         "responde vazio e não prova nada."),
    Rota("mw.executive_summary", "GET", "/plants/{slug}/executive-summary/{mes}",
         "O resumo executivo que o bot do WhatsApp lê", essencial=False,
         sonda=False, nao_sondada_porque="O marcador {mes} não existe na sonda; mês sem resumo responde vazio."),
    Rota("mw.portal", "GET", "/reports/portal",
         "Relatórios publicados no portal do dono de usina", essencial=False,
         campos_exigidos=(
             "reports[].id",
             "reports[].plant_slug",
             "reports[].period",
             "reports[].date_from",
             "reports[].date_to",
             "reports[].sent_at",
             "reports[].files[].kind",
             "reports[].files[].filename",
             # O peso do arquivo: quem está no 3G decide baixar por ele. Medido em
             # 05/09/2026 — 3 arquivos publicados, os três com `size_bytes` preenchido.
             "reports[].files[].size_bytes",
         )),
    Rota("mw.portal_arquivo", "GET", "/reports/{report_id}/files/{kind}",
         "Os PDFs de um fechamento publicado: geração, paradas e o resumo executivo",
         essencial=False,
         sonda=False,
         nao_sondada_porque="É o PDF de um dono de usina, baixado inteiro a cada varredura — e o "
                            "id sai de dentro de `reports[]`, que a conferência de forma "
                            "lê mas não colhe. A tela de Relatórios exercita sob demanda, "
                            "com o fechamento que a pessoa abriu."),
    Rota("mw.cad_funcionarios", "GET", "/enterprises/{empresa_id}/employees",
         "Quem já é da empresa no meuWatt, para o bot procurar a pessoa antes de cadastrar", essencial=False,
         sonda=False, nao_sondada_porque="O id da empresa é o da O&M de quem pede, e a sonda não tem pessoa."),
    Rota("mw.cad_provisionar", "POST", "/auth/external/provision",
         "Liga a conta do GS a uma conta do meuWatt (cria inerte ou vincula a que existe)", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mw.cad_por_na_empresa", "POST", "/enterprises/{empresa_id}/employees",
         "Põe a pessoa na O&M com o papel dela", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mw.cad_usinas", "PUT", "/enterprises/{empresa_id}/employees/{funcionario_id}/plants",
         "As usinas do técnico/operador na O&M", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mw.cad_entrar_pelo_gs", "POST", "/auth/gestao-solar",
         "A sessão da pessoa cadastrada, só para emitir o token dela", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mw.cad_token", "POST", "/auth/tokens",
         "O token da pessoa, que vai direto para o GS sem aparecer", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mw.cad_revogar", "DELETE", "/auth/tokens/{token_id}",
         "Desfaz o token que o GS recusou", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mw.cad_sair", "POST", "/auth/logout",
         "Fecha a sessão aberta para emitir o token", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mw.login", "POST", "/auth/login",
         "O login com a credencial do PRÓPRIO usuário, uma vez, ao entrar",
         sonda=False,
         nao_sondada_porque="Exige uma senha, e a sonda só tem o token pessoal. Se o "
                            "login sumisse, a tela de Conexões (que autentica de "
                            "verdade) avisaria antes."),
    # O GÊMEO DIGITAL mora no módulo de análise do meuWatt (outro endereço, mesmo token): o bot do WhatsApp lê.
    *[Rota(chave, "GET", caminho, "O gêmeo digital no bot do WhatsApp (" + o_que + ")", essencial=False, sonda=False,
           nao_sondada_porque="Mora no módulo de análise do meuWatt (analise.meuwatt.com.br), não na API que a "
                              "sonda conhece, e só a equipe da plataforma passa lá — com o token de uma empresa de "
                              "O&M daria 403 por desenho. O bot exercita sob demanda, com o token de quem pergunta.")
      for chave, caminho, o_que in (
          ("mw.gemeos", "/gemeos", "as usinas com gêmeo"),
          ("mw.gemeo_mes", "/gemeos/{plant_id}", "o mês"),
          ("mw.gemeo_dia", "/gemeos/{plant_id}/dia", "um dia hora a hora"),
          ("mw.gemeo_regua", "/gemeos/{plant_id}/regua", "a régua contra o PVsyst"),
          ("mw.gemeo_config", "/gemeos/{plant_id}/config", "o que o gêmeo sabe da usina"),
          ("mw.gemeo_pendencias", "/gemeos/{plant_id}/pendencias", "os problemas conhecidos da usina"))],
    Rota("mw.gemeo_problema_criar", "POST", "/gemeos/{plant_id}/pendencias",
         "Um problema conhecido novo, pelo bot do WhatsApp (lá, a plataforma e quem opera a usina)", essencial=False,
         sonda=False, nao_sondada_porque="Grava, e mora no módulo de análise do meuWatt: só roda quando alguém cadastra."),
]

#: Rotas do meuPlano. Prefixos `/api/v1/meuacesso` e `/api/v1/maintenance`.
MEUPLANO: list[Rota] = [
    Rota("mp.profile", "GET", "/api/v1/meuacesso/auth/me/profile",
         "De quem é o token, com nome — o que Conexões mostra",
         captura={"email": "email"}),
    Rota("mp.mcp", "POST", "/mcp", "O conector do Claude: o meuPlano pelo conector único do Gestão Solar",
         essencial=False, sonda=False,
         nao_sondada_porque="JSON-RPC com o token PESSOAL de quem conectou o Claude; a sonda lê com o da empresa."),
    Rota("mp.me", "GET", "/api/v1/meuacesso/auth/me",
         "O id do dono do token — sem ele não há como vincular a conta de um dono de usina",
         captura={"user_id": "user_id"}),
    Rota("mp.session", "GET", "/api/v1/meuacesso/auth/me/session",
         "Permissões e nível de acesso, que limitam o assistente do meuPlano"),
    Rota("mp.owners", "GET", "/api/v1/meuacesso/owners/",
         "As empresas de O&M (organizações PRESTADORAS) de lá, para casar com as daqui",
         params={"kind": "PRESTADORA"}),
    Rota("mp.usinas", "GET", "/api/v1/meuacesso/usinas/",
         "A lista de usinas do lado da manutenção",
         captura={"usina_id": "id"}),
    Rota("mp.criar_proprietaria", "POST", "/api/v1/meuacesso/owners/",
         "Cria no meuPlano a proprietária que nasceu no GS (oem-gs › Proprietárias)", essencial=False,
         sonda=False, nao_sondada_porque="Escreve: a sonda só lê. Roda só quando o gerente cria a proprietária no GS."),
    Rota("mp.criar_usina", "POST", "/api/v1/meuacesso/usinas/",
         "Cria no meuPlano a usina que nasceu no GS (oem-gs › Usinas › Nova usina)", essencial=False,
         sonda=False, nao_sondada_porque="Escreve: a sonda só lê. Roda só quando o gerente cria a usina no GS."),
    Rota("mp.ordens", "GET", "/api/v1/meuacesso/service-orders",
         "Ordens de serviço da usina", params={"plant_id": "{usina_id}"},
         captura={"so_id": "id"}),
    Rota("mp.ordem", "GET", "/api/v1/meuacesso/service-orders/{so_id}",
         "Cabeçalho da OS na tela de Manutenção — e a checagem de escopo antes do PDF"),
    Rota("mp.cronometro_os", "GET", "/api/v1/meuacesso/service-orders/{so_id}/time-logs",
         "O cronômetro da OS (o play da equipe no app): o aviso de \"a equipe começou o serviço\"", essencial=False),
    Rota("mp.tarefas", "GET", "/api/v1/meuacesso/tasks",
         "As tarefas dentro da OS: o que foi feito, item por item",
         params={"os_id": "{so_id}"}, captura={"task_id": "id"}),
    # A tarefa devolve o item do plano e o mês contratual de onde ela veio — o par que a
    # rota seguinte precisa. Tarefa avulsa (fora do plano) vem com os dois vazios, e a
    # seguinte fica pulada com a razão escrita, em vez de 422 por parâmetro faltando.
    Rota("mp.tarefa", "GET", "/api/v1/meuacesso/tasks/{task_id}",
         "Cabeçalho da tarefa na tela da OS, e a checagem de escopo antes da ficha",
         captura={"plan_item_id": "usina_type_plan_item_id",
                  "mes_contratual": "contract_month"}),
    Rota("mp.tarefas_do_item", "GET", "/api/v1/meuacesso/tasks",
         "As tarefas atrás de um X do cronograma (item do plano × mês)",
         params={"usina_type_plan_item_id": "{plan_item_id}",
                 "contract_month": "{mes_contratual}"}),
    Rota("mp.tarefa_ficha", "GET", "/api/v1/meuacesso/tasks/{task_id}/ficha",
         "As respostas da tarefa: medições, checklist, parecer, por equipamento",
         sonda=False,
         nao_sondada_porque="É leitura, mas monta a ficha inteira (sessões, leituras, "
                            "fotos) a cada chamada — uma coletiva de 20 inversores leva "
                            "dezenas de segundos. A tela da tarefa exercita sob demanda."),
    Rota("mp.tarefa_foto", "GET", "/api/v1/meuacesso/tasks/{task_id}/fotos/{foto_id}",
         "Os bytes de uma foto da ficha", essencial=False,
         sonda=False,
         nao_sondada_porque="O id da foto só existe dentro da ficha, que a sonda não "
                            "monta (acima). E é imagem, não JSON."),
    Rota("mp.tarefa_pdf", "GET", "/api/v1/meuacesso/tasks/{task_id}/pdf/view",
         "O PDF da ficha respondida", essencial=False,
         sonda=False,
         nao_sondada_porque="Renderiza o PDF inteiro quando algo mudou desde a última "
                            "versão. Sondar a cada varredura gastaria o gerador do "
                            "meuPlano para conferir uma rota que a tela exercita sob "
                            "demanda."),
    # O cronograma mora dentro de um contrato, e o contrato vem daqui — do pipeline, não
    # do financeiro: são duas tabelas de container com numerações próprias, e o cronograma
    # só reconhece a do pipeline. As duas rotas são sondadas em sequência de propósito, o
    # par (usina, contrato) tem de sair do MESMO registro.
    Rota("mp.contratos", "GET", "/api/v1/meuacesso/pipelines/global/contrato/containers",
         "Os contratos de O&M — é dentro de um deles que existe cronograma",
         captura={"container_id": "id", "contrato_usina_id": "usina_id"},
         captura_exige="usina_id"),
    # O cronograma que o CLIENTE vê vem do router `visao-cliente`, não da rota interna:
    # a interna cria o rascunho v1 ao ser lida (leitura com efeito colateral) e devolve
    # DRAFT como se fosse o combinado. A lista de contratos dessa visão diz qual deles tem
    # versão consolidada — `captura_exige` escolhe um assim, senão o cronograma responderia
    # 404 por culpa da sonda (contrato só com rascunho), não do produto.
    Rota("mp.vc_contratos", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/contratos",
         "Os contratos da usina com a versão consolidada de cada um — o seletor de "
         "contrato do portal do dono de usina",
         captura={"vc_container_id": "id"}, captura_exige="versao_consolidada"),
    Rota("mp.cronograma", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/cronograma",
         "Cronograma consolidado do contrato, com a cor de cada célula",
         params={"container_id": "{vc_container_id}"}),
    # ── cadastro com o meuPlano como base (oem-gs) ──────────────────────────
    Rota("mp.admin_users", "GET", "/api/v1/meuacesso/admin/users",
         "As pessoas do meuPlano que o oem-gs lista para puxar/ligar o cadastro", essencial=False),
    Rota("mp.admin_user_patch", "PATCH", "/api/v1/meuacesso/admin/users/{usuario_remoto_id}",
         "Gravar nome/e-mail/telefone no meuPlano quando o cadastro muda no GS", essencial=False,
         sonda=False, nao_sondada_porque="Escreve: a sonda só lê."),
    Rota("mp.lookup", "GET", "/api/v1/meuacesso/admin/users/lookup",
         "Achar a conta do dono de usina por e-mail, ao vincular",
         params={"email": "{email}"}),
    Rota("mp.usinas_do_usuario", "GET",
         "/api/v1/meuacesso/admin/users/{usuario_remoto_id}/usinas",
         "As usinas que a conta do dono de usina enxerga — as sugestões de concessão",
         sonda=False,
         nao_sondada_porque="Depende de um id de usuário do meuPlano, que só existe no "
                            "contexto de um dono de usina já vinculado. A tela de Diagnóstico "
                            "exercita este caminho com o dono de usina escolhido."),
    Rota("mp.notificacoes", "GET", "/api/v1/meuacesso/me/notifications",
         "Notificações do app", essencial=False),
    Rota("mp.nao_lidas", "GET", "/api/v1/meuacesso/me/notifications/unread-count",
         "O contador na aba", essencial=False),
    # Pendências do portal do dono de usina: a rota `visao-cliente` recorta pelo `shareable` sempre,
    # e o BFF recorta de novo. Não essenciais — sem elas o portal perde uma aba, não a ponte.
    Rota("mp.vc_pendencias", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/pendencias",
         "As pendências compartilháveis, na aba Pendências do portal do dono de usina",
         essencial=False, captura={"pendencia_id": "id"}),
    Rota("mp.vc_pendencia", "GET",
         "/api/v1/meuacesso/visao-cliente/pendencias/{pendencia_id}",
         "O drawer da pendência: parecer, documentos publicados e OSs vinculadas",
         essencial=False),
    Rota("mp.vc_documento", "GET",
         "/api/v1/meuacesso/pipelines/containers/{pendencia_id}/documents/{documento_id}/download",
         "Os bytes de um documento publicado da pendência", essencial=False,
         sonda=False,
         nao_sondada_porque="Baixa um arquivo do armazenamento a cada chamada, e o id do "
                            "documento só existe dentro do detalhe de uma pendência que "
                            "tenha algo publicado. A tela exercita este caminho sob "
                            "demanda, depois de conferir que o documento é publicado."),
    Rota("mp.pdf_os", "POST", "/api/v1/meuacesso/service-orders/{so_id}/pdf",
         "PDF da ordem de serviço", essencial=False,
         sonda=False,
         nao_sondada_porque="Gera um arquivo na cesta do produto de origem. A sonda não "
                            "escreve em sistema de terceiro."),
    Rota("mp.pdf_cesta", "GET", "/api/v1/meuacesso/pdf-basket/{item_id}/download",
         "Os bytes do PDF da OS, depois de gerado", essencial=False,
         sonda=False,
         nao_sondada_porque="O id da cesta só existe depois do POST que gera o arquivo, "
                            "e esse POST escreve no produto de origem — a sonda não o "
                            "chama. Sem ele não há item para baixar."),
    Rota("mp.pdf_cronograma", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/cronograma/pdf/view",
         "Cronograma anual consolidado em PDF", essencial=False,
         params={"container_id": "{vc_container_id}"},
         sonda=False,
         nao_sondada_porque="É leitura, mas renderiza o PDF inteiro a cada chamada. "
                            "Sondar isso a cada varredura gastaria o Chromium do "
                            "meuPlano para conferir uma rota que a tela exercita "
                            "sob demanda."),
    # O relatório de manutenção do portal, por competência: do mês passado ao atual é o
    # menor período que sempre existe. Vai com o contrato consolidado colhido acima — sem
    # ele o upstream escolheria sozinho, e sem nenhum consolidado responderia 404 por um
    # estado normal ("ainda não publicado"); pulada com a razão é o retrato honesto.
    Rota("mp.vc_relatorio", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/relatorio-manutencao",
         "O relatório de manutenção do período, na tela de Relatórios do portal",
         essencial=False,
         params={"de": "{mes_passado}", "ate": "{mes_atual}",
                 "container_id": "{vc_container_id}"}),
    Rota("mp.vc_relatorio_pdf", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/relatorio-manutencao/pdf/view",
         "O mesmo relatório em PDF", essencial=False,
         params={"de": "{mes_passado}", "ate": "{mes_atual}",
                 "container_id": "{vc_container_id}"},
         sonda=False,
         nao_sondada_porque="Renderiza o PDF inteiro a cada chamada. A tela do portal "
                            "exercita sob demanda."),
    # O relatório MENSAL liberado: outro documento e outro fluxo. O de cima é a consulta
    # (período livre, recalculado); este é o FECHAMENTO do mês, congelado e liberado por
    # alguém. O corte de lá é o STATUS — só atravessa o que foi liberado, e nem o degrau
    # chamado "aprovado" passa —, então a LISTA VAZIA é resposta normal, não falha: medido
    # em 06/09/2026, das sete usinas desta carteira só Porto Ferreira tem documento liberado
    # (agosto/2026, técnico e executivo); as outras seis respondem 200 com zero itens. Por
    # isso o valor da linha está em `campos_exigidos`: o modo de falha desta família não é
    # sumir, é responder 200 com um campo renomeado e a aba abrir vazia sem erro nenhum.
    Rota("mp.vc_relatorios_mensais", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/relatorios-mensais",
         "O índice dos relatórios mensais liberados, na aba Relatórios do portal e do "
         "aplicativo",
         essencial=False,
         captura={"relatorio_id": "id"}, captura_exige="liberado_em",
         campos_exigidos=("itens[].id", "itens[].usina_id", "itens[].competencia",
                          "itens[].tipo", "itens[].liberado_em"),
         # e, se a usina sondada não tiver nenhum documento liberado, a linha sai AMARELA
         # dizendo que não conferiu nada — verde ali seria vigilância de mentira.
         exige_itens=True),
    # As duas seguintes dependem de um id colhido acima. Enquanto nada estiver liberado,
    # elas saem PULADAS com a razão escrita — o retrato honesto, e o mesmo desenho de
    # `mp.vc_contratos`. `captura_exige="liberado_em"` garante que o id colhido é de um
    # documento entregue, nunca de um item pela metade.
    Rota("mp.vc_relatorio_mensal", "GET",
         "/api/v1/meuacesso/visao-cliente/relatorios-mensais/{relatorio_id}",
         "O relatório mensal aberto: os números congelados, o texto aprovado e as seções",
         essencial=False,
         # `texto` está na lista mesmo não atravessando para a tela: é dele que o PDF
         # entregue ao cliente é feito, e a prosa sumindo mudaria o documento em silêncio.
         # `dados.cronograma` é presença de CHAVE, não valor — uma usina sem cronograma
         # consolidado manda a chave com nulo, e isso é estado normal, não forma quebrada.
         campos_exigidos=("dados.cabecalho.usina", "dados.cronograma", "dados.pareceres",
                          "dados.problemas", "dados.pendencias", "texto")),
    Rota("mp.vc_relatorio_mensal_pdf", "GET",
         "/api/v1/meuacesso/visao-cliente/relatorios-mensais/{relatorio_id}/pdf/view",
         "O PDF do relatório mensal liberado", essencial=False,
         sonda=False,
         nao_sondada_porque="Renderiza o PDF inteiro a cada chamada (medido: 0,9-2,1 s, e "
                            "0,5-2,3 MB a mais quando a usina tem ortomosaico de capa). A "
                            "tela do portal exercita sob demanda."),
    # O pacote de fichas do portal: baixar TODOS os PDFs das tarefas de um período. O
    # inventário é leitura pura e é sondado — é ele que descobre, antes do cliente, que a
    # rota mudou de lugar. Os outros três não: PREPARAR escreve (gera PDF no meuPlano), o
    # ANDAMENTO só existe depois desse POST, e o PACOTE baixa dezenas de megabytes e
    # depende de um período que tenha ficha. Declarados com o motivo, como as demais.
    Rota("mp.vc_fichas", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/fichas",
         "O índice das fichas do período — o que a tela de Relatórios lista antes de "
         "oferecer o pacote de PDFs",
         essencial=False,
         params={"de": "{mes_passado}", "ate": "{mes_atual}"}),
    Rota("mp.vc_fichas_preparar", "POST",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/fichas/preparar",
         "Manda gerar as fichas que ainda não têm PDF, antes de montar o pacote",
         essencial=False,
         sonda=False,
         nao_sondada_porque="Escreve no produto de origem (gera versões de PDF). A sonda "
                            "não escreve em sistema de terceiro."),
    Rota("mp.vc_fichas_preparo", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/fichas/preparo/{preparo_id}",
         "O andamento do preparo — o \"14 de 17\" da tela",
         essencial=False,
         sonda=False,
         nao_sondada_porque="O número do preparo só existe depois do POST que o abre — e "
                            "esse POST a sonda não chama."),
    Rota("mp.vc_fichas_pacote", "GET",
         "/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/fichas/pacote/view",
         "O ZIP com todas as fichas do período, em partes numeradas",
         essencial=False,
         params={"de": "{mes_passado}", "ate": "{mes_atual}"},
         sonda=False,
         nao_sondada_porque="É download: monta um ZIP de dezenas de megabytes lendo "
                            "arquivo por arquivo do armazenamento, e só existe pacote "
                            "num período que tenha ficha pronta. A tela de Relatórios "
                            "exercita sob demanda, depois do inventário."),
    Rota("mp.assistente", "POST", "/api/v1/meuacesso/assistant/chat",
         "O assistente do meuPlano — a manutenção do bot do WhatsApp", essencial=False,
         sonda=False,
         nao_sondada_porque="Abre uma conversa e consome cota do modelo lá."),
    Rota("mp.assistente_aplicar", "POST", "/api/v1/meuacesso/assistant/apply",
         "A ação proposta pelo assistente do meuPlano, confirmada pela pessoa com o Sim (WhatsApp)",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava no meuPlano (cria OS, lança dia…) — só roda com a confirmação da pessoa."),
    Rota("mp.transcrever", "POST", "/api/v1/meuacesso/assistant/transcribe",
         "A nota de voz do WhatsApp em texto (o Whisper da entrada por voz do app de campo)",
         essencial=False, sonda=False,
         nao_sondada_porque="Manda áudio ao provedor de transcrição (custa); o bot chama quando chega áudio."),
    Rota("mp.anexar_na_tarefa", "POST", "/api/v1/meuacesso/tasks/{task_id}/attachments",
         "A foto do WhatsApp anexada na tarefa (a rota do app de campo), confirmada pela pessoa com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava um anexo na tarefa: só roda com a confirmação da pessoa."),
    Rota("mp.foto_no_diario", "POST", "/api/v1/meuacesso/rdo/{rdo_id}/fotos",
         "A foto ou o vídeo do WhatsApp no diário de obra, confirmado pela pessoa com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava uma foto no diário de obra: só roda com a confirmação da pessoa."),
    Rota("mp.anexar_na_os", "POST", "/api/v1/meuacesso/service-orders/{os_id}/attachments",
         "A foto ou o vídeo do WhatsApp nos Anexos da OS, confirmado pela pessoa com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava um anexo na OS: só roda com a confirmação da pessoa."),
    Rota("mp.wiki_regras", "GET", "/api/v1/meuacesso/wiki/ensino/regras",
         "Os tipos de anexo aceitos e os tetos do wiki (o bot diz os números certos ao ensinar)", essencial=False),
    Rota("mp.wiki_ensinar", "POST", "/api/v1/meuacesso/wiki/ensinar",
         "Ensinar o bot: o procedimento mandado pelo WhatsApp vira rascunho no wiki central", essencial=False,
         sonda=False, nao_sondada_porque="Cria uma página (rascunho) no wiki: só roda quando a pessoa ensina."),
    Rota("mp.wiki_pagina", "GET", "/api/v1/meuacesso/wiki/general/{wiki_id}",
         "A página do wiki relida para a prova do ensino", essencial=False, sonda=False,
         nao_sondada_porque="Precisa do id de uma página que a pessoa ensinou."),
    Rota("mp.wiki_alterar", "PATCH", "/api/v1/meuacesso/wiki/general/{wiki_id}",
         "A correção do título ou do texto da página ensinada (nova versão)", essencial=False, sonda=False,
         nao_sondada_porque="Grava uma versão nova da página."),
    Rota("mp.wiki_classificar", "POST", "/api/v1/meuacesso/wiki/general/{wiki_id}/classificar",
         "A família, o modelo ou a usina escolhida para a página ensinada", essencial=False, sonda=False,
         nao_sondada_porque="Grava uma versão nova da página."),
    Rota("mp.wiki_validar", "POST", "/api/v1/meuacesso/wiki/general/{wiki_id}/validar",
         "O \"Está certo\" do autor: a página passa a valer e entra no índice da IA", essencial=False, sonda=False,
         nao_sondada_porque="Valida e indexa a página: só roda com o toque do autor."),
    Rota("mp.wiki_descartar", "POST", "/api/v1/meuacesso/wiki/general/{wiki_id}/descartar",
         "O \"Descartar\" do autor (a página sai do índice, fica no histórico)", essencial=False, sonda=False,
         nao_sondada_porque="Muda a situação da página: só roda com o toque do autor."),
    Rota("mp.wiki_anexar", "POST", "/api/v1/meuacesso/wiki/general/{wiki_id}/anexos",
         "O arquivo do WhatsApp (foto, vídeo, PDF, ZIP, RAR) na página ensinada, conferido pelos bytes",
         essencial=False, sonda=False, nao_sondada_porque="Grava um arquivo no wiki."),
    Rota("mp.wiki_link", "POST", "/api/v1/meuacesso/wiki/general/{wiki_id}/links",
         "O link da mensagem guardado na página ensinada (como texto, ninguém o busca)", essencial=False,
         sonda=False, nao_sondada_porque="Grava um anexo do tipo link no wiki."),
    Rota("mp.foto_do_zelador", "POST", "/api/v1/meuacesso/rocagem/zelador/fotos",
         "A foto da roçagem do zelador autônomo: lá acha ou abre a OS de roçagem dele e anexa",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava a foto e pode abrir uma OS: só roda quando o zelador manda foto."),
    Rota("mp.zelador_eu", "GET", "/api/v1/meuacesso/rocagem/zelador/eu",
         "Se a pessoa é zelador autônomo e as OS de roçagem e veneno abertas pelas fotos dela",
         essencial=False, sonda=False,
         nao_sondada_porque="Responde com o token do zelador; a conexão da empresa não é zelador."),
    Rota("mp.finalizar_do_zelador", "POST", "/api/v1/meuacesso/rocagem/zelador/finalizar",
         "O \"acabei\" do zelador autônomo: fecha a OS de roçada e/ou de veneno aberta pelas fotos dele",
         essencial=False, sonda=False,
         nao_sondada_porque="Fecha OS: só roda quando o zelador manda «acabei»."),
    Rota("mp.abrir_ficha", "POST", "/api/v1/meuacesso/tasks/{task_id}/open-session",
         "A ficha da tarefa, aberta como no app de campo, para a foto do WhatsApp ir a ela",
         essencial=False, sonda=False,
         nao_sondada_porque="Cria a ficha da tarefa se ela ainda não existe: só roda com a confirmação da pessoa."),
    Rota("mp.anexar_na_ficha", "POST", "/api/v1/maintenance/test-assets/{test_asset_id}/sessions/{session_id}/attachments",
         "A foto do WhatsApp em Fotos e anexos da ficha da tarefa, confirmada pela pessoa com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava um anexo na ficha: só roda com a confirmação da pessoa."),
    Rota("mp.conta_de_email", "GET", "/api/v1/meuacesso/emails/config",
         "A conta de e-mail que a pessoa ligou no meuPlano, por onde o bot manda o e-mail que ela pede",
         essencial=False, sonda=False,
         nao_sondada_porque="Responde da conta do dono do token: a da conexão da empresa não diz nada das pessoas."),
    Rota("mp.enviar_email", "POST", "/api/v1/meuacesso/emails/send",
         "O e-mail a pedido pelo bot, enviado pela conta da própria pessoa",
         essencial=False, sonda=False,
         nao_sondada_porque="Manda um e-mail de verdade: só roda com o Sim da pessoa."),
    Rota("mp.meu_certificado", "GET", "/api/v1/meuacesso/auth/me/certificado",
         "Se a pessoa tem certificado digital no meuPlano, antes de o bot propor assinar o PDF que ela encaminhou",
         essencial=False, sonda=False,
         nao_sondada_porque="Responde sobre o certificado DA PESSOA: só faz sentido com o token dela, não com o da sonda."),
    Rota("mp.assinar_pdf", "POST", "/api/v1/meuacesso/auth/me/certificado/assinar",
         "O PDF encaminhado pelo WhatsApp assinado com o certificado digital da pessoa, confirmado com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Assina com o certificado da pessoa: só roda com a confirmação dela."),
    Rota("mp.marcar_coordenada", "POST", "/api/v1/meuacesso/usinas/{usina_id}/coordenada",
         "A localização mandada pelo WhatsApp gravada como coordenada da usina, confirmada pela pessoa com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava a coordenada da usina: só roda com a confirmação da pessoa."),
    # o técnico em CAMPO (`assistente_campo`, 18/11/2026): o equipamento pelo nome dito, o mapa único e a foto
    Rota("mp.equipamento_pelo_nome", "GET", "/api/v1/meuacesso/usinas/{usina_id}/equipamentos/pelo-nome",
         "O equipamento pelo nome dito em campo ('câmera 1'), para guardar a foto dele pelo WhatsApp",
         essencial=False, sonda=False, params={"nome": "{nome}"},
         nao_sondada_porque="Procura o nome que a pessoa disse: só roda quando ela manda a foto do equipamento."),
    Rota("mp.usina", "GET", "/api/v1/meuacesso/usinas/{usina_id}",
         "Uma usina, com o pino e o contorno: a miniatura do mapa no Painel do portal", essencial=False),
    Rota("mp.nos_da_usina", "GET", "/api/v1/meuacesso/usinas/{usina_id}/nodes",
         "A árvore da usina: os nós que o gerente liga aos dispositivos do índice (oem-gs › Usinas › Equipamentos)",
         essencial=False),
    Rota("mp.mapa_da_usina", "GET", "/api/v1/meuacesso/usinas/{usina_id}/mapa",
         "O mapa único da usina (gestao.solar/mapa): o voo e os equipamentos marcados, cada um ligado à árvore do meuPlano",
         essencial=False, sonda=False,
         nao_sondada_porque="Lê o mapa do meuWatt pelo meuPlano com o token de quem abre: só roda quando alguém abre o mapa."),
    Rota("mp.ponto_no_mapa_previa", "GET", "/api/v1/meuacesso/usinas/{usina_id}/mapa/ponto",
         "Onde o equipamento dito em campo já está no mapa único da usina, antes de marcar a localização",
         essencial=False, sonda=False, params={"nome": "{nome}"},
         nao_sondada_porque="Lê o mapa do meuWatt com o token da pessoa: só roda quando ela manda a localização."),
    Rota("mp.marcar_no_mapa", "POST", "/api/v1/meuacesso/usinas/{usina_id}/mapa/ponto",
         "A localização mandada pelo WhatsApp gravada como a posição do equipamento no mapa único, com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava no mapa da usina: só roda com a confirmação da pessoa."),
    Rota("mp.foto_no_equipamento", "POST", "/api/v1/meuacesso/equipment/{equipment_id}/photos",
         "As fotos mandadas pelo WhatsApp guardadas na ficha do equipamento, com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava a foto no equipamento: só roda com a confirmação da pessoa."),
    # o LUGAR onde a pessoa parou e a lista de lugares não recomendados da empresa (`assistente_local`, 12/11/2026)
    Rota("mp.lugares_perto", "GET", "/api/v1/meuacesso/veiculos/lugares/perto",
         "Que lugar é a localização mandada pelo WhatsApp (posto, restaurante…) e o que a equipe já marcou ali",
         essencial=False, sonda=False, params={"lat": "{lat}", "lng": "{lng}"},
         nao_sondada_porque="Procura no Google (custa) a partir da localização da pessoa: só roda quando ela manda uma."),
    Rota("mp.marcar_lugar", "POST", "/api/v1/meuacesso/veiculos/lugares-nao-recomendados",
         "O lugar marcado como NÃO RECOMENDADO pelo WhatsApp, com o motivo, confirmado pela pessoa com o Sim",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava na lista da empresa: só roda com a confirmação da pessoa."),
    # o RELATÓRIO da OS pelo bot (`assistente_relatorio`): o salvo da aba Relatórios ou um novo com IA, em PDF
    Rota("mp.relatorios_da_os", "GET", "/api/v1/meuacesso/word/relatorios",
         "Os relatórios salvos de uma OS (a aba Relatórios de lá), para o bot perguntar qual mandar",
         essencial=False, sonda=False,
         nao_sondada_porque="Precisa do número de uma OS: o bot lê quando a pessoa pede o relatório dela."),
    Rota("mp.relatorio_pdf", "GET", "/api/v1/meuacesso/word/relatorios/{rid}/arquivo",
         "O PDF de um relatório da OS, que o bot manda como arquivo", essencial=False, sonda=False,
         nao_sondada_porque="O id do relatório só existe depois da lista da OS — e o PDF é do cliente."),
    Rota("mp.relatorio_ia", "POST", "/api/v1/meuacesso/word/relatorio-ia",
         "O relatório NOVO da OS com IA (o mesmo botão do site)", essencial=False, sonda=False,
         nao_sondada_porque="Grava o documento na OS e consome cota do modelo: só roda quando a pessoa pede."),
    Rota("mp.relatorio_ia_estado", "GET", "/api/v1/meuacesso/word/relatorio-ia/{job}",
         "O andamento do relatório novo, por polling", essencial=False, sonda=False,
         nao_sondada_porque="O job só existe depois do POST que pede o relatório."),
    # a usina SEM CADASTRO (`assistente_relatorio.relatorio_sem_cadastro`): a pasta do Drive vira serviço, OS e relatório
    Rota("mp.drive_previa", "GET", "/api/v1/meuacesso/word/drive",
         "O que a pasta do Google Drive tem (fotos, vídeos, documentos), antes do Sim do relatório da usina sem cadastro",
         essencial=False, sonda=False,
         nao_sondada_porque="Precisa do link de uma pasta: o bot lê quando a pessoa manda a pasta."),
    # Os assuntos do help-desk para onde a pessoa manda a conversa do WhatsApp que ela liberou (Meu WhatsApp e bot).
    # Lidos com o token DELA; sem eles, o seletor de help-desk abre vazio.
    Rota("mp.helpdesk_garantias", "GET", "/api/v1/meuacesso/pipelines/global/garantia/containers",
         "As garantias no seletor de help-desk do Meu WhatsApp", essencial=False),
    Rota("mp.helpdesk_pendencias", "GET", "/api/v1/meuacesso/pipelines/global/pendencia/containers",
         "As pendências no seletor de help-desk do Meu WhatsApp", essencial=False),
    Rota("mp.helpdesk_sinistros", "GET", "/api/v1/meuacesso/pipelines/global/sinistro/containers",
         "Os sinistros no seletor de help-desk do Meu WhatsApp", essencial=False),
    Rota("mp.helpdesk_obras", "GET", "/api/v1/meuacesso/pipelines/global/servico_adicional/containers",
         "As obras no seletor de help-desk do Meu WhatsApp", essencial=False),
    Rota("mp.pipeline_global", "GET", "/api/v1/meuacesso/pipelines/global/servico_adicional",
         "O funil de Serviços Adicionais, onde nasce o serviço da usina sem cadastro", essencial=False),
    Rota("mp.criar_container", "POST", "/api/v1/meuacesso/pipelines/{pipeline_id}/containers",
         "O serviço da usina sem cadastro no funil de Serviços Adicionais, confirmado com o Sim", essencial=False,
         sonda=False, nao_sondada_porque="Cria um item no funil: só roda com a confirmação da pessoa."),
    Rota("mp.criar_os", "POST", "/api/v1/meuacesso/service-orders",
         "A OS do serviço na usina sem cadastro, confirmada com o Sim", essencial=False, sonda=False,
         nao_sondada_porque="Cria uma OS: só roda com a confirmação da pessoa."),
    Rota("mp.documentos_word_da_os", "GET", "/api/v1/meuacesso/word/documentos",
         "Os rascunhos Word da OS, para o bot alterar ou mandar em PDF o mais recente", essencial=False, sonda=False,
         nao_sondada_porque="Precisa do número de uma OS: o bot lê quando a pessoa pede a alteração ou o PDF."),
    Rota("mp.alterar_relatorio", "POST", "/api/v1/meuacesso/word/documentos/{doc_id}/alterar-ia",
         "A alteração do relatório pedida pelo WhatsApp, feita pela IA de lá sobre a versão atual do Word",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava uma versão nova do documento e consome cota do modelo: só quando a pessoa pede."),
    Rota("mp.fatos_da_os", "GET", "/api/v1/meuacesso/service-orders/{os_id}/fatos",
         "As informações do relatório da OS, para o bot conferir a OS antes de registrar", essencial=False, sonda=False,
         nao_sondada_porque="Precisa do número de uma OS: o bot lê quando a pessoa manda informação para o relatório."),
    Rota("mp.fato_texto", "POST", "/api/v1/meuacesso/service-orders/{os_id}/fatos",
         "O texto mandado pelo WhatsApp nas informações do relatório da OS, confirmado com o Sim", essencial=False,
         sonda=False, nao_sondada_porque="Grava na OS: só roda com a confirmação da pessoa."),
    Rota("mp.fato_arquivo", "POST", "/api/v1/meuacesso/service-orders/{os_id}/fatos/arquivo",
         "As fotos mandadas pelo WhatsApp nas informações do relatório da OS (com o Sim), antes do relatório novo",
         essencial=False, sonda=False,
         nao_sondada_porque="Grava a imagem na OS: só roda quando a pessoa pede o relatório com imagens de apoio."),
    Rota("mp.publicar_relatorio", "POST", "/api/v1/meuacesso/word/documentos/{doc_id}/relatorio-pdf",
         "O PDF do relatório novo, feito pelo WordCraft de lá, publicado na OS", essencial=False, sonda=False,
         nao_sondada_porque="Grava o relatório na OS: só roda depois do relatório novo."),
    Rota("mp.link_publico_relatorio", "POST", "/api/v1/meuacesso/word/relatorios/{rid}/link-publico",
         "O link público (sem login) de um relatório da OS, que o bot manda para a pessoa passar ao cliente",
         essencial=False, sonda=False,
         nao_sondada_porque="Cria o link na Central de compartilhamento de lá: só quando a pessoa pede o link."),
    Rota("mp.assistente_run", "GET", "/api/v1/meuacesso/assistant/runs/{run_id}",
         "A resposta do assistente do meuPlano, por polling", essencial=False,
         sonda=False,
         nao_sondada_porque="O id do run só existe depois do POST que abre a conversa — "
                            "e esse a sonda não chama."),
    Rota("mp.cad_criar", "POST", "/api/v1/meuacesso/admin/users",
         "Cria a pessoa no meuPlano, na organização da empresa", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mp.cad_prestador", "PATCH", "/api/v1/meuacesso/owners/{organizacao_id}/users/{usuario_remoto_id}/member-role",
         "Põe a pessoa como prestador de serviço (terceiro) da organização", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mp.cad_provisionar", "POST", "/api/v1/meuacesso/auth/external/provision",
         "Liga a conta do GS à pessoa do meuPlano", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mp.cad_entrar_pelo_gs", "POST", "/api/v1/meuacesso/auth/external/gestao-solar",
         "A sessão da pessoa cadastrada, só para emitir o token dela", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mp.cad_token", "POST", "/api/v1/meuacesso/auth/tokens",
         "O token da pessoa, que vai direto para o GS sem aparecer", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mp.cad_revogar", "DELETE", "/api/v1/meuacesso/auth/tokens/{token_id}",
         "Desfaz o token que o GS recusou", essencial=False, sonda=False,
         nao_sondada_porque="Grava no produto (cadastra pessoa, liga a conta ou emite o token dela): só roda com o Sim de quem pede pelo bot."),
    Rota("mp.login", "POST", "/api/v1/meuacesso/auth/login",
         "O login com a credencial do PRÓPRIO usuário, uma vez, ao entrar",
         sonda=False,
         nao_sondada_porque="Exige uma senha, e a sonda só tem o token pessoal. Se o "
                            "login sumisse, a tela de Conexões (que autentica de "
                            "verdade) avisaria antes."),
]

CATALOGO: dict[Produto, list[Rota]] = {
    Produto.MEUWATT: MEUWATT,
    Produto.MEUPLANO: MEUPLANO,
}

#: A porta do bot do HELPER (`clients/helper_bot.py`, contrato em `docs/bot.md` do
#: mw-modbus-helper). Declarada e não sondada: toda chamada exige o token do meuWatt da PESSOA,
#: e a plataforma não tem token. A saúde dela é o selo "Helper alcançável" do Log do bot (adm)
#: e do Bot do WhatsApp (oem): `ferramentas` (só a chave do chamador) + `rede` (a VPN).
_SEM_TOKEN = "Exige o token da pessoa; a saúde é o selo 'Helper alcançável' do Log do bot."
HELPER: list[Rota] = [
    Rota("hb.ferramentas", "POST", "/api/bot/ferramentas", "O catálogo do helper e a prova de vida do selo",
         essencial=False, sonda=False, nao_sondada_porque="Vira o selo 'Helper alcançável' (adm e oem)."),
    Rota("hb.rede", "POST", "/api/bot/rede", "A idade do contato da VPN até as usinas (respondida pelo filtro)",
         essencial=False, sonda=False, nao_sondada_porque="Vira o selo 'Helper alcançável' (adm e oem)."),
    Rota("hb.chamar", "POST", "/api/bot/chamar", "Ler o equipamento ou pedir uma ação (vira proposta)",
         essencial=False, sonda=False, nao_sondada_porque=_SEM_TOKEN),
    Rota("hb.confirmar", "POST", "/api/bot/confirmar", "Executar a ação que a pessoa confirmou com a senha",
         essencial=False, sonda=False, nao_sondada_porque="Grava no equipamento — só com a senha de atuação."),
]


#: O MEUGUARDA (CFTV das usinas, `clients/meuguarda.py`). Declarado e não sondado: toda rota exige a sessão do GS de
#: UMA pessoa (o meuGuarda aplica as permissões e as usinas dela lá), e a sonda não tem pessoa. A saúde é o
#: `/api/saude` no alto da tela Rotas; o bot exercita sob demanda, como quem pergunta.
_SO_COM_PESSOA = "Exige a sessão do GS da pessoa; o bot exercita sob demanda, como quem pergunta."
MEUGUARDA: list[Rota] = [
    Rota("mg.saude", "GET", "/api/saude", "A prova de vida do meuGuarda (o alto da tela Rotas)", essencial=False,
         sonda=False, nao_sondada_porque="Lida pelo alto da tela Rotas, sem sessão."),
    Rota("mg.eu", "GET", "/api/eu", "O que a pessoa pode no meuGuarda (permissões e usinas)", essencial=False,
         sonda=False, nao_sondada_porque=_SO_COM_PESSOA),
    Rota("mg.usinas", "GET", "/api/usinas", "As usinas com câmeras: online e alarmes abertos", essencial=False,
         sonda=False, nao_sondada_porque=_SO_COM_PESSOA),
    Rota("mg.cameras", "GET", "/api/usinas/{usina_id}/cameras", "As câmeras da usina e o alarme de cada uma",
         essencial=False, sonda=False, nao_sondada_porque=_SO_COM_PESSOA),
    Rota("mg.alarmes", "GET", "/api/alarmes", "Os alarmes abertos", essencial=False, sonda=False,
         nao_sondada_porque=_SO_COM_PESSOA),
    Rota("mg.link", "POST", "/api/cameras/{camera_id}/link", "O link de 15 min que abre a câmera ao vivo",
         essencial=False, sonda=False, nao_sondada_porque="Gera um link pessoal e um registro no log do meuGuarda."),
    Rota("mg.foto", "POST", "/api/cameras/{camera_id}/foto-agora", "A foto de agora da câmera", essencial=False,
         sonda=False, nao_sondada_porque="Manda um comando ao PC da usina e fica no log do meuGuarda."),
    Rota("mg.deteccao", "POST", "/api/usinas/{usina_id}/deteccao", "Ligar ou desligar o alarme das câmeras",
         essencial=False, sonda=False, nao_sondada_porque="Escreve: só roda com o Sim de quem pede pelo bot."),
    Rota("mg.pessoas", "GET", "/api/pessoas", "O papel, as usinas e o Telegram de cada pessoa (tela Usuários)",
         essencial=False, sonda=False, nao_sondada_porque=_SO_COM_PESSOA),
    Rota("mg.encerrar", "POST", "/api/pessoas/{apelido}/encerrar-sessoes",
         "Tirar a pessoa do meuGuarda na hora, quando o gerente desliga o acesso no GS", essencial=False, sonda=False,
         nao_sondada_porque="Escreve: derruba as sessões de lá; só roda quando o gerente desliga o acesso."),
    Rota("mg.papeis", "GET", "/api/papeis", "O que cada papel pode (tela Usuários)", essencial=False, sonda=False,
         nao_sondada_porque=_SO_COM_PESSOA),
    Rota("mg.contar", "POST", "/api/alarmes/contar", "Quantos eventos a classificação em massa pega", essencial=False,
         sonda=False, nao_sondada_porque=_SO_COM_PESSOA),
    Rota("mg.classificar_lote", "POST", "/api/alarmes/classificar-lote", "Classificar os eventos em massa",
         essencial=False, sonda=False, nao_sondada_porque="Escreve: só roda com o Sim de quem pede pelo bot."),
    Rota("mg.entrada", "POST", "/api/automacao/entrada", "Entrada na usina: a foto da roçagem desliga os alarmes, o «acabei» ativa",
         essencial=False, sonda=False, nao_sondada_porque="Escreve: desliga e ativa os alarmes da usina do zelador."),
]


#: O MINHAFATURA (locação de usina com desconto na conta, `clients/minhafatura.py`): a porta do bot de lá, só leitura,
#: com a chave interna. Declarado e não sondado: a sonda roda com a conexão de uma empresa, e aqui quem responde é a
#: pessoa que pergunta (a conta do GS ou o número dela); o bot exercita sob demanda.
MINHAFATURA: list[Rota] = [
    Rota("mf.catalogo", "GET", "/api/interno/bot/catalogo", "As consultas de fatura que o bot sabe pedir",
         essencial=False, sonda=False, nao_sondada_porque="Lida pelo bot a cada 10 min, com a chave interna."),
    Rota("mf.quem", "POST", "/api/interno/bot/quem",
         "De quem é o número que o GS não conhece (cliente ou vendedor de lá) e o contato para dúvidas",
         essencial=False, sonda=False, nao_sondada_porque="Exige a pessoa (a conta do GS ou o número dela)."),
    Rota("mf.consulta", "POST", "/api/interno/bot/consulta",
         "Faturas, conta de energia, link e PIX, comissões e créditos pelo bot", essencial=False, sonda=False,
         nao_sondada_porque="Exige a pessoa e fica no log de acesso do minhaFatura."),
    Rota("mf.comprovante", "POST", "/api/interno/bot/comprovante",
         "O comprovante de pagamento que o cliente manda pelo WhatsApp (lido e conferido lá)", essencial=False, sonda=False,
         nao_sondada_porque="Exige o arquivo do cliente e grava no minhaFatura."),
    Rota("mf.resposta", "POST", "/api/interno/bot/resposta",
         "A resposta do cliente à pergunta sobre o comprovante (qual conta, o valor) e o «já paguei»", essencial=False, sonda=False,
         nao_sondada_porque="Exige a conversa do cliente e grava no minhaFatura."),
    Rota("mf.avisos", "POST", "/api/interno/bot/avisos",
         "Os avisos da semana ao gerente (comprovante recebido, conta vencida) na tela de Notificações do aplicativo",
         essencial=False, sonda=False, nao_sondada_porque="Exige a pessoa (a conta do GS dela)."),
]


@dataclass
class Resultado:
    """O que aconteceu com uma rota. `situacao` decide a cor na tela."""

    chave: str
    metodo: str
    caminho: str
    alimenta: str
    essencial: bool
    #: `ok` · `falhou` · `pulada` · `nao_sondada`
    situacao: str
    status: int | None = None
    ms: int | None = None
    detalhe: str | None = None
    #: Quantos itens vieram, quando a resposta é uma lista. `None` quando é um objeto.
    itens: int | None = None
    #: Os campos que voltaram. É por aqui que uma mudança de formato aparece antes de
    #: virar tela quebrada.
    campos: list[str] = field(default_factory=list)


def _preencher(texto: str, contexto: dict[str, Any]) -> str | None:
    """Troca `{marcador}` pelo valor descoberto. `None` = ainda falta algum."""
    saida = texto
    while "{" in saida:
        inicio = saida.index("{")
        fim = saida.index("}", inicio)
        nome = saida[inicio + 1 : fim]
        if contexto.get(nome) in (None, ""):
            return None
        saida = saida[:inicio] + str(contexto[nome]) + saida[fim + 1 :]
    return saida


def _faltando(rota: Rota, contexto: dict[str, Any]) -> list[str]:
    """Quais marcadores desta rota ainda não têm valor — a razão de ela ser pulada."""
    bruto = rota.caminho + "".join(rota.params.values())
    nomes = []
    resto = bruto
    while "{" in resto:
        inicio = resto.index("{")
        fim = resto.index("}", inicio)
        nomes.append(resto[inicio + 1 : fim])
        resto = resto[fim + 1 :]
    return [n for n in dict.fromkeys(nomes) if contexto.get(n) in (None, "")]


def _resumir(corpo: Any) -> tuple[int | None, list[str]]:
    """Quantos itens e quais campos — a forma da resposta, sem o conteúdo.

    O conteúdo não entra de propósito: a sonda é uma ferramenta de diagnóstico aberta pelo
    time, e despejar dados de geração de cliente numa tela de infraestrutura é vazamento
    gratuito. A forma basta para o que ela responde.
    """
    if isinstance(corpo, list):
        primeiro = corpo[0] if corpo else None
        campos = sorted(primeiro.keys())[:12] if isinstance(primeiro, dict) else []
        return len(corpo), campos
    if isinstance(corpo, dict):
        # Envelope paginado: o interessante é o formato do item, não o do envelope.
        for chave in ("items", "results", "data"):
            if isinstance(corpo.get(chave), list):
                return _resumir(corpo[chave])
        return None, sorted(corpo.keys())[:12]
    return None, []


def _achar_campo(no: Any, partes: list[str]) -> str:
    """`ok` · `falta` · `vazio` para um caminho dentro da resposta.

    `vazio` é a terceira resposta que evita o falso alarme: um fechamento sem arquivo
    publicado é estado normal (medido em 05/09/2026 — 2 de 7 fechamentos tinham peça), e
    pintar de vermelho a rota porque ninguém publicou PDF seria mandar investigar uma
    decisão de quem publica. Por isso a busca percorre a lista inteira até achar um item
    que resolva o resto do caminho: o primeiro item sem `files` não condena os outros.
    """
    segmento = partes[0]

    if segmento.endswith("[]"):
        nome = segmento[:-2]
        if not isinstance(no, dict) or not isinstance(no.get(nome), list):
            return "falta"
        itens = no[nome]
        if not itens:
            return "vazio"
        veredito = "vazio"
        for item in itens:
            resultado = _achar_campo(item, partes[1:])
            if resultado == "ok":
                return "ok"
            if resultado == "falta":
                veredito = "falta"
        return veredito

    if not isinstance(no, dict) or segmento not in no:
        return "falta"
    if len(partes) == 1:
        # Presença da chave, não valor: `size_bytes: null` é forma intacta, e o valor de
        # um cliente não tem por que atravessar para a tela de infraestrutura.
        return "ok"
    return _achar_campo(no[segmento], partes[1:])


def _conferir_forma(
    corpo: Any, exigidos: tuple[str, ...]
) -> tuple[list[str], list[str], list[str]]:
    """(confirmados, faltando, sem_itens) para a forma declarada da rota."""
    confirmados: list[str] = []
    faltando: list[str] = []
    sem_itens: list[str] = []
    for caminho in exigidos:
        veredito = _achar_campo(corpo, caminho.split("."))
        if veredito == "ok":
            confirmados.append(caminho)
        elif veredito == "falta":
            faltando.append(caminho)
        else:
            sem_itens.append(caminho)
    return confirmados, faltando, sem_itens


def _colher(corpo: Any, campos: dict[str, str], exige: str | None = None) -> dict[str, Any]:
    """Os valores pedidos, todos do **mesmo item** da resposta.

    Do mesmo item é o ponto: `usina_id` de um contrato e `container_id` de outro formariam
    um par que não existe, e a rota seguinte tomaria 404 por culpa da sonda, não do
    produto.
    """
    if isinstance(corpo, dict):
        # `itens` entra ao lado dos três em inglês porque a visão-cliente do meuPlano fala
        # português: sem ele, uma lista dentro de `{"itens": [...]}` fazia `_colher` tratar
        # o ENVELOPE como se fosse o item, não achar campo nenhum e pular a rota seguinte
        # em silêncio — um vermelho a menos, mas também uma rota a menos vigiada.
        for chave in ("items", "results", "data", "itens"):
            if isinstance(corpo.get(chave), list):
                return _colher(corpo[chave], campos, exige)
        item = corpo
    elif isinstance(corpo, list):
        candidatos = [i for i in corpo if isinstance(i, dict)]
        if exige:
            candidatos = [i for i in candidatos if i.get(exige) not in (None, "")]
        item = candidatos[0] if candidatos else {}
    else:
        return {}

    return {
        nome: item.get(campo)
        for nome, campo in campos.items()
        if item.get(campo) not in (None, "")
    }


async def _bater(
    cliente: httpx.AsyncClient, base_url: str, rota: Rota, contexto: dict[str, Any]
) -> tuple[Resultado, Any]:
    """Exercita uma rota. Devolve o resultado e o corpo, para quem chama poder capturar."""
    base = Resultado(
        chave=rota.chave,
        metodo=rota.metodo,
        caminho=rota.caminho,
        alimenta=rota.alimenta,
        essencial=rota.essencial,
        situacao="ok",
    )

    caminho = _preencher(rota.caminho, contexto)
    params = {k: _preencher(v, contexto) for k, v in rota.params.items()}

    if caminho is None or any(v is None for v in params.values()):
        base.situacao = "pulada"
        base.detalhe = (
            "Depende de " + ", ".join(_faltando(rota, contexto)) + ", que a rota anterior "
            "não forneceu."
        )
        return base, None

    inicio = time.perf_counter()
    try:
        resposta = await cliente.request(rota.metodo, f"{base_url}{caminho}", params=params)
    except httpx.TimeoutException:
        base.situacao = "falhou"
        base.ms = int((time.perf_counter() - inicio) * 1000)
        base.detalhe = "Não respondeu a tempo."
        return base, None
    except httpx.HTTPError as exc:
        base.situacao = "falhou"
        base.ms = int((time.perf_counter() - inicio) * 1000)
        base.detalhe = f"{type(exc).__name__}: {exc}"
        return base, None

    base.ms = int((time.perf_counter() - inicio) * 1000)
    base.status = resposta.status_code
    base.caminho = caminho

    if resposta.status_code >= 400:
        base.situacao = "falhou"
        base.detalhe = integracoes.detalhe_do_upstream(resposta) or _frase_do_status(
            resposta.status_code
        )
        return base, None

    try:
        corpo = resposta.json()
    except ValueError:
        base.detalhe = "Respondeu, mas o corpo não é JSON."
        base.situacao = "falhou"
        return base, None

    base.itens, base.campos = _resumir(corpo)
    if base.itens == 0:
        # 200 com lista vazia não é erro, mas é a causa mais comum de tela vazia sem
        # mensagem — merece aparecer escrito.
        base.detalhe = "Respondeu, mas sem nenhum item."

    if rota.campos_exigidos:
        confirmados, faltando, sem_itens = _conferir_forma(corpo, rota.campos_exigidos)
        # Os campos conferidos substituem o retrato do envelope: em `/reports/portal` o
        # `_resumir` registra `["plants", "reports"]`, que não diz nada sobre o que quebra.
        base.campos = confirmados or base.campos
        if faltando:
            base.situacao = "falhou"
            base.detalhe = (
                "Respondeu " + str(resposta.status_code) + ", mas a forma mudou: "
                + ", ".join(faltando) + " não veio."
            )
            # Corpo de forma quebrada não alimenta as rotas seguintes: um parâmetro colhido
            # daqui produziria um vermelho a mais, por culpa da sonda.
            return base, None
        if sem_itens:
            base.detalhe = (
                "A forma bateu no que veio. Não deu para conferir "
                + ", ".join(sem_itens)
                + " — não veio nenhum item nesse nível."
            )
            if rota.exige_itens:
                # NEM verde NEM vermelho: a rota respondeu, mas esta rodada não vigiou o
                # que ela existe para vigiar. Verde aqui esconderia um rename de campo
                # para sempre; vermelho mandaria investigar uma lista vazia que é normal.
                base.situacao = "parcial"
                base.detalhe += (
                    " Esta rodada NÃO conferiu a forma desta rota — o retrato dela hoje "
                    "não vale como vigilância."
                )
        else:
            base.detalhe = f"Forma conferida: {len(confirmados)} campos."

    return base, corpo


def _frase_do_status(codigo: int) -> str:
    if codigo in (401, 403):
        return "Credencial recusada nesta rota."
    if codigo == 404:
        return "Esta rota não existe neste endereço — pode ter mudado de caminho."
    if codigo == 422:
        return "Os parâmetros enviados não foram aceitos — o contrato da rota mudou."
    if codigo >= 500:
        return f"O produto respondeu {codigo} — problema do lado dele."
    return f"Respondeu {codigo}."


@dataclass
class Varredura:
    produto: str
    base_url: str | None
    ok: bool
    detalhe: str
    executada_em: datetime
    rotas: list[Resultado] = field(default_factory=list)


async def varrer(db: Session, produto: Produto, empresa_id: int) -> Varredura:
    """Passa por todo o catálogo do produto com a conexão DESTA empresa — a plataforma não
    tem token (regra do dono, 23/10/2026).

    A ordem do catálogo importa: as rotas que capturam parâmetros vêm antes das que os
    consomem. Percorrer em sequência (e não em paralelo) é deliberado — além de a captura
    exigir ordem, doze requisições simultâneas contra um produto de terceiro é um pico de
    carga que ninguém pediu.
    """
    agora = datetime.now(UTC)
    integracao = integracoes.obter(db, produto, empresa_id)

    if integracao is None or not integracao.ativa:
        return Varredura(
            produto=produto.value, base_url=None, ok=False,
            detalhe=f"Esta empresa ainda não conectou a conta dela no {NOME[produto]} "
                    "(o gerente cola o token em oem-gs → Conexões).",
            executada_em=agora,
        )

    if not integracao.token_cifrado:
        return Varredura(
            produto=produto.value, base_url=integracao.base_url, ok=False,
            detalhe="A conexão desta empresa ainda é por conta de serviço. A sonda exige um "
                    "token pessoal — o gerente reconecta por token em oem-gs → Conexões.",
            executada_em=agora,
        )

    try:
        token = decifrar(integracao.token_cifrado)
    except SegredoInvalido as exc:
        return Varredura(
            produto=produto.value, base_url=integracao.base_url, ok=False,
            detalhe=str(exc), executada_em=agora,
        )

    hoje = date.today()
    # Competências (YYYY-MM) do relatório do portal: o mês passado até o atual é o menor
    # período que sempre existe — em janeiro inclusive, quando "este ano" é um mês só.
    primeiro_do_mes = hoje.replace(day=1)
    contexto: dict[str, Any] = {
        "hoje": hoje.isoformat(),
        "semana_passada": (hoje - timedelta(days=7)).isoformat(),
        "ano": str(hoje.year),
        # As duas seções do fechamento do mês pedem a data e o mês SEPARADOS — uma em
        # `date_from=YYYY-MM-DD`, a outra em `month=9`.
        "primeiro_do_mes": primeiro_do_mes.isoformat(),
        "mes_numero": str(hoje.month),
        "mes_atual": hoje.strftime("%Y-%m"),
        "mes_passado": (primeiro_do_mes - timedelta(days=1)).strftime("%Y-%m"),
    }

    resultados: list[Resultado] = []
    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
        headers={"Authorization": f"Bearer {token}"},
    ) as cliente:
        for rota in CATALOGO[produto]:
            if not rota.sonda:
                resultados.append(
                    Resultado(
                        chave=rota.chave, metodo=rota.metodo, caminho=rota.caminho,
                        alimenta=rota.alimenta, essencial=rota.essencial,
                        situacao="nao_sondada", detalhe=rota.nao_sondada_porque,
                    )
                )
                continue

            resultado, corpo = await _bater(cliente, integracao.base_url, rota, contexto)
            if rota.captura and corpo is not None:
                contexto.update(_colher(corpo, rota.captura, rota.captura_exige))
            resultados.append(resultado)

    exercitadas = [r for r in resultados if r.situacao in ("ok", "falhou")]
    falhas_essenciais = [r for r in exercitadas if r.situacao == "falhou" and r.essencial]
    falhas_outras = [r for r in exercitadas if r.situacao == "falhou" and not r.essencial]
    ok = len([r for r in exercitadas if r.situacao == "ok"])

    if falhas_essenciais:
        detalhe = (
            f"{len(falhas_essenciais)} rota(s) essenciais não responderam. "
            f"{ok} de {len(exercitadas)} passaram."
        )
    elif falhas_outras:
        detalhe = (
            f"As rotas essenciais passaram. {len(falhas_outras)} rota(s) secundárias "
            "falharam — recurso a menos, não ponte quebrada."
        )
    else:
        detalhe = f"As {ok} rotas exercitadas responderam."

    parciais = [r for r in resultados if r.situacao == "parcial"]
    if parciais:
        # Contadas à parte de propósito: não são falha (o produto respondeu) nem passe (a
        # forma não foi conferida). Sem esta frase, a única pista de que a vigilância não
        # aconteceu ficaria escondida no detalhe de uma linha.
        detalhe += (
            f" {len(parciais)} rota(s) responderam sem itens — a forma delas não foi "
            "conferida nesta rodada."
        )

    return Varredura(
        produto=produto.value,
        base_url=integracao.base_url,
        ok=not falhas_essenciais,
        detalhe=detalhe,
        executada_em=agora,
        rotas=resultados,
    )
