"""5営業日の並行予測と後日確定する実績を保存する。"""

from alembic import op

from stock_signal.persistence.schema import shadow_days

revision = "20261213_11"
down_revision = "20261209_10"
branch_labels = None
depends_on = None


def upgrade():
    """並行検証用の日別台帳を作る。"""
    shadow_days.create(op.get_bind(), checkfirst=True)


def downgrade():
    """並行検証用の日別台帳を削除する。"""
    shadow_days.drop(op.get_bind(), checkfirst=True)
