"""O disparador dos avisos por push.

É uma rota, e não um laço interno do processo, por duas razões práticas: o
Railway pode rodar mais de uma instância, e duas instâncias com laço próprio
mandariam o aviso em dobro; e uma rota é chamável na hora, o que torna possível
testar sem esperar o relógio.

**A autenticação não é de usuário.** Quem chama é um agendador, que não tem
login. A porta é um segredo em variável de ambiente (`AVISOS_TOKEN`), conferido
com comparação de tempo constante. **Sem a variável configurada a rota recusa
tudo** — falhar fechado é o único padrão aceitável para um endpoint que envia
mensagem ao celular de todo mundo.
"""

import asyncio
import hmac
import os

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.permissao import AvisoEnviado, Dispositivo
from app.services import avisos, insistencia, push, trava_de_horario

router = APIRouter(prefix="/api/v1/interno", tags=["interno · avisos"])

#: Uma volta de avisos por vez: a do motor (10 min) e a do webhook do meuWatt leriam a mesma parada antes de
#: uma gravar a trava, e o celular tocaria duas vezes.
TRAVA = asyncio.Lock()


class DisparoOut(BaseModel):
    #: Avisos que caberiam agora, antes da trava de repetição.
    candidatos: int = 0
    #: Bloqueados por já terem sido enviados. Alto é sinal de saúde, não de erro.
    repetidos: int = 0
    enviados: int = 0
    #: Aparelhos que o Expo declarou mortos e que foram apagados.
    dispositivos_removidos: int = 0
    #: Sem ninguém com permissão, ou sem aparelho registrado.
    sem_destino: int = 0
    #: Segurados pela trava de horário (`services/trava_de_horario.py`): o evento passou de 1 h, ou não tem hora.
    barrados: int = 0
    erros: list[str] = []


def _porta(x_avisos_token: str | None = Header(default=None)) -> None:
    esperado = os.environ.get("AVISOS_TOKEN") or ""
    if not esperado:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Disparo de avisos não configurado (AVISOS_TOKEN ausente).",
        )
    # `compare_digest` em vez de `==`: a comparação ingênua vaza o segredo pelo tempo
    # de resposta, um caractere por vez.
    if not hmac.compare_digest(x_avisos_token or "", esperado):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token inválido.")


@router.post("/avisos/paradas", response_model=DisparoOut, dependencies=[Depends(_porta)])
async def disparar_avisos_de_parada(
    simular: bool = False,
    db: Session = Depends(get_db),
) -> DisparoOut:
    """Avisa quem tem permissão sobre os inversores parados nas usinas dele.

    `simular=true` percorre tudo e devolve a contagem sem enviar nem gravar — é como
    conferir a régua antes de acordar alguém às três da manhã.
    """
    return await disparar(db, simular)


async def disparar(db: Session, simular: bool = False, imediatas: frozenset[str] = frozenset()) -> DisparoOut:
    saida = DisparoOut()
    await _paradas(db, simular, saida, imediatas)
    await _sem_comunicacao(db, simular, saida)
    await _trackers(db, simular, saida)
    await _strings(db, simular, saida)
    await _diagnosticos(db, simular, saida)
    await _religados(db, simular, saida)
    await _religa_tensao(db, simular, saida)
    try:   # a repetição de 30 min do app GS meuWatt; falhar aqui não cala os avisos acima
        saida.enviados += await insistencia.repetir(db, simular)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception("insistência: a volta falhou")
        db.rollback()
    return saida


