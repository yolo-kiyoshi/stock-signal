"""検討区分と期間別の実績を保存する。"""

from alembic import op

from stock_signal.persistence.schema import opportunity_days

revision = "20261213_12"
down_revision = "20261213_11"
branch_labels = None
depends_on = None


def upgrade():
    """検討区分用の日別台帳を作る。"""
    opportunity_days.create(op.get_bind(), checkfirst=True)


def downgrade():
    """検討区分用の日別台帳を削除する。"""
    opportunity_days.drop(op.get_bind(), checkfirst=True)
