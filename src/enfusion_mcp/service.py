"""Safe business service independent of MCP transport and model vendors."""

from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID

from pydantic import ValidationError

from .bridge_models import (
    BRIDGE_BUILD_ID,
    BRIDGE_PROTOCOL_VERSION,
    BridgeContextResponse,
    BridgeTerrainSampleRequest,
    BridgeTerrainSampleResponse,
)
from .catalog import PRODUCTION_CATALOG, VegetationCatalog
from .config import ServerConfig
from .coordinator import ApplyCoordinator, CoordinatorError, CoordinatorErrorCode
from .ledger import (
    Ledger,
    LedgerError,
    OperationNotFoundError,
    OperationRecord,
    OperationState,
    PlanRecord,
)
from .locking import LockError, TargetLockManager, TargetScope
from .models import (
    BoundsXZ,
    OperationStateName,
    PlanEligibilityCode,
    ToolErrorInfo,
    Vec3,
    VegetationApplyInput,
    VegetationApplyOutput,
    VegetationCatalogOutput,
    VegetationEffectiveLimits,
    VegetationPlanInput,
    VegetationPlanOutput,
    VegetationPlanReview,
    WorkbenchStatusOutput,
    WorldContextOutput,
)
from .net_api import (
    JsonValue,
    NetApiClient,
    NetApiError,
    NetApiPhase,
    UnknownOutcomeError,
    WorkbenchApiError,
)
from .offload import run_blocking
from .planner import (
    ALGORITHM_VERSION,
    ANGLE_SCALE,
    COORDINATE_SCALE,
    SCALE_SCALE,
    CatalogValidationError,
    PlannerError,
    PlanningContext,
    PreparedVegetationPlan,
    TerrainBounds,
    TerrainContractError,
    TerrainSample,
    VegetationPlan,
    finalize_vegetation_plan,
    prepare_vegetation_plan,
    underfilled_output,
    validate_vegetation_input,
)

MANUAL_START_GUIDANCE = (
    "Start Arma Reforger Tools manually through Steam/Proton, open the intended project, "
    "and enable File > Options > General > Net API. The server never starts Workbench."
)
MAX_ERROR_PAYLOAD_CHARS = 1024
MAX_ERROR_MESSAGE_CHARS = 2048
LOCK_FAILED_MESSAGE = (
    "Could not acquire the Workbench target lock. Check the local state directory."
)
SENDABLE_STATES = frozenset({OperationState.PLANNED, OperationState.PRE_SEND_FAILED})
BRIDGE_MISMATCH_CODES = frozenset(
    {"BRIDGE_VERSION_MISMATCH", "BRIDGE_BUILD_MISMATCH", "CATALOG_MISMATCH"}
)
NEW_PLAN_NEXT_ACTION = (
    "Deliberately change an input included in the plan ID, such as the seed, "
    "then review the new plan."
)
PLAN_NEXT_ACTIONS: Mapping[PlanEligibilityCode, str] = {
    "REVIEW_REQUIRED": "Review the exact placements and obtain approval before applying this plan.",
    "UNDERFILLED_REVIEW": "Review the actual accepted count and placements before approving apply.",
    "SAME_KEY_ONLY": "Review the accepted placements, then apply explicitly with the original key.",
    "CREATE_DISABLED": "Apply requires a matching server and bridge build with creation enabled.",
    "PLAN_EXPIRED": (
        f"Repeating unchanged inputs preserves the original expiry. {NEW_PLAN_NEXT_ACTION}"
    ),
    "TARGET_OPERATION_UNRESOLVED": "Recover the blocking operation in its original project first.",
    "RECONCILE_ONLY": "Reuse the original plan ID and key to reconcile the earlier operation.",
    "OPERATION_RETIRED": "Review the recorded disposition locally before preparing a new plan.",
}


