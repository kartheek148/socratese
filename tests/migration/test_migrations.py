import uuid

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from conftest import downgrade, migrate
from experience_engine.adapters.db.tables import APPEND_ONLY_TABLES, metadata

pytestmark = pytest.mark.migration

EXPECTED_TABLES = {t.name for t in metadata.sorted_tables}


def _tables(engine: sa.Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def _triggers(engine: sa.Engine) -> set[str]:
    with engine.connect() as conn:
        return set(
            conn.execute(sa.text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")).scalars()
        )


def test_upgrade_downgrade_upgrade_on_empty_database(scratch_database: str) -> None:
    engine = sa.create_engine(scratch_database)
    assert _tables(engine) == set()
    migrate(scratch_database)
    assert _tables(engine) == EXPECTED_TABLES
    expected_triggers = {f"{n}_append_only" for n in APPEND_ONLY_TABLES} | {
        "policy_decisions_guard"
    }
    assert expected_triggers <= _triggers(engine)

    downgrade(scratch_database)
    assert _tables(engine) == set() and _triggers(engine) == set()
    with engine.connect() as conn:  # helper functions are dropped as well
        funcs = (
            conn.execute(sa.text("SELECT proname FROM pg_proc WHERE proname LIKE 'ee\\_%'"))
            .scalars()
            .all()
        )
    assert funcs == []

    migrate(scratch_database)
    assert _tables(engine) == EXPECTED_TABLES
    engine.dispose()


def test_migration_matches_table_definitions_no_drift(scratch_database: str) -> None:
    migrate(scratch_database)
    engine = sa.create_engine(scratch_database)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), metadata)
    engine.dispose()
    assert diff == []


def test_schema_enforces_tenant_scoped_foreign_keys_and_checks(scratch_database: str) -> None:
    migrate(scratch_database)
    engine = sa.create_engine(scratch_database)
    insp = inspect(engine)
    for table in ("task_runs", "trace_events", "run_outcomes", "policy_decisions", "learning_jobs"):
        fks = insp.get_foreign_keys(table)
        assert any(fk["constrained_columns"][0] == "tenant_id" for fk in fks), table
    assert any(
        ix["name"] == "ix_outbox_events_pending" and ix["dialect_options"].get("postgresql_where")
        for ix in insp.get_indexes("outbox_events")
    )
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO outbox_events (event_id, tenant_id, type, aggregate_id, payload, "
                "correlation_id, status, attempts, next_attempt_at, created_at) VALUES "
                "(gen_random_uuid(), 't', 'x', 'a', '{}', 'c', 'BOGUS', 0, now(), now())"
            )
        )
    engine.dispose()


def test_populated_database_survives_noop_upgrade_and_downgrade_clears_it(
    scratch_database: str,
) -> None:
    migrate(scratch_database)
    engine = sa.create_engine(scratch_database)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tasks (tenant_id, task_id, spec, spec_hash, created_at) "
                "VALUES ('t', 'k', '{}', 'h', now())"
            )
        )
    migrate(scratch_database)  # already at head: must not touch data
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM tasks")).scalar_one() == 1
    downgrade(scratch_database)  # 0001 is the base schema: downgrade intentionally drops it
    assert _tables(engine) == set()
    engine.dispose()


