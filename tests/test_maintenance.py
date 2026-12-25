from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from enfusion_mcp.config import ServerConfig
from enfusion_mcp.ledger import DATABASE_FILENAME, Ledger, OperationState
from enfusion_mcp.locking import LockMode, TargetLockManager, TargetScope
from enfusion_mcp.maintenance import main

_KEY = "11111111-1111-4111-8111-111111111111"
_OTHER_KEY = "22222222-2222-4222-8222-222222222222"


def _environment(root: Path) -> dict[str, str]:
    project = root / "project"
    project.mkdir()
    prefix = root / "prefix"
    dosdevices = prefix / "dosdevices"
    dosdevices.mkdir(parents=True)
    (dosdevices / "z:").symlink_to(root)
    return {
        "ENFUSION_PLATFORM_MODE": "native-linux-proton",
        "ENFUSION_STEAM_TOOLS_APP_ID": "1874910",
        "ENFUSION_PROTON_PREFIX": str(prefix),
        "ENFUSION_WORKBENCH_HOST": "127.0.0.1",
        "ENFUSION_WORKBENCH_PORT": "5775",
        "ENFUSION_PROJECT_HOST_PATH": str(project),
        "ENFUSION_PROJECT_ENGINE_PATH": r"Z:\project",
        "ENFUSION_ALLOWED_WORLD": "$synthetic:world.ent",
        "ENFUSION_SAFE_MODE": "1",
        "ENFUSION_STATE_DIR": str(root / "state"),
    }


@pytest.fixture
def configured_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TargetScope:
    for name in tuple(os.environ):
        if name.startswith("ENFUSION_"):
            monkeypatch.delenv(name)
    for name, value in _environment(tmp_path).items():
        monkeypatch.setenv(name, value)
    config = ServerConfig.from_env()
    return TargetScope.derive(
        workbench_host=config.workbench_host,
        workbench_port=config.workbench_port,
        project_host_path=config.project_host_path.path,
        project_engine_path=config.project_engine_path.value,
        world=config.allowed_world.value,
    )


def _store_binding(
    ledger: Ledger,
    scope: TargetScope,
    *,
    identity: str = "verified",
) -> str:
    context = {"worldPath": "$synthetic:world.ent"}
    if identity == "other-world":
        context["worldPath"] = "$synthetic:other.ent"
    if identity != "legacy":
        context["targetScopeDigest"] = "0" * 64 if identity == "other-project" else scope.digest
    now = datetime.now(tz=UTC)
    plan = ledger.save_plan(
        {"context": context},
        created_at=now,
        expires_at=now + timedelta(minutes=5),
    )
    ledger.bind_operation(plan_id=plan.plan_id, idempotency_key=_KEY)
    endpoint = scope.endpoint_canonical
    if identity == "other-endpoint":
        endpoint = endpoint.replace('"workbenchPort":5775', '"workbenchPort":5776')
    ledger.transition_operation(
        _KEY,
        OperationState.SENDING,
        target_endpoint=None if identity == "unknown-endpoint" else endpoint,
    )
    return plan.plan_id


def _review(ledger: Ledger, scope: TargetScope, plan_id: str) -> dict[str, object]:
    inspection = ledger.inspect_operation(plan_id=plan_id, operation_id=_KEY)
    return {
        "plan_id": plan_id,
        "idempotency_key": _KEY,
        "target_endpoint": scope.endpoint_canonical,
        "target_scope_digest": scope.digest,
        "expected_state": OperationState.UNKNOWN,
        "expected_event_id": inspection.events[-1].event_id,
        "operator": "Synthetic Operator",
        "reviewed_by": "Synthetic Reviewer",
        "backup_reference": "case-001/complete-state-backup",
        "clients_quiesced_reference": "case-001/client-shutdown-log",
        "queued_actions_excluded_reference": "case-001/editor-session-inspection",
        "verified_project_state_reference": "case-001/independent-project-diff",
        "decision_reference": "case-001/reviewed-disposition",
    }


def _retire(root: Path, review: dict[str, object]) -> int:
    path = root / "review.json"
    path.write_text(json.dumps(review), encoding="utf-8")
    return main(["retire", "--evidence", str(path)])


