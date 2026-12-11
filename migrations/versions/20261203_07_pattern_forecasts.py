"""先行パターン分析の独立した保存領域を追加する。"""

from alembic import op

from stock_signal.persistence.schema import pattern_forecasts

revision = "20261203_07"
down_revision = "20261027_06"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新規DB・既存DBの双方に対応する。"""
    pattern_forecasts.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    """先行分析の保存領域を削除する。"""
    pattern_forecasts.drop(op.get_bind(), checkfirst=True)
