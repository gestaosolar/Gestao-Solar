"""BFF do Gestão Solar — a API, e só a API.

Agrega a mw-api (meuWatt) e o backend do meuPlano num contrato só, aplica a autorização do
dono da usina e hospeda o financeiro de mensalidades — que não existe em nenhum dos dois.

**Este serviço não serve tela.** O painel do gestor é uma aplicação própria, num serviço
próprio (`painel/`), e o aplicativo é nativo. Cada um no seu quadrado: a API escala pelo
volume de requisição, o painel é arquivo estático servido por um servidor estático, e um
deploy de tela não reinicia o processo que atende o aplicativo de ninguém.

O preço disso é que toda chamada do painel é origem cruzada — daí o CORS abaixo, com lista
explícita de origens (`GS_CORS_ORIGENS`).

Contrato completo em `docs/CONTRATO_API.md`.
"""

import asyncio

from sqlalchemy import select
import logging
import traceback
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.v1 import (
    app_meuwatt,
    meuwatt_webhook,
    interno_termovision,
    interno_caixa,
    interno_sistemas,
    interno_mapa_itens,
    interno_dispositivos,
    interno_fichas,
    interno_ia,
    termovision_aviso,
    unifilar_publico,
    auth,
    billing,
    carteira,
    documents,
    empresa,
    empresa_automacoes,
    empresa_central,
    empresa_dispositivos,
    empresa_fichas,
    energia,
    equipamentos,
    exportacao,
    avisos,
    home,
    manutencao,
    mcp,
    permissoes,
    notifications,
    pacotes,
    interno_meuguarda,
    interno_minhafatura,
    interno_meuplano_whats,
    interno_whatsapp,
    painel,
    painel_clientes,
    painel_contatos,
    painel_empresas,
    painel_ia,
    painel_notificacoes,
    motor_notificacoes,
    painel_usuarios,
    painel_acessos,
    painel_whatsapp,
    paradas,
    pendencias,
    plants,
    relatorio,
    relatorios_ano,
    resumo,
    sessao,
    tecnico,
    mapa,
)
from app.clients import http as http_upstream
from app.core.config import get_settings

settings = get_settings()
settings.validar_producao()

#: Quanto o ciclo espera antes da primeira ida a um upstream.
#:
#: Existe pelo `/health`: o Railway decide por ele se o deploy trocou de versão, e bater
#: nos upstreams no instante do boot o atrasa. Vinte segundos bastam para isso e são curtos
#: o suficiente para o MICRO já estar quente quando alguém abrir o aplicativo.
_FOLEGO_DO_BOOT_S = 20