def _tool_error(
    code: str,
    message: str,
    *,
    retryable: bool = False,
    unknown_outcome: bool = False,
    **details: str | int | float | bool | None,
) -> ToolErrorInfo:
    return ToolErrorInfo(
        code=code,
        message=message[:MAX_ERROR_MESSAGE_CHARS],
        retryable=retryable,
        unknown_outcome=unknown_outcome,
        details=details,
    )


def _is_unknown_apply_outcome(code: str, state: OperationState | None = None) -> bool:
    return code == CoordinatorErrorCode.UNKNOWN_OUTCOME.value or state in {
        OperationState.SENDING,
        OperationState.UNKNOWN,
        OperationState.ROLLBACK_FAILED,
    }


def _typed_net_error(
    error: NetApiError, *, include_workbench_diagnostics: bool = True
) -> ToolErrorInfo:
    details: dict[str, str | int | float | bool | None] = {
        "send_started": error.send_started,
    }
    workbench_error: WorkbenchApiError | None = None
    if isinstance(error, WorkbenchApiError):
        workbench_error = error
    if isinstance(error, UnknownOutcomeError):
        details["cause_code"] = error.cause.code.value
        details["cause_phase"] = error.cause.phase.value
        details["cause_send_started"] = error.cause.send_started
        if isinstance(error.cause, WorkbenchApiError):
            workbench_error = error.cause
    if workbench_error is not None and include_workbench_diagnostics:
        encoded_payload = workbench_error.payload.encode("utf-8")
        details["workbench_status"] = workbench_error.status[:256]
        details["workbench_payload"] = workbench_error.payload[:MAX_ERROR_PAYLOAD_CHARS]
        details["workbench_payload_bytes"] = len(encoded_payload)
        details["workbench_payload_truncated"] = (
            len(workbench_error.payload) > MAX_ERROR_PAYLOAD_CHARS
        )
        details["workbench_payload_sha256"] = hashlib.sha256(encoded_payload).hexdigest()
    message = str(error)
    if isinstance(error, WorkbenchApiError) and not include_workbench_diagnostics:
        message = "Workbench NET API returned an unsuccessful status."
    if error.code.value == "CONNECTION_REFUSED":
        message = f"{message} {MANUAL_START_GUIDANCE}"
    encoded_message = message.encode("utf-8")
    if len(message) > MAX_ERROR_MESSAGE_CHARS:
        details["message_bytes"] = len(encoded_message)
        details["message_truncated"] = True
        details["message_sha256"] = hashlib.sha256(encoded_message).hexdigest()
        message = message[:MAX_ERROR_MESSAGE_CHARS]
    return ToolErrorInfo(
        code=error.code.value,
        message=message,
        phase=error.phase.value,
        retryable=(
            not isinstance(error, UnknownOutcomeError)
            and error.code.value in {"CONNECTION_REFUSED", "CONNECTION_LOST", "TIMEOUT"}
        ),
        unknown_outcome=isinstance(error, UnknownOutcomeError),
        details=details,
    )


def _object_payload(value: JsonValue, endpoint: str) -> Mapping[str, JsonValue]:
    if not isinstance(value, dict):
        raise ValueError(f"{endpoint} returned a non-object payload")
    return value


def _status_flag(payload: Mapping[str, JsonValue], field: str, endpoint: str) -> bool | None:
    if field not in payload:
        return None
    value = payload[field]
    if type(value) is not bool:
        raise ValueError(f"{endpoint}.{field} must be a boolean")
    return value


def _snapshot_net_error(error: NetApiError) -> ToolErrorInfo:
    info = _typed_net_error(error, include_workbench_diagnostics=False)
    if isinstance(error, WorkbenchApiError):
        return info.model_copy(
            update={
                "message": "Workbench rejected the request. Verify the matching bridge handlers "
                "are installed and their scripts validate in Workbench."
            }
        )
    return info


