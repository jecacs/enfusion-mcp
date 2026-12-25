"""Local ledger inspection and reviewed retirement for Workbench operators."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, PositiveInt

from .config import ServerConfig
from .ledger import Ledger, LedgerError, OperationInspection, OperationState, RetirementEvidence
from .locking import LockError, LockMode, TargetLockManager, TargetScope

_MAX_REVIEW_BYTES: Final = 512 * 1024


class _ReviewedRetirement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    plan_id: str
    idempotency_key: str
    target_endpoint: str
    target_scope_digest: str
    expected_state: str
    expected_event_id: PositiveInt
    operator: str
    reviewed_by: str
    backup_reference: str
    clients_quiesced_reference: str
    queued_actions_excluded_reference: str
    verified_project_state_reference: str
    decision_reference: str

    def evidence(self) -> RetirementEvidence:
        return RetirementEvidence(
            target_scope_digest=self.target_scope_digest,
            operator=self.operator,
            reviewed_by=self.reviewed_by,
            backup_reference=self.backup_reference,
            clients_quiesced_reference=self.clients_quiesced_reference,
            queued_actions_excluded_reference=self.queued_actions_excluded_reference,
            verified_project_state_reference=self.verified_project_state_reference,
            decision_reference=self.decision_reference,
        )


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate review field {key!r}")
        result[key] = value
    return result


def _read_review(path: Path) -> _ReviewedRetirement:
    if not path.is_file():
        raise ValueError("retirement evidence must be a regular JSON file")
    with path.open("rb") as stream:
        content = stream.read(_MAX_REVIEW_BYTES + 1)
    if len(content) > _MAX_REVIEW_BYTES:
        raise ValueError("retirement evidence exceeds 512 KiB")
    try:
        document = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except RecursionError as error:
        raise ValueError("retirement evidence must be a flat JSON object") from error
    return _ReviewedRetirement.model_validate(document)


def _scope_status(inspection: OperationInspection, config: ServerConfig, scope: TargetScope) -> str:
    if inspection.target_endpoint not in {None, scope.endpoint_canonical}:
        return "different"
    plan = json.loads(inspection.plan.canonical_json)
    context = plan.get("context")
    if not isinstance(context, dict):
        return "unverified"
    digest = context.get("targetScopeDigest")
    world = context.get("worldPath")
    if digest not in (None, scope.digest) or world not in (None, config.allowed_world.value):
        return "different"
    if digest is None or world is None:
        return "unverified"
    if inspection.operation is not None and inspection.target_endpoint is None:
        return "unverified"
    return "verified"


def _retire(
    ledger: Ledger,
    config: ServerConfig,
    scope: TargetScope,
    review: _ReviewedRetirement,
) -> dict[str, object]:
    if (
        review.target_endpoint != scope.endpoint_canonical
        or review.target_scope_digest != scope.digest
    ):
        raise ValueError("reviewed endpoint or project/world scope differs from the configuration")
    expected_state = OperationState(review.expected_state)
    evidence = review.evidence()
    locks = TargetLockManager(config.state_dir.path, allowed_root=config.state_dir.path.parent)
    with locks.sync_lock(scope, LockMode.EXCLUSIVE, wait_limit=0.0) as target_lock:
        inspection = ledger.inspect_operation(
            plan_id=review.plan_id,
            operation_id=review.idempotency_key,
        )
        status = _scope_status(inspection, config, scope)
        if status == "different":
            raise ValueError(
                "the stored operation belongs to a different endpoint, project or world"
            )
        if status == "unverified":
            raise ValueError(
                "the original plan lacks verified project/world identity for this target; "
                "preserve the unresolved binding and review it with its original runtime"
            )
        retirement = ledger.retire_operation(
            plan_id=review.plan_id,
            operation_id=review.idempotency_key,
            target_scope=scope,
            expected_state=expected_state,
            expected_event_id=review.expected_event_id,
            evidence=evidence,
            target_lock=target_lock,
        )
    return {"retirement": asdict(retirement)}


def _execute(args: argparse.Namespace) -> dict[str, object]:
    config = ServerConfig.from_env()
    scope = TargetScope.derive(
        workbench_host=config.workbench_host,
        workbench_port=config.workbench_port,
        project_host_path=config.project_host_path.path,
        project_engine_path=config.project_engine_path.value,
        world=config.allowed_world.value,
    )
    review = _read_review(args.evidence) if args.command == "retire" else None
    ledger = Ledger.open_existing(
        config.state_dir.path,
        allowed_root=config.state_dir.path.parent,
        read_only=review is None,
    )
    if review is not None:
        return _retire(ledger, config, scope, review)

    if args.command == "blocking":
        inspection = ledger.inspect_blocking_operation(scope.endpoint_canonical)
    else:
        inspection = ledger.inspect_operation(
            plan_id=args.plan_id,
            operation_id=args.idempotency_key,
        )
    return {
        "configured_endpoint": scope.endpoint_canonical,
        "configured_target_scope_digest": scope.digest,
        "scope_status": _scope_status(inspection, config, scope) if inspection else None,
        "inspection": asdict(inspection) if inspection else None,
    }


def _json_datetime(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"unexpected JSON value of type {type(value).__name__}")


def main(argv: Sequence[str] | None = None) -> int:
    """Use explicit server configuration and operate only on its existing ledger."""
    parser = argparse.ArgumentParser(
        prog="python -m enfusion_mcp.maintenance",
        description="Inspect an existing local ledger or record a reviewed retirement.",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="inspect a plan or operation", allow_abbrev=False)
    inspect.add_argument("--plan-id")
    inspect.add_argument("--idempotency-key")
    commands.add_parser("blocking", help="inspect the current endpoint blocker", allow_abbrev=False)
    retire = commands.add_parser(
        "retire",
        help="record a reviewed retirement",
        description="Record the reviewed disposition of an irrecoverable operation after "
        "quiescing clients, backing up state and verifying the original project and editor queue.",
        allow_abbrev=False,
    )
    retire.add_argument("--evidence", required=True, type=Path, help="reviewed JSON file")
    args = parser.parse_args(argv)
    if args.command == "inspect" and args.plan_id is None and args.idempotency_key is None:
        inspect.error("provide --plan-id, --idempotency-key or both")

    try:
        result = _execute(args)
    except (LedgerError, LockError, OSError, sqlite3.Error, ValueError) as error:
        print(f"maintenance refused: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, default=_json_datetime))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
