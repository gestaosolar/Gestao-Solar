"""Aviso que insiste: o app GS meuWatt recebe de novo a cada 30 min até a pessoa reconhecer ou a falha acabar.

O dono, 26/12/2026 (Inv 21 de Ouro Fino desligado por comando às 13:12 do dia 25, ainda parado no dia 26): "neste app,
até eu não reconhecer a falha, quero receber push a cada 30 minutos". Vale para parada de inversor, desarme e string
parada; só os aparelhos do app GS meuWatt (`versao_app` "meuwatt …") recebem a repetição.

**Nunca enganar:** a repetição só sai com uma leitura FRESCA do meuWatt dizendo que ainda está parado. Sem leitura (o
meuWatt fora, ou a usina dormindo) não repete nem encerra: espera a próxima volta. Acaba sozinha só com a prova física
(o desarme `religado` pelo critério do mw-api, o inversor de volta ao normal, a string fora das paradas em curso).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.permissao import AvisoInsistente, Dispositivo
from app.services import push, vinculos

_log = logging.getLogger(__name__)

INTERVALO = timedelta(minutes=30)
CATEGORIA = "insistente"   # a categoria do Expo com o botão "Reconhecer" (meuwatt-app `src/lib/avisos.ts`)


def abrir(db: Session, user_id: int, chave: str, tipo: str, slug: str, ref: str, titulo: str, rota: str | None,
          desde: datetime | None = None) -> None:
    """Passa a insistir neste aviso (chamado logo depois do 1º push). Repetido = nada."""
    if db.scalar(select(AvisoInsistente.id).where(AvisoInsistente.user_id == user_id, AvisoInsistente.chave == chave)):
        return
    agora = datetime.now(UTC)
    db.add(AvisoInsistente(user_id=user_id, chave=chave[:160], tipo=tipo, slug=slug, ref=ref[:160],
                           titulo=titulo[:200], rota=rota, desde=desde or agora, ultimo_em=agora))


def ativa(tipo: str, ref: str, leitura: Any) -> bool | None:
    """A falha ainda está aí? True = sim (leitura fresca), False = acabou (prova), None = não dá para dizer. Puro."""
    if tipo == "parada":
        slot, _, desde = ref.partition("|")
        inv = next((i for i in (leitura or {}).get("inverters") or []
                    if isinstance(i, dict) and str(i.get("id")) == slot), None)
        if inv is None:
            return None
        estado = str(inv.get("status") or "").lower()
        if inv.get("down") is True or estado == "fault":
            # o mesmo inversor parado de NOVO é outra parada (outro aviso, outra insistência)
            return True if not desde or str(inv.get("down_since") or "") == desde else False
        if estado in ("bedtime", "") or inv.get("ignored"):
            return None                  # noite / sem estado: não é volta
        return False
    if tipo == "desarme":
        it = next((i for i in leitura or [] if isinstance(i, dict) and str(i.get("id")) == ref), None)
        if it is None:
            return None
        return {"desarmado": True, "religado": False}.get(it.get("situacao"))
    if tipo == "string":
        if not isinstance(leitura, dict) or "open_stops" not in leitura:
            return None
        return any(isinstance(s, dict) and str(s.get("stop_id")) == ref for s in leitura["open_stops"] or [])
    return None


def ha(desde: datetime, agora: datetime) -> str:
    desde = desde if desde.tzinfo else desde.replace(tzinfo=UTC)   # o SQLite devolve sem fuso
    m = max(0, int((agora - desde).total_seconds() // 60))
    return f"{m} min" if m < 60 else f"{m // 60} h" + (f" {m % 60:02d} min" if m % 60 else "")


def texto(av: AvisoInsistente, agora: datetime) -> tuple[str, str]:
    estado = {"desarme": "Ainda desarmado", "string": "String ainda parada"}.get(av.tipo, "Ainda parado")
    return av.titulo, f"{estado} · há {ha(av.desde, agora)} · toque para reconhecer"


def texto_do_grupo(grupo: list[AvisoInsistente], agora: datetime) -> tuple[str, str]:
    if len(grupo) == 1:
        return texto(grupo[0], agora)
    usina = grupo[0].titulo.split(" · ")[0]
    nome = {"desarme": "desarmes", "string": "strings paradas"}.get(grupo[0].tipo, "inversores parados")
    desde = min(a.desde for a in grupo)
    estado = {"desarme": "Ainda desarmados", "string": "Ainda paradas"}.get(grupo[0].tipo, "Ainda parados")
    return f"{usina}: {len(grupo)} {nome}", f"{estado} · há {ha(desde, agora)} · toque para reconhecer"


def tokens_do_app(db: Session, user_id: int) -> list[str]:
    return list(db.scalars(select(Dispositivo.token).where(
        Dispositivo.user_id == user_id, Dispositivo.versao_app.ilike("meuwatt%"))).all())


async def _ler(cliente: Any, tipo: str, slug: str) -> Any:
    if tipo == "parada":
        return await cliente.monitoramento_atual(slug)
    if tipo == "desarme":
        return await cliente.religamentos(slug, inicio=(datetime.now(UTC) - timedelta(days=7)).date().isoformat())
    return await cliente.perda_strings(slug)


async def repetir(db: Session, simular: bool = False, agora: datetime | None = None) -> int:
    """Uma volta: repete o que venceu os 30 min e ainda está parado; encerra o que acabou. Devolve quantos saíram."""
    agora = agora or datetime.now(UTC)
    abertos = db.scalars(select(AvisoInsistente).where(
        AvisoInsistente.reconhecido_em.is_(None), AvisoInsistente.encerrado_em.is_(None),
        AvisoInsistente.ultimo_em <= agora - INTERVALO)).all()   # ponytail: varre só os vencidos
    leituras: dict[tuple[int, str, str], Any] = {}
    enviados = 0
    devidos: dict[tuple[int, str, str], list[AvisoInsistente]] = {}
    for av in abertos:
        k = (av.user_id, av.tipo, av.slug)
        if k not in leituras:
            try:
                leituras[k] = await _ler(vinculos.cliente_meuwatt(db, av.user_id), av.tipo, av.slug)
            except Exception as exc:  # noqa: BLE001 (sem leitura: nem repete nem encerra)
                _log.warning("insistência: sem leitura de %s %s (%s)", av.tipo, av.slug, exc)
                leituras[k] = None
        situacao = ativa(av.tipo, av.ref, leituras[k]) if leituras[k] is not None else None
        if situacao is False:
            if not simular:
                av.encerrado_em = agora
            continue
        if situacao is None:
            continue
        devidos.setdefault((av.user_id, av.tipo, av.slug), []).append(av)
    # um toque por pessoa, usina e tipo: vinte inversores do mesmo skid são um evento (o dono, 30/09/2026)
    for (uid, tipo, _slug), grupo in devidos.items():
        tokens = tokens_do_app(db, uid)
        if not tokens:
            continue
        if simular:
            enviados += 1
            continue
        titulo, corpo = texto_do_grupo(grupo, agora)
        rota = "/mw/paradas" if len(grupo) > 1 and tipo == "parada" else grupo[0].rota
        r = await push.enviar(tokens, titulo, corpo,
                              {"tipo": "insistente", "aviso": "i:" + ",".join(str(a.id) for a in grupo), "rota": rota or ""},
                              evento_em=agora, categoria=CATEGORIA)   # o evento é a leitura de agora
        enviados += r.enviados
        for a in grupo:
            a.ultimo_em, a.vezes = agora, a.vezes + 1
        for t in r.invalidos:
            db.execute(Dispositivo.__table__.delete().where(Dispositivo.token == t))
    if not simular:
        db.commit()
    return enviados


async def reconhecer(db: Session, user_id: int, aviso: str) -> list[AvisoInsistente]:
    """A pessoa reconheceu: para a insistência dela e grava quem e quando. No desarme, reconhece também o trip no
    meuWatt (o mesmo "reconhecer" da tela do relé, com o token dela); falhar lá não desfaz o daqui."""
    q = select(AvisoInsistente).where(AvisoInsistente.user_id == user_id)
    if aviso.startswith("i:"):
        ids = [int(x) for x in aviso[2:].split(",") if x.strip().isdigit()][:200]
        q = q.where(AvisoInsistente.id.in_(ids or [0]))
    else:
        q = q.where(AvisoInsistente.chave == aviso)
    lista = list(db.scalars(q).all())
    agora = datetime.now(UTC)
    novos = [av for av in lista if av.reconhecido_em is None]
    for av in novos:
        av.reconhecido_em, av.reconhecido_por = agora, user_id
    db.commit()
    for av in novos:
        if av.tipo == "desarme" and av.ref.isdigit():
            try:
                await vinculos.cliente_meuwatt(db, user_id)._enviar(
                    "POST", f"/alerts/trip-events/{av.ref}/acknowledge", json={"note": "Reconhecido no app GS meuWatt"})
            except Exception as exc:  # noqa: BLE001
                _log.warning("insistência: o meuWatt não reconheceu o trip %s (%s)", av.ref, exc)
    return lista
