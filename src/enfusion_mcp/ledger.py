"""Durable, process-safe plan and mutation-operation ledger.

The ledger is deliberately independent from MCP sessions and agent identities.  A
plan and its idempotency binding therefore mean the same thing to every STDIO
server process using the same state directory.

The caller must provide an explicit trusted ``allowed_root``.  The state
directory is created as a private (0700) directory below that root, and the
SQLite database is a regular, non-symlink file with no group/other permissions.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Final
from uuid import RFC_4122, UUID

from enfusion_mcp.locking import (
    InterProcessFileLock,
    LockMode,
    TargetScope,
)

SCHEMA_VERSION: Final = 3
DATABASE_FILENAME: Final = "operations.sqlite3"
_INITIALIZATION_LOCK_FILENAME: Final = ".ledger-initialize.lock"
_TARGET_SCHEMA_VERSION: Final = 2
_LEGACY_SCHEMA_VERSIONS: Final = frozenset({1, _TARGET_SCHEMA_VERSION})
MAX_PLAN_JSON_BYTES: Final = 2 * 1024 * 1024
MAX_DETAIL_LENGTH: Final = 4096
MAX_TARGET_ENDPOINT_LENGTH: Final = 1024
_PLAN_ID_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_PROC_START_TICKS_INDEX: Final = 19
_UNIX_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


class LedgerError(RuntimeError):
    """Base class for durable-ledger failures."""


class StateDirectoryError(LedgerError):
    """The configured state location is not safe to use."""


class SchemaVersionError(LedgerError):
    """The on-disk ledger schema is unsupported or inconsistent."""


class PlanValidationError(LedgerError, ValueError):
    """A plan is malformed, non-canonical, or has the wrong digest."""


class PlanNotFoundError(LedgerError, LookupError):
    """No plan exists for the requested plan id."""


class PlanExpiredError(LedgerError):
    """A plan cannot be bound because its immutable expiry has passed."""


class PlanConflictError(LedgerError):
    """A plan id is already associated with different immutable content."""


class OperationNotFoundError(LedgerError, LookupError):
    """No operation exists for the requested operation id."""


class OperationConflictError(LedgerError):
    """An idempotency key or plan already has an incompatible binding."""


class OperationRetiredError(OperationConflictError):
    """A retired binding is permanently closed to runtime operations."""


class RetirementConflictError(OperationConflictError):
    """The known operation state or reviewed evidence does not permit retirement."""


class TargetOperationConflictError(OperationConflictError):
    """Another unresolved operation prevents a new mutation on this endpoint."""

    def __init__(self, operation: OperationRecord) -> None:
        super().__init__(
            f"Workbench target has unresolved operation {operation.operation_id} "
            f"in state {operation.state}; reconcile it before a new create"
        )
        self.operation = operation


class InvalidOperationTransitionError(LedgerError):
    """The requested operation-state transition is not permitted."""


class OperationState(StrEnum):
    """Conservative lifecycle shared by plans and their apply operations."""

    PLANNED = "PLANNED"
    SENDING = "SENDING"
    UNKNOWN = "UNKNOWN"
    APPLIED = "APPLIED"
    PARTIAL = "PARTIAL"
    ENTITY_CONFLICT = "ENTITY_CONFLICT"
    ROLLBACK_VERIFIED = "ROLLBACK_VERIFIED"
    ROLLBACK_FAILED = "ROLLBACK_FAILED"
    UNDONE = "UNDONE"
    PRE_SEND_FAILED = "PRE_SEND_FAILED"


_UNRESOLVED_TARGET_STATES: Final = frozenset(
    {
        OperationState.SENDING,
        OperationState.UNKNOWN,
        OperationState.PARTIAL,
        OperationState.ROLLBACK_FAILED,
        OperationState.ENTITY_CONFLICT,
    }
)


_ALLOWED_TRANSITIONS: Final[dict[OperationState, frozenset[OperationState]]] = {
    OperationState.PLANNED: frozenset({OperationState.SENDING, OperationState.PRE_SEND_FAILED}),
    OperationState.PRE_SEND_FAILED: frozenset({OperationState.SENDING}),
    OperationState.SENDING: frozenset(
        {
            OperationState.UNKNOWN,
            OperationState.PRE_SEND_FAILED,
            OperationState.APPLIED,
            OperationState.PARTIAL,
            OperationState.ENTITY_CONFLICT,
            OperationState.ROLLBACK_VERIFIED,
            OperationState.ROLLBACK_FAILED,
        }
    ),
    OperationState.UNKNOWN: frozenset(
        {
            OperationState.APPLIED,
            OperationState.PARTIAL,
            OperationState.ENTITY_CONFLICT,
            OperationState.ROLLBACK_FAILED,
            OperationState.UNDONE,
        }
    ),
    OperationState.APPLIED: frozenset({OperationState.UNDONE, OperationState.ENTITY_CONFLICT}),
    OperationState.PARTIAL: frozenset(
        {
            OperationState.ROLLBACK_VERIFIED,
            OperationState.ROLLBACK_FAILED,
            OperationState.ENTITY_CONFLICT,
        }
    ),
    OperationState.ENTITY_CONFLICT: frozenset(),
    OperationState.ROLLBACK_VERIFIED: frozenset(),
    OperationState.ROLLBACK_FAILED: frozenset(
        {OperationState.ROLLBACK_VERIFIED, OperationState.UNKNOWN}
    ),
    OperationState.UNDONE: frozenset(),
}


@dataclass(frozen=True, slots=True)
class PlanRecord:
    """One immutable canonical plan plus its durable lifecycle state."""

    plan_id: str
    canonical_json: str
    created_at: datetime
    expires_at: datetime
    state: OperationState

    def is_expired(self, *, at: datetime | None = None) -> bool:
        """Return whether the immutable expiry is at or before ``at``."""

        instant = at if at is not None else datetime.now(tz=UTC)
        return self.expires_at <= _require_aware_utc(instant, field="at")


@dataclass(frozen=True, slots=True)
class OperationRecord:
    """Immutable apply binding and its mutable, audited state."""

    operation_id: str
    idempotency_key: str
    plan_id: str
    state: OperationState
    created_at: datetime
    updated_at: datetime
    detail: str | None


@dataclass(frozen=True, slots=True)
class OperationEvent:
    """One recorded state transition with its durable sequence number."""

    event_id: int
    from_state: OperationState
    to_state: OperationState
    occurred_at: datetime
    detail: str | None


@dataclass(frozen=True, slots=True)
class RetirementEvidence:
    """Reviewed operator evidence for permanently closing one binding."""

    target_scope_digest: str
    operator: str
    reviewed_by: str
    backup_reference: str
    clients_quiesced_reference: str
    queued_actions_excluded_reference: str
    verified_project_state_reference: str
    decision_reference: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.target_scope_digest, str)
            or _PLAN_ID_RE.fullmatch(self.target_scope_digest) is None
        ):
            raise RetirementConflictError("evidence target_scope_digest must be a SHA-256 digest")
        for field in (
            "operator",
            "reviewed_by",
            "backup_reference",
            "clients_quiesced_reference",
            "queued_actions_excluded_reference",
            "verified_project_state_reference",
            "decision_reference",
        ):
            value = getattr(self, field)
            if (
                not isinstance(value, str)
                or not value
                or len(value) > MAX_DETAIL_LENGTH
                or value.strip() != value
                or "\x00" in value
            ):
                raise RetirementConflictError(f"retirement evidence requires bounded {field}")
        if self.operator.casefold() == self.reviewed_by.casefold():
            raise RetirementConflictError("retirement evidence requires a separate reviewer")


@dataclass(frozen=True, slots=True)
class RetirementRecord:
    """Immutable disposition anchored to the last reviewed operation event."""

    plan_id: str
    operation_id: str
    target_endpoint: str
    prior_state: OperationState
    event_id: int
    retired_at: datetime
    evidence: RetirementEvidence


@dataclass(frozen=True, slots=True)
class OperationInspection:
    """Plan, binding, event history and retirement from one read snapshot."""

    plan: PlanRecord
    operation: OperationRecord | None
    target_endpoint: str | None
    retirement: RetirementRecord | None
    events: tuple[OperationEvent, ...]


@dataclass(frozen=True, slots=True)
class _ProcessIdentity:
    pid: int
    boot_id: str | None
    start_ticks: str | None


def canonical_plan_json(plan: object) -> str:
    """Serialize a JSON-object plan with the project's canonical JSON rules.

    This layer fixes UTF-8 JSON spelling, key order, and separators.  Numeric
    quantization belongs to the deterministic planner and must happen before
    calling this function.
    """

    if not isinstance(plan, dict):
        raise PlanValidationError("a canonical plan must be a JSON object")
    try:
        encoded = json.dumps(
            plan,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        encoded_bytes = encoded.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise PlanValidationError(f"plan is not finite JSON: {exc}") from exc
    if len(encoded_bytes) > MAX_PLAN_JSON_BYTES:
        raise PlanValidationError("canonical plan exceeds the ledger size limit")
    return encoded


def plan_digest(canonical_json: str) -> str:
    """Return the lowercase SHA-256 id for canonical immutable plan JSON."""

    _validate_canonical_json(canonical_json)
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def validate_idempotency_key(value: str) -> str:
    """Validate and return a canonical lowercase RFC-4122 UUID string."""

    if not isinstance(value, str):
        raise OperationConflictError("idempotency_key must be a UUID string")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError) as exc:
        raise OperationConflictError("idempotency_key must be a canonical UUID") from exc
    if str(parsed) != value or parsed.variant != RFC_4122 or parsed.int == 0:
        raise OperationConflictError(
            "idempotency_key must be a non-nil, canonical lowercase RFC-4122 UUID"
        )
    return value


def prepare_state_directory(  # noqa: PLR0912 - security checks stay explicit and ordered
    state_dir: Path, *, allowed_root: Path, create: bool = True
) -> Path:
    """Create or validate a private state directory below a trusted root.

    Existing overly-permissive locations are rejected rather than silently
    chmod'ed, because they may already have exposed ledger contents.
    """

    raw_root = Path(allowed_root)
    raw_state = Path(state_dir)
    if not raw_root.is_absolute() or not raw_state.is_absolute():
        raise StateDirectoryError("state_dir and allowed_root must be absolute paths")
    try:
        root = raw_root.resolve(strict=True)
    except OSError as exc:
        raise StateDirectoryError(f"allowed_root cannot be resolved: {exc}") from exc
    if not root.is_dir():
        raise StateDirectoryError("allowed_root is not a directory")

    try:
        parent = raw_state.parent.resolve(strict=True)
    except OSError as exc:
        raise StateDirectoryError("the state directory parent must already exist") from exc
    if not parent.is_relative_to(root):
        raise StateDirectoryError("state directory escapes allowed_root")

    try:
        info = raw_state.lstat()
    except FileNotFoundError as exc:
        if not create:
            raise StateDirectoryError("the state directory does not exist") from exc
        try:
            os.mkdir(raw_state, mode=0o700)
        except FileExistsError:
            # A concurrent process created it; validate that object below.
            pass
        except OSError as exc:
            raise StateDirectoryError(f"cannot create state directory: {exc}") from exc
        try:
            info = raw_state.lstat()
        except OSError as exc:
            raise StateDirectoryError("state directory vanished during creation") from exc
    except OSError as exc:
        raise StateDirectoryError(f"cannot inspect state directory: {exc}") from exc

    if stat.S_ISLNK(info.st_mode):
        raise StateDirectoryError("state directory must not be a symlink")
    if not stat.S_ISDIR(info.st_mode):
        raise StateDirectoryError("state path is not a directory")
    if info.st_uid != os.geteuid():
        raise StateDirectoryError("state directory must be owned by the current user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise StateDirectoryError("state directory must not grant group/other permissions")

    resolved = raw_state.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise StateDirectoryError("resolved state directory escapes allowed_root")
    return resolved


class Ledger:
    """SQLite-backed immutable-plan and idempotent-operation repository."""

    def __init__(
        self,
        state_dir: Path,
        *,
        allowed_root: Path,
        busy_timeout_seconds: float = 5.0,
    ) -> None:
        self._configure(state_dir, allowed_root, busy_timeout_seconds, create=True, read_only=False)
        lock = InterProcessFileLock(
            self.state_dir / _INITIALIZATION_LOCK_FILENAME, LockMode.EXCLUSIVE
        )
        lock.acquire(timeout=busy_timeout_seconds)
        try:
            _prepare_database_file(self.database_path, create=True, read_only=False)
            self._initialize_schema()
        finally:
            lock.release()
        # Only rows whose recorded Linux process identity is demonstrably gone
        # are recovered.  A second live MCP process must never turn another
        # process's in-flight send into UNKNOWN merely by opening the ledger.
        self.recovered_operations = self.recover_orphaned_sending()

    @classmethod
    def open_existing(
        cls,
        state_dir: Path,
        *,
        allowed_root: Path,
        read_only: bool = True,
        busy_timeout_seconds: float = 5.0,
    ) -> Ledger:
        """Open a current ledger for maintenance without migration or startup recovery."""

        ledger = cls.__new__(cls)
        ledger._configure(
            state_dir, allowed_root, busy_timeout_seconds, create=False, read_only=read_only
        )
        _prepare_database_file(ledger.database_path, create=False, read_only=read_only)
        with ledger._connection(read_only=True) as connection:
            connection.execute("BEGIN")
            ledger._check_schema(connection, allow_upgrade=False)
        ledger.recovered_operations = 0
        return ledger

    def _configure(
        self,
        state_dir: Path,
        allowed_root: Path,
        busy_timeout_seconds: float,
        *,
        create: bool,
        read_only: bool,
    ) -> None:
        if not math.isfinite(busy_timeout_seconds) or busy_timeout_seconds <= 0:
            raise ValueError("busy_timeout_seconds must be finite and positive")
        self.state_dir = prepare_state_directory(
            state_dir, allowed_root=allowed_root, create=create
        )
        self.database_path = self.state_dir / DATABASE_FILENAME
        self._busy_timeout_ms = max(1, round(busy_timeout_seconds * 1000))
        self._read_only = read_only

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *_exc: object) -> None:
        # Connections are intentionally method-scoped, so there is no durable
        # handle to close.  Keeping this protocol makes ownership explicit.
        return None

    def store_plan(
        self,
        *,
        canonical_json: str,
        created_at: datetime,
        expires_at: datetime,
        plan_id: str | None = None,
    ) -> PlanRecord:
        """Insert a plan once, preserving prior state on identical repeats."""

        _validate_canonical_json(canonical_json)
        computed_id = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
        if plan_id is not None and plan_id != computed_id:
            raise PlanValidationError("plan_id does not match canonical plan SHA-256")
        effective_id = computed_id if plan_id is None else plan_id
        _validate_plan_id(effective_id)
        created_us = _datetime_to_microseconds(created_at, field="created_at")
        expires_us = _datetime_to_microseconds(expires_at, field="expires_at")
        if expires_us <= created_us:
            raise PlanValidationError("expires_at must be later than created_at")

        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM plans WHERE plan_id = ?", (effective_id,)
            ).fetchone()
            if existing is not None:
                record = _plan_from_row(existing)
                if record.canonical_json != canonical_json:
                    raise PlanConflictError("plan_id is already bound to different JSON")
                # created/expires metadata deliberately do not participate in
                # the digest.  An identical repeat returns the original row and
                # cannot reset APPLIED/UNKNOWN/UNDONE state or extend its TTL.
                return record

            connection.execute(
                """
                INSERT INTO plans(
                    plan_id, canonical_json, created_at_us, expires_at_us, state
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    effective_id,
                    canonical_json,
                    created_us,
                    expires_us,
                    OperationState.PLANNED.value,
                ),
            )
            row = connection.execute(
                "SELECT * FROM plans WHERE plan_id = ?", (effective_id,)
            ).fetchone()
            if row is None:  # pragma: no cover - SQLite contract guard
                raise LedgerError("inserted plan could not be read back")
            return _plan_from_row(row)

    def save_plan(
        self,
        plan: object,
        *,
        created_at: datetime,
        expires_at: datetime,
    ) -> PlanRecord:
        """Canonicalize and store a JSON-object plan."""

        return self.store_plan(
            canonical_json=canonical_plan_json(plan),
            created_at=created_at,
            expires_at=expires_at,
        )

    def get_plan(self, plan_id: str) -> PlanRecord:
        """Read a plan without changing its state or TTL."""

        _validate_plan_id(plan_id)
        with self._connection() as connection:
            return self._get_plan(connection, plan_id)

    @staticmethod
    def _get_plan(connection: sqlite3.Connection, plan_id: str) -> PlanRecord:
        row = connection.execute("SELECT * FROM plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if row is None:
            raise PlanNotFoundError(f"unknown plan_id: {plan_id}")
        return _plan_from_row(row)

    def count_plans(self) -> int:
        """Return the durable plan count without modifying ledger state."""

        with self._connection() as connection:
            row = connection.execute("SELECT COUNT(*) AS count FROM plans").fetchone()
        if row is None:  # pragma: no cover - SQLite aggregate contract guard
            raise LedgerError("plan count could not be read")
        return int(row["count"])

    def bind_operation(
        self,
        *,
        plan_id: str,
        idempotency_key: str,
        now: datetime | None = None,
        target_endpoint: str | None = None,
    ) -> OperationRecord:
        """Atomically bind one plan to one canonical UUID operation.

        ``operation_id`` is exactly ``idempotency_key``.  There is no second
        random identifier whose binding could diverge across MCP processes.
        """

        _validate_plan_id(plan_id)
        canonical_key = validate_idempotency_key(idempotency_key)
        if target_endpoint is not None:
            _validate_target_endpoint(target_endpoint)

        with self._transaction() as connection:
            instant = datetime.now(tz=UTC) if now is None else now
            now_us = _datetime_to_microseconds(instant, field="now")
            plan_row = connection.execute(
                "SELECT * FROM plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if plan_row is None:
                raise PlanNotFoundError(f"unknown plan_id: {plan_id}")
            plan = _plan_from_row(plan_row)

            by_key = connection.execute(
                "SELECT * FROM operations WHERE idempotency_key = ?", (canonical_key,)
            ).fetchone()
            if by_key is not None:
                existing = _operation_from_row(by_key)
                if existing.plan_id != plan_id:
                    raise OperationConflictError("idempotency key is already bound to another plan")
                self._assert_binding(connection, canonical_key, target_endpoint)
                return existing

            by_plan = connection.execute(
                "SELECT * FROM operations WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if by_plan is not None:
                existing = _operation_from_row(by_plan)
                raise OperationConflictError(
                    f"plan is already bound to operation {existing.operation_id}"
                )

            if plan.expires_at <= _microseconds_to_datetime(now_us):
                raise PlanExpiredError(f"plan {plan_id} has expired")
            if plan.state is not OperationState.PLANNED:
                raise OperationConflictError(
                    f"plan in state {plan.state.value} cannot start a new operation"
                )

            try:
                connection.execute(
                    """
                    INSERT INTO operations(
                        operation_id, idempotency_key, plan_id, state,
                        created_at_us, updated_at_us, detail,
                        owner_pid, owner_boot_id, owner_start_ticks
                    ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL)
                    """,
                    (
                        canonical_key,
                        canonical_key,
                        plan_id,
                        OperationState.PLANNED.value,
                        now_us,
                        now_us,
                    ),
                )
            except sqlite3.IntegrityError as exc:  # pragma: no cover - race guard
                raise OperationConflictError(
                    "operation binding raced with another process"
                ) from exc
            if target_endpoint is not None:
                connection.execute(
                    "INSERT INTO operation_targets(operation_id, endpoint) VALUES (?, ?)",
                    (canonical_key, target_endpoint),
                )
            row = connection.execute(
                "SELECT * FROM operations WHERE operation_id = ?", (canonical_key,)
            ).fetchone()
            if row is None:  # pragma: no cover - SQLite contract guard
                raise LedgerError("inserted operation could not be read back")
            return _operation_from_row(row)

    def get_operation(self, operation_id: str) -> OperationRecord:
        """Read an operation by its canonical UUID."""

        with self._connection() as connection:
            return _operation_from_row(self._get_operation_row(connection, operation_id))

    @staticmethod
    def _get_operation_row(connection: sqlite3.Connection, operation_id: str) -> sqlite3.Row:
        canonical_id = validate_idempotency_key(operation_id)
        row: sqlite3.Row | None = connection.execute(
            "SELECT * FROM operations WHERE operation_id = ?", (canonical_id,)
        ).fetchone()
        if row is None:
            raise OperationNotFoundError(f"unknown operation_id: {canonical_id}")
        return row

    def get_operation_for_plan(self, plan_id: str) -> OperationRecord | None:
        """Return a plan's unique operation binding, if one exists."""

        _validate_plan_id(plan_id)
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM operations WHERE plan_id = ?", (plan_id,)
            ).fetchone()
        return None if row is None else _operation_from_row(row)

    def transition_operation(  # noqa: PLR0913 - explicit atomic claim parameters
        self,
        operation_id: str,
        to_state: OperationState,
        *,
        expected_state: OperationState | None = None,
        detail: str | None = None,
        now: datetime | None = None,
        target_endpoint: str | None = None,
    ) -> OperationRecord:
        """Apply a validated state transition and mirror it onto the plan."""

        canonical_id = validate_idempotency_key(operation_id)
        if detail is not None and len(detail) > MAX_DETAIL_LENGTH:
            raise ValueError("operation detail is too long")
        if target_endpoint is not None:
            _validate_target_endpoint(target_endpoint)

        with self._transaction() as connection:
            # Busy-lock waiting can outlive a plan's TTL. Sample wall time
            # only after SQLite grants this write transaction.
            instant = datetime.now(tz=UTC) if now is None else now
            now_us = _datetime_to_microseconds(instant, field="now")
            row = self._get_operation_row(connection, canonical_id)
            current = _operation_from_row(row)
            self._assert_binding(
                connection,
                canonical_id,
                target_endpoint,
                require_endpoint=to_state is OperationState.SENDING,
            )
            if expected_state is not None and current.state is not expected_state:
                raise InvalidOperationTransitionError(
                    f"expected {expected_state.value}, found {current.state.value}"
                )
            if current.state is to_state and to_state is not OperationState.SENDING:
                return current
            if to_state not in _ALLOWED_TRANSITIONS[current.state]:
                raise InvalidOperationTransitionError(
                    f"transition {current.state.value} -> {to_state.value} is not allowed"
                )

            if to_state is OperationState.SENDING:
                # The final send claim checks expiry and unresolved peer
                # operations in this same write transaction, after preflight.
                plan_row = connection.execute(
                    "SELECT expires_at_us FROM plans WHERE plan_id = ?", (current.plan_id,)
                ).fetchone()
                if plan_row is None or int(plan_row["expires_at_us"]) <= now_us:
                    raise PlanExpiredError(f"plan {current.plan_id} has expired")
                self._raise_if_blocked(connection, canonical_id, target_endpoint)
                if target_endpoint is not None:
                    connection.execute(
                        "INSERT OR IGNORE INTO operation_targets(operation_id, endpoint) "
                        "VALUES (?, ?)",
                        (canonical_id, target_endpoint),
                    )

            # Preserve SQLite's monotonic audit-time invariant if the wall
            # clock is adjusted backwards between state transitions.
            effective_now_us = max(now_us, int(row["updated_at_us"]))
            owner = _current_process_identity() if to_state is OperationState.SENDING else None
            connection.execute(
                """
                UPDATE operations
                SET state = ?, updated_at_us = ?, detail = ?,
                    owner_pid = ?, owner_boot_id = ?, owner_start_ticks = ?
                WHERE operation_id = ?
                """,
                (
                    to_state.value,
                    effective_now_us,
                    detail,
                    None if owner is None else owner.pid,
                    None if owner is None else owner.boot_id,
                    None if owner is None else owner.start_ticks,
                    canonical_id,
                ),
            )
            connection.execute(
                "UPDATE plans SET state = ? WHERE plan_id = ?",
                (to_state.value, current.plan_id),
            )
            connection.execute(
                """
                INSERT INTO operation_events(
                    operation_id, from_state, to_state, occurred_at_us, detail
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    canonical_id,
                    current.state.value,
                    to_state.value,
                    effective_now_us,
                    detail,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM operations WHERE operation_id = ?", (canonical_id,)
            ).fetchone()
            if updated is None:  # pragma: no cover - SQLite contract guard
                raise LedgerError("updated operation could not be read back")
            return _operation_from_row(updated)

    def assert_target_binding(self, operation_id: str, target_endpoint: str) -> None:
        """Reject reconciliation against an endpoint different from the send target."""

        canonical_id = validate_idempotency_key(operation_id)
        _validate_target_endpoint(target_endpoint)
        with self._connection() as connection:
            self._assert_binding(connection, canonical_id, target_endpoint)

    def assert_target_sendable(self, operation_id: str, target_endpoint: str) -> None:
        """Reject unresolved peers before network I/O; send claim checks again atomically."""

        canonical_id = validate_idempotency_key(operation_id)
        _validate_target_endpoint(target_endpoint)
        with self._connection() as connection:
            connection.execute("BEGIN")
            self._assert_binding(connection, canonical_id, target_endpoint)
            self._raise_if_blocked(connection, canonical_id, target_endpoint)

    @staticmethod
    def _assert_binding(
        connection: sqlite3.Connection,
        operation_id: str,
        target_endpoint: str | None,
        *,
        require_endpoint: bool = True,
    ) -> None:
        row = connection.execute(
            """
            SELECT operation_targets.endpoint, operation_retirements.operation_id AS retired
            FROM operations
            LEFT JOIN operation_targets USING(operation_id)
            LEFT JOIN operation_retirements USING(operation_id)
            WHERE operations.operation_id = ?
            """,
            (operation_id,),
        ).fetchone()
        if row is None:
            return
        if row["retired"] is not None:
            raise OperationRetiredError("operation binding is permanently retired")
        endpoint = row["endpoint"]
        if (
            endpoint is not None
            and (require_endpoint or target_endpoint is not None)
            and endpoint != target_endpoint
        ):
            raise OperationConflictError("operation is bound to a different Workbench endpoint")

    @classmethod
    def _raise_if_blocked(
        cls, connection: sqlite3.Connection, operation_id: str, target_endpoint: str | None
    ) -> None:
        operation = cls._find_blocker(connection, target_endpoint, excluding=operation_id)
        if operation is not None:
            raise TargetOperationConflictError(operation)

    @staticmethod
    def _find_blocker(
        connection: sqlite3.Connection, target_endpoint: str | None, *, excluding: str | None
    ) -> OperationRecord | None:
        row = connection.execute(
            """
            SELECT operations.* FROM operations
            LEFT JOIN operation_targets USING(operation_id)
            LEFT JOIN operation_retirements USING(operation_id)
            WHERE operation_retirements.operation_id IS NULL
              AND operations.operation_id IS NOT ? AND operations.state IN (?, ?, ?, ?, ?)
              AND (? IS NULL OR operation_targets.endpoint IS NULL
                   OR operation_targets.endpoint = ?)
            ORDER BY operations.created_at_us, operations.operation_id
            LIMIT 1
            """,
            (
                excluding,
                *(state.value for state in _UNRESOLVED_TARGET_STATES),
                target_endpoint,
                target_endpoint,
            ),
        ).fetchone()
        return None if row is None else _operation_from_row(row)

    def get_blocking_operation(
        self, target_endpoint: str, *, excluding_operation_id: str | None = None
    ) -> OperationRecord | None:
        """Return the first unresolved binding that fences this endpoint."""

        _validate_target_endpoint(target_endpoint)
        excluding = (
            None
            if excluding_operation_id is None
            else validate_idempotency_key(excluding_operation_id)
        )
        with self._connection() as connection:
            return self._find_blocker(connection, target_endpoint, excluding=excluding)

    def inspect_blocking_operation(self, target_endpoint: str) -> OperationInspection | None:
        """Inspect the first blocker including its history from the same snapshot."""

        _validate_target_endpoint(target_endpoint)
        with self._connection() as connection:
            connection.execute("BEGIN")
            operation = self._find_blocker(connection, target_endpoint, excluding=None)
            if operation is None:
                return None
            plan = self._get_plan(connection, operation.plan_id)
            return self._inspect(connection, plan, operation)

    def inspect_operation(
        self, *, plan_id: str | None = None, operation_id: str | None = None
    ) -> OperationInspection:
        """Read an exact binding or an unbound plan without consulting the editor."""

        if plan_id is None and operation_id is None:
            raise OperationConflictError("inspection requires a plan_id or operation_id")
        if plan_id is not None:
            _validate_plan_id(plan_id)
        with self._connection() as connection:
            connection.execute("BEGIN")
            operation: OperationRecord | None
            if operation_id is not None:
                operation = _operation_from_row(self._get_operation_row(connection, operation_id))
                if plan_id is not None and operation.plan_id != plan_id:
                    raise OperationConflictError("operation is bound to another plan")
                plan = self._get_plan(connection, operation.plan_id)
            else:
                assert plan_id is not None
                plan = self._get_plan(connection, plan_id)
                row = connection.execute(
                    "SELECT * FROM operations WHERE plan_id = ?", (plan_id,)
                ).fetchone()
                operation = None if row is None else _operation_from_row(row)
            return self._inspect(connection, plan, operation)

    @classmethod
    def _inspect(
        cls, connection: sqlite3.Connection, plan: PlanRecord, operation: OperationRecord | None
    ) -> OperationInspection:
        if operation is None:
            return OperationInspection(plan, None, None, None, ())
        return OperationInspection(
            plan,
            operation,
            cls._get_endpoint(connection, operation.operation_id),
            cls._get_retirement(connection, operation.operation_id),
            cls._get_events(connection, operation.operation_id),
        )

    def get_retirement(self, operation_id: str) -> RetirementRecord | None:
        """Read the immutable disposition for a retired binding, if present."""

        canonical_id = validate_idempotency_key(operation_id)
        with self._connection() as connection:
            return self._get_retirement(connection, canonical_id)

    @staticmethod
    def _get_retirement(
        connection: sqlite3.Connection, operation_id: str
    ) -> RetirementRecord | None:
        row = connection.execute(
            "SELECT * FROM operation_retirements WHERE operation_id = ?", (operation_id,)
        ).fetchone()
        if row is None:
            return None
        return RetirementRecord(
            plan_id=row["plan_id"],
            operation_id=operation_id,
            target_endpoint=row["endpoint"],
            prior_state=OperationState(row["prior_state"]),
            event_id=row["event_id"],
            retired_at=_microseconds_to_datetime(row["retired_at_us"]),
            evidence=RetirementEvidence(**json.loads(row["evidence_json"])),
        )

    def retire_operation(  # noqa: PLR0913 - explicit reviewed compare-and-retire parameters
        self,
        *,
        plan_id: str,
        operation_id: str,
        target_scope: TargetScope,
        expected_state: OperationState,
        expected_event_id: int,
        evidence: RetirementEvidence,
        target_lock: InterProcessFileLock,
    ) -> RetirementRecord:
        """Permanently retire exactly one verified unresolved binding under its endpoint lock."""

        _validate_plan_id(plan_id)
        canonical_id = validate_idempotency_key(operation_id)
        target_endpoint = target_scope.endpoint_canonical
        _validate_target_endpoint(target_endpoint)
        if type(expected_event_id) is not int or expected_event_id <= 0:
            raise RetirementConflictError("retirement requires the last reviewed event ID")
        if not isinstance(evidence, RetirementEvidence):
            raise RetirementConflictError("retirement requires verified operator evidence")
        expected_lock = self.state_dir / target_scope.lock_filename
        if (
            not target_lock.acquired
            or target_lock.mode is not LockMode.EXCLUSIVE
            or target_lock.path != expected_lock
        ):
            raise RetirementConflictError("retirement requires the exclusive ledger endpoint lock")

        with self._transaction() as connection:
            row = self._get_operation_row(connection, canonical_id)
            current = _operation_from_row(row)
            if current.plan_id != plan_id:
                raise RetirementConflictError("operation is bound to another plan")
            self._assert_binding(connection, canonical_id, target_endpoint)
            if self._get_endpoint(connection, canonical_id) is None:
                raise RetirementConflictError("legacy operation has no recorded Workbench endpoint")
            plan = self._get_plan(connection, plan_id)
            self._check_retirement_evidence(plan, evidence, target_scope)
            self._check_retirement_state(connection, row, expected_state, expected_event_id)
            retired_at_us = max(time.time_ns() // 1000, row["updated_at_us"])
            connection.execute(
                """
                INSERT INTO operation_retirements(
                    operation_id, plan_id, endpoint, prior_state, event_id, retired_at_us,
                    evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    canonical_id,
                    plan_id,
                    target_endpoint,
                    current.state.value,
                    expected_event_id,
                    retired_at_us,
                    canonical_plan_json(asdict(evidence)),
                ),
            )
            return RetirementRecord(
                plan_id,
                canonical_id,
                target_endpoint,
                current.state,
                expected_event_id,
                _microseconds_to_datetime(retired_at_us),
                evidence,
            )

    @staticmethod
    def _check_retirement_evidence(
        plan: PlanRecord, evidence: RetirementEvidence, target_scope: TargetScope
    ) -> None:
        try:
            scope = json.loads(target_scope.canonical)
        except (ValueError, RecursionError) as error:
            raise RetirementConflictError("retirement requires a canonical target scope") from error
        if not isinstance(scope, dict):
            raise RetirementConflictError("retirement requires a canonical target scope")
        host, port = scope.get("workbenchHost"), scope.get("workbenchPort")
        if not isinstance(host, str) or type(port) is not int:
            raise RetirementConflictError("target scope has no valid Workbench endpoint")
        endpoint = canonical_plan_json({"workbenchHost": host, "workbenchPort": port})
        if endpoint != target_scope.endpoint_canonical:
            raise RetirementConflictError("target scope does not match the recorded endpoint")

        payload = json.loads(plan.canonical_json)
        context = payload.get("context")
        if not isinstance(context, dict) or context.get("targetScopeDigest") is None:
            raise RetirementConflictError(
                "legacy plan has no recorded full target scope; preserve it for reconciliation"
            )
        if (
            context["targetScopeDigest"] != target_scope.digest
            or evidence.target_scope_digest != target_scope.digest
        ):
            raise RetirementConflictError("retirement evidence does not match the target scope")
        world = scope.get("world")
        if not isinstance(world, str) or not world or context.get("worldPath") != world:
            raise RetirementConflictError("retirement target world does not match the stored plan")

    @staticmethod
    def _check_retirement_state(
        connection: sqlite3.Connection,
        operation: sqlite3.Row,
        expected_state: OperationState,
        expected_event_id: int,
    ) -> None:
        current_state = OperationState(operation["state"])
        if current_state is not expected_state or current_state not in _UNRESOLVED_TARGET_STATES:
            raise RetirementConflictError(
                f"operation state {current_state} is not the reviewed unresolved state"
            )
        if current_state is OperationState.SENDING:
            owner = _process_identity_from_row(operation)
            if owner.pid <= 0 or _process_identity_is_alive(owner):
                raise RetirementConflictError("operation may still have a live sender")
        last_event = connection.execute(
            """
            SELECT event_id, to_state FROM operation_events
            WHERE operation_id = ? ORDER BY event_id DESC LIMIT 1
            """,
            (operation["operation_id"],),
        ).fetchone()
        if (
            last_event is None
            or last_event["event_id"] != expected_event_id
            or last_event["to_state"] != current_state.value
        ):
            raise RetirementConflictError("operation history has changed since review")

    @staticmethod
    def _get_endpoint(connection: sqlite3.Connection, operation_id: str) -> str | None:
        row = connection.execute(
            "SELECT endpoint FROM operation_targets WHERE operation_id = ?", (operation_id,)
        ).fetchone()
        return None if row is None else str(row["endpoint"])

    def recover_orphaned_sending(self) -> int:
        """Conservatively turn dead-process ``SENDING`` rows into ``UNKNOWN``.

        A live sender is identified by Linux boot id, PID and process start
        ticks, avoiding both cross-process false recovery and ordinary PID reuse.
        If liveness cannot be disproved, the row remains ``SENDING`` (fail
        closed).  Kernel-released target locks make this safe to call at every
        process startup.
        """

        recovered = 0
        now_us = time.time_ns() // 1000
        with self._transaction() as connection:
            rows = connection.execute(
                """
                SELECT operation_id, plan_id, updated_at_us,
                       owner_pid, owner_boot_id, owner_start_ticks
                FROM operations WHERE state = ? AND NOT EXISTS (
                    SELECT 1 FROM operation_retirements
                    WHERE operation_retirements.operation_id = operations.operation_id
                )
                """,
                (OperationState.SENDING.value,),
            ).fetchall()
            for row in rows:
                if _process_identity_is_alive(_process_identity_from_row(row)):
                    continue
                operation_id = str(row["operation_id"])
                plan_id = str(row["plan_id"])
                effective_now_us = max(now_us, int(row["updated_at_us"]))
                detail = "sender process exited while mutation outcome was unresolved"
                cursor = connection.execute(
                    """
                    UPDATE operations
                    SET state = ?, updated_at_us = ?, detail = ?,
                        owner_pid = NULL, owner_boot_id = NULL, owner_start_ticks = NULL
                    WHERE operation_id = ? AND state = ?
                    """,
                    (
                        OperationState.UNKNOWN.value,
                        effective_now_us,
                        detail,
                        operation_id,
                        OperationState.SENDING.value,
                    ),
                )
                if cursor.rowcount == 0:  # pragma: no cover - transaction serialized
                    continue
                connection.execute(
                    "UPDATE plans SET state = ? WHERE plan_id = ?",
                    (OperationState.UNKNOWN.value, plan_id),
                )
                connection.execute(
                    """
                    INSERT INTO operation_events(
                        operation_id, from_state, to_state, occurred_at_us, detail
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        operation_id,
                        OperationState.SENDING.value,
                        OperationState.UNKNOWN.value,
                        effective_now_us,
                        detail,
                    ),
                )
                recovered += 1
        return recovered

    def operation_events(self, operation_id: str) -> tuple[tuple[str, str, str | None], ...]:
        """Return ordered state transitions for diagnostics and tests."""

        canonical_id = validate_idempotency_key(operation_id)
        with self._connection() as connection:
            events = self._get_events(connection, canonical_id)
        return tuple(
            (event.from_state.value, event.to_state.value, event.detail) for event in events
        )

    @staticmethod
    def _get_events(
        connection: sqlite3.Connection, operation_id: str
    ) -> tuple[OperationEvent, ...]:
        rows = connection.execute(
            """
            SELECT event_id, from_state, to_state, occurred_at_us, detail FROM operation_events
            WHERE operation_id = ? ORDER BY event_id
            """,
            (operation_id,),
        ).fetchall()
        return tuple(
            OperationEvent(
                event_id=row["event_id"],
                from_state=OperationState(row["from_state"]),
                to_state=OperationState(row["to_state"]),
                occurred_at=_microseconds_to_datetime(row["occurred_at_us"]),
                detail=row["detail"],
            )
            for row in rows
        )

    def quick_check(self) -> bool:
        """Run SQLite's bounded integrity check."""

        with self._connection() as connection:
            row = connection.execute("PRAGMA quick_check(1)").fetchone()
        return row is not None and str(row[0]) == "ok"

    @contextmanager
    def _connection(self, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
        mode = "ro" if self._read_only or read_only else "rw"
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode={mode}",
            uri=True,
            isolation_level=None,
            timeout=self._busy_timeout_ms / 1000,
        )
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
            connection.execute("PRAGMA synchronous = FULL")
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise
            else:
                connection.commit()

    def _initialize_schema(self) -> None:
        # A read-only connection cannot checkpoint an unsupported WAL ledger.
        with self._connection(read_only=True) as connection:
            connection.execute("BEGIN")
            version = self._check_schema(connection, allow_upgrade=True)
            connection.commit()
        if version != SCHEMA_VERSION:
            states = ", ".join(f"'{state.value}'" for state in OperationState)
            with self._transaction() as connection:
                version = self._check_schema(connection, allow_upgrade=True)
                if version == 0:
                    self._create_schema(connection, states=states)
                elif version == 1:
                    # Preserve the absent endpoint of legacy operations.
                    self._create_target_schema(connection)
                if version != SCHEMA_VERSION:
                    self._create_retirement_schema(connection, states=states)
                    connection.execute(
                        "UPDATE schema_metadata SET version = ? WHERE singleton = 1",
                        (SCHEMA_VERSION,),
                    )
                    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

        # WAL is persistent. Set it only after successful schema eligibility
        # checks and migration, while still holding the initialization lock.
        with self._connection() as connection:
            row = connection.execute("PRAGMA journal_mode = WAL").fetchone()
            if row is None or row[0] != "wal":
                raise LedgerError("could not enable SQLite WAL mode")

    @staticmethod
    def _check_schema(connection: sqlite3.Connection, *, allow_upgrade: bool) -> int:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version in _LEGACY_SCHEMA_VERSIONS and not allow_upgrade:
            raise SchemaVersionError(
                f"ledger schema {version} needs a normal startup upgrade to {SCHEMA_VERSION}"
            )
        if version != SCHEMA_VERSION and (
            not allow_upgrade or version not in {0, *_LEGACY_SCHEMA_VERSIONS}
        ):
            raise SchemaVersionError(
                f"ledger schema {version} is unsupported; expected {SCHEMA_VERSION}"
            )
        objects = Ledger._schema_objects(connection)
        if version == 0:
            if objects:
                raise SchemaVersionError("unversioned non-empty database is not safe to migrate")
            return version

        added_in = {
            "operation_targets": _TARGET_SCHEMA_VERSION,
            "operation_retirements": SCHEMA_VERSION,
        }
        for (name, table), definition in Ledger._expected_schema().items():
            if version >= added_in.get(table, 1) and objects.get((name, table)) != definition:
                raise SchemaVersionError(
                    f"ledger schema has a missing or invalid {name} definition"
                )
        metadata = connection.execute(
            "SELECT version FROM schema_metadata WHERE singleton = 1"
        ).fetchone()
        if metadata is None or metadata[0] != version:
            raise SchemaVersionError("ledger schema metadata is inconsistent")
        return version

    @staticmethod
    def _schema_objects(connection: sqlite3.Connection) -> dict[tuple[str, str], str]:
        rows = connection.execute(
            """
            SELECT name, tbl_name, sql FROM sqlite_master
            WHERE sql IS NOT NULL AND substr(name, 1, 7) != 'sqlite_'
            """
        )
        return {(name, table): " ".join(sql.split()) for name, table, sql in rows}

    @staticmethod
    @cache
    def _expected_schema() -> dict[tuple[str, str], str]:
        # Use the same DDL as initialization to check columns, constraints and
        # immutability triggers without writing to the candidate database.
        states = ", ".join(f"'{state.value}'" for state in OperationState)
        with closing(sqlite3.connect(":memory:")) as reference:
            Ledger._create_schema(reference, states=states)
            Ledger._create_retirement_schema(reference, states=states)
            return Ledger._schema_objects(reference)

    @staticmethod
    def _create_schema(connection: sqlite3.Connection, *, states: str) -> None:
        connection.execute(
            """
            CREATE TABLE schema_metadata (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                version INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO schema_metadata(singleton, version) VALUES (1, ?)",
            (SCHEMA_VERSION,),
        )
        connection.execute(
            f"""
            CREATE TABLE plans (
                plan_id TEXT PRIMARY KEY
                    CHECK(length(plan_id) = 64)
                    CHECK(lower(plan_id) = plan_id)
                    CHECK(plan_id NOT GLOB '*[^0-9a-f]*'),
                canonical_json TEXT NOT NULL,
                created_at_us INTEGER NOT NULL,
                expires_at_us INTEGER NOT NULL CHECK(expires_at_us > created_at_us),
                state TEXT NOT NULL CHECK(state IN ({states}))
            )
            """
        )
        connection.execute(
            f"""
            CREATE TABLE operations (
                operation_id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                plan_id TEXT NOT NULL UNIQUE REFERENCES plans(plan_id) ON DELETE RESTRICT,
                state TEXT NOT NULL CHECK(state IN ({states})),
                created_at_us INTEGER NOT NULL,
                updated_at_us INTEGER NOT NULL,
                detail TEXT,
                owner_pid INTEGER,
                owner_boot_id TEXT,
                owner_start_ticks TEXT,
                CHECK(operation_id = idempotency_key),
                CHECK(length(operation_id) = 36),
                CHECK(lower(operation_id) = operation_id),
                CHECK(updated_at_us >= created_at_us)
            )
            """
        )
        connection.execute(
            f"""
            CREATE TABLE operation_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                operation_id TEXT NOT NULL REFERENCES operations(operation_id)
                    ON DELETE RESTRICT,
                from_state TEXT NOT NULL CHECK(from_state IN ({states})),
                to_state TEXT NOT NULL CHECK(to_state IN ({states})),
                occurred_at_us INTEGER NOT NULL,
                detail TEXT
            )
            """
        )
        connection.execute(
            "CREATE INDEX operation_events_operation_idx "
            "ON operation_events(operation_id, event_id)"
        )
        connection.execute(
            """
            CREATE TRIGGER plans_immutable_fields
            BEFORE UPDATE OF plan_id, canonical_json, created_at_us, expires_at_us ON plans
            BEGIN
                SELECT RAISE(ABORT, 'immutable plan fields cannot be updated');
            END
            """
        )
        connection.execute(
            """
            CREATE TRIGGER operation_binding_immutable
            BEFORE UPDATE OF operation_id, idempotency_key, plan_id, created_at_us ON operations
            BEGIN
                SELECT RAISE(ABORT, 'operation binding cannot be updated');
            END
            """
        )
        Ledger._create_target_schema(connection)

    @staticmethod
    def _create_target_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE operation_targets (
                operation_id TEXT PRIMARY KEY REFERENCES operations(operation_id)
                    ON DELETE RESTRICT,
                endpoint TEXT NOT NULL CHECK(length(endpoint) BETWEEN 1 AND 1024)
            )
            """
        )
        connection.execute(
            "CREATE INDEX operation_targets_endpoint_idx ON operation_targets(endpoint)"
        )
        connection.execute(
            """
            CREATE TRIGGER operation_target_immutable
            BEFORE UPDATE ON operation_targets
            BEGIN
                SELECT RAISE(ABORT, 'operation endpoint cannot be updated');
            END
            """
        )
        connection.execute(
            """
            CREATE TRIGGER operation_target_not_deleted
            BEFORE DELETE ON operation_targets
            BEGIN
                SELECT RAISE(ABORT, 'operation endpoint cannot be deleted');
            END
            """
        )

    @staticmethod
    def _create_retirement_schema(connection: sqlite3.Connection, *, states: str) -> None:
        connection.execute(
            f"""
            CREATE TABLE operation_retirements (
                operation_id TEXT PRIMARY KEY REFERENCES operation_targets(operation_id)
                    ON DELETE RESTRICT,
                plan_id TEXT NOT NULL REFERENCES plans(plan_id) ON DELETE RESTRICT,
                endpoint TEXT NOT NULL CHECK(length(endpoint) BETWEEN 1 AND 1024),
                prior_state TEXT NOT NULL CHECK(prior_state IN ({states})),
                event_id INTEGER NOT NULL REFERENCES operation_events(event_id) ON DELETE RESTRICT,
                retired_at_us INTEGER NOT NULL,
                evidence_json TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TRIGGER operation_retirement_immutable
            BEFORE UPDATE ON operation_retirements
            BEGIN
                SELECT RAISE(ABORT, 'operation retirement cannot be updated');
            END
            """
        )
        connection.execute(
            """
            CREATE TRIGGER operation_retirement_not_deleted
            BEFORE DELETE ON operation_retirements
            BEGIN
                SELECT RAISE(ABORT, 'operation retirement cannot be deleted');
            END
            """
        )
        connection.execute(
            """
            CREATE TRIGGER operation_retirement_not_replaced
            BEFORE INSERT ON operation_retirements
            WHEN EXISTS (
                SELECT 1 FROM operation_retirements WHERE operation_id = NEW.operation_id
            )
            BEGIN
                SELECT RAISE(ABORT, 'operation retirement cannot be replaced');
            END
            """
        )


def _validate_plan_id(plan_id: str) -> None:
    if not isinstance(plan_id, str) or _PLAN_ID_RE.fullmatch(plan_id) is None:
        raise PlanValidationError("plan_id must be exactly 64 lowercase hexadecimal characters")


def _validate_target_endpoint(value: str) -> None:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_TARGET_ENDPOINT_LENGTH
        or value.strip() != value
        or "\x00" in value
    ):
        raise OperationConflictError("target endpoint must be bounded, non-empty trusted text")


def _reject_json_constant(value: str) -> object:
    raise PlanValidationError(f"non-finite JSON constant is forbidden: {value}")


def _object_without_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PlanValidationError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _validate_canonical_json(value: str) -> None:
    if not isinstance(value, str):
        raise PlanValidationError("canonical_json must be a string")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PlanValidationError("canonical plan is not valid UTF-8 text") from exc
    if len(encoded) > MAX_PLAN_JSON_BYTES:
        raise PlanValidationError("canonical plan exceeds the ledger size limit")
    try:
        parsed = json.loads(
            value,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except PlanValidationError:
        raise
    except (json.JSONDecodeError, RecursionError) as exc:
        raise PlanValidationError(f"invalid plan JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise PlanValidationError("a canonical plan must be a JSON object")
    if canonical_plan_json(parsed) != value:
        raise PlanValidationError("plan JSON is not in canonical form")


def _require_aware_utc(value: datetime, *, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise PlanValidationError(f"{field} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _datetime_to_microseconds(value: datetime, *, field: str) -> int:
    utc_value = _require_aware_utc(value, field=field)
    delta = utc_value - _UNIX_EPOCH
    return ((delta.days * 86_400) + delta.seconds) * 1_000_000 + delta.microseconds


def _microseconds_to_datetime(value: int) -> datetime:
    return _UNIX_EPOCH + timedelta(microseconds=value)


def _plan_from_row(row: sqlite3.Row) -> PlanRecord:
    return PlanRecord(
        plan_id=str(row["plan_id"]),
        canonical_json=str(row["canonical_json"]),
        created_at=_microseconds_to_datetime(int(row["created_at_us"])),
        expires_at=_microseconds_to_datetime(int(row["expires_at_us"])),
        state=OperationState(str(row["state"])),
    )


def _operation_from_row(row: sqlite3.Row) -> OperationRecord:
    detail_raw = row["detail"]
    return OperationRecord(
        operation_id=str(row["operation_id"]),
        idempotency_key=str(row["idempotency_key"]),
        plan_id=str(row["plan_id"]),
        state=OperationState(str(row["state"])),
        created_at=_microseconds_to_datetime(int(row["created_at_us"])),
        updated_at=_microseconds_to_datetime(int(row["updated_at_us"])),
        detail=None if detail_raw is None else str(detail_raw),
    )


def _prepare_database_file(path: Path, *, create: bool, read_only: bool) -> None:
    flags = os.O_RDONLY if read_only else os.O_RDWR
    flags |= os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    if create:
        flags |= os.O_CREAT
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise StateDirectoryError(f"cannot safely open ledger database: {exc}") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise StateDirectoryError("ledger database must be a regular file")
        if info.st_uid != os.geteuid():
            raise StateDirectoryError("ledger database must be owned by the current user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise StateDirectoryError("ledger database must not grant group/other permissions")
    finally:
        os.close(descriptor)


def _current_process_identity() -> _ProcessIdentity:
    pid = os.getpid()
    return _ProcessIdentity(
        pid=pid,
        boot_id=_read_boot_id(),
        start_ticks=_read_process_start_ticks(pid),
    )


def _process_identity_from_row(row: sqlite3.Row) -> _ProcessIdentity:
    return _ProcessIdentity(
        pid=-1 if row["owner_pid"] is None else int(row["owner_pid"]),
        boot_id=row["owner_boot_id"],
        start_ticks=row["owner_start_ticks"],
    )


def _process_identity_is_alive(identity: _ProcessIdentity) -> bool:
    if identity.pid <= 0:
        return False
    try:
        os.kill(identity.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

    current_boot = _read_boot_id()
    if (
        identity.boot_id is not None
        and current_boot is not None
        and identity.boot_id != current_boot
    ):
        return False
    current_start = _read_process_start_ticks(identity.pid)
    # Failure to prove death must not let a second live server process alter an
    # in-flight operation owned by the first one.
    return not (
        identity.start_ticks is not None
        and current_start is not None
        and identity.start_ticks != current_start
    )


def _read_boot_id() -> str | None:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return None


def _read_process_start_ticks(pid: int) -> str | None:
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return None
    closing_parenthesis = stat_text.rfind(")")
    if closing_parenthesis < 0:
        return None
    remaining_fields = stat_text[closing_parenthesis + 2 :].split()
    # The tail starts at procfs field 3; starttime is field 22.
    if len(remaining_fields) <= _PROC_START_TICKS_INDEX:
        return None
    return remaining_fields[_PROC_START_TICKS_INDEX]