def test_0005_backfills_acted_true_and_downgrades_cleanly(scratch_database: str) -> None:
    migrate(scratch_database, "0004")
    engine = sa.create_engine(scratch_database)
    run_id = "018f0000-0000-7000-8000-000000000001"
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tasks (tenant_id, task_id, spec, spec_hash, created_at) "
                "VALUES ('t', 'k', '{}', 'h', now())"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO task_runs (run_id, tenant_id, task_id, correlation_id, config_id, "
                "policy_version, runtime_version, model_settings, tags, status, started_at) "
                "VALUES (:r, 't', 'k', 'c', 'cfg', 'p', 'v', '{}', '{}', 'RUNNING', now())"
            ),
            {"r": run_id},
        )
        conn.execute(
            sa.text(
                "INSERT INTO policy_decisions (decision_id, tenant_id, run_id, policy_version, "
                "feature_snapshot, eligible_actions, estimates, selected_action, reason, "
                "created_at) "
                "VALUES (gen_random_uuid(), 't', :r, 'rule-capability/1', '{}', '[]', '{}', "
                "'GENERAL_PLANNING', 'legacy', now())"
            ),
            {"r": run_id},
        )
    migrate(scratch_database)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT acted FROM policy_decisions")).scalar_one() is True
        assert "controller_policies" in set(inspect(engine).get_table_names())
        assert "controller_policies_guard" in _triggers(engine)
    downgrade(scratch_database, "0004")
    with engine.connect() as conn:
        cols = {c["name"] for c in inspect(conn).get_columns("policy_decisions")}
        assert "acted" not in cols
        assert conn.execute(sa.text("SELECT count(*) FROM policy_decisions")).scalar_one() == 1
    assert "controller_policies" not in _tables(engine)
    engine.dispose()


def _insert_policy(conn: sa.Connection, kind: str, version: int) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO controller_policies (version_id, tenant_id, policy_id, version, kind, "
            "state, definition, definition_hash, created_at) VALUES (gen_random_uuid(), 't', 'p', "
            ":v, :k, 'CANDIDATE', '{}', 'h', now())"
        ),
        {"v": version, "k": kind},
    )


def test_0006_allows_the_evidence_driven_kind_and_never_rewrites_history(
    scratch_database: str,
) -> None:
    migrate(scratch_database, "0005")
    engine = sa.create_engine(scratch_database)
    with engine.begin() as conn:
        _insert_policy(conn, "BANDIT", 1)
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 2)  # not allowed before 0006
    migrate(scratch_database)
    with engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 2)
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert_policy(conn, "UNKNOWN_KIND", 3)
    with pytest.raises(sa.exc.DBAPIError, match="not rewriting history"):
        downgrade(scratch_database, "0005")
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM controller_policies")).scalar_one() == 2
    with engine.begin() as conn:  # only with the evidence-driven rows gone can it step back
        conn.execute(sa.text("ALTER TABLE controller_policies DISABLE TRIGGER ALL"))
        conn.execute(sa.text("DELETE FROM controller_policies WHERE kind = 'EVIDENCE_DRIVEN'"))
        conn.execute(sa.text("ALTER TABLE controller_policies ENABLE TRIGGER ALL"))
    downgrade(scratch_database, "0005")
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 4)
    engine.dispose()


def test_0007_adds_the_append_only_drift_transition_table_and_never_rewrites_history(
    scratch_database: str,
) -> None:
    migrate(scratch_database, "0006")
    engine = sa.create_engine(scratch_database)
    assert "controller_drift_transitions" not in _tables(engine)
    with engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 1)
    migrate(scratch_database)
    assert "controller_drift_transitions" in _tables(engine)
    assert "controller_drift_transitions_append_only" in _triggers(engine)
    row = (
        "INSERT INTO controller_drift_transitions (transition_id, tenant_id, policy_id, version, "
        "cell_key, seq, from_state, to_state, trigger, effect, mode, applied, measurements, "
        "n_window, config, config_hash, detector_version, decision_id, created_at) VALUES "
        "(gen_random_uuid(), 't', 'p', :v, 'c', :seq, :f, :to, 'SUCCESS_DEGRADATION', 'MONITOR', "
        "'SHADOW', false, '{}', 20, '{}', 'h', 'drift-monitor/1', 'd-1', now())"
    )
    with engine.begin() as conn:
        conn.execute(sa.text(row), {"v": 1, "seq": 1, "f": "NORMAL", "to": "SUSPECT"})
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # unique (cell, seq)
        conn.execute(sa.text(row), {"v": 1, "seq": 1, "f": "NORMAL", "to": "SUSPECT"})
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # state CHECK
        conn.execute(sa.text(row), {"v": 1, "seq": 2, "f": "NORMAL", "to": "BOGUS"})
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # policy FK
        conn.execute(sa.text(row), {"v": 9, "seq": 1, "f": "NORMAL", "to": "SUSPECT"})
    with pytest.raises(sa.exc.DBAPIError), engine.begin() as conn:  # append-only
        conn.execute(sa.text("UPDATE controller_drift_transitions SET effect = 'X'"))
    with pytest.raises(sa.exc.DBAPIError, match="not rewriting history"):
        downgrade(scratch_database, "0006")
    with engine.connect() as conn:  # nothing was lost by the refused downgrade
        assert (
            conn.execute(sa.text("SELECT count(*) FROM controller_drift_transitions")).scalar_one()
            == 1
        )
        assert conn.execute(sa.text("SELECT count(*) FROM controller_policies")).scalar_one() == 1
    engine.dispose()