async def _rodar_motor_de_tempos_em_tempos(minutos: int) -> None:
    """O agendador dos avisos, dentro do próprio processo.

    O motor tinha duas portas de disparo — a do cron (`/api/v1/interno/...`) e a do botão
    do painel — e **ninguém chamava nenhuma das duas**: nenhum aviso saía sozinho, em
    nenhuma usina. Um laço aqui resolve sem serviço novo, sem credencial e sem cron
    externo, e é seguro porque o disparo é idempotente por `gs_notificacoes_enviadas`.

    Dorme antes de ir aos upstreams: subir e bater nos dois na hora atrasaria o `/health`
    de um deploy, que é o que o Railway usa para decidir se trocou de versão. O fôlego do
    boot é CURTO (`_FOLEGO_DO_BOOT_S`), não a volta inteira — o MICRO precisa estar quente
    para a primeira abertura do aplicativo, e eram os dez minutos de espera que deixavam
    quem abria logo depois de uma publicação lendo "o portal do fabricante não respondeu".

    Nada aqui derruba a API: uma volta que estoura é registrada e a próxima acontece.
    """
    from app.api.v1 import plants
    from app.api.v1.avisos import TRAVA, disparar_avisos_de_parada
    from app.core.db import SessionLocal
    from app.services import motor

    await asyncio.sleep(_FOLEGO_DO_BOOT_S)
    conferido_em = None

    while True:
        # O MICRO é aquecido ANTES da espera, e os avisos depois. A leitura ao vivo dele
        # leva ~24 s a frio e 2–3 s em seguida: sem alguém aquecendo, a PRIMEIRA abertura
        # do aplicativo estoura o prazo da tela e lê "o portal do fabricante não
        # respondeu" (o que o dono viu em 05/10/2026). Aqui ela acontece sem ninguém
        # esperando, e dez minutos cabem na validade do guardado.
        #
        # **Antes** da espera porque a primeira volta é a do deploy: com ele no fim do
        # corpo havia dez minutos em que o valor não existia, e quem abrisse o aplicativo
        # logo depois de uma publicação lia o aviso — conferido em produção em
        # 05/10/2026, no deploy desta própria correção.
        try:
            with SessionLocal() as db:
                quantas = await plants.aquecer_micro(db)
            _log.info("micro/aquecer: %s micro usinas guardadas", quantas)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _log.exception("micro/aquecer: a volta falhou; a próxima continua agendada")

        await asyncio.sleep(minutos * 60)
        # Os dois caminhos de aviso, que são separados e têm travas próprias: o PUSH
        # (`gs_avisos_enviados`) e o WhatsApp (`gs_notificacoes_enviadas`). O push é o que
        # entrega hoje — o WhatsApp ainda espera a aprovação da Meta —, e por isso ele vem
        # primeiro: uma falha do segundo não pode calar o primeiro.
        try:
            with SessionLocal() as db:
                async with TRAVA:
                    r = await disparar_avisos_de_parada(simular=False, db=db)
            _log.info(
                "avisos/push: %s candidatos, %s enviados, %s repetidos",
                r.candidatos, r.enviados, r.repetidos,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _log.exception("avisos/push: a volta falhou; a próxima continua agendada")

        try:
            with SessionLocal() as db:
                async with TRAVA:
                    rel = await motor.disparar(db)
            _log.info(
                "motor/whatsapp: %s eventos, %s enviadas, %s avisos",
                rel.eventos, rel.enviadas, len(rel.avisos),
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _log.exception("motor: a volta falhou; a próxima continua agendada")

        # Base única do cadastro: o que mudou no meuPlano (nome, e-mail, CELULAR) chega às
        # contas ligadas daqui. Sem isto, celular trocado lá só valia para o assistente do
        # WhatsApp quando alguém abrisse a tela de Usuários no oem-gs.
        try:
            from app.models.empresa import Empresa
            from app.services import cadastro
            with SessionLocal() as db:
                for empresa_id in db.scalars(select(Empresa.id).where(Empresa.ativa)).all():
                    await cadastro.sincronizar(db, empresa_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _log.exception("cadastro/sincronizar: a volta falhou; a próxima continua agendada")

        # A conferência diária (docs/USINA_NASCE_NO_GS.md, fase 5): usina do meuWatt/meuPlano que não está no GS vai à
        # fila "A confirmar" do oem-gs. Uma vez por dia (a 1ª volta do dia, e a do deploy).
        from datetime import UTC, datetime
        hoje = datetime.now(UTC).date()
        if conferido_em != hoje:
            try:
                from app.services import conferencia
                with SessionLocal() as db:
                    r = await conferencia.conferir_todas(db)
                conferido_em = hoje
                _log.info("conferencia: %s", {e: len(n) for e, n in r.items()})
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                _log.exception("conferencia: a volta falhou; tenta na próxima")


async def _rodar_automacoes_de_minuto_em_minuto() -> None:
    """As automações (Plano Assistente GS): uma volta por minuto, com a trava de cada regra no banco
    (`services/automacoes.pegar_devidas`). Uma volta que estoura é registrada e a seguinte acontece."""
    from datetime import UTC, datetime

    from app.core.db import SessionLocal
    from app.services import automacoes

    automacoes.INICIADO_EM = datetime.now(UTC)
    await asyncio.sleep(_FOLEGO_DO_BOOT_S)
    while True:
        try:
            with SessionLocal() as db:
                await automacoes.rodar_tique(db)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _log.exception("automacoes: a volta falhou; a próxima continua agendada")
        await asyncio.sleep(automacoes.VOLTA_S)


async def _rodar_central_de_minuto_em_minuto() -> None:
    """A Central de notificações: uma volta por minuto (o Telegram, materializar, enviar), com a trava de cada gatilho
    e de cada envio no banco (`services/central/motor.py`): dois processos (o deploy) não mandam o mesmo duas vezes."""
    from datetime import UTC, datetime

    from app.core.db import SessionLocal
    from app.services.central import motor as central

    central.INICIADO_EM = datetime.now(UTC)
    await asyncio.sleep(_FOLEGO_DO_BOOT_S)
    while True:
        try:
            with SessionLocal() as db:
                await central.rodar_tique(db)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _log.exception("central: a volta falhou; a próxima continua agendada")
        await asyncio.sleep(central.VOLTA_S)


async def _rodar_ensino_wiki_de_minuto_em_minuto() -> None:
    """ENSINAR O BOT: o ensino que esperava o meuPlano voltar (deploy, 502) é levado de novo, com a prova à pessoa
    (`assistente_wiki.reenviar_pendentes`; a linha é tomada no banco, dois processos não criam a página duas vezes)."""
    from app.core.db import SessionLocal
    from app.services import assistente_wiki

    await asyncio.sleep(_FOLEGO_DO_BOOT_S)
    while True:
        try:
            with SessionLocal() as db:
                await assistente_wiki.reenviar_pendentes(db)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _log.exception("ensino do wiki: a volta falhou; a próxima continua agendada")
        await asyncio.sleep(assistente_wiki.VOLTA_S)


@asynccontextmanager
async def _ciclo_de_vida(_app: FastAPI):
    """As sessões com os upstreams vivem enquanto o processo vive (keep-alive, ver
    `clients/http.py`); no desligamento elas são devolvidas, para não ficar conexão
    pendurada. E, se `GS_MOTOR_MINUTOS` for maior que zero, o motor de avisos roda aqui (e, sem o
    `GS_AUTOMACOES_DESLIGADAS`, a volta de um minuto das automações)."""
    tarefas = []
    if settings.gs_motor_minutos > 0:
        tarefas.append(asyncio.create_task(_rodar_motor_de_tempos_em_tempos(settings.gs_motor_minutos)))
        if not settings.gs_automacoes_desligadas:
            tarefas.append(asyncio.create_task(_rodar_automacoes_de_minuto_em_minuto()))
        if not settings.gs_central_desligada:
            tarefas.append(asyncio.create_task(_rodar_central_de_minuto_em_minuto()))
        tarefas.append(asyncio.create_task(_rodar_ensino_wiki_de_minuto_em_minuto()))
    yield
    for tarefa in tarefas:
        tarefa.cancel()
    await http_upstream.fechar_sessoes()


app = FastAPI(
    title="Gestão Solar API",
    version="0.1.0",
    lifespan=_ciclo_de_vida,
    # Em produção o Swagger fica fora — mesma postura da mw-api.
    docs_url=None if settings.producao else "/docs",
    redoc_url=None,
    openapi_url=None if settings.producao else "/openapi.json",
)

# Em produção vale exatamente o que `GS_CORS_ORIGENS` disser — e `validar_producao` recusa
# subir com a lista vazia. Em desenvolvimento, além dela, qualquer porta local: o painel
# roda em 5180, o Expo web sorteia a sua, e o celular com Expo Go entra pelo IP da rede.
_origens = settings.cors_origens
_regex_local = None if settings.producao else r"http://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+):\d+"

_log = logging.getLogger("gs.erro")


async def _erro_com_cors(request: Request, chamar_proximo):
    """Todo erro não previsto vira 500 com corpo — e com os cabeçalhos de CORS.

    Sem isto, uma exceção não tratada sobe até o `ServerErrorMiddleware`, que fica ACIMA
    do CORS: a resposta sai sem `Access-Control-Allow-Origin`, o navegador a classifica
    como falha de rede e o portal exibe "Sem conexão com o servidor." — mandando o
    cliente corporativo culpar a própria internet por um defeito nosso. Foi exatamente o
    que aconteceu com o 500 do "Ficha em PDF" (nome de tarefa com travessão no
    `Content-Disposition`): o defeito era do servidor e a tela acusava a rede.

    Este middleware é registrado ANTES do CORS de propósito — no Starlette o último
    `add_middleware` é o mais externo, então o CORS envolve este e carimba a resposta.
    """
    try:
        return await chamar_proximo(request)
    except Exception:  # noqa: BLE001
        referencia = uuid.uuid4().hex[:8]
        _log.error(
            "erro nao tratado ref=%s %s %s\n%s",
            referencia,
            request.method,
            request.url.path,
            traceback.format_exc(),
        )
        return JSONResponse(
            status_code=500,
            content={
                "detail": (
                    "O servidor não conseguiu concluir esta operação. "
                    f"Tente de novo; se continuar, informe o código {referencia}."
                )
            },
        )


app.add_middleware(BaseHTTPMiddleware, dispatch=_erro_com_cors)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_origens,
    allow_origin_regex=_regex_local,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Em origem cruzada o navegador ESCONDE do JavaScript todo cabeçalho que não esteja
    # aqui — o corpo chega, os cabeçalhos não. O portal baixaria a parte 1 de 2 do pacote
    # de fichas sem ter como descobrir que existe uma parte 2, e sem o nome do arquivo. A
    # lista mora junto de quem escreve esses cabeçalhos (`api/v1/pacotes.py`); uma segunda
    # cópia aqui divergiria no dia em que um deles fosse acrescentado.
    expose_headers=pacotes.CABECALHOS_EXPOSTOS,
)

app.include_router(auth.router)
app.include_router(sessao.router)
app.include_router(painel.router)
app.include_router(painel_clientes.router)
app.include_router(painel_empresas.router)
app.include_router(painel_contatos.router)
app.include_router(painel_notificacoes.router)
app.include_router(motor_notificacoes.router)
app.include_router(painel_usuarios.router)
app.include_router(painel_whatsapp.router)
app.include_router(painel_acessos.router)
app.include_router(interno_whatsapp.router)
app.include_router(interno_meuguarda.router)
app.include_router(interno_minhafatura.router)
app.include_router(interno_meuplano_whats.router)
app.include_router(empresa.router)
app.include_router(empresa_automacoes.router)
app.include_router(empresa_central.router)
app.include_router(empresa_dispositivos.router)
app.include_router(plants.router)
app.include_router(paradas.router)
app.include_router(billing.router)
app.include_router(home.router)
app.include_router(equipamentos.router)
app.include_router(notifications.router)
app.include_router(manutencao.router)
app.include_router(pacotes.router)
app.include_router(pendencias.router)
app.include_router(permissoes.router)
app.include_router(avisos.router)
app.include_router(meuwatt_webhook.router)
app.include_router(termovision_aviso.router)
app.include_router(interno_termovision.router)
app.include_router(interno_caixa.router)
app.include_router(interno_sistemas.router)
app.include_router(interno_mapa_itens.router)
app.include_router(interno_dispositivos.router)
app.include_router(interno_fichas.router)
app.include_router(interno_ia.router)
app.include_router(painel_ia.router)
app.include_router(empresa_fichas.router)
app.include_router(empresa_fichas.router_tecnico)
app.include_router(documents.router)
app.include_router(energia.router)
app.include_router(exportacao.router)
app.include_router(resumo.router)
app.include_router(relatorio.router)
app.include_router(relatorios_ano.router)
app.include_router(carteira.router)
app.include_router(tecnico.router)
app.include_router(mapa.router)
# o conector do Claude: /mcp, /oauth/* e /.well-known/* na raiz, como o MCP pede
app.include_router(mcp.router)
app.include_router(app_meuwatt.router)
# o unifilar do helper num link só de ver (/publico/unifilar/<link>/), pedido pelo WhatsApp
app.include_router(unifilar_publico.router)


@app.get("/health", tags=["infra"])
def health() -> dict[str, str]:
    """Sonda de saúde do serviço. Responde sem tocar no banco nem nos upstreams — é sobre
    o processo estar de pé, não sobre o sistema estar inteiro. Para essa outra pergunta
    existem as telas de Conexões e Rotas."""
    return {"status": "ok", "ambiente": settings.environment}


# Os routers do app entram aqui conforme as fases avançam:
#   Fase 1  auth ✔, plants
#   Fase 2  generation
#   Fase 3  equipment
#   Fase 4  maintenance
#   Fase 5  documents
#   Fase 6  billing
#   Fase 7  assistant, notifications