@pytest.mark.parametrize("existing_state_dir", [False, True])
def test_inspection_never_initializes_ledger(
    tmp_path: Path,
    configured_target: TargetScope,
    capsys: pytest.CaptureFixture[str],
    *,
    existing_state_dir: bool,
) -> None:
    state_dir = tmp_path / "state"
    if existing_state_dir:
        state_dir.mkdir(mode=0o700)

    assert main(["blocking"]) == 2
    assert state_dir.exists() is existing_state_dir
    assert not (state_dir / DATABASE_FILENAME).exists()
    result = capsys.readouterr()
    assert result.out == ""
    assert "maintenance refused" in result.err


def test_inspection_requires_explicit_target(
    tmp_path: Path,
    configured_target: TargetScope,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("ENFUSION_WORKBENCH_PORT")

    assert main(["blocking"]) == 2
    assert "ENFUSION_WORKBENCH_PORT" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


def test_read_only_inspection_by_plan_key_and_endpoint(
    tmp_path: Path,
    configured_target: TargetScope,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger = Ledger(tmp_path / "state", allowed_root=tmp_path)
    plan_id = _store_binding(ledger, configured_target)
    # A read-only maintenance command should preserve this sender and its evidence.
    original_events = ledger.operation_events(_KEY)

    for args in (
        ["inspect", "--plan-id", plan_id],
        ["inspect", "--idempotency-key", _KEY],
        ["blocking"],
    ):
        assert main(args) == 0
        result = json.loads(capsys.readouterr().out)
        inspection = result["inspection"]
        assert result["configured_target_scope_digest"] == configured_target.digest
        assert result["scope_status"] == "verified"
        assert inspection["operation"]["operation_id"] == _KEY
        assert inspection["operation"]["state"] == "SENDING"
        assert inspection["events"][-1]["to_state"] == "SENDING"
        assert inspection["retirement"] is None
    assert ledger.operation_events(_KEY) == original_events
    assert not (ledger.state_dir / configured_target.lock_filename).exists()

    assert main(["inspect", "--plan-id", plan_id, "--idempotency-key", _OTHER_KEY]) == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert "maintenance refused" in result.err


def test_reviewed_retirement_is_visible_in_history_and_removes_blocker(
    tmp_path: Path,
    configured_target: TargetScope,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger = Ledger(tmp_path / "state", allowed_root=tmp_path)
    plan_id = _store_binding(ledger, configured_target)
    ledger.transition_operation(_KEY, OperationState.UNKNOWN, detail="reply lost")
    original = ledger.inspect_operation(operation_id=_KEY)
    review = _review(ledger, configured_target, plan_id)

    assert _retire(tmp_path, review) == 0
    retirement = json.loads(capsys.readouterr().out)["retirement"]
    assert retirement["prior_state"] == "UNKNOWN"
    assert retirement["plan_id"] == plan_id
    assert retirement["operation_id"] == _KEY
    assert retirement["evidence"]["operator"] == review["operator"]
    assert retirement["evidence"]["decision_reference"] == review["decision_reference"]

    assert main(["inspect", "--plan-id", plan_id, "--idempotency-key", _KEY]) == 0
    inspection = json.loads(capsys.readouterr().out)["inspection"]
    assert inspection["retirement"] == retirement
    restored = ledger.inspect_operation(operation_id=_KEY)
    assert restored.events[: len(original.events)] == original.events
    assert main(["blocking"]) == 0
    assert json.loads(capsys.readouterr().out)["inspection"] is None

    assert _retire(tmp_path, review) == 2
    assert "permanently retired" in capsys.readouterr().err
    assert ledger.inspect_operation(operation_id=_KEY) == restored


@pytest.mark.parametrize(
    "identity",
    ["legacy", "other-project", "other-world", "other-endpoint", "unknown-endpoint"],
)
def test_retirement_refuses_unverified_original_plan_target(
    tmp_path: Path,
    configured_target: TargetScope,
    capsys: pytest.CaptureFixture[str],
    identity: str,
) -> None:
    ledger = Ledger(tmp_path / "state", allowed_root=tmp_path)
    plan_id = _store_binding(ledger, configured_target, identity=identity)
    ledger.transition_operation(_KEY, OperationState.UNKNOWN)

    assert main(["blocking"]) == 0
    result = json.loads(capsys.readouterr().out)
    if identity == "other-endpoint":
        assert result["inspection"] is None
        assert main(["inspect", "--idempotency-key", _KEY]) == 0
        result = json.loads(capsys.readouterr().out)
    legacy = identity in {"legacy", "unknown-endpoint"}
    assert result["scope_status"] == ("unverified" if legacy else "different")
    assert result["inspection"]["operation"]["operation_id"] == _KEY

    assert _retire(tmp_path, _review(ledger, configured_target, plan_id)) == 2
    expected_error = (
        "lacks verified project/world identity" if legacy else "belongs to a different endpoint"
    )
    assert expected_error in capsys.readouterr().err
    assert ledger.get_retirement(_KEY) is None


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("backup_reference", ""),
        ("queued_actions_excluded_reference", " "),
        ("reviewed_by", "synthetic operator"),
        ("target_endpoint", "a different endpoint"),
        ("target_scope_digest", "0" * 64),
        ("expected_event_id", True),
        ("expected_state", "PARTIAL"),
    ],
)
def test_retirement_rejects_mismatched_review_and_insufficient_evidence(
    tmp_path: Path,
    configured_target: TargetScope,
    capsys: pytest.CaptureFixture[str],
    field: str,
    invalid: object,
) -> None:
    ledger = Ledger(tmp_path / "state", allowed_root=tmp_path)
    plan_id = _store_binding(ledger, configured_target)
    ledger.transition_operation(_KEY, OperationState.UNKNOWN)
    review = _review(ledger, configured_target, plan_id) | {field: invalid}

    assert _retire(tmp_path, review) == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert "maintenance refused" in result.err
    assert ledger.get_retirement(_KEY) is None


def test_retirement_rechecks_event_after_state_changes_away_and_back(
    tmp_path: Path,
    configured_target: TargetScope,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger = Ledger(tmp_path / "state", allowed_root=tmp_path)
    plan_id = _store_binding(ledger, configured_target)
    ledger.transition_operation(_KEY, OperationState.UNKNOWN)
    review = _review(ledger, configured_target, plan_id)
    ledger.transition_operation(_KEY, OperationState.ROLLBACK_FAILED)
    ledger.transition_operation(_KEY, OperationState.UNKNOWN)

    assert _retire(tmp_path, review) == 2
    assert "history has changed since review" in capsys.readouterr().err
    assert ledger.get_retirement(_KEY) is None


def test_retirement_refuses_held_endpoint_lock_and_live_send_owner(
    tmp_path: Path,
    configured_target: TargetScope,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger = Ledger(tmp_path / "state", allowed_root=tmp_path)
    plan_id = _store_binding(ledger, configured_target)
    review = _review(ledger, configured_target, plan_id)
    review["expected_state"] = OperationState.SENDING
    lock_manager = TargetLockManager(ledger.state_dir, allowed_root=tmp_path)

    with lock_manager.sync_lock(configured_target, LockMode.EXCLUSIVE):
        assert _retire(tmp_path, review) == 2
    assert "timed out acquiring exclusive lock" in capsys.readouterr().err

    assert _retire(tmp_path, review) == 2
    assert "live sender" in capsys.readouterr().err
    assert ledger.get_operation(_KEY).state is OperationState.SENDING
    assert ledger.get_retirement(_KEY) is None


def test_review_rejects_duplicate_fields_before_opening_ledger(
    tmp_path: Path,
    configured_target: TargetScope,
    capsys: pytest.CaptureFixture[str],
) -> None:
    evidence_path = tmp_path / "review.json"
    evidence_path.write_text('{"expected_state":"UNKNOWN","expected_state":"SENDING"}')

    assert main(["retire", "--evidence", str(evidence_path)]) == 2
    assert "duplicate review field 'expected_state'" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


def test_module_entry_point(tmp_path: Path, configured_target: TargetScope) -> None:
    Ledger(tmp_path / "state", allowed_root=tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "enfusion_mcp.maintenance", "blocking"],
        capture_output=True,
        check=False,
        text=True,
        timeout=5,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["inspection"] is None