def test_0007_downgrades_cleanly_when_no_audit_rows_exist(scratch_database: str) -> None:
    migrate(scratch_database)
    engine = sa.create_engine(scratch_database)
    downgrade(scratch_database, "0006")
    assert "controller_drift_transitions" not in _tables(engine)
    assert "controller_policies" in _tables(engine)  # 0006 and earlier are intact
    migrate(scratch_database)  # and it can be re-applied
    assert "controller_drift_transitions" in _tables(engine)
    engine.dispose()


def test_0008_adds_append_only_revalidation_tables_and_never_rewrites_history(
    scratch_database: str,
) -> None:
    migrate(scratch_database, "0007")
    engine = sa.create_engine(scratch_database)
    for name in ("controller_revalidation_transitions", "controller_revalidation_trials"):
        assert name not in _tables(engine)
    with engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 1)
    migrate(scratch_database)
    for name in ("controller_revalidation_transitions", "controller_revalidation_trials"):
        assert name in _tables(engine)
        assert f"{name}_append_only" in _triggers(engine)
    transition = (
        "INSERT INTO controller_revalidation_transitions (transition_id, tenant_id, policy_id, "
        "version, cell_key, episode, cycle, seq, from_state, to_state, trigger, reason, strategy, "
        "measurements, detail, facts, rebase, n_trials, n_unverified, tokens_cycle, anchor, "
        "params_hash, config, applied, log_version, created_at) VALUES (gen_random_uuid(), 't', "
        "'p', :v, 'c', 1, 0, :seq, :f, :to, :trig, 'PERFORMANCE_DEGRADATION', 'FIXED', '{}', '[]', "
        "'{}', '{}', 0, 0, 0, 'a', 'h', '{}', true, 'revalidation/1', now())"
    )
    ok = {"v": 1, "seq": 1, "f": None, "to": "QUARANTINED", "trig": "CASE_OPENED"}
    with engine.begin() as conn:  # a case opens from no state
        conn.execute(sa.text(transition), ok)
    for bad in (
        {**ok},  # unique (cell, seq)
        {**ok, "seq": 2, "to": "RECOVERING"},  # not a case state
        {**ok, "seq": 2, "trig": "TIMER_ELAPSED"},  # there is no such trigger
        {**ok, "seq": 0},  # sequence starts at 1
        {**ok, "seq": 2, "v": 9},  # tenant-scoped policy FK
    ):
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            conn.execute(sa.text(transition), bad)
    with pytest.raises(sa.exc.DBAPIError), engine.begin() as conn:  # append-only
        conn.execute(sa.text("UPDATE controller_revalidation_transitions SET reason = 'UNKNOWN'"))
    with pytest.raises(sa.exc.DBAPIError, match="not rewriting history"):
        downgrade(scratch_database, "0007")
    with engine.connect() as conn:  # the refused downgrade lost nothing
        assert (
            conn.execute(
                sa.text("SELECT count(*) FROM controller_revalidation_transitions")
            ).scalar_one()
            == 1
        )
        assert conn.execute(sa.text("SELECT count(*) FROM controller_policies")).scalar_one() == 1
    engine.dispose()