async def _paradas(db: Session, simular: bool, saida: DisparoOut, imediatas: frozenset[str] = frozenset()) -> None:
    candidatos = await avisos.paradas_por_usuario(db, imediatas=imediatas)
    saida.candidatos = len(candidatos)
    if not candidatos:
        return

    # Uma consulta para todas as chaves, em vez de uma por aviso: numa usina com
    # dez inversores parados e cinco clientes, seriam cinquenta idas ao banco.
    ja_enviados = set(
        db.execute(
            select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
                AvisoEnviado.chave.in_([c.chave for c in candidatos])
            )
        ).all()
    )

    novos = [c for c in candidatos if (c.usuario.id, c.chave) not in ja_enviados]
    saida.repetidos = len(candidatos) - len(novos)
    # A trava de horário: parada que começou há mais de 1 h (ou sem a hora) não vira notícia agora.
    velhas = [c for c in novos if trava_de_horario.barrada(c.evento_em, "aviso de parada", c.usuario.apelido)]
    saida.barrados += len(velhas)
    novos = [c for c in novos if c not in velhas]
    if not novos:
        return

    # Agrupado por PESSOA e por USINA, nesta ordem, e as duas agrupam por motivos
    # diferentes:
    #
    # - por pessoa, porque os tokens dela são os mesmos para todos os avisos e
    #   consultá-los por aviso repetiria a query;
    # - por usina, porque cinco inversores do mesmo skid caem juntos: é um evento, não
    #   cinco. Em 30/09/2026 o dono recebeu VINTE toques seguidos, um por inversor de
    #   Porto Ferreira, enquanto o meuPlano mandou um só dizendo "20 inversores pararam".
    #   O ruído de vinte toques pelo mesmo problema é o que faz desligar a notificação —
    #   e aí o alarme verdadeiro da semana seguinte não chega em ninguém.
    #
    # A trava continua POR PARADA: o grupo grava uma linha de `AvisoEnviado` para cada
    # chave. Um sexto inversor que cair depois gera aviso novo, com só ele dentro.
    por_pessoa_e_usina: dict[tuple[int, int], list[avisos.AvisoDeParada]] = {}
    for c in novos:
        por_pessoa_e_usina.setdefault((c.usuario.id, c.usina.id), []).append(c)

    tokens_por_pessoa: dict[int, list[str]] = {}
    mortos: set[str] = set()
    for grupo in por_pessoa_e_usina.values():
        pessoa = grupo[0].usuario
        if pessoa.id not in tokens_por_pessoa:
            tokens_por_pessoa[pessoa.id] = avisos.tokens_do_usuario(db, pessoa)
        tokens = tokens_por_pessoa[pessoa.id]
        if not tokens:
            # Tem permissão e nunca abriu o app, ou negou o aviso no Android. Não é
            # erro — e não marcamos como enviado, para que ele receba quando registrar.
            saida.sem_destino += len(grupo)
            continue

        titulo, corpo, dados = avisos.texto_do_grupo(grupo)
        if simular:
            saida.enviados += 1
            continue

        resultado = await push.enviar(tokens, titulo, corpo, dados,
                                      evento_em=max(trava_de_horario.instante(a.evento_em) for a in grupo))
        saida.enviados += resultado.enviados
        saida.erros.extend(resultado.erros)
        mortos.update(resultado.invalidos)

        # A trava é gravada mesmo quando a entrega falhou por rede: reenviar em laço um
        # aviso que o Expo recusou transformaria uma falha em enxurrada. Se a parada
        # persistir, o `down_since` continua o mesmo — e é justamente esse o caso em que
        # não se deve avisar de novo.
        for aviso in grupo:
            db.add(AvisoEnviado(user_id=pessoa.id, chave=aviso.chave))
            if aviso.usina.mw_plant_slug and aviso.equipamento_id:   # repete a cada 30 min até reconhecer
                insistencia.abrir(db, pessoa.id, aviso.chave, "parada", aviso.usina.mw_plant_slug,
                                  f"{aviso.equipamento_id}|{aviso.chave.split(':', 2)[2]}",   # a chave: usina:slot:down_since
                                  f"{aviso.usina.nome} · {aviso.inversor}", avisos.rota_da_parada(aviso),
                                  trava_de_horario.instante(aviso.evento_em))

    if not simular:
        for token in mortos:
            db.execute(
                Dispositivo.__table__.delete().where(Dispositivo.token == token)
            )
        saida.dispositivos_removidos = len(mortos)
        db.commit()


