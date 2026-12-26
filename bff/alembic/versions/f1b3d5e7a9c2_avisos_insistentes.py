"""Avisos que o app GS meuWatt repete a cada 30 min até a pessoa reconhecer (o dono, 26/12/2026). Aditiva.

Revisão: f1b3d5e7a9c2
Anterior: e5a7c9d1f3b6
"""

import sqlalchemy as sa
from alembic import op

revision = "f1b3d5e7a9c2"
down_revision = "e5a7c9d1f3b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("gs_avisos_insistentes"):
        return
    op.create_table(
        "gs_avisos_insistentes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("gs_users.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("chave", sa.String(160), nullable=False),
        sa.Column("tipo", sa.String(20), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("ref", sa.String(160), nullable=False),
        sa.Column("titulo", sa.String(200), nullable=False),
        sa.Column("rota", sa.String(300), nullable=True),
        sa.Column("desde", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ultimo_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("vezes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reconhecido_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconhecido_por", sa.Integer(), sa.ForeignKey("gs_users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("encerrado_em", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("user_id", "chave", name="uq_gs_aviso_insistente"),
    )


def downgrade() -> None:
    op.drop_table("gs_avisos_insistentes")