def test_0008_downgrades_cleanly_when_no_audit_rows_exist(scratch_database: str) -> None:
    migrate(scratch_database)
    engine = sa.create_engine(scratch_database)
    downgrade(scratch_database, "0007")
    assert "controller_revalidation_trials" not in _tables(engine)
    assert "controller_drift_transitions" in _tables(engine)  # 0007 and earlier are intact
    migrate(scratch_database)
    assert "controller_revalidation_trials" in _tables(engine)
    engine.dispose()


# ---- 0009: recovery evidence semantics (M6.4 Phase 1) --------------------------------------
_RV_TRANSITION = (
    "INSERT INTO controller_revalidation_transitions (transition_id, tenant_id, policy_id, "
    "version, cell_key, episode, cycle, seq, from_state, to_state, trigger, reason, strategy, "
    "measurements, detail, facts, rebase, {gates_col} n_trials, n_unverified, tokens_cycle, "
    "anchor, params_hash, config, applied, log_version, created_at) VALUES (gen_random_uuid(), "
    "'t', 'p', 1, 'c', 1, 0, :seq, :f, :to, :trig, 'PERFORMANCE_DEGRADATION', 'FIXED', '{{}}', "
    "'[]', '{{}}', '{{}}', {gates_val} 0, 0, 0, 'a', :h, CAST(:cfg AS jsonb), true, "
    "'revalidation/1', now())"
)
_RV_TRIAL = (
    "INSERT INTO controller_revalidation_trials (trial_id, tenant_id, policy_id, version, "
    "cell_key, episode, cycle, stage, ordinal, anchor, task_ref, verdict, tokens, {extra_cols} "
    "observed_at, accepted, created_at) VALUES (gen_random_uuid(), 't', 'p', 1, 'c', 1, 0, "
    "'EVIDENCE', :o, 'a', 'x', :verdict, 1, {extra_vals} now(), true, now())"
)
_PASSING = (
    '{"eligible": true, "policy_version": "m6.4-gates-v1", "failed_gates": [], '
    '"passed_gates": ["evidence_presence"], "evidence_ids": ["c|e1|c0|E0"], "config_hash": "h"}'
)


def _transition(
    conn: sa.Connection,
    seq: int,
    to: str,
    trig: str,
    *,
    gates: str | None,
    config: str = "{}",
    from_state: str | None = "RECOVERY_CANDIDATE",
) -> None:
    sql = _RV_TRANSITION.format(
        gates_col="" if gates is None else "gates,",
        gates_val="" if gates is None else "CAST(:g AS jsonb),",
    )
    params: dict[str, object] = {"seq": seq, "f": from_state, "to": to, "trig": trig, "h": "h",
                                 "cfg": config}  # fmt: skip
    if gates is not None:
        params["g"] = gates
    conn.execute(sa.text(sql), params)


def _trial(conn: sa.Connection, o: int, verdict: str, *, origin: str | None = None,
           provenance: str | None = None) -> None:  # fmt: skip
    cols, vals, params = "", "", {"o": o, "verdict": verdict}
    if origin is not None:
        cols, vals = cols + "timeout_origin,", vals + ":origin,"
        params["origin"] = origin
    if provenance is not None:
        cols, vals = cols + "provenance,", vals + "CAST(:prov AS jsonb),"
        params["prov"] = provenance
    conn.execute(sa.text(_RV_TRIAL.format(extra_cols=cols, extra_vals=vals)), params)


