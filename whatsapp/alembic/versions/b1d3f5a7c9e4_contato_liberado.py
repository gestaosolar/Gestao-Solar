"""`wa_caixa_contatos.liberado`: o sistema só lê a conversa do contato que a pessoa liberou (02/01/2027).

O contato passa a existir também sem nome (quem escreveu e não está na agenda): `nome_cifrado` aceita nulo.

Revisão: b1d3f5a7c9e4
Anterior: a9c1e3f5b7d2
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b1d3f5a7c9e4"
down_revision: Union[str, None] = "a9c1e3f5b7d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("wa_caixa_contatos", sa.Column("liberado", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.alter_column("wa_caixa_contatos", "nome_cifrado", existing_type=sa.Text(), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM wa_caixa_contatos WHERE nome_cifrado IS NULL")
    op.alter_column("wa_caixa_contatos", "nome_cifrado", existing_type=sa.Text(), nullable=False)
    op.drop_column("wa_caixa_contatos", "liberado")
