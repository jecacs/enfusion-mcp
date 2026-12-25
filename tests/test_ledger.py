from __future__ import annotations

import multiprocessing
import os
import sqlite3
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Literal

import pytest

from enfusion_mcp.ledger import (
    DATABASE_FILENAME,
    SCHEMA_VERSION,
    InvalidOperationTransitionError,
    Ledger,
    OperationConflictError,
    OperationRetiredError,
    OperationState,
    PlanExpiredError,
    PlanValidationError,
    RetirementConflictError,
    RetirementEvidence,
    SchemaVersionError,
    StateDirectoryError,
    TargetOperationConflictError,
    canonical_plan_json,
    plan_digest,
)
from enfusion_mcp.locking import LockMode, TargetLockManager, TargetScope

_KEY_ONE = "11111111-1111-4111-8111-111111111111"
_KEY_TWO = "22222222-2222-4222-8222-222222222222"
_CREATED = datetime(2020, 1, 1, tzinfo=UTC)
_EXPIRES = datetime(2100, 1, 1, tzinfo=UTC)
_WORLD = "$myaddon:world.ent"


def _new_ledger(root: Path) -> Ledger:
    return Ledger(root / "state", allowed_root=root)


def _plan_payload(*, seed: int = 0) -> dict[str, object]:
    return {
        "algorithmVersion": "pcg32-v1",
        "count": 8,
        "seed": seed,
        "worldPath": _WORLD,
    }


def _stored_plan(ledger: Ledger, *, seed: int = 0) -> str:
    return ledger.save_plan(
        _plan_payload(seed=seed), created_at=_CREATED, expires_at=_EXPIRES
    ).plan_id


def _leave_operation_sending(
    root_text: str,
    state_text: str,
    plan_id: str,
    idempotency_key: str,
) -> None:
    root = Path(root_text)
    ledger = Ledger(Path(state_text), allowed_root=root)
    operation = ledger.bind_operation(
        plan_id=plan_id,
        idempotency_key=idempotency_key,
        now=datetime(2025, 1, 1, tzinfo=UTC),
    )
    ledger.transition_operation(operation.operation_id, OperationState.SENDING)


def _race_operation_binding(
    root_text: str,
    state_text: str,
    plan_id: str,
    idempotency_key: str,
    connection: Connection,
) -> None:
    ledger = Ledger(Path(state_text), allowed_root=Path(root_text))
    connection.send("ready")
    connection.recv()
    try:
        operation = ledger.bind_operation(
            plan_id=plan_id,
            idempotency_key=idempotency_key,
            now=datetime(2025, 1, 1, tzinfo=UTC),
        )
    except OperationConflictError:
        connection.send(("conflict", idempotency_key))
    else:
        connection.send(("bound", operation.operation_id))
    finally:
        connection.close()


def _race_fresh_ledger(root: Path, connection: Connection) -> None:
    with connection:
        connection.send("ready")
        connection.recv()
        ledger = _new_ledger(root)
        connection.send((ledger.quick_check(), _stored_plan(ledger)))


def _leave_unsupported_wal(database: Path) -> None:
    connection = sqlite3.connect(database)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA wal_autocheckpoint = 0")
    connection.execute("PRAGMA user_version = 77")
    connection.commit()
    # Leave committed data in the WAL like a writer that exited abruptly.
    os._exit(0)


def test_canonical_plan_json_and_digest_are_stable_utf8() -> None:
    first = canonical_plan_json({"я": "куст 🌿", "a": [2, 1], "seed": 0})
    second = canonical_plan_json({"seed": 0, "a": [2, 1], "я": "куст 🌿"})

    assert first == second
    assert first == '{"a":[2,1],"seed":0,"я":"куст 🌿"}'
    assert plan_digest(first) == plan_digest(second)
    assert len(plan_digest(first)) == 64


def test_canonical_plan_json_rejects_lone_unicode_surrogate() -> None:
    with pytest.raises(PlanValidationError, match="not finite JSON"):
        canonical_plan_json({"name": "\ud800"})


@pytest.mark.parametrize(
    "invalid",
    [
        '{"b":1, "a":2}',
        '{"a":NaN}',
        '{"a":1,"a":2}',
        "[]",
    ],
)
def test_store_plan_rejects_noncanonical_or_nonfinite_json(tmp_path: Path, invalid: str) -> None:
    ledger = _new_ledger(tmp_path)

    with pytest.raises(PlanValidationError):
        ledger.store_plan(
            canonical_json=invalid,
            created_at=_CREATED,
            expires_at=_EXPIRES,
        )


def test_private_state_directory_database_and_schema_are_durable(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)

    state_mode = stat.S_IMODE((tmp_path / "state").stat().st_mode)
    database_mode = stat.S_IMODE((tmp_path / "state" / DATABASE_FILENAME).stat().st_mode)
    assert state_mode & 0o077 == 0
    assert database_mode & 0o077 == 0
    assert ledger.quick_check()

    reopened = _new_ledger(tmp_path)
    assert reopened.get_plan(plan_id).canonical_json == canonical_plan_json(_plan_payload())
    assert reopened.quick_check()


