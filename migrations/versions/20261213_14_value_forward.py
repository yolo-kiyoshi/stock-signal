"""初回スコアと事後成績を保存する。"""

from alembic import op

from stock_signal.persistence.schema import value_forward

revision = "20261213_14"
down_revision = "20261213_13"
branch_labels = None
depends_on = None


def upgrade():
    """初回スコアと事後成績用の日別台帳を作る。"""
    value_forward.create(op.get_bind(), checkfirst=True)


def downgrade():
    """初回スコアと事後成績用の日別台帳を削除する。"""
    value_forward.drop(op.get_bind(), checkfirst=True)
