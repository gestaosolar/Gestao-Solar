"""A aba IA do app GS meuWatt (14/12/2026, o dono: "faça a rota da IA"). O celular só guarda a sessão do meuWatt (a do GS
some depois do login, `meuwatt-app/src/lib/entrar.ts`), então é ela que entra aqui: o `/auth/me` do meuWatt diz de quem
é, e o vínculo `meuwatt` do GS diz qual conta daqui é essa pessoa. Daí em diante é o bot, com o token PRÓPRIO dela
(`ger.preparar`) e SÓ as ferramentas de leitura (`LEITURA`): pelo app não se cria OS, não se comanda o helper, não se
marca nada. Ação segue no WhatsApp, com o Sim e a senha de atuação.
"""

from __future__ import annotations

import time

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import _empresa_ativa
from app.models.user import User, VinculoProduto

router = APIRouter(prefix="/api/v1/app/meuwatt", tags=["app-meuwatt"])

#: o que o bot pode usar quando a pergunta vem do app: só leitura. Ferramenta nova fica de fora até entrar aqui.
LEITURA = frozenset({
    "listar_usinas", "geracao", "comparar_usinas", "irradiacao", "projeto", "paradas", "reles", "diagnostico_usina",
    "leituras_usina", "manobras", "resumo_executivo", "gemeo", "gemeo_dia", "gemeo_regua", "problemas_conhecidos", "gemeo_config",
    "balanco_energia", "paradas_a_classificar", "procurar_consulta", "consultar",
})
AVISO_APP = ("\n\n[sistema] A pergunta veio do APP GS meuWatt, não do WhatsApp: aqui você só LÊ. Não proponha nem prometa "
             "nenhuma ação (criar OS, comandar, marcar, gravar); se a pessoa pedir uma, diga que pelo app só se consulta "
             "e que a ação se pede ao bot no WhatsApp. Responda em até 15 linhas, sem tabela larga.")
POR_HORA = 30
_feitas: dict[int, list[float]] = {}     # ponytail: em memória, por processo (a API roda um worker só)

NAO_LIGADO = ("Sua conta do meuWatt não está ligada a uma conta do Gestão Solar. Entre de novo no app pela senha do "
              "Gestão Solar.")


class Mensagem(BaseModel):
    papel: str = Field(pattern="^(pessoa|ia)$")
    texto: str = Field(max_length=4000)


class Pergunta(BaseModel):
    pergunta: str = Field(min_length=1, max_length=2000)
    #: as últimas mensagens desta conversa no celular (o app não guarda nada no servidor)
    historico: list[Mensagem] = Field(default_factory=list, max_length=8)