def test_0009_widens_the_revalidation_tables_and_keeps_every_earlier_row_valid(
    scratch_database: str,
) -> None:
    migrate(scratch_database, "0008")
    engine = sa.create_engine(scratch_database)
    with engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 1)
        _transition(conn, 1, "RECOVERED", "CONFIRMED", gates=None)  # an M6.3 restoration
        _trial(conn, 0, "TIMEOUT")  # an M6.3 trial: no origin, no provenance
    migrate(scratch_database)
    cols = {c["name"] for c in inspect(engine).get_columns("controller_revalidation_transitions")}
    assert "gates" in cols
    trial_cols = {c["name"] for c in inspect(engine).get_columns("controller_revalidation_trials")}
    assert {"timeout_origin", "provenance"} <= trial_cols
    with engine.connect() as conn:  # the old rows are unchanged and carry explicit empty values
        assert conn.execute(
            sa.text("SELECT gates = '{}'::jsonb FROM controller_revalidation_transitions")
        ).scalar_one()
        row = conn.execute(
            sa.text(
                "SELECT timeout_origin, provenance = '{}'::jsonb "
                "FROM controller_revalidation_trials"
            )
        ).one()
        assert row == (None, True)
    with engine.begin() as conn:  # the new vocabulary
        _trial(conn, 1, "INFRASTRUCTURE_FAILURE", origin="INFRASTRUCTURE")
        _trial(conn, 2, "INFRASTRUCTURE_FAILURE")
        _trial(conn, 3, "EXECUTION_INCOMPLETE")
        _trial(conn, 4, "TIMEOUT", origin="CAPABILITY", provenance='{"executor_id": "e"}')
        _transition(conn, 2, "REVALIDATING", "SUSPENDED", gates=None, from_state="REVALIDATING")
        for seq, trig in enumerate(("OUTAGE_PROBE", "RESUMED", "SUSPENSION_TIMEOUT",
                                    "EVIDENCE_EXPIRED"), start=3):  # fmt: skip
            _transition(conn, seq, "REVALIDATING", trig, gates=None, from_state="REVALIDATING")
    for bad in (
        lambda c: _trial(c, 10, "TIMEOUT", origin="INFRASTRUCTURE"),  # an infrastructure timeout
        lambda c: _trial(c, 10, "INFRASTRUCTURE_FAILURE", origin="CAPABILITY"),
        lambda c: _trial(c, 10, "SUCCESS", origin="CAPABILITY"),
        lambda c: _trial(c, 10, "MAYBE"),
        lambda c: _trial(c, 10, "SUCCESS", provenance="[]"),  # provenance is a document
        lambda c: _transition(c, 10, "REVALIDATING", "TIMER_ELAPSED", gates=None),
        lambda c: _transition(c, 10, "REVALIDATING", "SUSPENDED", gates="[]"),
    ):
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            bad(conn)
    with pytest.raises(sa.exc.DBAPIError), engine.begin() as conn:  # still append-only
        conn.execute(sa.text("UPDATE controller_revalidation_trials SET tokens = 2"))
    engine.dispose()


def test_0009_lets_the_database_itself_refuse_a_recovery_without_a_passing_gate_report(
    scratch_database: str,
) -> None:
    migrate(scratch_database)
    engine = sa.create_engine(scratch_database)
    with engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 1)
    gated = '{"recovery": {"gates_version": "m6.4-gates-v1"}}'
    passing = _PASSING
    recovered = {"to": "RECOVERED", "trig": "CONFIRMED"}
    refused = {
        "no report": "{}",
        "not eligible": passing.replace("true", "false"),
        "a failed gate listed": passing.replace('"failed_gates": []', '"failed_gates": ["x"]'),
        "no passed gate": passing.replace(
            '"passed_gates": ["evidence_presence"]', '"passed_gates": []'
        ),
        "no evidence": passing.replace('"evidence_ids": ["c|e1|c0|E0"]', '"evidence_ids": []'),
        "no policy version": passing.replace("m6.4-gates-v1", ""),
        "another configuration": passing.replace('"config_hash": "h"', '"config_hash": "z"'),
        "eligibility not stated": passing.replace('"eligible": true, ', ""),
        "failed gates not a list": passing.replace('"failed_gates": []', '"failed_gates": "none"'),
        "only a populated payload": '{"eligible": "true", "evidence": [1, 2, 3], "x": "y"}',
    }
    for gates in refused.values():
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            _transition(conn, 1, gates=gates, config=gated, **recovered)  # type: ignore[arg-type]
    with engine.begin() as conn:
        _transition(conn, 1, gates=passing, config=gated, **recovered)  # type: ignore[arg-type]
        # a policy without a recovery block keeps its M6.3 semantics: no report is required
        _transition(conn, 2, gates="{}", config="{}", **recovered)  # type: ignore[arg-type]
        # a gate failure must carry a report that says so
        _transition(conn, 3, "QUARANTINED", "GATE_FAILED",
                    gates=passing.replace("true", "false"), config=gated)  # fmt: skip
    for gates in ("{}", passing):
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            _transition(conn, 9, "QUARANTINED", "GATE_FAILED", gates=gates, config=gated)
    engine.dispose()