async def _sem_comunicacao(db: Session, simular: bool, saida: DisparoOut) -> None:
    """Usina sem comunicação (`avisos.sem_comunicacao_por_usuario`): um toque por pessoa e por queda, com a mesma trava
    de repetição (`AvisoEnviado`, a chave leva o último dado da usina)."""
    candidatos = await avisos.sem_comunicacao_por_usuario(db)
    saida.candidatos += len(candidatos)
    ja = set(db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
        AvisoEnviado.chave.in_([c.chave for c in candidatos]))).all()) if candidatos else set()
    novos = [c for c in candidatos if (c.usuario.id, c.chave) not in ja]
    saida.repetidos += len(candidatos) - len(novos)
    for aviso in novos:
        if trava_de_horario.barrada(aviso.evento_em, "aviso sem comunicação", aviso.usuario.apelido):
            saida.barrados += 1
            continue
        tokens = avisos.tokens_do_usuario(db, aviso.usuario)
        if not tokens:
            saida.sem_destino += 1                       # sem aparelho: avisa quando ele registrar
            continue
        if simular:
            saida.enviados += 1
            continue
        resultado = await push.enviar(tokens, *avisos.texto_sem_comunicacao(aviso), evento_em=aviso.evento_em)
        saida.enviados += resultado.enviados
        saida.erros.extend(resultado.erros)
        db.add(AvisoEnviado(user_id=aviso.usuario.id, chave=aviso.chave))
        for token in resultado.invalidos:
            db.execute(Dispositivo.__table__.delete().where(Dispositivo.token == token))
        saida.dispositivos_removidos += len(resultado.invalidos)
    if not simular:
        db.commit()


async def _trackers(db: Session, simular: bool, saida: DisparoOut) -> None:
    """Tracker travado, não voltou e a volta (`avisos.trackers_por_usuario`): um toque por pessoa e por aviso, com a
    trava de repetição de sempre; a volta só para quem recebeu o "travou" (`depois_de`)."""
    candidatos = await avisos.trackers_por_usuario(db)
    chaves = [c.chave for c in candidatos] + [c.depois_de for c in candidatos if c.depois_de]
    ja = set(db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
        AvisoEnviado.chave.in_(chaves))).all()) if candidatos else set()
    candidatos = [c for c in candidatos if not c.depois_de or (c.usuario.id, c.depois_de) in ja]
    saida.candidatos += len(candidatos)
    novos = [c for c in candidatos if (c.usuario.id, c.chave) not in ja]
    saida.repetidos += len(candidatos) - len(novos)
    for aviso in novos:
        if trava_de_horario.barrada(aviso.evento_em, "aviso de tracker", aviso.usuario.apelido):
            saida.barrados += 1
            continue
        tokens = avisos.tokens_do_usuario(db, aviso.usuario)
        if not tokens:
            saida.sem_destino += 1
            continue
        if simular:
            saida.enviados += 1
            continue
        resultado = await push.enviar(tokens, aviso.titulo, aviso.corpo,
                                      {"tipo": avisos.SUBCATEGORIA_TRACKER, "usina_id": aviso.usina.id},
                                      evento_em=aviso.evento_em)
        saida.enviados += resultado.enviados
        saida.erros.extend(resultado.erros)
        db.add(AvisoEnviado(user_id=aviso.usuario.id, chave=aviso.chave))
        for token in resultado.invalidos:
            db.execute(Dispositivo.__table__.delete().where(Dispositivo.token == token))
        saida.dispositivos_removidos += len(resultado.invalidos)
    if not simular:
        db.commit()


async def _strings(db: Session, simular: bool, saida: DisparoOut) -> None:
    """String parada (`avisos.strings_por_usuario`): um toque por pessoa e por parada, com a trava de repetição de
    sempre (`AvisoEnviado`, a chave leva o início da parada)."""
    candidatos = await avisos.strings_por_usuario(db)
    saida.candidatos += len(candidatos)
    ja = set(db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
        AvisoEnviado.chave.in_([c.chave for c in candidatos]))).all()) if candidatos else set()
    novos = [c for c in candidatos if (c.usuario.id, c.chave) not in ja]
    saida.repetidos += len(candidatos) - len(novos)
    for aviso in novos:
        if trava_de_horario.barrada(aviso.evento_em, "aviso de string parada", aviso.usuario.apelido):
            saida.barrados += 1
            continue
        tokens = avisos.tokens_do_usuario(db, aviso.usuario)
        if not tokens:
            saida.sem_destino += 1
            continue
        if simular:
            saida.enviados += 1
            continue
        resultado = await push.enviar(tokens, aviso.titulo, aviso.corpo, aviso.dados, evento_em=aviso.evento_em)
        saida.enviados += resultado.enviados
        saida.erros.extend(resultado.erros)
        db.add(AvisoEnviado(user_id=aviso.usuario.id, chave=aviso.chave))
        insistencia.abrir(db, aviso.usuario.id, aviso.chave, "string", aviso.usina.mw_plant_slug,
                          aviso.chave.rsplit(":string:", 1)[-1], aviso.titulo, aviso.dados.get("rota"),
                          trava_de_horario.instante(aviso.evento_em))
        for token in resultado.invalidos:
            db.execute(Dispositivo.__table__.delete().where(Dispositivo.token == token))
        saida.dispositivos_removidos += len(resultado.invalidos)
    if not simular:
        db.commit()


