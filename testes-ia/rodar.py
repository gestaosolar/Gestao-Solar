"""Testa o bot do WhatsApp contra a IA REAL: a mesma chave, o mesmo modelo e o mesmo banco da produção.

Roda DENTRO do contêiner da API, chamado por `testar.sh`, com o `bff/app` da pasta de quem chama: testa o prompt e as
ferramentas que estão NESTA pasta (o que vai subir no próximo push), sem publicar nada. Nada vai ao WhatsApp nem ao Log
do bot. Ação para no resumo (o Sim só existe no WhatsApp) e a memória dela morre com este processo.

  escolha (padrão)  só a 1ª volta: que ferramenta a IA chama e com que dados. Nada roda.
  --inteira         a resposta inteira, como chegaria à pessoa. As LEITURAS rodam de verdade, com o token dela.
  --banco           o banco.json inteiro (só a escolha); termina com erro se alguma pergunta errar.
  --colher          os casos reais do Log do bot que ainda não estão no banco, para alimentá-lo.
"""
import argparse
import asyncio
import base64
import json
import os
import re
import sys
from contextvars import ContextVar

from sqlalchemy import select

from app.clients import whatsapp
from app.core.db import SessionLocal
from app.models.conversa_whatsapp import RegistroBot
from app.models.user import User
from app.services import assistente as a, assistente_geracao as ger

AQUI = os.path.dirname(os.path.abspath(__file__))
PARALELO = 5


#: `--avaliar`: o que cada pergunta mandaria ao chat (os arquivos) e cada ferramenta que rodou, para o avaliador
_ARQUIVOS: ContextVar[list | None] = ContextVar("arquivos_do_caso", default=None)
_TRILHA: ContextVar[list | None] = ContextVar("trilha_do_caso", default=None)


async def _nada_ao_whatsapp(**kw) -> dict:
    """No lugar do envio: no `--inteira` as ferramentas rodam de verdade, e o gráfico e o documento que elas mandam
    iam ao celular da conta (17/11/2026). O que iria fica em `ctx.enviados` e sai na tela (com `--avaliar`, o arquivo
    também)."""
    if (lst := _ARQUIVOS.get()) is not None and isinstance(kw.get("arquivo"), bytes):
        lst.append({"nome": kw.get("filename") or "arquivo", "texto": kw.get("texto") or "", "dados": kw["arquivo"]})
    return {"ok": True}


def _gravar_trilha() -> None:
    original = a._executar

    async def executar(ctx, c):
        res = await original(ctx, c)
        if (lst := _TRILHA.get()) is not None:
            lst.append({"ferramenta": c["function"]["name"], "argumentos": c["function"].get("arguments"),
                        "resultado": json.dumps(res, ensure_ascii=False, default=str)[:2500]})
        return res
    a._executar = executar


def _conta(db, apelido: str) -> User:
    u = db.scalar(select(User).where(User.apelido == apelido))
    if u is None:
        sys.exit(f"Conta '{apelido}' não existe no GS.")
    return u


def _limpo(texto: str, valores=(), credencial: bool = False) -> str:
    """O que aparece no terminal: sem senha, como no Log do bot (mas o texto fica, para ver se a IA recusou)."""
    return a._sem_segredos(texto or "", valores, credencial or a._e_de_credencial(texto or ""),
                           a.publicos_do_turno(texto or ""))