def test_0009_downgrades_cleanly_when_only_earlier_vocabulary_is_in_use(
    scratch_database: str,
) -> None:
    migrate(scratch_database, "0008")
    engine = sa.create_engine(scratch_database)
    with engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 1)
        _transition(conn, 1, "RECOVERED", "CONFIRMED", gates=None)
        _trial(conn, 0, "SUCCESS")
    migrate(scratch_database)
    downgrade(scratch_database, "0008")
    cols = {c["name"] for c in inspect(engine).get_columns("controller_revalidation_transitions")}
    assert "gates" not in cols
    with engine.connect() as conn:  # nothing was lost
        for table in ("controller_revalidation_transitions", "controller_revalidation_trials"):
            assert conn.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one() == 1
    migrate(scratch_database)
    assert "gates" in {c["name"] for c in inspect(engine).get_columns(
        "controller_revalidation_transitions")}  # fmt: skip
    engine.dispose()


@pytest.mark.parametrize(
    "write",
    [
        lambda c: _trial(c, 5, "EXECUTION_INCOMPLETE"),
        lambda c: _trial(c, 5, "SUCCESS", provenance='{"executor_id": "e"}'),
        lambda c: _trial(c, 5, "INFRASTRUCTURE_FAILURE", origin="INFRASTRUCTURE"),
        lambda c: _transition(c, 2, "REVALIDATING", "SUSPENDED", gates=None,
                              from_state="REVALIDATING"),
        lambda c: _transition(c, 2, "QUARANTINED", "GATE_FAILED",
                              gates=_PASSING.replace("true", "false")),
    ],
    ids=["new verdict", "provenance", "timeout origin", "new trigger", "gate report"],
)  # fmt: skip
def test_0009_never_rewrites_history(scratch_database: str, write: object) -> None:
    migrate(scratch_database)
    engine = sa.create_engine(scratch_database)
    with engine.begin() as conn:
        _insert_policy(conn, "EVIDENCE_DRIVEN", 1)
        write(conn)  # type: ignore[operator]
    with pytest.raises(sa.exc.DBAPIError, match="not rewriting history"):
        downgrade(scratch_database, "0008")
    with engine.connect() as conn:  # the refused downgrade lost nothing
        total = sum(
            conn.execute(sa.text(f"SELECT count(*) FROM {t}")).scalar_one()
            for t in ("controller_revalidation_transitions", "controller_revalidation_trials")
        )
    assert total == 1
    engine.dispose()


# ---- 0010: automated learning loop (M6.6) -------------------------------------------------

_CYCLE = (
    "INSERT INTO learning_cycles (cycle_id, tenant_id, plane, status, trigger, requested_by, "
    "requested_at, started_at, finished_at, options, summary) VALUES "
    "(:id, :t, :plane, :status, 'API', 'api:key', now(), "
    "CASE WHEN :status = 'REQUESTED' THEN NULL ELSE now() END, "
    "CASE WHEN :status IN ('SUCCEEDED','PARTIAL','FAILED') THEN now() END, '{}', '{}')"
)
_CYCLE_EVENT = (
    "INSERT INTO learning_cycle_events (event_id, tenant_id, cycle_id, seq, stage, outcome, "
    "subject, tokens, wall_ms, detail, correlation_id, created_at) VALUES "
    "(gen_random_uuid(), :t, :cid, :seq, :stage, 'OK', 'cap:x:1', 0, 5, '{}', 'corr', now())"
)


