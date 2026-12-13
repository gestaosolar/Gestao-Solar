"""Quem usa o Gestão Solar.

Uma tabela só para cliente e gestor: os dois entram com apelido e senha, e o que muda é o
`perfil`. Separar em duas tabelas duplicaria autenticação, senha e sessão para ganhar
nada — a diferença entre eles é o que a tela abre, não como entram.

Quem autentica é o **apelido**, não o e-mail (ver `core/apelido.py`). O motivo é concreto:
a mesma pessoa pode ser o gestor do sistema e, separadamente, o dono de uma usina que ele
atende. São dois papéis, dois conjuntos de poderes e duas contas — e com o e-mail como
chave a segunda seria recusada como duplicada.
"""

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

if TYPE_CHECKING:
    from app.models.plant import PlantLink


class Perfil(StrEnum):
    """O que a conta abre.

    `cliente` entra no app e vê as usinas dele. `atendimento` abre o painel e cuida de
    cliente e diagnóstico. `administrador` faz tudo, inclusive mexer nas pontes com os
    produtos e na própria equipe — é a conta que, se comprometida, dá acesso às
    credenciais de serviço dos dois sistemas.

    Os perfis estão em dois LADOS, e é essa separação que sustenta o multiempresa:
    `atendimento` e `administrador` são da **plataforma** e não pertencem a empresa
    nenhuma; `gestor_empresa`, `tecnico` e `cliente` pertencem a uma.
    """

    CLIENTE = "cliente"
    ATENDIMENTO = "atendimento"
    ADMINISTRADOR = "administrador"
    #: O gerente da empresa de O&M. Opera a empresa dele — usinas, clientes e as conexões
    #: de WhatsApp dela — e não abre o painel da plataforma. Não existe um segundo papel
    #: de empresa: quem mexe é o gerente, e um perfil sem ninguém para ocupá-lo é código
    #: que envelhece sem uso.
    GESTOR_EMPRESA = "gestor_empresa"
    #: O técnico da empresa de O&M. Entra no painel só para conectar o WhatsApp Business
    #: DELE, que passa a ser o número das conversas dos tickets dele no help-desk do
    #: meuPlano. Não administra nada: tem portão próprio (`escopo=tecnico`, rotas em
    #: `/api/tecnico/*`), e por isso nenhuma rota do gerente o aceita nem por descuido.
    #: Criado pelo gerente. Ver `docs/PLANO_WHATSAPP_TECNICOS.md`.
    TECNICO = "tecnico"


#: O token PRÓPRIO que cada parte do assistente exige. O helper reconhece a pessoa pelo token
#: do meuWatt dela (contrato `docs/bot.md` do mw-modbus-helper). O meuGuarda (câmeras) não pede
#: token: ele confere a sessão do GS da própria pessoa no `/eu` daqui (`clients/meuguarda.py`). O minhaFatura (faturas)
#: também não: a porta de lá recebe do GS quem pergunta e decide o que a pessoa vê (`clients/minhafatura.py`).
BOT_TOKEN: dict[str, str | None] = {"bot_meuwatt": "meuwatt", "bot_meuplano": "meuplano", "bot_helper": "meuwatt",
                                    "bot_meuguarda": None, "bot_minhafatura": None}


