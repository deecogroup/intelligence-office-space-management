"""Join the help assistant and office spaces migrations (DC-93).

`0037_help_questions` (DC-89) and the office chain `0038` to `0041` (DC-75 to DC-78) were both
written on top of `0036`, so `develop` had two heads and `alembic upgrade head` refused to run.
This merge revision has no schema change. A database at `0038` to `0041` (staging) runs `0037`
and then this one; a database at `0037` runs `0038` to `0041` and then this one.

Revision ID: 0042
Revises: 0037, 0041
Create Date: 2026-12-09
"""

revision = "0042"
down_revision = ("0037", "0041")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
