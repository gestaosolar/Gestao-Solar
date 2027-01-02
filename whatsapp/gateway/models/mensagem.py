"""O que entra e o que sai pelo WhatsApp.

**O evento cru é gravado ANTES de responder 200.** A Meta reenvia o que não recebe resposta
rápida, e reenvio vira mensagem repetida no celular de alguém; mas processar antes de
responder atrasa a resposta e provoca o reenvio do mesmo jeito. A saída é gravar o corpo —
um INSERT, milissegundos —, responder, e processar depois. Se o processo cair no meio, a
linha continua lá com `processado_em` nulo e a varredura a retoma. É a fila que este serviço
não tem, e não precisa ter.

**O `wamid` é a identidade da mensagem.** UNIQUE: reentrega da Meta vira no-op em vez de
segunda linha. Ele é nulo enquanto a mensagem está `pendente` — o id só existe depois de a
Graph aceitar —, e por isso a coluna aceita nulo com UNIQUE (vários nulos convivem em
Postgres e em SQLite).

**Status só avança.** `pendente → enviada → entregue → lida`. Os avisos de status chegam
fora de ordem com frequência (a leitura antes da entrega, por exemplo), e regravar o valor
anterior faria a tela do gestor dizer "enviada" sobre uma mensagem que o cliente já leu.
`falhou` é diferente: grava sempre, porque erro novo é informação nova.
"""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from gateway.core.db import Base

#: A ordem que o status pode percorrer. `falhou` fica fora: ele não avança, ele interrompe.
ORDEM_DO_STATUS = ("pendente", "enviada", "entregue", "lida")


def avanca(atual: str, novo: str) -> bool:
    """O status pode passar de `atual` para `novo`?"""
    if novo == "falhou":
        return True
    if atual == "falhou":
        return False
    try:
        return ORDEM_DO_STATUS.index(novo) > ORDEM_DO_STATUS.index(atual)
    except ValueError:
        return False


class WebhookEvento(Base):
    """A entrega crua da Meta, como ela chegou."""

    __tablename__ = "wa_webhook_eventos"

    id: Mapped[int] = mapped_column(primary_key=True)
    recebido_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    #: O corpo inteiro. Guardado porque é a única prova do que a Meta mandou quando algo
    #: sair errado — e porque é dele que a varredura reprocessa.
    corpo: Mapped[dict] = mapped_column(JSON)

    processado_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    tentativas: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    erro: Mapped[str | None] = mapped_column(Text, nullable=True)


class Mensagem(Base):
    """Uma mensagem, em qualquer direção."""

    __tablename__ = "wa_mensagens"

    id: Mapped[int] = mapped_column(primary_key=True)

    #: Id da Meta. Nulo só enquanto `pendente`; UNIQUE porque reentrega não pode duplicar.
    #: 255 e não 80: em 10/2026 a Meta passou a mandar 82 caracteres, e o INSERT estourava.
    wamid: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    #: `entrada` (o cliente escreveu) ou `saida` (a empresa mandou).
    direcao: Mapped[str] = mapped_column(String(10), index=True)

    #: Por qual dos NOSSOS números a mensagem passou (`value.metadata.phone_number_id`).
    #: Com um número só ele era implícito; com o número de cada técnico, é o que diz de
    #: quem é a conversa. Nulo nas linhas anteriores a esta coluna.
    phone_number_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    #: O identificador do contato no WhatsApp, como a Meta manda — a chave da conversa.
    wa_id: Mapped[str] = mapped_column(String(32), index=True)
    #: O mesmo número em E.164, quando dá para normalizar. Serve para casar com o cadastro.
    telefone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    nome_perfil: Mapped[str | None] = mapped_column(String(120), nullable=True)

    #: `text`, `template`, `image`, `audio`… O que a Meta disse que é.
    tipo: Mapped[str] = mapped_column(String(20), default="text")
    #: Nome do template, quando a mensagem foi enviada por modelo aprovado.
    template: Mapped[str | None] = mapped_column(String(80), nullable=True)
    #: O texto em si. Nulo em tipo não suportado — e a tela mostra "Áudio", não vazio.
    texto: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Áudio, documento, imagem: `{id, mime, nome, legenda}` (o id é o da Meta, para baixar).
    midia: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: O id do botão tocado ("sim:<código do resumo>"): de QUAL resumo veio o toque.
    botao: Mapped[str | None] = mapped_column(String(80), nullable=True)

    #: Hora do evento SEGUNDO A META, não a do servidor. É ela que a janela de 24 h conta.
    ocorrida_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    status: Mapped[str] = mapped_column(String(20), default="pendente", server_default="pendente")
    status_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    erro_codigo: Mapped[str | None] = mapped_column(String(20), nullable=True)
    erro_detalhe: Mapped[str | None] = mapped_column(Text, nullable=True)

    #: Quem pediu o envio: `bff`, `robo`, ou o que mais vier. Vazio na entrada.
    #: `celular` = o técnico mandou pelo aplicativo do telefone (eco da coexistência).
    origem: Mapped[str | None] = mapped_column(String(40), nullable=True)
    #: Quando o BFF foi avisado desta mensagem. Nulo = a varredura ainda deve avisar.
    notificada_bff_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    #: A CAIXA PESSOAL (01/12/2026): a mensagem passou pelo número pessoal de alguém (`wa_contas`). Ela é só dessa
    #: pessoa: texto, arquivo, nome do contato e botão ficam em `conteudo_cifrado`, com a chave DELA
    #: (`cripto.cifrar_da_pessoa`), e as colunas em claro ficam nulas. Nulo = o número da plataforma (o bot).
    gs_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    conteudo_cifrado: Mapped[str | None] = mapped_column(Text, nullable=True)

    #: A chave de quem pediu o envio (a Central do BFF: `central:<envio>:<canal>`). Única: pedir de novo com a mesma
    #: chave devolve a mensagem da primeira vez, sem chamar a Meta (o BFF que caiu no meio repete sem duplicar).
    idempotencia: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)

    criada_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ContatoDaCaixa(Base):
    """Um contato do WhatsApp pessoal de alguém, e se ELA liberou o sistema a ler a conversa com ele (02/01/2027).

    Regra do dono: por padrão o sistema não lê nada do WhatsApp da pessoa. A mensagem de contato NÃO liberado não é
    guardada (nem no evento cru): fica só esta linha, com o número e o nome, para ela achar o contato na lista e
    liberar. Liberado (`liberado`), a conversa passa a ser guardada (cifrada) e vai ao help-desk que ela escolheu.

    O nome é o da agenda do celular (a Meta manda pelo `smb_app_state_sync` na coexistência: UMA vez na conexão e,
    depois, a cada contato criado, editado ou apagado) ou, na falta, o do perfil de quem escreveu. Fica cifrado com a
    chave da dona; o número fica em claro, como em `wa_mensagens.telefone`.
    """

    __tablename__ = "wa_caixa_contatos"
    __table_args__ = (UniqueConstraint("gs_user_id", "phone_number_id", "contato"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    gs_user_id: Mapped[int] = mapped_column(Integer, index=True)
    phone_number_id: Mapped[str] = mapped_column(String(40))
    #: o telefone como em `wa_mensagens.telefone` (+55…, com o 9); de outro país, só os dígitos
    contato: Mapped[str] = mapped_column(String(32))
    nome_cifrado: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: a hora da MUDANÇA na agenda (a Meta manda): evento atrasado não desfaz o mais novo
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    liberado: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