class User(Base):
    __tablename__ = "gs_users"

    id: Mapped[int] = mapped_column(primary_key=True)

    #: Como esta conta entra. Único, minúsculo, validado em `core/apelido.py`.
    apelido: Mapped[str] = mapped_column(String(32), unique=True, index=True)

    #: Contato — e, no cliente, a chave que acha a conta dele no meuWatt e no meuPlano.
    #: Opcional porque não é o que autentica: uma conta de gestor pode não ter e-mail
    #: próprio, e duas contas da mesma pessoa podem compartilhar o mesmo.
    email: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    nome: Mapped[str] = mapped_column(String(255))

    #: O humano dono desta conta. Contas irmãs (mesma pessoa, papéis diferentes) dividem
    #: a mesma linha em `gs_pessoas`, e é isso que permite trocar de papel sem sair e
    #: entrar de novo. **Não carrega poder**: a autorização continua sendo da conta.
    pessoa_id: Mapped[int | None] = mapped_column(
        ForeignKey("gs_pessoas.id", ondelete="SET NULL"), index=True, nullable=True
    )

    #: A empresa de O&M a que esta conta pertence. **Nulo = conta da plataforma** (staff),
    #: e nunca "todas as empresas": quem decide o alcance é o perfil, e a leitura acontece
    #: num lugar só (`services/empresas.no_escopo`).
    #:
    #: É a empresa de ORIGEM: a que cuida da conta (senha, celular, tokens, bot). Desde
    #: 23/10/2026 a conta pode ser TAMBÉM de outras empresas, com o mesmo papel
    #: (`gs_usuario_empresas`, ver `models/empresa.MembroDaEmpresa`); quem lista "quem é desta
    #: empresa" usa `services/empresas.contas_da_empresa`, nunca esta coluna sozinha.
    empresa_id: Mapped[int | None] = mapped_column(
        ForeignKey("gs_empresas.id", ondelete="RESTRICT"), index=True, nullable=True
    )

    #: O nome da empresa como texto, de antes de `gs_empresas` existir. Mantido só
    #: enquanto a migração é conferida; a fonte é `empresa_id`.
    empresa: Mapped[str | None] = mapped_column(String(255), nullable=True)

    #: "Encerrar todas as sessões" (R4): todo token emitido ANTES disto vale nada, inclusive o que nunca foi usado.
    sessoes_desde: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: A verificação em duas etapas (R12, obrigatória para gerente e plataforma): o segredo do autenticador, cifrado;
    #: `totp_ativo_em` nulo = cadastro começado e não confirmado; `totp_ultimo_passo` = o último código aceito (o mesmo
    #: código não vale duas vezes).
    totp_segredo_cifrado: Mapped[str | None] = mapped_column(String(300), nullable=True)
    totp_ativo_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    totp_ultimo_passo: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    #: A PROPRIETÁRIA de que o dono de usina é (Plano Casa GS, R11): as pessoas da mesma proprietária dividem as usinas
    #: dela. Nula para a equipe e para quem ainda não foi posto numa.
    proprietaria_id: Mapped[int | None] = mapped_column(
        ForeignKey("gs_proprietarias.id", ondelete="SET NULL"), index=True, nullable=True
    )

    #: Em E.164 (`+5516999998888`), normalizado em `core/telefone.py` — um número, um
    #: formato. É para onde as notificações vão; sem ele não há destino.
    telefone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    #: O que o assistente do WhatsApp responde a esta pessoa — decisão do gerente da O&M
    #: (oem-gs), POR PRODUTO. O bot só atende quem tem o celular cadastrado E ao menos um.
    bot_meuplano: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    bot_meuwatt: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    bot_helper: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: A ATUAÇÃO pelo WhatsApp no meuGuarda: desarmar e rearmar alarme, classificar eventos em massa (com o Sim). Só
    #: com o meuGuarda liberado (`meuguarda_liberado`). Consultar câmeras vem com o acesso. Decisão do dono, 11/11/2026.
    bot_meuguarda: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: O ACESSO ao meuGuarda (CFTV das usinas): o gerente libera aqui, as permissões são dadas lá. Falso = a pessoa fica
    #: fora do meuGuarda (vai no `/eu` dos portões e na asserção do SSO, e o meuGuarda recusa). Migração `d1f3a5b7c9e2`.
    meuguarda_liberado: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: O ACESSO ao TermoVision (inspeção térmica) pelo "Entrar com o Gestão Solar", como o do meuGuarda: vai na asserção
    #: e o TermoVision recusa o falso. O que a pessoa vê lá é decidido lá. Migração `e4a6c8d0f2b4`.
    termovision_liberado: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: O ACESSO ao minhaFatura (locação de usina com desconto na conta) pelo "Entrar com o Gestão Solar": vai na asserção
    #: e o minhaFatura recusa o falso. O papel da pessoa lá (gerente, operador, vendedor, cliente) é decidido lá.
    #: Sistema novo: todos nascem SEM, o gerente libera. Migração `d3f5a7b9c1e4`.
    minhafatura_liberado: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: As FATURAS pelo WhatsApp (minhaFatura: faturas, contas de energia, link e PIX; só consulta). Só com o minhaFatura
    #: liberado (`minhafatura_liberado`); sem token: o que a pessoa vê é decidido lá. Nasce desligada para todos.
    #: Migração `e5a7c9d1f3b6`.
    bot_minhafatura: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: A senha que o bot pede antes de AÇÃO no equipamento (helper: ligar, desligar, gravar) — só
    #: números, 6 a 8, e nunca a de login. Ação do meuPlano (criar/fechar OS) confirma com SIM.
    senha_atuacao_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)

    def tem_token(self, produto: str) -> bool:
        """Tem o token PRÓPRIO naquele produto (`gs_vinculos_produto`), não o da empresa."""
        return any(v.produto == produto and v.token_cifrado for v in self.vinculos)

    @property
    def bot_ativo(self) -> set[str]:
        """O que o assistente responde DE FATO: liberado pelo gerente E com o token da pessoa.
        Regra do dono (23/10/2026): cada um usa o bot com o SEU token — nunca o da empresa
        nem o da plataforma. Liberado sem token fica parado, e a tela diz que falta o token."""
        return {c for c, p in BOT_TOKEN.items() if getattr(self, c) and (p is None or self.tem_token(p))}

    @property
    def entra_no_meuguarda(self) -> bool:
        """O que vai no `/eu` e na asserção do meuGuarda. A plataforma sempre (combinado com o meuGuarda)."""
        return self.perfil in (Perfil.ADMINISTRADOR, Perfil.ATENDIMENTO) or bool(self.meuguarda_liberado)

    @property
    def entra_no_meuwatt(self) -> bool:
        """Ligada à conta dela no meuWatt (`gs_vinculos_produto`): só então o meuWatt aceita o passe do GS."""
        return any(v.produto == "meuwatt" for v in self.vinculos)

    @property
    def entra_no_meuplano(self) -> bool:
        return any(v.produto == "meuplano" for v in self.vinculos)

    @property
    def entra_no_termovision(self) -> bool:
        return self.perfil in (Perfil.ADMINISTRADOR, Perfil.ATENDIMENTO) or bool(self.termovision_liberado)

    @property
    def entra_no_minhafatura(self) -> bool:
        return self.perfil in (Perfil.ADMINISTRADOR, Perfil.ATENDIMENTO) or bool(self.minhafatura_liberado)

    @property
    def bot_liberado(self) -> bool:
        return bool(self.telefone) and bool(self.bot_ativo)
    #: Quando o gestor registrou que o cliente aceitou receber mensagens no WhatsApp. A
    #: autorização é a cláusula do contrato; esta coluna é o registro de que ela existe.
    #: Nulo = não recebe nada, por mais que esteja marcado na central.
    whatsapp_aceite_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    whatsapp_aceite_por: Mapped[int | None] = mapped_column(
        ForeignKey("gs_users.id", ondelete="SET NULL"), nullable=True
    )

    perfil: Mapped[Perfil] = mapped_column(
        Enum(Perfil, native_enum=False, length=20), default=Perfil.CLIENTE
    )

    senha_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Enquanto verdadeiro, o app leva o cliente para a troca de senha antes de qualquer
    # tela. É o que fecha o ciclo da senha provisória entregue pelo gestor.
    trocar_senha: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    # Espelho do `AppUser.nivel_acesso` do meuPlano (0-5), usado para decidir se o
    # assistente pode revelar uma credencial. Fonte da verdade continua sendo lá.
    nivel_acesso: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    ativo: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    ultimo_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    acessos: Mapped[list["UserPlantAccess"]] = relationship(
        back_populates="usuario", cascade="all, delete-orphan"
    )
    # `foreign_keys` é obrigatório aqui: VinculoProduto aponta duas vezes para gs_users —
    # o cliente dono do vínculo e o gestor que o criou. Sem isto o SQLAlchemy não sabe
    # qual das duas define a relação.
    vinculos: Mapped[list["VinculoProduto"]] = relationship(
        back_populates="usuario",
        cascade="all, delete-orphan",
        foreign_keys="VinculoProduto.gs_user_id",
    )

    @property
    def identificacao(self) -> str:
        """Como esta conta aparece num registro de auditoria.

        Prefere o e-mail, que alcança a pessoa fora do sistema; cai no apelido quando não
        há e-mail, para a linha do histórico nunca ficar sem autor.
        """
        return self.email or self.apelido

    @property
    def abre_painel(self) -> bool:
        return self.perfil in (Perfil.ATENDIMENTO, Perfil.ADMINISTRADOR)

    @property
    def e_administrador(self) -> bool:
        return self.perfil is Perfil.ADMINISTRADOR

    @property
    def abre_empresa(self) -> bool:
        """Entra pelo portão `/api/empresa/*` — o gerente da O&M, e só ele."""
        return self.perfil is Perfil.GESTOR_EMPRESA

    @property
    def abre_tecnico(self) -> bool:
        """Entra pelo portão `/api/tecnico/*` — e só por ele."""
        return self.perfil is Perfil.TECNICO


