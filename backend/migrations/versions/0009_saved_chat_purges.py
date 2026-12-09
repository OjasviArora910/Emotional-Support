"""Record outstanding Redis cleanup after conversation deletion."""

from alembic import op
import sqlalchemy as sa

revision = "0009_saved_chat_purges"
down_revision = "0007_privacy_audit_deletion"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "saved_chat_purges",
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
    )


def downgrade():
    op.drop_table("saved_chat_purges")