async def _quem(token: str) -> str:
    """O id da pessoa no meuWatt, conferido pelo próprio meuWatt."""
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(f"{get_settings().meuwatt_api_url}/auth/me", headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError:
        raise HTTPException(503, "O meuWatt não respondeu agora. Tente de novo.")
    if r.status_code in (401, 403):
        raise HTTPException(401, "Sua sessão do meuWatt venceu. Entre de novo no app.")
    if r.status_code != 200 or not r.json().get("id"):
        raise HTTPException(503, f"O meuWatt respondeu {r.status_code}. Tente de novo.")
    return str(r.json()["id"])


def conta(db: Session, mw_id: str) -> User:
    """A conta daqui desta pessoa do meuWatt (sem exigir a IA liberada)."""
    us = db.scalars(select(User).join(VinculoProduto, VinculoProduto.gs_user_id == User.id).where(
        VinculoProduto.produto == "meuwatt", VinculoProduto.usuario_remoto_id == mw_id)).all()
    if len(us) != 1:          # nenhuma ou mais de uma conta daqui com o mesmo meuWatt: não se adivinha quem é
        raise HTTPException(403, NAO_LIGADO)
    u = us[0]
    if not u.ativo:
        raise HTTPException(403, "Esta conta do Gestão Solar está desativada.")
    _empresa_ativa(db, u)
    return u


def pessoa(db: Session, mw_id: str) -> User:
    u = conta(db, mw_id)
    if "bot_meuwatt" not in u.bot_ativo:
        raise HTTPException(403, "A IA não está liberada para a sua conta. Peça ao gerente no Gestão Solar "
                                 "(Bot do WhatsApp › meuWatt).")
    return u


def _cota(uid: int, agora: float) -> None:
    recentes = [t for t in _feitas.get(uid, []) if t > agora - 3600]
    if len(recentes) >= POR_HORA:
        raise HTTPException(429, f"Passou de {POR_HORA} perguntas nesta hora. Espere um pouco.")
    _feitas[uid] = [*recentes, agora]


@router.post("/perguntar")
async def perguntar(corpo: Pergunta, authorization: str = Header(""), db: Session = Depends(get_db)):
    from app.services import assistente, assistente_geracao as ger

    if not authorization.lower().startswith("bearer ") or len(authorization) > 4096:
        raise HTTPException(401, "Entre no app de novo.")
    u = pessoa(db, await _quem(authorization[7:].strip()))
    _cota(u.id, time.time())
    inicio = time.monotonic()
    ctx = ger.Contexto(db=db, user=u, telefone=u.telefone or "", so_ler=LEITURA)
    await ger.preparar(ctx)
    ctx.pedido = corpo.pergunta
    hist = [{"role": "user" if m.papel == "pessoa" else "assistant", "content": m.texto} for m in corpo.historico]
    try:
        texto = await assistente.responder(ctx, [*hist, {"role": "user", "content": corpo.pergunta}], aviso=AVISO_APP)
    except Exception as exc:  # noqa: BLE001 — a pessoa sempre recebe uma frase
        assistente._registrar(db, u.telefone or "", u, "erro", pergunta=corpo.pergunta, ferramentas=["app"],
                              inicio=inicio, erro=repr(exc))
        raise HTTPException(503, "A IA não conseguiu responder agora. Tente de novo.")
    fonte = assistente.linha_da_fonte(ctx, texto)
    assistente._registrar(db, u.telefone or "", u, "app", pergunta=corpo.pergunta, resposta=texto,
                          ferramentas=["app", *(f.get("ferramenta", "") for f in ctx.fontes if isinstance(f, dict))],
                          inicio=inicio)
    return {"resposta": texto, "fonte": fonte or None}


async def _da_sessao(db: Session, authorization: str) -> User:
    if not authorization.lower().startswith("bearer ") or len(authorization) > 4096:
        raise HTTPException(401, "Entre no app de novo.")
    return conta(db, await _quem(authorization[7:].strip()))


class Aparelho(BaseModel):
    token: str = Field(min_length=10, max_length=255)
    plataforma: str | None = Field(default=None, max_length=16)
    versao_app: str | None = Field(default=None, max_length=32)


@router.post("/dispositivo", status_code=204)
async def dispositivo(corpo: Aparelho, authorization: str = Header(""), db: Session = Depends(get_db)) -> None:
    """Registra o celular para os avisos com a sessão do MEUWATT (26/12/2026: o registro só existia na entrada, com a
    sessão do GS, e o app atualizado sem sair e entrar nunca se registrou: o Inv 21 de Ouro Fino não chegou nele)."""
    from app.api.v1.permissoes import DispositivoIn, registrar_dispositivo

    u = await _da_sessao(db, authorization)
    registrar_dispositivo(DispositivoIn(token=corpo.token, plataforma=corpo.plataforma,
                                        versao_app=corpo.versao_app or "meuwatt"), db, u)


class Reconhecimento(BaseModel):
    aviso: str = Field(min_length=1, max_length=160)


@router.post("/reconhecer")
async def reconhecer(corpo: Reconhecimento, authorization: str = Header(""), db: Session = Depends(get_db)):
    """A pessoa reconheceu o aviso no app: para a repetição de 30 min dela (`services/insistencia.py`)."""
    from app.services import insistencia

    u = await _da_sessao(db, authorization)
    lista = await insistencia.reconhecer(db, u.id, corpo.aviso)
    if not lista:
        raise HTTPException(404, "Esse aviso não está mais repetindo.")
    return {"reconhecidos": len(lista), "titulos": [a.titulo for a in lista],
            "reconhecido_em": max(a.reconhecido_em for a in lista).isoformat()}
