"""Join the two heads 0037 and 0041 into one (no schema change).

0037 (help questions, DC-89) and 0038 (offices, DC-75, followed by 0039-0041) were both
written on top of 0036 and merged into develop on the same day, leaving two heads. This
revision only joins them, so the chain has a single head again. A database that already
ran either branch upgrades through it unchanged.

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