class VinculoProduto(Base):
    """A conta deste cliente em cada produto — e o token com que se lê por ela.

    Guarda o e-mail e o nome de lá junto do id: o painel precisa mostrar *quem* foi
    vinculado sem ir buscar no upstream a cada carregamento de tela, e o registro
    continua legível mesmo se a conta sumir de lá.

    O token é o que faz desta linha um vínculo PROVADO em vez de digitado. O gestor não
    afirma mais "este cliente é aquela conta": ele apresenta o token da pessoa, o produto
    responde de quem ele é, e o `usuario_remoto_id` vem dessa resposta. Um engano de
    digitação deixou de ser possível — o que resta é colar o token de outra pessoa, e aí
    o nome que aparece na tela é o dela.

    Da mesma linha saem duas consequências que vale a pena distinguir:

    * **ler** — o BFF chama os produtos com este token, como o cliente, e recebe
      exatamente o escopo que ele teria lá. É o que substitui as rotas administrativas de
      "quais usinas o usuário N vê", que só conheciam concessões explícitas e por isso
      mentiam sobre quem enxerga usina pela regra da organização.
    * **entrar** — o produto grava que esta conta do Gestão Solar é aquele usuário dele e
      passa a aceitar "Entrar com Gestão Solar". `login_externo_em` marca quando isso foi
      confirmado; fica nulo quando o token serve para ler mas o registro da identidade
      ainda não aconteceu — o produto estava fora do ar, por exemplo.
    """

    __tablename__ = "gs_vinculos_produto"
    __table_args__ = (UniqueConstraint("gs_user_id", "produto", name="uq_usuario_produto"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    gs_user_id: Mapped[int] = mapped_column(
        ForeignKey("gs_users.id", ondelete="CASCADE"), index=True
    )
    produto: Mapped[str] = mapped_column(String(20))

    usuario_remoto_id: Mapped[str] = mapped_column(String(64))
    usuario_remoto_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    usuario_remoto_nome: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # ── o token do próprio cliente ──────────────────────────────────────────────
    #: Cifrado (Fernet). Entra, some, e nunca volta pela tela — nem para quem o colou.
    #: Quem precisar dele de novo gera outro no produto.
    token_cifrado: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: `mw_pat_a1b2`, em claro. É por ele que se reconhece, na lista de tokens do produto,
    #: qual é este — sem isso, revogar o token certo vira tentativa e erro.
    token_prefixo: Mapped[str | None] = mapped_column(String(16), nullable=True)
    token_gravado_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # ── resultado do último teste ───────────────────────────────────────────────
    #: `nunca` | `ok` | `falhou`. Guardado para a ficha do cliente abrir já dizendo o
    #: estado, sem bater nos dois upstreams a cada carregamento.
    estado: Mapped[str] = mapped_column(String(20), default="nunca", server_default="nunca")
    detalhe: Mapped[str | None] = mapped_column(Text, nullable=True)
    usinas_visiveis: Mapped[int | None] = mapped_column(Integer, nullable=True)

    #: Quando o produto confirmou que aceita o login desta conta do Gestão Solar.
    login_externo_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    vinculado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    vinculado_por: Mapped[int | None] = mapped_column(
        ForeignKey("gs_users.id", ondelete="SET NULL"), nullable=True
    )

    usuario: Mapped["User"] = relationship(back_populates="vinculos", foreign_keys=[gs_user_id])

    @property
    def conectado(self) -> bool:
        """Tem token gravado — o BFF consegue ler os produtos como este cliente."""
        return bool(self.token_cifrado)

    @property
    def login_externo(self) -> bool:
        """O produto aceita "Entrar com Gestão Solar" para esta conta."""
        return self.login_externo_em is not None


class SenhaProvisoria(Base):
    """Registro de que um acesso foi entregue — não a senha.

    A senha só existe no `senha_hash` do usuário e no momento em que o painel a exibe.
    Esta tabela responde a pergunta operacional: "entreguei o acesso a este cliente? ele
    já usou?" — que é o que evita cobrar alguém que nunca recebeu nada.
    """

    __tablename__ = "gs_senhas_provisorias"

    id: Mapped[int] = mapped_column(primary_key=True)
    gs_user_id: Mapped[int] = mapped_column(
        ForeignKey("gs_users.id", ondelete="CASCADE"), index=True
    )
    gerada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    gerada_por: Mapped[int | None] = mapped_column(
        ForeignKey("gs_users.id", ondelete="SET NULL"), nullable=True
    )
    usada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserPlantAccess(Base):
    """A que usinas este usuário tem direito.

    Para cliente, é o que o gestor definiu no painel — e uma usina só pode estar em um
    cliente (a regra é aplicada no serviço, não no banco, para a mensagem de erro poder
    dizer de quem é a usina).
    """

    __tablename__ = "gs_user_plant_access"
    __table_args__ = (UniqueConstraint("user_id", "plant_link_id", name="uq_user_plant"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("gs_users.id", ondelete="CASCADE"), index=True)
    plant_link_id: Mapped[int] = mapped_column(ForeignKey("gs_plant_links.id", ondelete="CASCADE"))
    concedido_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    usuario: Mapped["User"] = relationship(back_populates="acessos")
    usina: Mapped["PlantLink"] = relationship()