def _cycle(conn: sa.Connection, tenant: str, plane: str, status: str) -> str:
    cid = str(uuid.uuid4())
    conn.execute(sa.text(_CYCLE), {"id": cid, "t": tenant, "plane": plane, "status": status})
    return cid


def test_0010_adds_the_cycle_journal_and_the_database_enforces_its_invariants(
    scratch_database: str,
) -> None:
    migrate(scratch_database, "0009")
    engine = sa.create_engine(scratch_database)
    assert not {"learning_cycles", "learning_cycle_events"} & _tables(engine)
    migrate(scratch_database)
    assert {"learning_cycles", "learning_cycle_events"} <= _tables(engine)
    assert "learning_cycle_events_append_only" in _triggers(engine)

    with engine.begin() as conn:
        running = _cycle(conn, "t1", "LEARNING", "RUNNING")
        _cycle(conn, "t1", "LEARNING", "REQUESTED")
        _cycle(conn, "t1", "EVALUATOR", "RUNNING")  # another plane runs alongside
        _cycle(conn, "t2", "LEARNING", "RUNNING")  # another tenant runs alongside
        _cycle(conn, "t1", "LEARNING", "SUCCEEDED")  # finished history is not limited
        _cycle(conn, "t1", "LEARNING", "SUCCEEDED")
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # one running per plane
        _cycle(conn, "t1", "LEARNING", "RUNNING")
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # one waiting request
        _cycle(conn, "t1", "LEARNING", "REQUESTED")
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # plane CHECK
        _cycle(conn, "t9", "BOGUS", "RUNNING")
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # status CHECK
        _cycle(conn, "t9", "LEARNING", "BOGUS")
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # terminal needs finished_at
        conn.execute(
            sa.text("UPDATE learning_cycles SET status = 'FAILED' WHERE cycle_id = :c"),
            {"c": running},
        )

    with engine.begin() as conn:
        conn.execute(
            sa.text(_CYCLE_EVENT), {"t": "t1", "cid": running, "seq": 1, "stage": "INGEST"}
        )
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # unique (cycle, seq)
        conn.execute(
            sa.text(_CYCLE_EVENT), {"t": "t1", "cid": running, "seq": 1, "stage": "COMPILE"}
        )
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # stage CHECK
        conn.execute(sa.text(_CYCLE_EVENT), {"t": "t1", "cid": running, "seq": 2, "stage": "BOGUS"})
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # tenant-scoped FK
        conn.execute(
            sa.text(_CYCLE_EVENT), {"t": "t2", "cid": running, "seq": 2, "stage": "INGEST"}
        )
    with pytest.raises(sa.exc.DBAPIError), engine.begin() as conn:  # append-only
        conn.execute(sa.text("UPDATE learning_cycle_events SET outcome = 'FAILED'"))
    with pytest.raises(sa.exc.DBAPIError), engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM learning_cycle_events"))

    with pytest.raises(sa.exc.DBAPIError, match="not rewriting history"):
        downgrade(scratch_database, "0009")
    with engine.connect() as conn:  # nothing was lost by the refused downgrade
        assert conn.execute(sa.text("SELECT count(*) FROM learning_cycle_events")).scalar_one() == 1
    engine.dispose()


def test_0010_downgrades_cleanly_when_no_cycle_exists(scratch_database: str) -> None:
    migrate(scratch_database)
    engine = sa.create_engine(scratch_database)
    downgrade(scratch_database, "0009")
    assert not {"learning_cycles", "learning_cycle_events"} & _tables(engine)
    assert "controller_revalidation_trials" in _tables(engine)  # 0009 and earlier are intact
    migrate(scratch_database)
    assert {"learning_cycles", "learning_cycle_events"} <= _tables(engine)
    engine.dispose()
