"""Create the resumeable correction jobs table.

Revision ID: 0004_add_correction_jobs
Revises: 0003_create_analysis_corrections
Create Date: 2026-10-31 00:00:00.000000

This revision is strictly additive: it only creates ``correction_jobs`` and
its indexes. No existing table, column, constraint, or row is altered. The
portable SQLAlchemy types keep the migration valid for PostgreSQL and the local
SQLite development database.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "0004_add_correction_jobs"
down_revision = "0003_create_analysis_corrections"
branch_labels = None
depends_on = None

_TABLE = "correction_jobs"

_INDEXES = (
    ("ix_correction_jobs_analysis_id", ["analysis_id"]),
    ("ix_correction_jobs_user_id", ["user_id"]),
    ("ix_correction_jobs_status", ["status"]),
)


def upgrade() -> None:
    """Create the correction jobs table and its indexes."""
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("analysis_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("user_id", sa.String(length=128), nullable=True),
        sa.Column("language", sa.String(length=20), nullable=False),
        sa.Column("file", sa.String(length=500), nullable=True),
        sa.Column("source_code", sa.Text(), nullable=False),
        sa.Column("current_code", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'queued'"),
        ),
        sa.Column(
            "iteration",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "max_iterations",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("3"),
        ),
        sa.Column(
            "budget_seconds",
            sa.Float(),
            nullable=False,
            server_default=sa.text("80.0"),
        ),
        sa.Column("targets", sa.JSON(), nullable=True),
        sa.Column("baseline", sa.JSON(), nullable=True),
        sa.Column("remaining", sa.JSON(), nullable=True),
        sa.Column("iterations", sa.JSON(), nullable=True),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column(
            "lease_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["analysis_id"],
            ["analyses.id"],
            name="fk_correction_jobs_analysis_id",
            ondelete="CASCADE",
        ),
    )

    for name, columns in _INDEXES:
        op.create_index(name, _TABLE, columns)


def downgrade() -> None:
    """Drop the correction jobs table and its indexes."""
    for name, _columns in reversed(_INDEXES):
        op.drop_index(name, table_name=_TABLE)
    op.drop_table(_TABLE)