async def _diagnosticos(db: Session, simular: bool, saida: DisparoOut) -> None:
    """A causa do que parou (`avisos.diagnosticos_por_usuario`): o push e, para quem falou com o bot nas últimas 24 h
    (a janela em que a Meta aceita texto livre), a mensagem inteira no WhatsApp. Fora da janela o WhatsApp pede um
    template aprovado na Meta, que ainda não existe: vai só o push. Sem nenhum dos dois, a trava não é gravada (a pessoa
    recebe quando registrar o aparelho ou abrir a janela, enquanto o achado for de hoje)."""
    from datetime import UTC, datetime

    from app.clients import whatsapp
    from app.models.notificacao import NotificacaoEnviada

    candidatos = await avisos.diagnosticos_por_usuario(db)
    saida.candidatos += len(candidatos)
    marcados: set[tuple[int, str]] = set()
    for c in candidatos:
        a, pessoa = c.achado, c.usuario
        # A trava de horário (o dono, 02/12/2026 18:56: três "skid DESARMADO agora" com os trips das 09:29–09:54):
        # o achado diz a hora do EVENTO (o trip, o começo da parada, a última leitura do relé mudo); mais de 1 h, não sai.
        if trava_de_horario.barrada(a.evento_em, f"diagnóstico {a.usina} · {', '.join(a.skids)}", pessoa.apelido):
            saida.barrados += 1
            continue
        tokens = avisos.tokens_do_usuario(db, pessoa)
        zap = avisos.na_janela_do_whatsapp(db, pessoa)
        if not tokens and not zap:
            saida.sem_destino += 1
            continue
        if simular:
            saida.enviados += 1
            continue
        if tokens:
            titulo, corpo = a.push()
            dados = {"tipo": "diagnostico", "usina_id": c.usina.id}
            if a.titulo == avisos.DESARMADO:
                slug = c.usina.mw_plant_slug
                dados = {"tipo": "desarme", "usina_id": c.usina.id, "slug": slug, "desarme_id": c.desarme_id,
                         "rota": f"/hp?aba=religar&slug={slug}"}
                # a trava da volta: quem recebeu este push recebe o "religado" (uma vez por desarme)
                if c.desarme_id is not None and (pessoa.id, f"desarme:{slug}:{c.desarme_id}") not in marcados:
                    marcados.add((pessoa.id, f"desarme:{slug}:{c.desarme_id}"))
                if c.desarme_id is not None:   # repete a cada 30 min até reconhecer ou religar
                    dados["aviso"] = f"desarme:{slug}:{c.desarme_id}"
                    insistencia.abrir(db, pessoa.id, dados["aviso"], "desarme", slug, str(c.desarme_id),
                                      titulo, f"/religamento?slug={slug}&id={c.desarme_id}",
                                      trava_de_horario.instante(a.evento_em))
            resultado = await push.enviar(tokens, titulo, corpo, dados, evento_em=a.evento_em)
            saida.enviados += resultado.enviados
            saida.erros.extend(resultado.erros)
            for token in resultado.invalidos:
                db.execute(Dispositivo.__table__.delete().where(Dispositivo.token == token))
            saida.dispositivos_removidos += len(resultado.invalidos)
        if zap:
            try:
                r = await whatsapp.enviar_conteudo(telefone=pessoa.telefone, tipo="text", texto=a.texto(),
                                                   origem="diagnostico", evento_em=a.evento_em)
                erro = None if r.get("ok") else str(r.get("erro") or r.get("error") or r)[:500]
            except whatsapp.GatewayIndisponivel as exc:
                erro = str(exc)[:500]
            # O fluxo de classificar paradas confere esta tabela: um "ok" depois deste aviso não é resposta de lá.
            db.add(NotificacaoEnviada(user_id=pessoa.id, tipo="diagnostico", chave=a.chave[:160],
                                      plant_link_id=c.usina.id, canal="whatsapp", destino=pessoa.telefone,
                                      status="falhou" if erro else "enviada", status_em=datetime.now(UTC), erro=erro))
            saida.enviados += erro is None
        db.add(AvisoEnviado(user_id=pessoa.id, chave=a.chave))
    if marcados:
        ja = set(db.execute(select(AvisoEnviado.user_id, AvisoEnviado.chave).where(
            AvisoEnviado.chave.in_([k for _, k in marcados]))).all())
        for uid, k in marcados - ja:
            db.add(AvisoEnviado(user_id=uid, chave=k))
    if not simular:
        db.commit()


