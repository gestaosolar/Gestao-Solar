"""Dá acesso a uma pessoa às usinas, em TODOS os sistemas, de uma vez (o Renan, 18/12/2026: "vai ser frequente,
precisaria ter isso mapeado"). O caminho feito à mão para o Roberto (convidado de Porto Ferreira), num comando só.

Regras (a conta é 100% do GS; apelido e celular bastam, e-mail nunca é exigido):
* GS: conta de cliente da empresa da usina, na PROPRIETÁRIA da usina (quem divide a usina com o dono), as usinas
  concedidas, o celular (é por ele que o bot reconhece). Senha provisória só quando a conta nasce.
* meuWatt: conta pelo login do GS (sem e-mail: gs<id>@sem-email.gestao.solar), "dono" na O&M da usina, SÓ as usinas
  pedidas, o token próprio e a parte meuWatt do bot.
* meuPlano: conta que nasce do login do GS na organização PROPRIETÁRIA (lá ela é cliente: consulta), só as usinas
  pedidas, o token próprio e a parte meuPlano do bot.
* meuGuarda: o acesso e o papel "Dono / investidor" com as usinas pedidas.
* helper: a parte helper do bot (leitura ao vivo).
* Só leitura por padrão. `--atuacao` dá a senha de atuação (comando no equipamento pelo helper) e a atuação do meuGuarda.
Cada mudança vai ao Registro de acessos do GS (quem fez = `--por`); a do meuWatt, também ao audit_logs de lá.

Roda DENTRO do contêiner da API (a chave que assina o login do GS e o meuGuarda só existem lá):
  ssh -i /root/.ssh/kinghost_ed25519 root@177.153.20.214 'c=$(docker ps -q -f name=xdvig6kzxa8etla4noobfdx7|head -1); \
    docker exec -w /app $c python scripts/dar_acesso.py --apelido roberto.kamai --nome "Roberto Kamai" \
    --celular "+55 35 99706-0062" --usina "Porto Ferreira"'
Repetir é seguro: o que já existe fica, o que falta é feito.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.core.telefone import exibir  # noqa: E402
from app.models.empresa import Empresa, Proprietaria  # noqa: E402
from app.models.integracao import Produto  # noqa: E402
from app.models.plant import PlantLink  # noqa: E402
from app.models.user import Perfil, User  # noqa: E402
from app.services import acessos, cadastro, clientes, login_externo  # noqa: E402
from app.services import assistente_helper as helper  # noqa: E402
from app.services import assistente_meuguarda as amg  # noqa: E402
from app.services.assistente_cadastro import _clientes, _ligar_token  # noqa: E402

PAPEL_MEUWATT = "plant_owner"
PAPEL_MEUGUARDA = "Dono / investidor"


def _usinas(db, nomes: list[str]) -> list[PlantLink]:
    ativas = list(db.scalars(select(PlantLink).where(PlantLink.ativo)))
    achadas = []
    for nome in nomes:
        casa = [u for u in ativas if nome.strip().lower() in (u.nome or "").lower() or nome.strip() == str(u.id)]
        if len(casa) != 1:
            sys.exit(f"Usina «{nome}»: {'nenhuma' if not casa else 'mais de uma: ' + ', '.join(u.nome for u in casa)}.")
        achadas.append(casa[0])
    if len({u.empresa_id for u in achadas}) != 1:
        sys.exit("As usinas são de empresas diferentes: rode uma vez por empresa.")
    if len({u.proprietaria_id for u in achadas}) != 1:
        sys.exit("As usinas são de proprietárias diferentes: rode uma vez por proprietária.")
    return achadas


def _conta(db, a, usinas: list[PlantLink], por: User) -> tuple[User, str | None]:
    conta = db.scalar(select(User).where(User.apelido == a.apelido.strip().lower()))
    senha = None
    if conta is None:
        tel = cadastro.celular_livre(db, a.celular, None) if a.celular else None
        criado = clientes.criar(db, nome=a.nome or a.apelido, apelido=a.apelido, email=None, empresa=None, criado_por=por)
        conta, senha = criado.usuario, criado.senha_provisoria
        conta.empresa_id, conta.perfil, conta.telefone = usinas[0].empresa_id, Perfil.CLIENTE, tel
        conta.proprietaria_id = usinas[0].proprietaria_id
        cadastro.adotar_mensagens(db, conta)
        db.commit()
        acessos.criada(db, conta, por, "scripts/dar_acesso.py", empresa_id=conta.empresa_id)
    elif conta.perfil != Perfil.CLIENTE:
        sys.exit(f"{conta.apelido} é {conta.perfil.value}, não cliente: equipe se cadastra pelo oem-gs.")
    elif a.celular and not conta.telefone:
        conta.telefone = cadastro.celular_livre(db, a.celular, conta.id)
        db.commit()
    antes = acessos.usinas_de(db, conta)
    ids = sorted({*(x.plant_link_id for x in conta.acessos), *(u.id for u in usinas)})
    if conta.proprietaria_id is None:
        conta.proprietaria_id = usinas[0].proprietaria_id
    clientes.definir_usinas(db, conta, ids, empresa_id=conta.empresa_id)
    db.commit()
    acessos.mudou(db, conta, por, acessos.conjunto("usinas", antes, acessos.usinas_de(db, conta)),
                  "scripts/dar_acesso.py", empresa_id=conta.empresa_id)
    return conta, senha


async def _meuwatt(db, conta: User, por: User, usinas: list[PlantLink]) -> str:
    eid = db.get(Empresa, conta.empresa_id).mw_enterprise_id
    slugs = {u.mw_plant_slug for u in usinas if u.mw_plant_slug}
    if not (eid and slugs):
        return "meuWatt: as usinas não têm monitoramento (ou a empresa não está ligada ao meuWatt) — pulado"
    mw, _ = _clientes(db, por)
    if mw is None:
        return f"meuWatt: {por.apelido} não tem o token do meuWatt — pulado"
    prov = await mw.provisionar(str(conta.id), conta.email, conta.nome, vincular_existente=False)
    uid = prov["user_id"]
    func = next((f for f in await mw.funcionarios(eid) if f.get("user_id") == uid), None) \
        or await mw.por_na_empresa(eid, uid, PAPEL_MEUWATT)
    if func.get("role") != "system_admin":
        await mw.conceder_usinas(eid, func["id"], [u["id"] for u in await mw.usinas() if u.get("slug") in slugs])
    linha = f"meuWatt: conta #{uid} ({func.get('role')})"
    if not conta.tem_token(Produto.MEUWATT.value):
        sessao = await mw.entrar_pelo_gs(login_externo.assinar(conta, Produto.MEUWATT, db=db))
        acessos.registrar(db, None, acao="passe", sistema="meuwatt", user=conta, por=por, motivo="dar_acesso: token")
        try:
            linha += ", " + await _ligar_token(db, por, conta, Produto.MEUWATT, mw, sessao)
        finally:
            await mw.sair(sessao)
        db.refresh(conta)
    cadastro.liberar_bot(conta, "bot_meuwatt", True)
    return linha


async def _meuplano(db, conta: User, por: User, usinas: list[PlantLink]) -> str:
    prop = db.get(Proprietaria, conta.proprietaria_id) if conta.proprietaria_id else None
    ids = [u.mp_usina_id for u in usinas if u.mp_usina_id]
    if not (prop and prop.mp_owner_id and ids):
        return "meuPlano: a usina não tem proprietária ligada ao meuPlano — pulado"
    _, mp = _clientes(db, por)
    if mp is None:
        return f"meuPlano: {por.apelido} não tem o token do meuPlano — pulado"
    r = await mp.criar_pela_identidade(login_externo.assinar(conta, Produto.MEUPLANO, db=db), prop.mp_owner_id,
                                       {"name": conta.nome, "phone": exibir(conta.telefone) if conta.telefone else None,
                                        "username": conta.apelido})
    uid = int(r["user_id"])
    atuais = await mp.usinas_do_usuario(uid)
    await mp._req("PUT", f"/api/v1/meuacesso/admin/users/{uid}/usinas", json={"usina_ids": sorted({*atuais, *ids})})
    linha = f"meuPlano: conta #{uid} na {prop.nome}"
    if not conta.tem_token(Produto.MEUPLANO.value):
        sessao = await mp.entrar_pelo_gs(login_externo.assinar(conta, Produto.MEUPLANO, db=db))
        try:
            linha += ", " + await _ligar_token(db, por, conta, Produto.MEUPLANO, mp, sessao)
        finally:
            try:
                await mp.sair(sessao)
            except Exception:                                # noqa: BLE001 — a sessão vence sozinha
                pass
        db.refresh(conta)
    cadastro.liberar_bot(conta, "bot_meuplano", True)
    return linha


async def _meuguarda(conta: User, por: User, usinas: list[PlantLink], atuacao: bool) -> str:
    cadastro.liberar_meuguarda(conta, True)
    mg = amg.cliente(por)
    ids = [u["id"] for u in await mg.usinas() if u.get("gs_usina_id") in {x.id for x in usinas}]
    if not ids:
        return "meuGuarda: as usinas não estão no meuGuarda — só o acesso foi liberado"
    await mg._req("PUT", f"/api/pessoas/{conta.apelido}", {"papel": PAPEL_MEUGUARDA, "usinas": ids, "nome": conta.nome})
    if atuacao:
        cadastro.liberar_bot(conta, "bot_meuguarda", True)
    return f"meuGuarda: {PAPEL_MEUGUARDA}, usinas {ids}" + (", com atuação" if atuacao else "")


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--apelido", required=True)
    p.add_argument("--nome")
    p.add_argument("--celular")
    p.add_argument("--usina", action="append", required=True, help="nome ou id do GS; repita para mais de uma")
    p.add_argument("--sistemas", default="meuwatt,meuplano,meuguarda,helper")
    p.add_argument("--atuacao", action="store_true", help="senha de atuação + atuação do meuGuarda (padrão: só leitura)")
    p.add_argument("--por", default="renan.marquezini", help="quem concede (o token dele cria lá)")
    a = p.parse_args()
    sistemas = {s.strip() for s in a.sistemas.split(",") if s.strip()}

    db = SessionLocal()
    por = db.scalar(select(User).where(User.apelido == a.por))
    if por is None:
        sys.exit(f"Conta {a.por} não existe.")
    usinas = _usinas(db, a.usina)
    conta, senha = _conta(db, a, usinas, por)
    retrato = acessos.retrato(conta)
    saida = [f"GS: {conta.apelido} (conta #{conta.id}), usinas {sorted(acessos.usinas_de(db, conta))}"]
    for nome, f in (("meuwatt", _meuwatt), ("meuplano", _meuplano)):
        if nome in sistemas:
            try:
                saida.append(await f(db, conta, por, usinas))
            except Exception as e:                           # noqa: BLE001 — um sistema não derruba os outros
                saida.append(f"{nome}: FALHOU ({type(e).__name__}: {str(e)[:200]})")
    if "meuguarda" in sistemas:
        try:
            saida.append(await _meuguarda(conta, por, usinas, a.atuacao))
        except Exception as e:                               # noqa: BLE001
            saida.append(f"meuguarda: FALHOU ({type(e).__name__}: {str(e)[:200]})")
    if "helper" in sistemas:
        cadastro.liberar_bot(conta, "bot_helper", True)
        saida.append("helper: leitura pelo bot")
    pin = None
    if a.atuacao:
        while pin is None:
            try:
                pin = helper.validar_senha_atuacao("".join(secrets.choice("0123456789") for _ in range(6)))
            except ValueError:
                pass
        conta.senha_atuacao_hash = helper.hash_da_senha_atuacao(pin)
        helper.nova_senha(conta.id)
    else:
        conta.senha_atuacao_hash = None
        conta.bot_meuguarda = False
    db.commit()
    acessos.mudou(db, conta, por, acessos.diferencas(retrato, acessos.retrato(conta)), "scripts/dar_acesso.py",
                  empresa_id=conta.empresa_id)
    db.refresh(conta)
    saida.append(f"bot: {', '.join(sorted(conta.bot_ativo)) or 'nenhuma parte'}; "
                 + ("COM atuação" if a.atuacao else "só leitura"))
    print("\n".join(saida))
    if senha or pin:
        print("\nPara mandar à pessoa:" + (f"\n  login {conta.apelido} · senha provisória {senha} (troca na 1ª entrada)"
                                            if senha else "") + (f"\n  senha de atuação {pin}" if pin else ""))


if __name__ == "__main__":
    asyncio.run(main())
