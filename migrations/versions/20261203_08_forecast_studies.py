"""先行分析の比較検証レポートを保存する。"""

import sqlalchemy as sa
from alembic import op

from stock_signal.persistence.schema import pattern_forecast_studies

revision = "20261203_08"
down_revision = "20261203_07"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """比較結果の保存領域を追加する。"""
    pattern_forecast_studies.create(op.get_bind(), checkfirst=True)
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("pattern_forecasts")}
    if "checked_at" not in columns:
        op.add_column(
            "pattern_forecasts",
            sa.Column(
                "checked_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )
        op.execute("UPDATE pattern_forecasts SET checked_at = created_at")


def downgrade() -> None:
    """比較結果の保存領域を削除する。"""
    pattern_forecast_studies.drop(op.get_bind(), checkfirst=True)
    op.drop_column("pattern_forecasts", "checked_at")
