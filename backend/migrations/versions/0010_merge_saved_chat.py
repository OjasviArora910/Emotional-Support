"""Join Saved Chat cleanup with the optional pgvector branch."""

revision = "0010_merge_saved_chat"
down_revision = ("0009_saved_chat_purges", "0008_merge_privacy_and_pgvector")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