async def _turno(apelido: str, frase: str, inteira: bool, sem: tuple = (), antes: tuple = ()) -> dict:
    """`antes`: a conversa até ali ([{role, content}]), para o caso em mais de uma mensagem (a localização, a pergunta
    do bot, e então o pedido)."""
    db = SessionLocal()
    _ARQUIVOS.set([])
    _TRILHA.set([])
    try:
        user = _conta(db, apelido)
        if sem:
            # a pessoa SEM uma parte do bot ("sem": ["bot_meuguarda"]): a conta sai da sessão antes, e a mudança fica
            # só neste processo — o commit que solta a conexão não a grava
            user.vinculos
            db.expunge(user)
            for parte in sem:
                setattr(user, parte, False)
        ctx = ger.Contexto(db=db, user=user, telefone=user.telefone or "", pedido=frase)
        await ger.preparar(ctx)
        if m := re.search(r"\[📷 (\d+) foto\(s\) recebida\(s\)", frase):
            # a foto ESPERANDO, como no bot (só neste processo; nada baixa antes do Sim): sem ela, o caminho é outro — o
            # atalho do meuPlano respondia no lugar da ferramenta daqui (05/11/2026)
            from app.services import assistente_fotos as fotos
            fotos._RECEBIDAS[ctx.telefone] = [{"id": f"teste-{i}", "legenda": "", "em": fotos.monotonic()}
                                              for i in range(int(m.group(1)))]
        if nomes := re.findall(r"\[📄 PDF recebido: «([^»]+)»\]", frase):
            # o PDF ESPERANDO, como no bot: sem ele, `assinar_pdf` diz que não há PDF e a IA escolhe outro caminho
            from app.services import assistente_pdf as pdf
            pdf._RECEBIDOS[ctx.telefone] = [{"id": f"teste-{i}", "nome": n, "em": pdf.monotonic()}
                                            for i, n in enumerate(nomes)]
        if "[📍" not in frase:
            # as coordenadas escritas ou o link do Google Maps viram a localização GUARDADA, como no bot (12/11/2026:
            # sem isto `lugar_da_localizacao` dizia que não havia localização)
            from app.services import assistente_local as local
            frase = ctx.pedido = await local.do_link(ctx.telefone, frase)
        if inteira:
            texto = await a.responder(ctx, [*antes, {"role": "user", "content": frase}])
            if ctx.rodape:                                  # os links do mapa, como no bot
                texto += "\n\n" + "\n\n".join(ctx.rodape)
            if ctx.proposta is not None:
                texto += "\n\n" + a.helper.bloco_da_proposta(ctx.proposta)
            return {"ferramentas": ctx.ferramentas, "enviados": ctx.enviados, "arquivos": _ARQUIVOS.get(),
                    "trilha": _TRILHA.get(), "texto": _limpo(texto, [*ctx.segredos, *ctx.digitados], ctx.credencial)}
        msgs = [{"role": "system", "content": a._sistema(ctx)}, *antes, {"role": "user", "content": frase}]
        ferramentas = [a.FERRAMENTAS[n][1] for n in a.permitidas(user)]
        db.commit()                                        # solta a conexão enquanto a IA pensa
        m = await a._llm(msgs, ferramentas)
        chamadas = [{"nome": c["function"]["name"], "dados": _limpo(c["function"].get("arguments") or "")}
                    for c in m.get("tool_calls") or []]
        return {"ferramentas": [c["nome"] for c in chamadas], "chamadas": chamadas,
                "texto": _limpo(m.get("content") or "")}
    except Exception as e:                                  # noqa: BLE001 — uma pergunta não derruba as outras
        return {"ferramentas": [], "texto": "", "erro": f"{type(e).__name__}: {str(e)[:300]}"}
    finally:
        db.close()


PRAZO_S = 240


async def _varias(casos: list[dict], inteira: bool, vezes: int) -> list[tuple[dict, dict]]:
    sem = asyncio.Semaphore(PARALELO)

    async def um(caso):
        async with sem:
            try:                    # uma chamada presa não segura o banco inteiro (18/12/2026: 3 h parado)
                return caso, await asyncio.wait_for(_turno(caso.get("como", "renan.marquezini"), caso["frase"], inteira,
                                                           tuple(caso.get("sem", ())), tuple(caso.get("antes", ()))),
                                                    PRAZO_S)
            except TimeoutError:
                return caso, {"erro": f"passou de {PRAZO_S} s sem resposta", "ferramentas": [], "texto": "",
                              "chamadas": []}
    return await asyncio.gather(*(um(c) for c in casos for _ in range(vezes)))


def _passou(caso: dict, r: dict) -> bool:
    """`espera` vazio = responder sem ferramenta; senão, a 1ª volta chama ao menos uma das esperadas
    (`ou_sem_ferramenta`: responder direto também vale)."""
    if r.get("erro"):
        return False
    if caso.get("diz") and not any(t.lower() in (r.get("texto") or "").lower() for t in caso["diz"]):
        return False                                        # `diz`: a resposta traz ao menos um destes trechos
    if not r["ferramentas"]:
        return not caso["espera"] or caso.get("ou_sem_ferramenta", False)
    return bool(set(r["ferramentas"]) & set(caso["espera"])) and _argumentos_certos(caso, r)


def _argumentos_certos(caso: dict, r: dict) -> bool:
    """`argumentos`: {ferramenta: {campo: valor}} — a chamada dessa ferramenta, SE houve, traz cada campo (texto: o
    valor contido, sem maiúsculas; false: falso ou ausente; o resto: igual). O nome da ferramenta sozinho não via o
    lugar errado (17/11/2026); para exigir a chamada, ponha só ela no `espera`."""
    for c in r.get("chamadas", []):
        esperado = (caso.get("argumentos") or {}).get(c["nome"])
        if not esperado:
            continue
        try:
            dados = json.loads(c["dados"] or "{}")
        except ValueError:
            return False
        for campo, valor in esperado.items():
            v = dados.get(campo)
            if valor is False and not v:                       # false: ausente também vale ("não use o atalho")
                continue
            if isinstance(valor, str) and not (isinstance(v, str) and valor.lower() in v.lower()):
                return False
            if not isinstance(valor, str) and v != valor:
                return False
    return True