class SafeRuntimeService:
    """Implement safe tools over a separately testable NET API client."""

    def __init__(  # noqa: PLR0913 - explicit dependencies make policy wiring auditable
        self,
        config: ServerConfig,
        client: NetApiClient,
        *,
        catalog: VegetationCatalog = PRODUCTION_CATALOG,
        ledger: Ledger,
        lock_manager: TargetLockManager,
        target_scope: TargetScope,
    ) -> None:
        try:
            client_address = client.workbench_address
        except AttributeError as error:
            raise TypeError("client must expose its immutable Workbench address") from error
        if client_address != config.workbench_address:
            raise ValueError(
                "NET API client target does not match the validated server configuration"
            )
        expected_state_dir = config.state_dir.path.resolve(strict=True)
        if ledger.state_dir != expected_state_dir or lock_manager.state_dir != expected_state_dir:
            raise ValueError(
                "ledger and lock manager must use the configured shared state directory"
            )
        expected_scope = TargetScope.derive(
            workbench_host=config.workbench_host,
            workbench_port=config.workbench_port,
            project_host_path=config.project_host_path.path,
            project_engine_path=config.project_engine_path.value,
            world=config.allowed_world.value,
        )
        if target_scope != expected_scope:
            raise ValueError("target scope does not match the validated server configuration")
        if type(catalog) is not VegetationCatalog:
            raise TypeError("catalog must be an immutable VegetationCatalog")
        self._config = config
        self._client = client
        self._catalog = catalog
        self._ledger = ledger
        self._lock_manager = lock_manager
        self._target_scope = target_scope
        self._coordinator = ApplyCoordinator(
            ledger=ledger,
            lock_manager=lock_manager,
            target_scope=target_scope,
            bridge=client,
            expected_catalog_hash=catalog.catalog_hash,
            expected_prefabs=frozenset(entry.resource_name for entry in catalog.entries),
            expected_world_path=config.allowed_world.value,
            validate_observed_world_path=config.validate_observed_world_path,
        )

    async def workbench_status(self) -> WorkbenchStatusOutput:
        reachable = False
        workbench_running = editor_running = None
        workbench_compiled = editor_compiled = None
        error_info = None
        try:
            raw_workbench = await self._client.call("IsWorkbenchRunning")
            reachable = True
            workbench = _object_payload(raw_workbench, "IsWorkbenchRunning")
            workbench_running = _status_flag(workbench, "IsRunning", "IsWorkbenchRunning")
            workbench_compiled = _status_flag(workbench, "ScriptsCompiled", "IsWorkbenchRunning")
            editor = _object_payload(
                await self._client.call("IsWorldEditorRunning"),
                "IsWorldEditorRunning",
            )
            editor_running = _status_flag(editor, "IsRunning", "IsWorldEditorRunning")
            editor_compiled = _status_flag(editor, "ScriptsCompiled", "IsWorldEditorRunning")
        except NetApiError as error:
            reachable = reachable or error.phase not in {
                NetApiPhase.BEFORE_CONNECT,
                NetApiPhase.CONNECT,
            }
            error_info = _typed_net_error(error, include_workbench_diagnostics=False)
        except ValueError as error:
            error_info = _tool_error("INVALID_RESPONSE", str(error))

        if not reachable or False in (workbench_running, editor_running):
            message = MANUAL_START_GUIDANCE
        elif error_info is not None:
            message = "Workbench returned an invalid or incomplete module status."
        elif False in (workbench_compiled, editor_compiled):
            message = "Validate scripts in Workbench before using the bridge."
        elif None in (workbench_running, editor_running, workbench_compiled, editor_compiled):
            message = "Workbench did not report every module running and script compilation status."
        else:
            message = "Workbench and World Editor report running with compiled scripts."

        return WorkbenchStatusOutput(
            ok=error_info is None,
            reachable=reachable,
            workbench_running=workbench_running,
            world_editor_running=editor_running,
            workbench_scripts_compiled=workbench_compiled,
            world_editor_scripts_compiled=editor_compiled,
            host=self._config.workbench_host,
            port=self._config.workbench_port,
            message=message,
            error=error_info,
        )

    async def world_context(self) -> WorldContextOutput:
        try:
            context = await self._fetch_context()
        except NetApiError as error:
            return self._context_error_output(_snapshot_net_error(error))
        except PlannerError as error:
            return self._context_error_output(
                _tool_error(error.code, str(error)),
                bridge_compatible=error.code not in BRIDGE_MISMATCH_CODES,
                project_verified=(
                    False if error.code in {"PROJECT_UNVERIFIED", "WORLD_NOT_ALLOWED"} else None
                ),
            )
        except (ValidationError, ValueError):
            return self._context_error_output(
                _tool_error(
                    "INVALID_RESPONSE",
                    "Workbench returned an invalid context. Validate the matching bridge scripts.",
                )
            )
        bounds = context.terrain_bounds
        plan_blocker = None
        try:
            self._validate_planning_snapshot(context)
        except PlannerError as error:
            plan_blocker = _tool_error(error.code, str(error))
        return WorldContextOutput(
            ok=True,
            world_path=context.world_path,
            mode=context.mode,
            subscene=context.current_subscene,
            current_layer_id=context.current_layer_id,
            active_layer_path=context.active_layer_path,
            active_layer_locked=context.active_layer_locked,
            terrain_bounds=(
                BoundsXZ(
                    min_x=bounds.min_x,
                    min_z=bounds.min_z,
                    max_x=bounds.max_x,
                    max_z=bounds.max_z,
                )
                if bounds is not None
                else None
            ),
            selection_count=context.selection_count,
            selected_name=context.selected_name or None,
            selected_class=context.selected_class or None,
            polygon_compatible=context.polygon_compatible,
            shape_closed=context.shape_closed,
            shape_points_world=[
                Vec3(x=point.x, y=point.y, z=point.z) for point in context.shape_points_world
            ],
            bridge_protocol_version=context.bridge_protocol_version,
            bridge_build_id=context.bridge_build_id,
            catalog_hash=context.catalog_hash,
            bridge_compatible=True,
            project_verified=True,
            catalog_ready=self._catalog.production_ready,
            bridge_create_enabled=context.create_enabled,
            create_enabled=self._catalog.create_enabled and context.create_enabled,
            plan_blocker=plan_blocker,
        )

    def _context_error_output(
        self,
        error: ToolErrorInfo,
        *,
        bridge_compatible: bool | None = None,
        project_verified: bool | None = None,
    ) -> WorldContextOutput:
        return WorldContextOutput(
            ok=False,
            catalog_ready=self._catalog.production_ready,
            create_enabled=None if self._catalog.create_enabled else False,
            bridge_compatible=bridge_compatible,
            project_verified=project_verified,
            error=error,
        )

    async def vegetation_catalog(self) -> VegetationCatalogOutput:
        return self._catalog.as_output()

    async def vegetation_plan(self, request: VegetationPlanInput) -> VegetationPlanOutput:
        try:
            validated = await run_blocking(validate_vegetation_input, request, self._catalog)
            request = validated.request
        except PlannerError as error:
            return underfilled_output(request, error)
        try:
            async with self._lock_manager.shared(self._target_scope):
                bridge_context = await self._fetch_context()
                prepared, terrain_request = await run_blocking(
                    self._prepare_terrain_request, bridge_context, request
                )
                raw_terrain = await self._client.call(
                    "EnfusionMCP_TerrainSample", terrain_request.model_dump(mode="json")
                )
                return await run_blocking(
                    self._finish_plan,
                    prepared,
                    terrain_request,
                    raw_terrain,
                    bridge_context.create_enabled,
                )
        except NetApiError as error:
            error_info = _snapshot_net_error(error)
        except (PlannerError, CatalogValidationError, TerrainContractError) as error:
            return underfilled_output(request, error)
        except (LedgerError, sqlite3.Error, OSError):
            error_info = _tool_error("LEDGER_ERROR", "Could not persist the vegetation plan.")
        except (ValidationError, ValueError):
            error_info = _tool_error("INVALID_RESPONSE", "Workbench returned an invalid snapshot.")
        except LockError:
            error_info = _tool_error("LOCK_FAILED", LOCK_FAILED_MESSAGE)
        return VegetationPlanOutput(
            ok=False,
            algorithm_version=ALGORITHM_VERSION,
            requested_count=request.count,
            target_layer=request.target_layer,
            error=error_info,
        )

    def _prepare_terrain_request(
        self, context: BridgeContextResponse, request: VegetationPlanInput
    ) -> tuple[PreparedVegetationPlan, BridgeTerrainSampleRequest]:
        planning_context = self._planning_context(context)
        prepared = prepare_vegetation_plan(planning_context, request, self._catalog)
        terrain_request = BridgeTerrainSampleRequest.model_validate(
            {
                "bridgeBuildId": context.bridge_build_id,
                "catalogHash": context.catalog_hash,
                "worldPath": context.world_path,
                "worldAbsolutePath": context.world_absolute_path,
                "subscene": context.current_subscene,
                "targetLayer": request.target_layer,
                "targetLayerId": context.current_layer_id,
                "selectedName": context.selected_name,
                "selectedClass": context.selected_class,
                "shapePointsWorld": context.shape_points_world,
                "points": [{"x": q.x, "z": q.z} for q in prepared.terrain_queries],
            }
        )
        return prepared, terrain_request

    def _finish_plan(
        self,
        prepared: PreparedVegetationPlan,
        terrain_request: BridgeTerrainSampleRequest,
        raw_terrain: JsonValue,
        bridge_create_enabled: bool,
    ) -> VegetationPlanOutput:
        terrain_response = BridgeTerrainSampleResponse.model_validate(raw_terrain)
        self._validate_terrain_reply(terrain_request, terrain_response)
        samples = tuple(
            TerrainSample(
                requested_x=item.requested_x,
                requested_z=item.requested_z,
                has_terrain=item.has_terrain,
                terrain_y=item.terrain_y,
                normal_x=item.normal_x,
                normal_y=item.normal_y,
                normal_z=item.normal_z,
            )
            for item in terrain_response.results
        )
        plan = finalize_vegetation_plan(prepared, samples, created_at=datetime.now(tz=UTC))
        persisted = self._ledger.store_plan(
            canonical_json=plan.canonical_json,
            created_at=plan.created_at,
            expires_at=plan.expires_at,
            plan_id=plan.plan_id,
        )
        review = self._plan_review(plan, prepared, persisted, bridge_create_enabled)
        return plan.as_output().model_copy(
            update={
                "created_at": persisted.created_at.isoformat(),
                "expires_at": persisted.expires_at.isoformat(),
                "review": review,
            }
        )

    def _plan_review(
        self,
        plan: VegetationPlan,
        prepared: PreparedVegetationPlan,
        persisted: PlanRecord,
        bridge_create_enabled: bool,
    ) -> VegetationPlanReview:
        operation = self._ledger.get_operation_for_plan(persisted.plan_id)
        operation_id = operation.operation_id if operation is not None else None
        state = operation.state if operation is not None else persisted.state
        expired = persisted.is_expired()
        retired = operation_id is not None and self._ledger.get_retirement(operation_id) is not None
        accepted_count = len(plan.placements)
        code: PlanEligibilityCode
        if retired:
            code = "OPERATION_RETIRED"
        elif state not in SENDABLE_STATES:
            code = "RECONCILE_ONLY"
        elif expired:
            code = "PLAN_EXPIRED"
        elif (
            self._ledger.get_blocking_operation(
                self._target_scope.endpoint_canonical, excluding_operation_id=operation_id
            )
            is not None
        ):
            code = "TARGET_OPERATION_UNRESOLVED"
        elif not (self._catalog.create_enabled and bridge_create_enabled):
            code = "CREATE_DISABLED"
        elif operation_id is not None:
            code = "SAME_KEY_ONLY"
        elif accepted_count < plan.requested_count:
            code = "UNDERFILLED_REVIEW"
        else:
            code = "REVIEW_REQUIRED"

        next_action = PLAN_NEXT_ACTIONS[code]
        if code == "RECONCILE_ONLY" and state is OperationState.APPLIED:
            next_action = (
                "The batch was applied. Reuse the original key to check its current state."
            )
        elif code == "RECONCILE_ONLY" and state is OperationState.UNDONE:
            next_action = (
                "The batch is absent. Repeating unchanged inputs returns the same undone plan. "
                f"{NEW_PLAN_NEXT_ACTION}"
            )
        elif code == "RECONCILE_ONLY" and state is OperationState.ROLLBACK_VERIFIED:
            next_action = (
                "Rollback was verified. Resolve the cause of the failed create before planning. "
                f"{NEW_PLAN_NEXT_ACTION}"
            )
        return VegetationPlanReview(
            world_path=prepared.world_path,
            selected_name=prepared.selected_name,
            selected_class=prepared.selected_class,
            accepted_count=accepted_count,
            prefab_counts=dict(Counter(placement.prefab for placement in plan.placements)),
            effective_limits=VegetationEffectiveLimits(
                min_spacing_m=prepared.min_spacing_units / COORDINATE_SCALE,
                max_slope_deg=prepared.max_slope_units / ANGLE_SCALE,
                scale_min=prepared.scale_min_units / SCALE_SCALE,
                scale_max=prepared.scale_max_units / SCALE_SCALE,
            ),
            state=state.value,
            expired=expired,
            operation_id=operation_id,
            retired=retired,
            create_eligible=code in {"REVIEW_REQUIRED", "UNDERFILLED_REVIEW", "SAME_KEY_ONLY"},
            eligibility_code=code,
            next_action=next_action,
        )

    async def vegetation_apply(
        self,
        plan_id: str,
        idempotency_key: UUID,
    ) -> VegetationApplyOutput:
        validated = VegetationApplyInput(plan_id=plan_id, idempotency_key=str(idempotency_key))
        operation_id = validated.idempotency_key
        if not self._catalog.production_ready:
            return await run_blocking(
                self._apply_error_output,
                plan_id,
                operation_id,
                "CATALOG_NOT_READY",
                "Apply is fail-closed while the production catalog is unverified.",
            )
        try:
            if self._catalog.create_enabled:
                result = await self._coordinator.apply(plan_id, operation_id)
            else:
                operation = await run_blocking(self._ledger.get_operation_for_plan, plan_id)
                if (
                    operation is None
                    or operation.operation_id != operation_id
                    or operation.state in SENDABLE_STATES
                ):
                    return await run_blocking(
                        self._apply_error_output,
                        plan_id,
                        operation_id,
                        "CREATE_DISABLED",
                        "This server build has disabled vegetation creation.",
                    )
                result = await self._coordinator.reconcile(plan_id, operation_id)
        except CoordinatorError as error:
            return await run_blocking(
                self._apply_error_output,
                plan_id,
                operation_id,
                error.code.value,
                LOCK_FAILED_MESSAGE
                if error.code is CoordinatorErrorCode.LOCK_FAILED
                else str(error),
                blocking_operation=error.blocking_operation,
            )
        except (LedgerError, sqlite3.Error, OSError):
            return await run_blocking(
                self._apply_error_output,
                plan_id,
                operation_id,
                "LEDGER_ERROR",
                "Could not read or persist vegetation apply state. "
                "Keep the original plan ID and idempotency key for recovery.",
            )
        error_info = None
        if not result.ok:
            code = result.error_code or CoordinatorErrorCode.STATE_CONFLICT
            code_text = code.value if isinstance(code, CoordinatorErrorCode) else code
            error_info = _tool_error(
                code_text,
                result.message or code_text,
                unknown_outcome=_is_unknown_apply_outcome(code_text, result.state),
            )
        return VegetationApplyOutput(
            ok=result.ok,
            plan_id=result.plan_id,
            operation_id=result.operation_id,
            state=result.state.value,
            created_count=result.created_count,
            matched_count=result.matched_count,
            reconciled=result.reconciled,
            error=error_info,
        )

    def _apply_error_output(
        self,
        plan_id: str,
        operation_id: str,
        code: str,
        message: str,
        *,
        blocking_operation: OperationRecord | None = None,
    ) -> VegetationApplyOutput:
        """Preserve durable outcomes even when this invocation fails before send.

        Top-level IDs always describe the requested binding. A different
        existing binding is reported only in details; its uncertainty must not
        disappear behind a pre-send failure of the conflicting invocation.
        """

        state: OperationStateName = "PRE_SEND_FAILED"
        unknown = _is_unknown_apply_outcome(code)
        details: dict[str, str | int | float | bool | None] = {
            "state_subject": "requested_invocation",
        }
        try:
            existing = blocking_operation or self._ledger.get_operation_for_plan(plan_id)
            if existing is None:
                try:
                    existing = self._ledger.get_operation(operation_id)
                except OperationNotFoundError:
                    existing = None
            if existing is not None:
                same_binding = existing.plan_id == plan_id and existing.operation_id == operation_id
                details.update(
                    existing_plan_id=existing.plan_id,
                    existing_operation_id=existing.operation_id,
                    existing_state=existing.state.value,
                )
                if same_binding:
                    state = existing.state.value
                    details["state_subject"] = "requested_operation"
                unknown = _is_unknown_apply_outcome(code, existing.state)
        except (LedgerError, sqlite3.Error, OSError):
            # Failure to read durable evidence is never proof that no previous
            # send occurred. Preserve IDs and report conservative uncertainty.
            state = "UNKNOWN"
            unknown = True
            details["state_subject"] = "ledger_unavailable"
        return VegetationApplyOutput(
            ok=False,
            plan_id=plan_id,
            operation_id=operation_id,
            state=state,
            error=ToolErrorInfo(
                code=code,
                message=message[:MAX_ERROR_MESSAGE_CHARS],
                unknown_outcome=unknown,
                details=details,
            ),
        )

    async def _fetch_context(self) -> BridgeContextResponse:
        payload = await self._client.call("EnfusionMCP_GetContext")
        return await run_blocking(self._verified_context, payload)

    def _verified_context(self, payload: JsonValue) -> BridgeContextResponse:
        context = BridgeContextResponse.model_validate(payload)
        self._validate_context_identity(context)
        return context

    def _validate_context_identity(self, context: BridgeContextResponse) -> None:
        if context.bridge_protocol_version != BRIDGE_PROTOCOL_VERSION:
            raise PlannerError(
                "BRIDGE_VERSION_MISMATCH", "Install the bridge matching this server version."
            )
        if context.bridge_build_id != BRIDGE_BUILD_ID:
            raise PlannerError(
                "BRIDGE_BUILD_MISMATCH", "Use the server paired with the installed bridge build."
            )
        if context.catalog_hash != self._catalog.catalog_hash:
            raise PlannerError(
                "CATALOG_MISMATCH",
                "Use the matching server and bridge from the same catalog build.",
            )
        if context.status == "error":
            message = {
                "PROJECT_UNVERIFIED": "Open the configured project and check its Proton mappings.",
                "WORLD_EDITOR_NOT_RUNNING": "Open World Editor in the intended Workbench project.",
                "WORLD_EDITOR_API_UNAVAILABLE": "Open the intended world in World Editor.",
            }.get(context.error_code, "Workbench context handler rejected the request.")
            raise PlannerError(context.error_code, message)
        if context.world_path != self._config.allowed_world.value:
            raise PlannerError(
                "WORLD_NOT_ALLOWED",
                f"Open the configured world {self._config.allowed_world.value} in World Editor.",
            )
        try:
            self._config.validate_observed_world_path(context.world_absolute_path)
        except ValueError:
            raise PlannerError(
                "PROJECT_UNVERIFIED",
                "Open the configured project and check its Proton path mapping.",
            ) from None

    @staticmethod
    def _validate_terrain_reply(
        request: BridgeTerrainSampleRequest, response: BridgeTerrainSampleResponse
    ) -> None:
        if response.bridge_protocol_version != BRIDGE_PROTOCOL_VERSION:
            raise TerrainContractError(
                "BRIDGE_VERSION_MISMATCH", "Terrain handler protocol version does not match Python"
            )
        if response.bridge_build_id != request.bridge_build_id:
            raise TerrainContractError("BRIDGE_BUILD_MISMATCH", "Terrain handler build ID changed")
        if response.catalog_hash != request.catalog_hash:
            raise TerrainContractError("CATALOG_MISMATCH", "Terrain handler catalog hash changed")
        if response.status == "error":
            raise TerrainContractError(response.error_code, "Terrain handler rejected the request.")
        if response.world_path != request.world_path or response.subscene != request.subscene:
            raise TerrainContractError("STALE_WORLD", "World or subscene changed during sampling")
        if response.world_absolute_path != request.world_absolute_path:
            raise TerrainContractError(
                "STALE_PROJECT", "Observed world file changed during sampling"
            )

    @staticmethod
    def _validate_planning_snapshot(context: BridgeContextResponse) -> None:
        if context.mode != "edit":
            raise PlannerError("INVALID_EDITOR_MODE", "Return World Editor to normal edit mode.")
        if context.current_layer_id < 0 or context.active_layer_path not in {
            "MCP_Preview",
            "MCP_Vegetation",
        }:
            raise PlannerError(
                "TARGET_LAYER_NOT_ACTIVE", "Activate the root layer MCP_Preview or MCP_Vegetation."
            )
        if context.active_layer_locked:
            raise PlannerError("LAYER_LOCKED", "Unlock the active layer and its parent layers.")
        if context.selection_count != 1:
            raise PlannerError("INVALID_SELECTION", "Select exactly one closed polyline Shape.")
        if not context.polygon_compatible or not context.selected_class:
            raise PlannerError(
                "SELECTION_NOT_SHAPE", "Select a closed polyline Shape without splines."
            )
        if not context.selected_name.strip():
            raise PlannerError(
                "SHAPE_UNNAMED", "Name the selected Shape before planning vegetation."
            )
        if not context.shape_closed:
            raise PlannerError(
                "SHAPE_NOT_CLOSED", "Close the selected polyline Shape before planning."
            )

    def _planning_context(self, context: BridgeContextResponse) -> PlanningContext:
        self._validate_planning_snapshot(context)
        bounds = context.terrain_bounds
        if bounds is None:
            raise PlannerError("TERRAIN_UNAVAILABLE", "Context did not return terrain bounds")
        return PlanningContext(
            world_path=context.world_path,
            target_scope_digest=self._target_scope.digest,
            world_absolute_path=context.world_absolute_path,
            mode=context.mode,
            current_subscene=context.current_subscene,
            current_layer_id=context.current_layer_id,
            active_layer_path=context.active_layer_path,
            terrain_bounds=TerrainBounds(
                min_x=bounds.min_x,
                min_y=bounds.min_y,
                min_z=bounds.min_z,
                max_x=bounds.max_x,
                max_y=bounds.max_y,
                max_z=bounds.max_z,
            ),
            selection_count=context.selection_count,
            selected_name=context.selected_name,
            selected_class=context.selected_class,
            polygon_compatible=context.polygon_compatible,
            shape_closed=context.shape_closed,
            shape_points_world=tuple(
                Vec3(x=point.x, y=point.y, z=point.z) for point in context.shape_points_world
            ),
            bridge_protocol_version=context.bridge_protocol_version,
            bridge_build_id=context.bridge_build_id,
            bridge_catalog_hash=context.catalog_hash,
        )


__all__ = ["MANUAL_START_GUIDANCE", "SafeRuntimeService"]
