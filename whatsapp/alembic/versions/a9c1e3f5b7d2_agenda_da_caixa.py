"""`wa_caixa_contatos`: a agenda do celular, para a conversa da caixa pessoal ter nome (02/01/2027).

O histórico da coexistência vem só com o número do contato; o nome vem pelo `smb_app_state_sync`, que o gateway
descartava. Só o nome é guardado, cifrado com a chave da dona.

Revisão: a9c1e3f5b7d2
Anterior: a7c9e1b3d5f6
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a9c1e3f5b7d2"
down_revision: Union[str, None] = "a7c9e1b3d5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "wa_caixa_contatos",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("gs_user_id", sa.Integer(), nullable=False),
        sa.Column("phone_number_id", sa.String(40), nullable=False),
        sa.Column("contato", sa.String(32), nullable=False),
        sa.Column("nome_cifrado", sa.Text(), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("gs_user_id", "phone_number_id", "contato"),
    )
    op.create_index("ix_wa_caixa_contatos_gs_user_id", "wa_caixa_contatos", ["gs_user_id"])


def downgrade() -> None:
    op.drop_index("ix_wa_caixa_contatos_gs_user_id", table_name="wa_caixa_contatos")
    op.drop_table("wa_caixa_contatos")
