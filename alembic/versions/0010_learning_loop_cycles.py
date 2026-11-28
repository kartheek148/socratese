"""automated learning loop: cycle journal and its audited actions (M6.6)

Revision ID: 0010
Revises: 0009

Two new tables, no change to existing ones. `learning_cycles` is the work queue and run record of
the learning and evaluator planes (status moves in place; partial unique indexes allow at most one
RUNNING cycle and one waiting REQUESTED cycle per tenant and plane, so concurrency is enforced by
the database). `learning_cycle_events` is the append-only audit trail of what a cycle did to which
subject. Rows are tenant scoped. The downgrade refuses while any cycle exists (history is not
rewritten).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CYCLES = "learning_cycles"
EVENTS = "learning_cycle_events"

STAGES = (
    "INGEST", "COMPILE", "BUILD_MEMORY", "VALIDATE", "SHADOW", "CANARY", "ACTIVATE", "ROLLBACK",
)  # fmt: skip


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ",".join(f"'{x}'" for x in values) + ")"


def upgrade() -> None:
    op.create_table(
        CYCLES,
        sa.Column("cycle_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("plane", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("requested_by", sa.Text(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("policy_hash", sa.Text(), server_default="", nullable=False),
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(status = 'REQUESTED') = (started_at IS NULL)",
            name=op.f("ck_learning_cycles_started_iff_not_requested"),
        ),
        sa.CheckConstraint(
            "(status IN ('SUCCEEDED','PARTIAL','FAILED')) = (finished_at IS NOT NULL)",
            name=op.f("ck_learning_cycles_finished_iff_terminal"),
        ),
        sa.CheckConstraint(
            _in("plane", ("LEARNING", "EVALUATOR")), name=op.f("ck_learning_cycles_plane")
        ),
        sa.CheckConstraint(
            _in("status", ("REQUESTED", "RUNNING", "SUCCEEDED", "PARTIAL", "FAILED")),
            name=op.f("ck_learning_cycles_status"),
        ),
        sa.CheckConstraint(
            _in("trigger", ("SCHEDULE", "API", "MANUAL")), name=op.f("ck_learning_cycles_trigger")
        ),
        sa.PrimaryKeyConstraint("cycle_id", name=op.f("pk_learning_cycles")),
        sa.UniqueConstraint(
            "tenant_id", "cycle_id", name=op.f("uq_learning_cycles_tenant_id_cycle_id")
        ),
    )
    op.create_index(
        "ix_learning_cycles_tenant_id_requested_at",
        CYCLES,
        ["tenant_id", "requested_at"],
        unique=False,
    )
    for status, name in (("REQUESTED", "one_requested"), ("RUNNING", "one_running")):
        op.create_index(
            f"uq_learning_cycles_{name}",
            CYCLES,
            ["tenant_id", "plane"],
            unique=True,
            postgresql_where=sa.text(f"status = '{status}'"),
        )
    op.create_table(
        EVENTS,
        sa.Column("event_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("cycle_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column("wall_ms", sa.Integer(), nullable=False),
        sa.Column("detail", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("correlation_id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            _in("outcome", ("OK", "SKIPPED", "BLOCKED", "FAILED")),
            name=op.f("ck_learning_cycle_events_outcome"),
        ),
        sa.CheckConstraint(_in("stage", STAGES), name=op.f("ck_learning_cycle_events_stage")),
        sa.CheckConstraint(
            "seq >= 1 AND tokens >= 0 AND wall_ms >= 0",
            name=op.f("ck_learning_cycle_events_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "cycle_id"],
            [f"{CYCLES}.tenant_id", f"{CYCLES}.cycle_id"],
            name=op.f("fk_learning_cycle_events_tenant_id_cycle_id"),
        ),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_learning_cycle_events")),
        sa.UniqueConstraint("cycle_id", "seq", name=op.f("uq_learning_cycle_events_cycle_id_seq")),
    )
    op.create_index(
        "ix_learning_cycle_events_subject",
        EVENTS,
        ["tenant_id", "subject", "stage", "outcome"],
        unique=False,
    )
    op.execute(
        f"CREATE TRIGGER {EVENTS}_append_only BEFORE UPDATE OR DELETE ON {EVENTS} "
        "FOR EACH ROW EXECUTE FUNCTION ee_reject_mutation()"
    )


def downgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM {CYCLES}) THEN
            RAISE EXCEPTION '{CYCLES} holds audit rows; not rewriting history';
          END IF;
        END $$
        """
    )
    op.drop_index("ix_learning_cycle_events_subject", table_name=EVENTS)
    op.drop_table(EVENTS)
    op.drop_index("uq_learning_cycles_one_running", table_name=CYCLES)
    op.drop_index("uq_learning_cycles_one_requested", table_name=CYCLES)
    op.drop_index("ix_learning_cycles_tenant_id_requested_at", table_name=CYCLES)
    op.drop_table(CYCLES)
