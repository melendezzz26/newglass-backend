"""Store attempt-scoped platform identity and administrative closure evidence."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "s2rec03a001"
down_revision = "s2sec02a001"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("platform_identity", "recovery_evidence"):
        op.add_column("optimization_worker_attempts", sa.Column(name, postgresql.JSONB(none_as_null=True)))


def downgrade():
    op.drop_column("optimization_worker_attempts", "recovery_evidence")
    op.drop_column("optimization_worker_attempts", "platform_identity")