async def _religados(db: Session, simular: bool, saida: DisparoOut) -> None:
    """A volta do desarme (`avisos.religados_por_usuario`): um toque por pessoa e por desarme, só com o meuWatt
    dizendo "religado"."""
    candidatos = await avisos.religados_por_usuario(db)
    saida.candidatos += len(candidatos)
    for c in candidatos:
        if trava_de_horario.barrada(c.item["religado_em"], f"religado {c.usina.nome}", c.usuario.apelido):
            saida.barrados += 1
            if not simular:                       # notícia velha não volta a cada rodada
                db.add(AvisoEnviado(user_id=c.usuario.id, chave=c.chave))
            continue
        tokens = avisos.tokens_do_usuario(db, c.usuario)
        if not tokens:
            saida.sem_destino += 1
            continue
        if simular:
            saida.enviados += 1
            continue
        resultado = await push.enviar(tokens, *c.texto(), c.dados(), evento_em=c.item["religado_em"])
        saida.enviados += resultado.enviados
        saida.erros.extend(resultado.erros)
        db.add(AvisoEnviado(user_id=c.usuario.id, chave=c.chave))
        for token in resultado.invalidos:
            db.execute(Dispositivo.__table__.delete().where(Dispositivo.token == token))
        saida.dispositivos_removidos += len(resultado.invalidos)
    if not simular:
        db.commit()


async def _religa_tensao(db: Session, simular: bool, saida: DisparoOut) -> None:
    """Cada passo da regra «Religar quando a tensão voltar» do helper (`avisos.religa_tensao_por_usuario`): um toque
    por pessoa e por linha da ocorrência, a quem tem "Usina parada" e vê a usina."""
    try:
        candidatos = await avisos.religa_tensao_por_usuario(db)
    except Exception:  # noqa: BLE001 (helper fora não cala os outros avisos)
        import logging
        logging.getLogger(__name__).exception("religa_tensao: a volta falhou")
        return
    saida.candidatos += len(candidatos)
    for c in candidatos:
        if trava_de_horario.barrada(c.em, f"religa_tensao {c.usina.nome}", c.usuario.apelido):
            saida.barrados += 1
            if not simular:
                db.add(AvisoEnviado(user_id=c.usuario.id, chave=c.chave))
            continue
        tokens = avisos.tokens_do_usuario(db, c.usuario)
        if not tokens:
            saida.sem_destino += 1
            continue
        if simular:
            saida.enviados += 1
            continue
        resultado = await push.enviar(tokens, *c.texto(), c.dados(), evento_em=c.em)
        saida.enviados += resultado.enviados
        saida.erros.extend(resultado.erros)
        db.add(AvisoEnviado(user_id=c.usuario.id, chave=c.chave))
        for token in resultado.invalidos:
            db.execute(Dispositivo.__table__.delete().where(Dispositivo.token == token))
        saida.dispositivos_removidos += len(resultado.invalidos)
    if not simular:
        db.commit()
