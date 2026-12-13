"""Empresas de O&M — a tela da PLATAFORMA que cria e desliga inquilino.

Fica em `/api/painel/*` porque é da plataforma: quem abre isto vê a lista inteira de
empresas, e nenhuma delas deve saber que as outras existem. A área é `empresas`, do grupo
Sistema, pelo mesmo motivo de `conexoes`: criar inquilino é decisão de quem administra.

**Desligar, não apagar.** `ativa=false` tira a empresa de operação — o gerente dela para
de entrar na requisição seguinte — e preserva usina, cliente e histórico. Apagar levaria
junto o que alguém ainda precisa auditar, e a chave estrangeira é `RESTRICT` justamente
para o banco recusar a tentativa em vez de arrastar o resto.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import administrador_atual, exige_area, gerar_hash_senha
from app.core.telefone import exibir as exibir_telefone
from app.models.empresa import Empresa, MembroDaEmpresa
from app.models.integracao import Integracao, Produto
from app.models.plant import PlantLink
from app.models.user import BOT_TOKEN, Perfil, User, UserPlantAccess, VinculoProduto
from app.services import empresas as svc
from app.services import pessoas

router = APIRouter(prefix="/api/painel", tags=["painel · empresas"])

EXIGE_EMPRESAS = exige_area("empresas")


class EmpresaOut(BaseModel):
    id: int
    nome: str
    documento: str | None = None
    ativa: bool
    #: Quem é da empresa (de origem ou também dela), por papel — a lista responde "quem
    #: está aqui dentro?" sem abrir a empresa.
    usuarios: int = 0
    gerentes: int = 0
    tecnicos: int = 0
    donos: int = 0
    usinas: int = 0
    #: Para qual empresa de cada produto esta linha aponta. Sem nenhum dos dois ela é
    #: fantasma: aparece na lista e todas as telas dela vêm vazias.
    mw_enterprise_id: int | None = None
    mp_tenant_id: int | None = None
    #: O estado da conta DA EMPRESA em cada produto (`ok` · `falhou` · `nunca`), ou nulo se
    #: o gerente ainda não conectou. Só o estado: o token é dela, e o adm não tem token.
    conexao_meuwatt: str | None = None
    conexao_meuplano: str | None = None


def _saida(db: Session, e: Empresa) -> EmpresaOut:
    por_papel = dict(
        db.execute(
            select(User.perfil, func.count())
            .where(svc.contas_da_empresa(e.id), User.perfil.not_in(pessoas.DA_PLATAFORMA))
            .group_by(User.perfil)
        ).all()
    )
    conexoes = {
        i.produto: (i.estado.value if i.token_cifrado or i.senha_cifrada else None)
        for i in db.scalars(select(Integracao).where(Integracao.empresa_id == e.id)).all()
    }
    return EmpresaOut(
        id=e.id,
        nome=e.nome,
        documento=e.documento,
        ativa=e.ativa,
        mw_enterprise_id=e.mw_enterprise_id,
        mp_tenant_id=e.mp_tenant_id,
        conexao_meuwatt=conexoes.get(Produto.MEUWATT),
        conexao_meuplano=conexoes.get(Produto.MEUPLANO),
        usuarios=sum(por_papel.values()),
        gerentes=por_papel.get(Perfil.GESTOR_EMPRESA, 0),
        tecnicos=por_papel.get(Perfil.TECNICO, 0),
        donos=por_papel.get(Perfil.CLIENTE, 0),
        usinas=db.scalar(
            select(func.count()).select_from(PlantLink).where(PlantLink.empresa_id == e.id)
        )
        or 0,
    )


@router.get("/empresas", response_model=list[EmpresaOut])
def listar(
    db: Session = Depends(get_db), _gestor: User = Depends(EXIGE_EMPRESAS)
) -> list[EmpresaOut]:
    empresas = db.scalars(select(Empresa).order_by(Empresa.nome)).all()
    return [_saida(db, e) for e in empresas]


@router.get("/empresas/{empresa_id}", response_model=EmpresaOut)
def detalhe(
    empresa_id: int, db: Session = Depends(get_db), _gestor: User = Depends(EXIGE_EMPRESAS)
) -> EmpresaOut:
    return _saida(db, svc.por_id(db, empresa_id))


class EmpresaIn(BaseModel):
    nome: str
    documento: str | None = None


@router.post("/empresas", response_model=EmpresaOut, status_code=201)
def criar(
    body: EmpresaIn, db: Session = Depends(get_db), _gestor: User = Depends(EXIGE_EMPRESAS)
) -> EmpresaOut:
    empresa = svc.criar(db, body.nome, body.documento)
    db.commit()
    return _saida(db, empresa)


class EmpresaPatch(BaseModel):
    nome: str | None = None
    documento: str | None = None
    ativa: bool | None = None


@router.patch("/empresas/{empresa_id}", response_model=EmpresaOut)
def editar(
    empresa_id: int,
    body: EmpresaPatch,
    db: Session = Depends(get_db),
    _gestor: User = Depends(EXIGE_EMPRESAS),
) -> EmpresaOut:
    empresa = svc.por_id(db, empresa_id)
    if body.nome is not None:
        empresa.nome = body.nome.strip() or empresa.nome
    if body.documento is not None:
        empresa.documento = body.documento.strip() or None
    mudou_ativa = body.ativa is not None and body.ativa != empresa.ativa
    if body.ativa is not None:
        empresa.ativa = body.ativa
    db.commit()
    if mudou_ativa:                                        # corta (ou devolve) a entrada de todos da empresa: vai
        from app.services import acessos                    # para o registro de cada um
        for conta in db.scalars(select(User).where(svc.contas_da_empresa(empresa.id))):
            acessos.mudou(db, conta, _gestor, [f"empresa {empresa.nome} {'reativada' if empresa.ativa else 'desativada'}"],
                          "adm-gs, empresas", empresa_id=empresa.id)
    return _saida(db, empresa)


class UsuarioDaEmpresaOut(BaseModel):
    """Uma conta, como a plataforma a vê: papel, empresas, celular, o bot e se a pessoa tem
    o token dela — nunca o token."""

    id: int
    nome: str
    apelido: str
    perfil: str
    ativo: bool
    email: str | None = None
    ultimo_login: datetime | None = None
    #: `(17) 9 9737-7626`
    telefone: str | None = None
    #: Usinas concedidas a esta pessoa (as desta empresa, quando a lista é de uma empresa).
    usinas: int = 0
    #: O que o gerente liberou no assistente (`bot_meuwatt`, `bot_meuplano`, `bot_helper`, `bot_meuguarda`,
    #: `bot_minhafatura`)
    #: e o que responde de fato — liberado E com o token PRÓPRIO da pessoa.
    bot: list[str] = []
    bot_ativo: list[str] = []
    #: Em quais produtos a pessoa tem o token DELA (`meuwatt`, `meuplano`). Só o fato — e de
    #: quem o produto disse que ele é (`tokens_de`), nunca o valor nem o prefixo.
    tokens: list[str] = []
    tokens_de: dict[str, str] = {}
    #: A empresa que cuida da conta, quando não é a desta lista (usuário em mais de uma).
    cuidada_por: str | None = None
    #: As OUTRAS empresas desta conta.
    outras_empresas: list[str] = []
    #: Se esta conta está no MEU grupo de papéis — é a que aparece em "Trocar papel".
    minha: bool = False
    #: a verificação em duas etapas (R12): `ativa`, `a_cadastrar` (no próximo login) ou `nao_exigida`
    duas_etapas: str = "nao_exigida"
    #: Edita a Central de notificações DESTA empresa (`central.editar`; só com `empresa_id` na listagem).
    central_editar: bool = False


def resumo_das_contas(
    db: Session, contas: list[User], gestor: User, empresa_id: int | None = None,
    nomes: dict[int, str] | None = None, membro: dict[int, list[int]] | None = None,
) -> list[UsuarioDaEmpresaOut]:
    """A linha de cada conta, montada num lugar só para a lista da empresa e a lista de
    todos os usuários não divergirem. Com `empresa_id`, as usinas contadas são as dela.
    `nomes` e `membro` já lidos por quem chama poupam duas idas ao banco (~200 ms cada)."""
    if not contas:
        return []
    ids = [c.id for c in contas]
    from app.services.central import permissoes as central_permissoes
    editam = central_permissoes.quem_tem(db, empresa_id) if empresa_id is not None else set()
    if nomes is None:
        nomes = {e.id: e.nome for e in db.scalars(select(Empresa)).all()}
    if membro is None:
        membro = {}
        for uid, eid in db.execute(
            select(MembroDaEmpresa.user_id, MembroDaEmpresa.empresa_id)
            .where(MembroDaEmpresa.user_id.in_(ids))
            .order_by(MembroDaEmpresa.id)
        ).all():
            membro.setdefault(uid, []).append(eid)
    consulta = (
        select(UserPlantAccess.user_id, func.count())
        .join(PlantLink, PlantLink.id == UserPlantAccess.plant_link_id)
        .where(UserPlantAccess.user_id.in_(ids))
        .group_by(UserPlantAccess.user_id)
    )
    if empresa_id is not None:
        consulta = consulta.where(
            (PlantLink.empresa_id == empresa_id) | PlantLink.empresa_id.is_(None)
        )
    usinas = dict(db.execute(consulta).all())
    tokens: dict[int, list[str]] = {}
    tokens_de: dict[int, dict[str, str]] = {}
    for v in db.scalars(select(VinculoProduto).where(VinculoProduto.gs_user_id.in_(ids))).all():
        if v.token_cifrado:
            tokens.setdefault(v.gs_user_id, []).append(str(v.produto))
            tokens_de.setdefault(v.gs_user_id, {})[str(v.produto)] = (
                v.usuario_remoto_nome or v.usuario_remoto_email or f"id {v.usuario_remoto_id}"
            )

    from app.services import duas_etapas
    saida = []
    for c in contas:
        todas = ([c.empresa_id] if c.empresa_id else []) + membro.get(c.id, [])
        saida.append(
            UsuarioDaEmpresaOut(
                id=c.id,
                nome=c.nome,
                apelido=c.apelido,
                perfil=c.perfil.value,
                ativo=c.ativo,
                email=c.email,
                ultimo_login=c.ultimo_login,
                telefone=exibir_telefone(c.telefone),
                usinas=usinas.get(c.id, 0),
                bot=[campo for campo in BOT_TOKEN if getattr(c, campo)],
                # O mesmo que `User.bot_ativo`, com os tokens já lidos acima (uma ida ao
                # banco para todas as contas, e não uma por conta).
                bot_ativo=sorted(
                    campo for campo, produto in BOT_TOKEN.items()
                    if getattr(c, campo) and (produto is None or produto in tokens.get(c.id, []))
                ) if c.telefone else [],
                tokens=sorted(tokens.get(c.id, [])),
                tokens_de=tokens_de.get(c.id, {}),
                cuidada_por=(
                    nomes.get(c.empresa_id)
                    if empresa_id is not None and c.empresa_id != empresa_id
                    else None
                ),
                outras_empresas=[nomes[e] for e in todas if e != empresa_id and e in nomes],
                minha=gestor.pessoa_id is not None and c.pessoa_id == gestor.pessoa_id,
                duas_etapas=duas_etapas.situacao(c),
                central_editar=c.id in editam,
            )
        )
    return saida


@router.get("/empresas/{empresa_id}/usuarios", response_model=list[UsuarioDaEmpresaOut])
def usuarios_da_empresa(
    empresa_id: int, db: Session = Depends(get_db), gestor: User = Depends(EXIGE_EMPRESAS)
) -> list[UsuarioDaEmpresaOut]:
    """Quem é desta empresa — gerentes, técnicos e donos de usina, inclusive quem é dela E
    de outra (usuário em mais de uma empresa).

    A plataforma gere o gerente AQUI, e não em Usuários do sistema: aquela tela é do staff
    da plataforma, e misturar as duas coisas já deixava um clique errado promover o gerente
    de um inquilino a administrador do sistema inteiro.
    """
    svc.por_id(db, empresa_id)
    contas = list(
        db.scalars(
            select(User)
            .where(svc.contas_da_empresa(empresa_id), User.perfil.not_in(pessoas.DA_PLATAFORMA))
            .order_by(User.nome)
        ).all()
    )
    return resumo_das_contas(db, contas, gestor, empresa_id)


class UsuarioPatch(BaseModel):
    ativo: bool | None = None
    #: Define uma senha nova. Some da resposta: quem a define é quem a entrega.
    senha: str | None = None
    #: O papel DENTRO da empresa: dono de usina, gerente ou técnico.
    perfil: Perfil | None = None


#: Os papéis que existem dentro de uma empresa. Os da plataforma não se dão por aqui.
PAPEIS_DA_EMPRESA = (Perfil.CLIENTE, Perfil.GESTOR_EMPRESA, Perfil.TECNICO)


def _conta_desta_empresa(db: Session, empresa_id: int, usuario_id: int) -> User:
    alvo = db.get(User, usuario_id)
    if alvo is None or empresa_id not in svc.empresas_da_conta(db, alvo):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conta não encontrada nesta empresa.")
    if alvo.perfil in (Perfil.ATENDIMENTO, Perfil.ADMINISTRADOR):
        # Conta da plataforma com empresa gravada (acontece: um administrador que também é
        # dono de usina). Ela não se administra por aqui.
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Esta é uma conta da plataforma. Administre-a em Usuários.",
        )
    return alvo


@router.patch("/empresas/{empresa_id}/usuarios/{usuario_id}", response_model=UsuarioDaEmpresaOut)
def editar_usuario_da_empresa(
    empresa_id: int,
    usuario_id: int,
    body: UsuarioPatch,
    db: Session = Depends(get_db),
    gestor: User = Depends(EXIGE_EMPRESAS),
) -> UsuarioDaEmpresaOut:
    """Desativa, reativa, redefine a senha ou muda o papel de quem é da empresa.

    **Só mexe em quem é DESTA empresa** — o id vem da URL e a conta é conferida contra ele.
    Sem essa checagem, trocar o número na barra de endereço redefiniria a senha de qualquer
    conta do sistema a partir de uma tela de empresa.
    """
    svc.por_id(db, empresa_id)
    alvo = _conta_desta_empresa(db, empresa_id, usuario_id)
    if body.ativo is False or (body.perfil is not None and body.perfil is not Perfil.GESTOR_EMPRESA):
        svc.exigir_outro_gerente_em_todas(db, alvo)
    from app.services import acessos
    antes = acessos.retrato(alvo)

    if body.ativo is not None:
        alvo.ativo = body.ativo
    if body.senha:
        if len(body.senha) < 8:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "A senha precisa de pelo menos 8 caracteres."
            )
        alvo.senha_hash = gerar_hash_senha(body.senha)
    if body.perfil is not None and body.perfil is not alvo.perfil:
        if body.perfil not in PAPEIS_DA_EMPRESA:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Dentro da empresa só existem dono de usina, gerente e técnico.",
            )
        if alvo.perfil is Perfil.CLIENTE and db.scalar(
            select(UserPlantAccess.id).where(UserPlantAccess.user_id == alvo.id).limit(1)
        ):
            # Gerente e técnico não recebem concessão (o gerente vê a carteira inteira; o
            # técnico, só o WhatsApp dele): trocar o papel com usina concedida deixaria a
            # concessão órfã, disputando a usina com o dono dela.
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Esta pessoa ainda recebe usinas como dona. Tire as usinas dela antes de "
                "mudar o papel.",
            )
        alvo.perfil = body.perfil
    db.commit()
    if body.senha:                                         # depois do commit: a troca recusada não fica meio gravada
        acessos.senha_redefinida(db, alvo, gestor, "adm-gs, empresas")
        from app.services.sessoes import encerrar_todas_de
        encerrar_todas_de(db, alvo, gestor, "adm-gs (senha redefinida)")   # as sessões abertas acabam junto
    acessos.mudou(db, alvo, gestor, acessos.diferencas(antes, acessos.retrato(alvo)), "adm-gs, empresas")
    return resumo_das_contas(db, [alvo], gestor, empresa_id)[0]


class NovoUsuarioIn(BaseModel):
    nome: str = Field(min_length=2)
    apelido: str = Field(min_length=3)
    email: EmailStr | None = None
    perfil: Perfil = Perfil.CLIENTE


class NovoUsuarioOut(BaseModel):
    id: int
    nome: str
    apelido: str
    #: A senha provisória, mostrada UMA vez — entregue com o APELIDO, que é o que autentica.
    senha: str


@router.post("/empresas/{empresa_id}/usuarios", response_model=NovoUsuarioOut, status_code=201)
def criar_usuario_da_empresa(
    empresa_id: int,
    body: NovoUsuarioIn,
    db: Session = Depends(get_db),
    gestor: User = Depends(EXIGE_EMPRESAS),
) -> NovoUsuarioOut:
    """Cria um usuário DENTRO da empresa: dono de usina, gerente ou técnico. A empresa é o
    caminho da rota, então o vínculo é obrigatório por construção."""
    from app.services import clientes

    svc.por_id(db, empresa_id)
    if body.perfil not in PAPEIS_DA_EMPRESA:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Dentro da empresa só existem dono de usina, gerente e técnico.",
        )
    try:
        criado = clientes.criar(
            db,
            nome=body.nome,
            apelido=body.apelido,
            email=str(body.email) if body.email else None,
            empresa=None,
            criado_por=gestor,
        )
    except clientes.RegraDeNegocio as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    criado.usuario.empresa_id = empresa_id
    criado.usuario.perfil = body.perfil
    db.commit()
    from app.services import acessos
    acessos.criada(db, criado.usuario, gestor, "adm-gs, empresas", empresa_id=empresa_id)
    return NovoUsuarioOut(
        id=criado.usuario.id,
        nome=criado.usuario.nome,
        apelido=criado.usuario.apelido,
        senha=criado.senha_provisoria,
    )


@router.put("/empresas/{empresa_id}/usuarios/{usuario_id}", response_model=UsuarioDaEmpresaOut)
def por_usuario_na_empresa(
    empresa_id: int,
    usuario_id: int,
    db: Session = Depends(get_db),
    gestor: User = Depends(EXIGE_EMPRESAS),
) -> UsuarioDaEmpresaOut:
    """Põe uma conta que JÁ EXISTE nesta empresa — sem tirar das outras (usuário em mais de
    uma empresa). Sem empresa nenhuma, esta passa a ser a de origem (a que cuida da conta)."""
    conta = db.get(User, usuario_id)
    if conta is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conta não encontrada.")
    ja = empresa_id in svc.empresas_da_conta(db, conta)
    svc.por_na_empresa(db, conta, empresa_id, gestor)
    db.commit()
    if not ja:
        from app.services import acessos
        acessos.mudou(db, conta, gestor, [f"entrou na empresa {svc.por_id(db, empresa_id).nome}"], "adm-gs, empresas",
                      empresa_id=empresa_id)
    return resumo_das_contas(db, [conta], gestor, empresa_id)[0]


@router.delete("/empresas/{empresa_id}/usuarios/{usuario_id}", status_code=204)
def tirar_usuario_da_empresa(
    empresa_id: int,
    usuario_id: int,
    db: Session = Depends(get_db),
    _gestor: User = Depends(EXIGE_EMPRESAS),
) -> None:
    """Tira a conta desta empresa — e as usinas que ela recebia daqui. A conta continua
    existindo (e nas outras empresas dela); não se apaga ninguém por esta tela."""
    conta = db.get(User, usuario_id)
    if conta is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conta não encontrada.")
    svc.exigir_outro_gerente(db, empresa_id, conta)
    svc.tirar_da_empresa(db, conta, empresa_id)
    db.commit()
    from app.services import acessos
    acessos.mudou(db, conta, _gestor, [f"saiu da empresa {svc.por_id(db, empresa_id).nome}"], "adm-gs, empresas",
                  empresa_id=empresa_id)


# ── a Central de notificações: quem edita, e os canais ──────────────────────


class CentralPermissaoIn(BaseModel):
    concedida: bool
    motivo: str = Field(min_length=5, max_length=1000)


@router.put("/empresas/{empresa_id}/usuarios/{usuario_id}/central", response_model=UsuarioDaEmpresaOut)
def permissao_da_central(
    empresa_id: int, usuario_id: int, body: CentralPermissaoIn, request: Request,
    db: Session = Depends(get_db), admin: User = Depends(administrador_atual),
) -> UsuarioDaEmpresaOut:
    """Concede ou tira "Editar a Central de notificações" de uma conta DESTA empresa. Só o administrador da
    plataforma: quem dá o poder não é quem o usa. Vai à auditoria da Central e ao Registro de acessos."""
    from app.services.central import permissoes as central_permissoes

    svc.por_id(db, empresa_id)
    alvo = _conta_desta_empresa(db, empresa_id, usuario_id)
    if body.concedida and not alvo.abre_empresa:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Só o gerente da O&M edita a Central de notificações.")
    central_permissoes.definir(db, alvo, empresa_id, body.concedida, admin, body.motivo, request)
    return resumo_das_contas(db, [alvo], admin, empresa_id)[0]


class CanalOut(BaseModel):
    chave: str
    nome: str
    habilitado: bool
    motivo: str | None = None
    configurado: bool


class CanalIn(BaseModel):
    habilitado: bool
    #: Por que liga ou desliga (obrigatório nos dois sentidos: fica no histórico; desligado, a tela do gerente mostra).
    motivo: str | None = Field(default=None, max_length=500)


class CanalHistoricoOut(BaseModel):
    id: int
    chave: str
    em: datetime
    por: str
    antes: str
    depois: str
    motivo: str


def _canal_out(c) -> CanalOut:
    from app.core.config import get_settings

    s = get_settings()
    configurado = {"telegram": bool(s.gs_telegram_bot_token), "email": bool(s.gs_smtp_host and s.gs_smtp_remetente),
                   "sms": False}.get(c.chave, True)
    return CanalOut(chave=c.chave, nome=c.nome, habilitado=c.habilitado, motivo=c.motivo, configurado=configurado)


@router.get("/central/canais", response_model=list[CanalOut])
def canais_da_central(db: Session = Depends(get_db), admin: User = Depends(administrador_atual)) -> list[CanalOut]:
    from app.services.central import canais

    return [_canal_out(c) for c in canais.todos(db).values()]


@router.put("/central/canais/{chave}", response_model=CanalOut)
def ligar_canal(chave: str, body: CanalIn, request: Request, db: Session = Depends(get_db),
                admin: User = Depends(administrador_atual)) -> CanalOut:
    """Liga ou desliga um canal para TODAS as empresas (o Renan liga o WhatsApp, o e-mail, o push quando estiverem
    prontos). O motivo é obrigatório nos dois sentidos, e cada mudança vira uma linha só de acréscimo no histórico
    (quem, quando, motivo, antes → depois; M2 da revisão de 10/12/2026)."""
    from datetime import UTC
    from datetime import datetime as dt

    from app.models.central import CentralCanalHistorico
    from app.services import acessos
    from app.services.central import canais

    c = canais.todos(db).get(chave)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Canal não encontrado.")
    motivo = (body.motivo or "").strip()
    if len(motivo) < 5:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Diga por que o canal " + ("fica ligado." if body.habilitado else "fica desligado."))
    if c.habilitado == body.habilitado:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"O canal {c.nome} já está {'ligado' if c.habilitado else 'desligado'}.")
    agora = dt.now(UTC)
    db.add(CentralCanalHistorico(chave=c.chave, em=agora, por_id=admin.id, por_nome=admin.nome,
                                 habilitado_antes=c.habilitado, habilitado_depois=body.habilitado, motivo=motivo,
                                 ip=acessos._ip(request)))
    c.habilitado, c.motivo = body.habilitado, (None if body.habilitado else motivo)
    c.atualizado_em, c.atualizado_por_id = agora, admin.id
    db.commit()
    return _canal_out(c)


@router.get("/central/canais/historico", response_model=list[CanalHistoricoOut])
def historico_dos_canais(db: Session = Depends(get_db),
                         admin: User = Depends(administrador_atual)) -> list[CanalHistoricoOut]:
    """Quem ligou e desligou cada canal, quando, por quê, antes → depois (o mais novo primeiro)."""

    from app.models.central import CentralCanalHistorico

    est = lambda b: "ligado" if b else "desligado"                         # noqa: E731
    linhas = db.scalars(select(CentralCanalHistorico).order_by(CentralCanalHistorico.id.desc()).limit(200)).all()
    return [CanalHistoricoOut(id=h.id, chave=h.chave, em=h.em, por=h.por_nome, antes=est(h.habilitado_antes),
                              depois=est(h.habilitado_depois), motivo=h.motivo) for h in linhas]