def _colher(banco: list[dict]) -> None:
    ja = {c["origem"] for c in banco}
    db = SessionLocal()
    try:
        linhas = db.execute(select(RegistroBot, User.apelido).join(User, User.id == RegistroBot.gs_user_id)
                            .order_by(RegistroBot.id)).all()
    finally:
        db.close()
    novos = 0
    for r, apelido in linhas:
        # a mensagem respondida junto com a seguinte ("junto") não é caso: sozinha, ela perde o contexto
        if f"log #{r.id}" in ja or not r.pergunta or (r.ferramentas or "") == "confirmacao" \
                or "junto" in (r.ferramentas or "").split(","):
            continue
        novos += 1
        print(json.dumps({"origem": f"log #{r.id}", "em": f"{r.em:%d/%m %H:%M}", "como": apelido,
                          "resultado": r.resultado, "o_bot_chamou": (r.ferramentas or "").split(",") if r.ferramentas
                          else [], "frase": r.pergunta}, ensure_ascii=False))
    print(f"# {novos} caso(s) real(is) fora do banco.", file=sys.stderr)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("frases", nargs="*")
    p.add_argument("--inteira", action="store_true")
    p.add_argument("--banco", action="store_true")
    p.add_argument("--colher", action="store_true")
    p.add_argument("--como", default="renan.marquezini")
    p.add_argument("--vezes", type=int, default=1)
    p.add_argument("--avaliar", action="store_true", help="com --inteira: a trilha das ferramentas e os arquivos")
    o = p.parse_args(json.loads(base64.b64decode(sys.argv[1])) if len(sys.argv) > 1 else [])
    with open(os.path.join(AQUI, "banco.json"), encoding="utf-8") as f:
        banco = json.load(f)
    if o.colher:
        return _colher(banco)
    if o.banco:
        casos = banco
    elif o.frases:
        casos = [{"frase": fr, "como": o.como} for fr in o.frases]
    else:
        sys.exit("Passe uma ou mais frases, --banco ou --colher.")
    print(f"# modelo {a.get_settings().llm_model}", file=sys.stderr)
    whatsapp.enviar_conteudo = _nada_ao_whatsapp
    # avisar entrada/saída não pede Sim: no teste não vai ao meuGuarda (seria um acesso no Controle e a central avisada)
    from app.clients.meuguarda import MeuGuarda

    async def _entrada_de_teste(self, acao, *a, **k):
        return {"texto": f"[teste] {acao} não foi ao meuGuarda.", "execucao_id": None}
    MeuGuarda.entrada = _entrada_de_teste
    if o.avaliar:
        _gravar_trilha()
    erros = 0
    erradas = []
    for caso, r in asyncio.run(_varias(casos, o.inteira, o.vezes)):
        if "espera" in caso:
            ok = _passou(caso, r)
            erros += not ok
            if not ok:
                erradas.append(f"{caso['frase'][:60]!r} | esperado {caso['espera'] or 'sem ferramenta'}"
                               f" | chamou {r['ferramentas'] or 'nada'}")
            print(f"{'OK  ' if ok else 'ERRO'} | {caso['frase'][:70]} | esperado {caso['espera'] or 'sem ferramenta'}"
                  f" | chamou {r['ferramentas'] or 'nada'}" + ("" if ok else f" | {r.get('erro') or r['texto'][:200]}"
                  + (f" | devia dizer um de {caso['diz']}" if caso.get("diz") else "")
                  + "".join(f" | {c['nome']}: {c['dados'][:200]}" for c in r.get("chamadas", [])
                            if c["nome"] in (caso.get("argumentos") or {}))))
            continue
        print(f"--- {caso['frase']}\nchamou: {r['ferramentas'] or 'nada'}")
        for c in r.get("chamadas", []):
            print(f"  {c['nome']}: {c['dados'][:400]}")
        if r.get("enviados"):
            print(f"iria ao chat (não foi): {r['enviados']}")
        if o.avaliar:
            for t in r.get("trilha") or []:
                print("@@TRILHA " + json.dumps(t, ensure_ascii=False))
            for n, f in enumerate(r.get("arquivos") or []):
                print(f"@@ARQ {n} {f['nome']} {base64.b64encode(f['dados']).decode()}")
        if r.get("erro") or r["texto"]:
            print(r.get("erro") or r["texto"])
    if o.banco:
        total = len(casos) * o.vezes
        print(f"\n{total - erros}/{total} certas" + (f" · {erros} ERRADA(S)" if erros else ""))
        if erradas:                 # a lista junta no fim: quem só vê o fim do log (a bancada) enxerga todas
            print("ERRADAS:", *erradas, sep=chr(10) + "  ")
        sys.exit(1 if erros else 0)


if __name__ == "__main__":
    main()
