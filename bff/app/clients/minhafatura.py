"""A porta do bot no minhaFatura (locação de usina com desconto na conta, da família Gestão Solar): `api/app/bot.py`
de lá, plano em `docs/plano-bot.md` do repositório `gestaosolar/minhafatura`.

Só leitura e só com a chave interna que os dois sistemas dividem (`MINHAFATURA_CHAVE_INTERNA`, a mesma da porta daqui
que o minhaFatura chama). Sem token de pessoa: cada pedido diz QUEM pergunta — `{"gs": {...}}` (a conta do GS, com os
dados do passe de entrada) ou `{"telefone": "+55…"}` (quem não tem conta aqui) —, e o minhaFatura decide o que ela vê.
A recusa (403/404/422) volta com a frase dele em `detail`.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.core.config import get_settings

ESPERA_S = 20.0
#: "de quem é este número?" roda antes de o bot responder a um desconhecido, e o catálogo antes de cada resposta a quem
#: tem a parte: nenhum dos dois pode segurar o turno
ESPERA_QUEM_S = 6.0


def configurado() -> bool:
    s = get_settings()
    return bool(s.minhafatura_web_url and s.minhafatura_chave_interna)


async def _req(metodo: str, caminho: str, corpo: dict | None = None, espera_s: float = ESPERA_S) -> Any:
    s = get_settings()
    async with httpx.AsyncClient(timeout=espera_s) as c:
        r = await c.request(metodo, f"{s.minhafatura_web_url.rstrip('/')}{caminho}",
                            headers={"X-Chave-Interna": s.minhafatura_chave_interna}, json=corpo)
    return r.raise_for_status().json()


async def catalogo() -> list[dict[str, Any]]:
    """As consultas que o bot sabe pedir: `[{consulta, descricao, parametros: {nome: descrição}}]`."""
    return await _req("GET", "/api/interno/bot/catalogo", espera_s=ESPERA_QUEM_S)


async def quem(pessoa: dict[str, Any], espera_s: float = ESPERA_QUEM_S) -> dict[str, Any]:
    """`{conhecido: false}` ou `{conhecido: true, perfil, nome, empresa, duvidas_com: {nome, celular} | null}`."""
    return await _req("POST", "/api/interno/bot/quem", pessoa, espera_s)


async def consulta(pessoa: dict[str, Any], nome: str, args: dict[str, Any]) -> Any:
    """Uma consulta do catálogo, como ESTA pessoa. 403: o minhaFatura não a conhece ou o perfil dela não vê aquilo;
    404: consulta desconhecida; 422: argumento ruim."""
    return await _req("POST", "/api/interno/bot/consulta", {"quem": pessoa, "consulta": nome, "args": args})


#: a leitura do comprovante passa pela IA de lá (uns 5 s; teto de 75 s): o turno espera, com o "digitando…" ligado
ESPERA_COMPROVANTE_S = 90.0


async def comprovante(corpo: dict[str, Any]) -> dict[str, Any]:
    """O cliente mandou foto ou PDF: `{telefone, gs?, arquivo_b64}` → `{atende, texto, botoes?, espera?}`. `atende: false`
    = não é comprovante de fatura de lá (o bot segue o fluxo dele)."""
    return await _req("POST", "/api/interno/bot/comprovante", corpo, ESPERA_COMPROVANTE_S)


async def resposta(corpo: dict[str, Any]) -> dict[str, Any]:
    """Texto ou botão de quem pode ter uma pergunta de lá em aberto (qual conta? o valor é esse?) ou diz «já paguei»:
    `{telefone, gs?, texto?, botao?}` → o mesmo formato. Rápido: roda antes de a IA ser chamada."""
    return await _req("POST", "/api/interno/bot/resposta", corpo, ESPERA_QUEM_S)


async def avisos(pessoa: dict[str, Any]) -> list[dict[str, Any]]:
    """Os avisos da semana ao gerente (os mesmos do push de `/interno/minhafatura/avisar`), guardados lá:
    `[{id, em, titulo, texto, link, saiu, empresa}]`. Vazio para quem não é gerente lá."""
    return (await _req("POST", "/api/interno/bot/avisos", pessoa, ESPERA_QUEM_S))["avisos"]
