"""make predictions.cloud_base nullable

Story 11.1 : NULL = aucun niveau saturé détecté (plus de sentinelle 5000).

Revision ID: f3a4b5c6d7e8
Revises: e7f8a9b0c1d2
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "f3a4b5c6d7e8"
down_revision: str | None = "e7f8a9b0c1d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEGACY_NO_CLOUD_BASE = 5000.0


def upgrade() -> None:
    op.alter_column("predictions", "cloud_base", existing_type=sa.Float(), nullable=True)


def downgrade() -> None:
    # L'ancien schéma représentait « aucun niveau saturé » par la sentinelle 5000 : les lignes
    # NULL la retrouvent pour permettre le retour en NOT NULL (retour arrière d'urgence seulement).
    predictions = sa.table("predictions", sa.column("cloud_base", sa.Float()))
    op.execute(
        predictions.update()
        .where(predictions.c.cloud_base.is_(None))
        .values(cloud_base=LEGACY_NO_CLOUD_BASE)
    )
    op.alter_column("predictions", "cloud_base", existing_type=sa.Float(), nullable=False)
