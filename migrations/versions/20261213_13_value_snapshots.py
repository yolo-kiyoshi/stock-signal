"""価格位置・投資妙味と期間別の実績を保存する。"""

from alembic import op

from stock_signal.persistence.schema import value_snapshots

revision = "20261213_13"
down_revision = "20261213_12"
branch_labels = None
depends_on = None


def upgrade():
    """価格位置・投資妙味用の日別台帳を作る。"""
    value_snapshots.create(op.get_bind(), checkfirst=True)


def downgrade():
    """価格位置・投資妙味用の日別台帳を削除する。"""
    value_snapshots.drop(op.get_bind(), checkfirst=True)
