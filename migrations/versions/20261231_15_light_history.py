"""Lightの決算公表履歴・日次指標・業種構成を保存する。"""

from alembic import op

from stock_signal.persistence.schema import (
    daily_valuations,
    earnings_publications,
    sector_memberships,
)

revision = "20261231_15"
down_revision = "20261213_14"
branch_labels = None
depends_on = None


def upgrade():
    for table in (earnings_publications, daily_valuations, sector_memberships):
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    for table in (sector_memberships, daily_valuations, earnings_publications):
        table.drop(op.get_bind(), checkfirst=True)
