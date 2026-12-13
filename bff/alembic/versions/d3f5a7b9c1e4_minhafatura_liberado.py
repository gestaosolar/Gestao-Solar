"""minhaFatura: o ACESSO pelo Gestão Solar, como o do meuGuarda e o do TermoVision.

O minhaFatura (locação de usina com desconto na conta de energia, 13/12/2026) entra pelo passe do GS. O gerente libera
aqui (tela Usuários); vai na asserção do "Entrar com o Gestão Solar" e o minhaFatura recusa o falso. Sistema novo,
ninguém o usa ainda: TODOS nascem sem (as contas que já existem também), a plataforma entra sempre. Aditiva.

Revisão: d3f5a7b9c1e4
Anterior: c1e3a5b7d9f2
"""

import sqlalchemy as sa
from alembic import op

revision = "d3f5a7b9c1e4"
down_revision = "c1e3a5b7d9f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # idempotente: a coluna pode entrar antes do deploy (aditiva, o código anterior não a lê)
    if "minhafatura_liberado" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("gs_users")}:
        op.add_column("gs_users", sa.Column("minhafatura_liberado", sa.Boolean(), nullable=False,
                                            server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("gs_users", "minhafatura_liberado")