def test_state_location_must_be_absolute_contained_private_and_not_symlink(
    tmp_path: Path,
) -> None:
    with pytest.raises(StateDirectoryError, match="absolute"):
        Ledger(Path(".state"), allowed_root=tmp_path)

    outside = tmp_path.parent / f"{tmp_path.name}-outside-state"
    with pytest.raises(StateDirectoryError, match="escapes"):
        Ledger(outside, allowed_root=tmp_path)

    insecure = tmp_path / "insecure"
    insecure.mkdir(mode=0o755)
    insecure.chmod(0o755)
    with pytest.raises(StateDirectoryError, match="group/other"):
        Ledger(insecure, allowed_root=tmp_path)

    real_state = tmp_path / "real-state"
    real_state.mkdir(mode=0o700)
    linked_state = tmp_path / "linked-state"
    linked_state.symlink_to(real_state, target_is_directory=True)
    with pytest.raises(StateDirectoryError, match="symlink"):
        Ledger(linked_state, allowed_root=tmp_path)


def test_database_symlink_is_rejected(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    database = ledger.database_path
    database.unlink()
    decoy = tmp_path / "decoy.sqlite3"
    decoy.touch(mode=0o600)
    database.symlink_to(decoy)

    with pytest.raises(StateDirectoryError, match="database"):
        _new_ledger(tmp_path)


def test_identical_plan_repeat_preserves_original_ttl_and_applied_state(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    original = ledger.save_plan(_plan_payload(), created_at=_CREATED, expires_at=_EXPIRES)
    operation = ledger.bind_operation(
        plan_id=original.plan_id,
        idempotency_key=_KEY_ONE,
        now=datetime(2025, 1, 1, tzinfo=UTC),
    )
    ledger.transition_operation(operation.operation_id, OperationState.SENDING)
    ledger.transition_operation(operation.operation_id, OperationState.APPLIED)

    repeated = ledger.save_plan(
        _plan_payload(),
        created_at=_CREATED + timedelta(days=1),
        expires_at=_EXPIRES + timedelta(days=1),
    )

    assert repeated.plan_id == original.plan_id
    assert repeated.created_at == original.created_at
    assert repeated.expires_at == original.expires_at
    assert repeated.state is OperationState.APPLIED


def test_plan_hash_and_timestamp_validation_happen_before_insert(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    canonical = canonical_plan_json(_plan_payload())

    with pytest.raises(PlanValidationError, match="does not match"):
        ledger.store_plan(
            canonical_json=canonical,
            plan_id="0" * 64,
            created_at=_CREATED,
            expires_at=_EXPIRES,
        )
    with pytest.raises(PlanValidationError, match="later"):
        ledger.store_plan(
            canonical_json=canonical,
            created_at=_CREATED,
            expires_at=_CREATED,
        )
    with pytest.raises(PlanValidationError, match="timezone-aware"):
        ledger.store_plan(
            canonical_json=canonical,
            created_at=datetime(2020, 1, 1),
            expires_at=_EXPIRES,
        )


def test_operation_binding_is_unique_and_operation_id_is_the_uuid(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    first_plan = _stored_plan(ledger)
    second_plan = _stored_plan(ledger, seed=1)

    first = ledger.bind_operation(
        plan_id=first_plan,
        idempotency_key=_KEY_ONE,
        now=datetime(2025, 1, 1, tzinfo=UTC),
    )
    repeat = ledger.bind_operation(
        plan_id=first_plan,
        idempotency_key=_KEY_ONE,
        now=datetime(2025, 1, 2, tzinfo=UTC),
    )

    assert first == repeat
    assert first.operation_id == _KEY_ONE
    assert first.idempotency_key == _KEY_ONE
    with pytest.raises(OperationConflictError, match="another plan"):
        ledger.bind_operation(
            plan_id=second_plan,
            idempotency_key=_KEY_ONE,
            now=datetime(2025, 1, 1, tzinfo=UTC),
        )
    with pytest.raises(OperationConflictError, match="already bound"):
        ledger.bind_operation(
            plan_id=first_plan,
            idempotency_key=_KEY_TWO,
            now=datetime(2025, 1, 1, tzinfo=UTC),
        )


@pytest.mark.parametrize(
    "invalid_key",
    [
        "11111111-1111-4111-8111-11111111111Z",
        "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA",
        "{11111111-1111-4111-8111-111111111111}",
        "00000000-0000-0000-0000-000000000000",
    ],
)
def test_idempotency_key_is_a_strict_canonical_uuid(tmp_path: Path, invalid_key: str) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)

    with pytest.raises(OperationConflictError, match="UUID"):
        ledger.bind_operation(
            plan_id=plan_id,
            idempotency_key=invalid_key,
            now=datetime(2025, 1, 1, tzinfo=UTC),
        )


def test_expired_plan_cannot_be_bound(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    plan = ledger.save_plan(
        _plan_payload(),
        created_at=datetime(2025, 1, 1, tzinfo=UTC),
        expires_at=datetime(2025, 1, 2, tzinfo=UTC),
    )

    with pytest.raises(PlanExpiredError):
        ledger.bind_operation(
            plan_id=plan.plan_id,
            idempotency_key=_KEY_ONE,
            now=datetime(2025, 1, 2, tzinfo=UTC),
        )


def test_state_machine_mirrors_plan_state_and_audits_transitions(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)
    operation = ledger.bind_operation(
        plan_id=plan_id,
        idempotency_key=_KEY_ONE,
        now=datetime(2025, 1, 1, tzinfo=UTC),
    )

    sending = ledger.transition_operation(
        operation.operation_id,
        OperationState.SENDING,
        expected_state=OperationState.PLANNED,
    )
    unknown = ledger.transition_operation(
        operation.operation_id,
        OperationState.UNKNOWN,
        detail="response lost after send",
    )
    applied = ledger.transition_operation(operation.operation_id, OperationState.APPLIED)

    assert sending.state is OperationState.SENDING
    assert unknown.state is OperationState.UNKNOWN
    assert applied.state is OperationState.APPLIED
    assert ledger.get_plan(plan_id).state is OperationState.APPLIED
    assert ledger.operation_events(operation.operation_id) == (
        ("PLANNED", "SENDING", None),
        ("SENDING", "UNKNOWN", "response lost after send"),
        ("UNKNOWN", "APPLIED", None),
    )
    with pytest.raises(InvalidOperationTransitionError):
        ledger.transition_operation(operation.operation_id, OperationState.SENDING)


def test_operation_state_enum_contains_the_complete_fail_closed_vocabulary() -> None:
    assert {state.value for state in OperationState} == {
        "PLANNED",
        "SENDING",
        "UNKNOWN",
        "APPLIED",
        "PARTIAL",
        "ENTITY_CONFLICT",
        "ROLLBACK_VERIFIED",
        "ROLLBACK_FAILED",
        "UNDONE",
        "PRE_SEND_FAILED",
    }


def test_second_live_ledger_does_not_recover_another_live_sender(tmp_path: Path) -> None:
    first_ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(first_ledger)
    operation = first_ledger.bind_operation(
        plan_id=plan_id,
        idempotency_key=_KEY_ONE,
        now=datetime(2025, 1, 1, tzinfo=UTC),
    )
    first_ledger.transition_operation(operation.operation_id, OperationState.SENDING)

    second_ledger = _new_ledger(tmp_path)

    assert second_ledger.recovered_operations == 0
    assert second_ledger.get_operation(operation.operation_id).state is OperationState.SENDING


def test_process_restart_recovers_orphaned_sending_as_unknown(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)
    context = multiprocessing.get_context("spawn")
    process = context.Process(
        target=_leave_operation_sending,
        args=(str(tmp_path), str(ledger.state_dir), plan_id, _KEY_ONE),
    )
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 0

    restarted = _new_ledger(tmp_path)

    assert restarted.recovered_operations == 1
    recovered = restarted.get_operation(_KEY_ONE)
    assert recovered.state is OperationState.UNKNOWN
    assert restarted.get_plan(plan_id).state is OperationState.UNKNOWN
    assert "sender process exited" in (recovered.detail or "")
    assert restarted.operation_events(_KEY_ONE)[-1][:2] == ("SENDING", "UNKNOWN")


def test_two_processes_cannot_bind_different_keys_to_one_plan(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)
    context = multiprocessing.get_context("spawn")
    parent_one, child_one = context.Pipe()
    parent_two, child_two = context.Pipe()
    first = context.Process(
        target=_race_operation_binding,
        args=(str(tmp_path), str(ledger.state_dir), plan_id, _KEY_ONE, child_one),
    )
    second = context.Process(
        target=_race_operation_binding,
        args=(str(tmp_path), str(ledger.state_dir), plan_id, _KEY_TWO, child_two),
    )
    first.start()
    second.start()
    child_one.close()
    child_two.close()
    assert parent_one.recv() == "ready"
    assert parent_two.recv() == "ready"
    parent_one.send("go")
    parent_two.send("go")
    results = {parent_one.recv(), parent_two.recv()}
    first.join(timeout=10)
    second.join(timeout=10)
    parent_one.close()
    parent_two.close()

    assert first.exitcode == 0
    assert second.exitcode == 0
    assert {result[0] for result in results} == {"bound", "conflict"}
    stored = ledger.get_operation_for_plan(plan_id)
    assert stored is not None
    assert stored.operation_id in {_KEY_ONE, _KEY_TWO}


def test_sqlite_constraints_make_plan_payload_and_operation_binding_immutable(
    tmp_path: Path,
) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)
    ledger.bind_operation(
        plan_id=plan_id,
        idempotency_key=_KEY_ONE,
        now=datetime(2025, 1, 1, tzinfo=UTC),
    )

    connection = sqlite3.connect(ledger.database_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="immutable plan"):
            connection.execute(
                "UPDATE plans SET canonical_json = ? WHERE plan_id = ?", ("{}", plan_id)
            )
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="operation binding"):
            connection.execute(
                "UPDATE operations SET idempotency_key = ? WHERE operation_id = ?",
                (_KEY_TWO, _KEY_ONE),
            )
    finally:
        connection.close()


def test_unknown_schema_version_fails_closed(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    database = state / DATABASE_FILENAME
    database.touch(mode=0o600)
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")
        connection.execute("INSERT INTO unrelated VALUES ('preserve me')")
        connection.execute("PRAGMA user_version = 77")
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    original = database.read_bytes()

    with pytest.raises(SchemaVersionError, match="unsupported"):
        _new_ledger(tmp_path)

    assert database.read_bytes() == original
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_unknown_schema_is_not_checkpointed_on_refusal(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    database = state / DATABASE_FILENAME
    database.touch(mode=0o600)
    wal = state / f"{DATABASE_FILENAME}-wal"
    context = multiprocessing.get_context("spawn")
    process = context.Process(target=_leave_unsupported_wal, args=(database,))
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 0
    original = (database.read_bytes(), wal.read_bytes())

    with pytest.raises(SchemaVersionError, match="77 is unsupported"):
        _new_ledger(tmp_path)

    assert (database.read_bytes(), wal.read_bytes()) == original


@pytest.mark.parametrize("version", [1, 2, SCHEMA_VERSION])
@pytest.mark.parametrize("defect", ["missing_columns", "missing_unique_key"])
def test_malformed_schema_lookalike_is_not_changed(
    tmp_path: Path, version: int, defect: str
) -> None:
    ledger = _new_ledger(tmp_path)
    database = ledger.database_path
    with closing(sqlite3.connect(database)) as connection, connection:
        assert connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0] == "delete"
        if version < SCHEMA_VERSION:
            connection.execute("DROP TABLE operation_retirements")
        if version == 1:
            connection.execute("DROP TABLE operation_targets")
        connection.execute(f"PRAGMA user_version = {version}")
        connection.execute("UPDATE schema_metadata SET version = ?", (version,))
        table, trigger = (
            connection.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()[
                0
            ]
            for name in ("operations", "operation_binding_immutable")
        )
        connection.execute("DROP TABLE operations")
        if defect == "missing_columns":
            connection.execute("CREATE TABLE operations (unrelated TEXT)")
        else:
            connection.execute(
                table.replace(
                    "idempotency_key TEXT NOT NULL UNIQUE", "idempotency_key TEXT NOT NULL"
                )
            )
            connection.execute(trigger)
    original = database.read_bytes()

    with pytest.raises(SchemaVersionError, match="invalid operations definition"):
        _new_ledger(tmp_path)

    assert database.read_bytes() == original
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert connection.execute("PRAGMA user_version").fetchone()[0] == version


@pytest.mark.parametrize("process_count", [2, 8])
def test_fresh_database_open_is_serialized_across_processes(
    tmp_path: Path, process_count: int
) -> None:
    context = multiprocessing.get_context("spawn")
    parents: list[Connection] = []
    processes = []
    try:
        for _ in range(process_count):
            parent, child = context.Pipe()
            process = context.Process(target=_race_fresh_ledger, args=(tmp_path, child))
            process.start()
            child.close()
            parents.append(parent)
            processes.append(process)
        for parent in parents:
            assert parent.poll(10)
            assert parent.recv() == "ready"
        for parent in parents:
            parent.send("go")
        results = set()
        for parent in parents:
            assert parent.poll(10)
            results.add(parent.recv())
        for process in processes:
            process.join(timeout=10)
            assert process.exitcode == 0
        assert results == {(True, plan_digest(canonical_plan_json(_plan_payload())))}
        assert _new_ledger(tmp_path).count_plans() == 1
    finally:
        for parent in parents:
            parent.close()
        for process in processes:
            if process.is_alive():
                process.kill()
                process.join(timeout=5)


def test_database_owner_matches_current_user(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)

    assert ledger.database_path.stat().st_uid == os.geteuid()


@pytest.mark.parametrize(
    "state",
    [
        OperationState.SENDING,
        OperationState.UNKNOWN,
        OperationState.PARTIAL,
        OperationState.ROLLBACK_FAILED,
        OperationState.ENTITY_CONFLICT,
    ],
)
def test_send_claim_atomically_blocks_unresolved_same_endpoint(
    tmp_path: Path, state: OperationState
) -> None:
    ledger = _new_ledger(tmp_path)
    first = _stored_plan(ledger, seed=1)
    second = _stored_plan(ledger, seed=2)
    ledger.bind_operation(plan_id=first, idempotency_key=_KEY_ONE)
    ledger.bind_operation(plan_id=second, idempotency_key=_KEY_TWO)
    ledger.transition_operation(_KEY_ONE, OperationState.SENDING, target_endpoint="endpoint-a")
    if state is not OperationState.SENDING:
        ledger.transition_operation(_KEY_ONE, state)
    with pytest.raises(TargetOperationConflictError) as captured:
        ledger.transition_operation(_KEY_TWO, OperationState.SENDING, target_endpoint="endpoint-a")
    assert captured.value.operation.operation_id == _KEY_ONE
    assert ledger.get_operation(_KEY_TWO).state is OperationState.PLANNED
    # A different real endpoint has an independent mutation history.
    ledger.transition_operation(_KEY_TWO, OperationState.SENDING, target_endpoint="endpoint-b")


def test_endpoint_binding_survives_restart_and_cannot_be_reassigned(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)
    ledger.bind_operation(plan_id=plan_id, idempotency_key=_KEY_ONE)
    ledger.transition_operation(_KEY_ONE, OperationState.SENDING, target_endpoint="endpoint-a")
    ledger.transition_operation(_KEY_ONE, OperationState.PRE_SEND_FAILED)
    restarted = _new_ledger(tmp_path)
    with pytest.raises(OperationConflictError, match="different Workbench endpoint"):
        restarted.transition_operation(
            _KEY_ONE, OperationState.SENDING, target_endpoint="endpoint-b"
        )
    with pytest.raises(OperationConflictError, match="different Workbench endpoint"):
        restarted.assert_target_binding(_KEY_ONE, "endpoint-b")
    with sqlite3.connect(ledger.database_path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="cannot be updated"):
            connection.execute("UPDATE operation_targets SET endpoint = 'endpoint-b'")
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute("DELETE FROM operation_targets")


@pytest.mark.parametrize("version", [1, 2])
def test_migration_preserves_history_and_endpoint_fences(
    tmp_path: Path,
    version: int,
) -> None:
    ledger = _new_ledger(tmp_path)
    first = _stored_plan(ledger, seed=1)
    second = _stored_plan(ledger, seed=2)
    ledger.bind_operation(plan_id=first, idempotency_key=_KEY_ONE)
    endpoint = "endpoint-a" if version == 2 else None
    ledger.transition_operation(_KEY_ONE, OperationState.SENDING, target_endpoint=endpoint)
    ledger.transition_operation(_KEY_ONE, OperationState.UNKNOWN, detail="legacy lost response")
    original_plan = ledger.get_plan(first)
    original_events = ledger.operation_events(_KEY_ONE)
    # Reconstitute the historical layout, including its endpoint information.
    with sqlite3.connect(ledger.database_path) as connection:
        connection.execute("DROP TABLE operation_retirements")
        if version == 1:
            connection.execute("DROP TABLE operation_targets")
            connection.execute("PRAGMA user_version = 1")
        else:
            connection.execute("PRAGMA user_version = 2")
        connection.execute("UPDATE schema_metadata SET version = ?", (version,))

    with pytest.raises(SchemaVersionError, match="needs a normal startup upgrade"):
        Ledger.open_existing(ledger.state_dir, allowed_root=tmp_path)

    migrated = _new_ledger(tmp_path)
    assert migrated.get_plan(first) == original_plan
    assert migrated.operation_events(_KEY_ONE) == original_events
    assert migrated.quick_check()
    migrated.bind_operation(plan_id=second, idempotency_key=_KEY_TWO)
    for blocked_endpoint in ("endpoint-a", "endpoint-b") if version == 1 else ("endpoint-a",):
        with pytest.raises(TargetOperationConflictError):
            migrated.transition_operation(
                _KEY_TWO, OperationState.SENDING, target_endpoint=blocked_endpoint
            )
    with sqlite3.connect(ledger.database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert (
            connection.execute("SELECT COUNT(*) FROM operation_targets").fetchone()[0]
            == version - 1
        )
    assert migrated.get_retirement(_KEY_ONE) is None
    assert migrated.inspect_operation(operation_id=_KEY_ONE).target_endpoint == endpoint
    if version == 1:
        # A proved complete reconciliation can resolve a legacy UNKNOWN safely.
        migrated.transition_operation(_KEY_ONE, OperationState.APPLIED)
    migrated.transition_operation(_KEY_TWO, OperationState.SENDING, target_endpoint="endpoint-b")


@pytest.mark.parametrize("state", [OperationState.PLANNED, OperationState.PRE_SEND_FAILED])
def test_final_send_claim_checks_expiry_without_advancing_state(
    tmp_path: Path, state: OperationState
) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)
    ledger.bind_operation(plan_id=plan_id, idempotency_key=_KEY_ONE)
    if state is OperationState.PRE_SEND_FAILED:
        ledger.transition_operation(_KEY_ONE, state)
    events = ledger.operation_events(_KEY_ONE)
    with pytest.raises(PlanExpiredError):
        ledger.transition_operation(
            _KEY_ONE, OperationState.SENDING, now=_EXPIRES, target_endpoint="endpoint-a"
        )
    assert ledger.get_operation(_KEY_ONE).state is state
    assert ledger.operation_events(_KEY_ONE) == events


@pytest.mark.parametrize("stage", ["bind", "claim"])
def test_expiry_is_sampled_after_waiting_for_sqlite_write_lock(tmp_path: Path, stage: str) -> None:
    ledger = _new_ledger(tmp_path)
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=0.25)
    plan = ledger.save_plan(_plan_payload(), created_at=now, expires_at=expires_at)
    if stage == "claim":
        ledger.bind_operation(plan_id=plan.plan_id, idempotency_key=_KEY_ONE)
    started = threading.Event()
    outcome: list[str] = []

    def write() -> None:
        started.set()
        try:
            if stage == "bind":
                ledger.bind_operation(plan_id=plan.plan_id, idempotency_key=_KEY_ONE)
            else:
                ledger.transition_operation(
                    _KEY_ONE, OperationState.SENDING, target_endpoint="endpoint-a"
                )
        except PlanExpiredError:
            outcome.append("expired")
        else:
            outcome.append("sent")

    with sqlite3.connect(ledger.database_path) as blocking_connection:
        blocking_connection.execute("BEGIN IMMEDIATE")
        worker = threading.Thread(target=write)
        worker.start()
        assert started.wait(timeout=2)
        time.sleep(max(0.0, (expires_at - datetime.now(UTC)).total_seconds()) + 0.05)
        blocking_connection.commit()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert outcome == ["expired"]
    operation = ledger.get_operation_for_plan(plan.plan_id)
    if stage == "bind":
        assert operation is None
    else:
        assert operation is not None and operation.state is OperationState.PLANNED


def test_endpoint_is_checked_before_a_no_op_sending_claim(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)
    ledger.bind_operation(plan_id=plan_id, idempotency_key=_KEY_ONE, target_endpoint="endpoint-a")
    ledger.transition_operation(_KEY_ONE, OperationState.SENDING, target_endpoint="endpoint-a")

    with pytest.raises(InvalidOperationTransitionError, match="SENDING -> SENDING"):
        ledger.transition_operation(
            _KEY_ONE,
            OperationState.SENDING,
            expected_state=OperationState.SENDING,
            target_endpoint="endpoint-a",
        )
    with pytest.raises(OperationConflictError, match="different Workbench endpoint"):
        ledger.transition_operation(
            _KEY_ONE,
            OperationState.SENDING,
            expected_state=OperationState.SENDING,
            target_endpoint="endpoint-b",
        )
    with pytest.raises(OperationConflictError, match="different Workbench endpoint"):
        ledger.transition_operation(_KEY_ONE, OperationState.APPLIED, target_endpoint="endpoint-b")
    assert ledger.operation_events(_KEY_ONE) == (("PLANNED", "SENDING", None),)


def test_competing_endpoints_cannot_both_claim_one_plan(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    plan_id = _stored_plan(ledger)
    barrier = threading.Barrier(2)

    def claim(endpoint: str) -> bool:
        barrier.wait(timeout=5)
        try:
            operation = ledger.bind_operation(
                plan_id=plan_id, idempotency_key=_KEY_ONE, target_endpoint=endpoint
            )
            ledger.transition_operation(
                operation.operation_id,
                OperationState.SENDING,
                expected_state=operation.state,
                target_endpoint=endpoint,
            )
        except OperationConflictError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(claim, ("endpoint-a", "endpoint-b")))
    assert sorted(results) == [False, True]
    binding = ledger.inspect_operation(plan_id=plan_id)
    assert binding.target_endpoint == ("endpoint-a" if results[0] else "endpoint-b")
    assert len(binding.events) == 1
    assert binding.events[0].to_state is OperationState.SENDING


def _scope(root: Path, *, port: int = 5775) -> TargetScope:
    return TargetScope.derive(
        workbench_host="127.0.0.1",
        workbench_port=port,
        project_host_path=root / "project",
        project_engine_path=r"C:\project",
        world=_WORLD,
    )


def _bound_plan(
    ledger: Ledger,
    scope: TargetScope,
    *,
    key: str = _KEY_ONE,
    legacy: Literal["unbound", "no_scope"] | None = None,
    outcome: OperationState = OperationState.UNKNOWN,
) -> str:
    payload = _plan_payload()
    if legacy != "no_scope":
        payload["context"] = {"targetScopeDigest": scope.digest, "worldPath": _WORLD}
    plan_id = ledger.save_plan(payload, created_at=_CREATED, expires_at=_EXPIRES).plan_id
    endpoint = None if legacy == "unbound" else scope.endpoint_canonical
    ledger.bind_operation(plan_id=plan_id, idempotency_key=key, target_endpoint=endpoint)
    ledger.transition_operation(key, OperationState.SENDING, target_endpoint=endpoint)
    if outcome is not OperationState.SENDING:
        ledger.transition_operation(key, outcome, target_endpoint=endpoint)
    return plan_id


def _evidence(scope: TargetScope) -> RetirementEvidence:
    return RetirementEvidence(
        target_scope_digest=scope.digest,
        operator="map author",
        reviewed_by="project reviewer",
        backup_reference="ledger backup reference",
        clients_quiesced_reference="client stop record",
        queued_actions_excluded_reference="editor shutdown reference",
        verified_project_state_reference="original world restore reference",
        decision_reference="reviewed change reference",
    )


def test_retirement_keeps_original_history_and_releases_only_its_fence(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    scope = _scope(tmp_path)
    endpoint = scope.endpoint_canonical
    other_scope = _scope(tmp_path, port=5776)
    plan_id = _bound_plan(ledger, scope)
    _bound_plan(ledger, other_scope, key=_KEY_TWO)
    original = ledger.inspect_operation(plan_id=plan_id, operation_id=_KEY_ONE)
    assert ledger.inspect_blocking_operation(endpoint) == original
    manager = TargetLockManager(ledger.state_dir, allowed_root=tmp_path)
    with manager.sync_lock(scope, LockMode.EXCLUSIVE) as lock:
        retirement = ledger.retire_operation(
            plan_id=plan_id,
            operation_id=_KEY_ONE,
            target_scope=scope,
            expected_state=OperationState.UNKNOWN,
            expected_event_id=original.events[-1].event_id,
            evidence=_evidence(scope),
            target_lock=lock,
        )
        with pytest.raises(OperationRetiredError, match="permanently retired"):
            ledger.retire_operation(
                plan_id=plan_id,
                operation_id=_KEY_ONE,
                target_scope=scope,
                expected_state=OperationState.UNKNOWN,
                expected_event_id=original.events[-1].event_id,
                evidence=_evidence(scope),
                target_lock=lock,
            )

    reopened = _new_ledger(tmp_path)
    assert reopened.get_retirement(_KEY_ONE) == retirement
    assert reopened.inspect_operation(operation_id=_KEY_ONE) == replace(
        original, retirement=retirement
    )
    assert reopened.inspect_blocking_operation(endpoint) is None
    blocker = reopened.get_blocking_operation(other_scope.endpoint_canonical)
    assert blocker is not None and blocker.operation_id == _KEY_TWO
    with pytest.raises(OperationRetiredError):
        reopened.assert_target_sendable(_KEY_ONE, endpoint)
    with pytest.raises(OperationRetiredError):
        reopened.assert_target_binding(_KEY_ONE, endpoint)
    with pytest.raises(OperationRetiredError):
        reopened.transition_operation(_KEY_ONE, OperationState.UNKNOWN, target_endpoint=endpoint)
    with pytest.raises(OperationRetiredError):
        reopened.transition_operation(_KEY_ONE, OperationState.APPLIED, target_endpoint=endpoint)
    with pytest.raises(OperationRetiredError):
        reopened.transition_operation(_KEY_ONE, OperationState.SENDING, target_endpoint=endpoint)
    with pytest.raises(OperationRetiredError):
        reopened.bind_operation(plan_id=plan_id, idempotency_key=_KEY_ONE, target_endpoint=endpoint)
    with sqlite3.connect(ledger.database_path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="cannot be updated"):
            connection.execute("UPDATE operation_retirements SET evidence_json = '{}'")
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute("DELETE FROM operation_retirements")
        with pytest.raises(sqlite3.IntegrityError, match="cannot be replaced"):
            connection.execute(
                "INSERT OR REPLACE INTO operation_retirements SELECT * FROM operation_retirements"
            )


@pytest.mark.parametrize(
    ("legacy", "outcome", "message"),
    [
        ("unbound", OperationState.UNKNOWN, "no recorded Workbench endpoint"),
        ("no_scope", OperationState.UNKNOWN, "no recorded full target scope"),
        (None, OperationState.SENDING, "live sender"),
    ],
)
def test_retirement_refuses_ambiguous_bindings_and_live_senders(
    tmp_path: Path,
    legacy: Literal["unbound", "no_scope"] | None,
    outcome: OperationState,
    message: str,
) -> None:
    ledger = _new_ledger(tmp_path)
    scope = _scope(tmp_path)
    plan_id = _bound_plan(ledger, scope, legacy=legacy, outcome=outcome)
    inspection = ledger.inspect_operation(plan_id=plan_id)
    manager = TargetLockManager(ledger.state_dir, allowed_root=tmp_path)
    with (
        manager.sync_lock(scope, LockMode.EXCLUSIVE) as lock,
        pytest.raises(RetirementConflictError, match=message),
    ):
        ledger.retire_operation(
            plan_id=plan_id,
            operation_id=_KEY_ONE,
            target_scope=scope,
            expected_state=outcome,
            expected_event_id=inspection.events[-1].event_id,
            evidence=_evidence(scope),
            target_lock=lock,
        )
    assert ledger.inspect_blocking_operation(scope.endpoint_canonical) == inspection


@pytest.mark.parametrize("misbound", ["endpoint", "mixed_scope", "world"])
def test_retirement_requires_one_consistent_scope(tmp_path: Path, misbound: str) -> None:
    ledger = _new_ledger(tmp_path)
    original = _scope(tmp_path)
    actual = _scope(tmp_path, port=5776) if misbound != "world" else original
    requested = actual
    if misbound == "mixed_scope":
        # Both digest checks on TargetScope pass independently. The scope's
        # canonical identity and the endpoint lock still need to agree.
        requested = replace(
            original,
            endpoint_canonical=actual.endpoint_canonical,
            endpoint_digest=actual.endpoint_digest,
        )
    stored_world = "$other:world.ent" if misbound == "world" else _WORLD
    plan = ledger.save_plan(
        {"context": {"targetScopeDigest": original.digest, "worldPath": stored_world}},
        created_at=_CREATED,
        expires_at=_EXPIRES,
    )
    endpoint = actual.endpoint_canonical
    ledger.bind_operation(plan_id=plan.plan_id, idempotency_key=_KEY_ONE, target_endpoint=endpoint)
    ledger.transition_operation(_KEY_ONE, OperationState.SENDING, target_endpoint=endpoint)
    ledger.transition_operation(_KEY_ONE, OperationState.UNKNOWN, target_endpoint=endpoint)
    inspection = ledger.inspect_operation(operation_id=_KEY_ONE)
    manager = TargetLockManager(ledger.state_dir, allowed_root=tmp_path)
    with (
        manager.sync_lock(actual, LockMode.EXCLUSIVE) as lock,
        pytest.raises(RetirementConflictError, match="does not match"),
    ):
        ledger.retire_operation(
            plan_id=plan.plan_id,
            operation_id=_KEY_ONE,
            target_scope=requested,
            expected_state=OperationState.UNKNOWN,
            expected_event_id=inspection.events[-1].event_id,
            evidence=_evidence(original),
            target_lock=lock,
        )
    assert ledger.inspect_blocking_operation(endpoint) == inspection
    assert ledger.get_retirement(_KEY_ONE) is None


def test_retirement_competes_with_an_outcome_transition(tmp_path: Path) -> None:
    ledger = _new_ledger(tmp_path)
    scope = _scope(tmp_path)
    endpoint = scope.endpoint_canonical
    plan_id = _bound_plan(ledger, scope)
    inspection = ledger.inspect_operation(operation_id=_KEY_ONE)
    manager = TargetLockManager(ledger.state_dir, allowed_root=tmp_path)
    ready = threading.Barrier(2)

    def record_outcome() -> bool:
        ready.wait(timeout=5)
        try:
            ledger.transition_operation(_KEY_ONE, OperationState.APPLIED, target_endpoint=endpoint)
        except OperationRetiredError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(record_outcome)
        with manager.sync_lock(scope, LockMode.EXCLUSIVE) as lock:
            ready.wait(timeout=5)
            try:
                ledger.retire_operation(
                    plan_id=plan_id,
                    operation_id=_KEY_ONE,
                    target_scope=scope,
                    expected_state=OperationState.UNKNOWN,
                    expected_event_id=inspection.events[-1].event_id,
                    evidence=_evidence(scope),
                    target_lock=lock,
                )
            except RetirementConflictError:
                retired = False
            else:
                retired = True
        assert future.result(timeout=5) is not retired

    assert (ledger.get_retirement(_KEY_ONE) is not None) is retired
    assert ledger.get_operation(_KEY_ONE).state is (
        OperationState.UNKNOWN if retired else OperationState.APPLIED
    )


def test_inspection_will_not_create_a_ledger_or_recover_a_sender(tmp_path: Path) -> None:
    state = tmp_path / "state"
    with pytest.raises(StateDirectoryError, match="does not exist"):
        Ledger.open_existing(state, allowed_root=tmp_path)
    assert not state.exists()
    state.mkdir(mode=0o700)
    with pytest.raises(StateDirectoryError, match="cannot safely open"):
        Ledger.open_existing(state, allowed_root=tmp_path, read_only=False)
    assert not tuple(state.iterdir())

    ledger = _new_ledger(tmp_path)
    scope = _scope(tmp_path)
    plan_id = _bound_plan(ledger, scope, outcome=OperationState.SENDING)
    live = ledger.inspect_operation(plan_id=plan_id)
    with sqlite3.connect(ledger.database_path) as connection:
        connection.execute("UPDATE operations SET owner_pid = -1")
    inspection = Ledger.open_existing(state, allowed_root=tmp_path)
    assert inspection.inspect_operation(operation_id=_KEY_ONE) == live
    assert inspection.recovered_operations == 0
    with pytest.raises(sqlite3.OperationalError, match="readonly database"):
        _stored_plan(inspection, seed=2)
