"""Bot: a parte das FATURAS (minhaFatura), desligada para todos.

O minhaFatura entra no bot do WhatsApp (13/12/2026): faturas, contas de energia, link e PIX, só consulta. A chave é por
pessoa (oem-gs → Bot do WhatsApp), só liga com o minhaFatura liberado e não pede token: a porta de lá recebe do GS
quem pergunta e decide o que a pessoa vê. Sistema novo: NINGUÉM nasce com ela, o gerente liga. Aditiva.

Revisão: e5a7c9d1f3b6
Anterior: d3f5a7b9c1e4
"""

import sqlalchemy as sa
from alembic import op

revision = "e5a7c9d1f3b6"
down_revision = "d3f5a7b9c1e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # idempotente: a coluna pode entrar antes do deploy (aditiva, o código anterior não a lê)
    if "bot_minhafatura" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("gs_users")}:
        op.add_column("gs_users", sa.Column("bot_minhafatura", sa.Boolean(), nullable=False,
                                            server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("gs_users", "bot_minhafatura")
