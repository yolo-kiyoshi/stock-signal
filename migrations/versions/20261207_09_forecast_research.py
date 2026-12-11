"""銘柄横断モデルの時系列比較結果を保存する。"""

from alembic import op

from stock_signal.persistence.schema import forecast_research_runs

revision = "20261207_09"
down_revision = "20261203_08"
branch_labels = None
depends_on = None


def upgrade():
    """比較結果の保存領域を追加する。"""
    forecast_research_runs.create(op.get_bind(), checkfirst=True)


def downgrade():
    """比較結果の保存領域を削除する。"""
    forecast_research_runs.drop(op.get_bind(), checkfirst=True)
