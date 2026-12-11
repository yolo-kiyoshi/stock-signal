"""価格予測の履歴保存領域を追加する。"""

from alembic import op

from stock_signal.persistence.schema import price_forecasts

revision = "20261209_10"
down_revision = "20261207_09"
branch_labels = None
depends_on = None


def upgrade():
    """価格予測テーブルを追加する。"""
    price_forecasts.create(op.get_bind(), checkfirst=True)


def downgrade():
    """価格予測テーブルを削除する。"""
    price_forecasts.drop(op.get_bind(), checkfirst=True)
