from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from pathlib import PurePosixPath
import sys
import threading
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from .models import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalRequestRecord,
    ApprovalListResponse,
    ArtifactListResponse,
    ArtifactContentResponse,
    ExecutionPlan,
    MemoryRecord,
    MemoryScope,
    MemoryListResponse,
    RetryState,
    RunArtifactRecord,
    RunEventRecord,
    RunListResponse,
    RunRecord,
    RunResult,
    RunResultResponse,
    RunStatus,
    SubmitTaskRequest,
    TaskRecord,
    TaskSubmissionResponse,
    TenantPolicy,
    ToolInvocationRecord,
    ToolInvocationListResponse,
    WaitingOn,
)
from .repo_tools import (
    RepoToolError,
    apply_writes,
    inspect_repo,
    is_protected,
    run_validation_commands,
    split_command,
    write_artifact_json,
)
from .store import SqliteBackedStore
from .workflow_runtime import WorkflowRuntime


class AgentServiceError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class AgentService:
    def __init__(self, project_root: Path, tenant_policies: dict[str, TenantPolicy] | None = None) -> None:
        self.project_root = project_root
        self.store = SqliteBackedStore(project_root / ".nodus" / "agent_service" / "store.sqlite3")
        self.runtime = WorkflowRuntime(project_root, project_root / "workflows" / "repo_change_request_v1.nd")
        self.artifacts_root = project_root / ".nodus" / "agent_service" / "artifacts"
        self.tenant_policies = tenant_policies or self._default_tenant_policies()
        # One decision at a time: "still pending? then record it" has to be one step.
        self._decision_lock = threading.Lock()

    def _now(self) -> datetime:
        return datetime.now(UTC)

    def _new_id(self, prefix: str) -> str:
        return f"{prefix}_{uuid4().hex[:12]}"

    def _default_tenant_policies(self) -> dict[str, TenantPolicy]:
        default_policy = TenantPolicy(
            tenant_id="tenant_acme",
            workspace_roots=[str(self.project_root.resolve())],
            allowed_branches=["main", "master"],
            allowed_validation_modules=["py_compile", "pytest", "unittest"],
            allowed_validation_executables=["pytest"],
            readable_memory_scopes=["run", "subject", "agent", "tenant"],
            writable_memory_scopes=["run", "subject", "agent"],
        )
        return {default_policy.tenant_id: default_policy}

    def _tenant_policy(self, tenant_id: str) -> TenantPolicy:
        policy = self.tenant_policies.get(tenant_id)
        if policy is None:
            raise AgentServiceError(
                "tenant_policy_not_found",
                "Tenant does not have an installed policy.",
                {"tenant_id": tenant_id},
            )
        return policy

    def assert_repo_path_allowed(self, tenant_id: str, repo_path: str) -> None:
        policy = self._tenant_policy(tenant_id)
        resolved_repo = Path(repo_path).resolve()
        for workspace_root in policy.workspace_roots:
            resolved_root = Path(workspace_root).resolve()
            if not resolved_repo.is_relative_to(resolved_root):
                continue
            # Not a folder inside .git or a virtual environment either, where every
            # file would pass the checks on a path relative to it.
            if not any(is_protected(part) for part in resolved_repo.relative_to(resolved_root).parts):
                return
        raise AgentServiceError(
            "tenant_repo_access_denied",
            "Repository path is outside the allowed tenant workspace roots.",
            {
                "tenant_id": tenant_id,
                "repo_path": repo_path,
                "workspace_roots": list(policy.workspace_roots),
            },
        )

    def _assert_memory_scope_allowed(self, tenant_id: str, scope_type: MemoryScope, *, access: str) -> None:
        policy = self._tenant_policy(tenant_id)
        allowed = policy.readable_memory_scopes if access == "read" else policy.writable_memory_scopes
        if scope_type not in allowed:
            raise AgentServiceError(
                "memory_scope_access_denied",
                "Tenant policy does not allow this memory scope access.",
                {
                    "tenant_id": tenant_id,
                    "scope_type": scope_type,
                    "access": access,
                    "allowed_scopes": list(allowed),
                },
            )

    def _stable_memory_id(self, tenant_id: str, scope_type: str, scope_key: str, path: str) -> str:
        key = json.dumps([tenant_id, scope_type, scope_key, path])
        return f"mem_{uuid5(NAMESPACE_URL, key).hex[:12]}"

    def _append_event(self, run_id: str, event_type: str, *, step: str | None = None, data: dict[str, Any] | None = None) -> None:
        category, _, action = event_type.partition(".")
        payload = {
            "event_category": category,
            "event_action": action or event_type,
            "run_id": run_id,
        }
        if step is not None:
            payload["step_name"] = step
        if data is not None:
            payload.update(data)
        event = RunEventRecord(
            event_id=self._new_id("evt"),
            run_id=run_id,
            timestamp=self._now(),
            type=event_type,
            step=step,
            data=payload,
        )
        self.store.append_event(event)

    def _outcome_class(self, status: RunStatus) -> str:
        if status == "completed":
            return "success"
        if status == "cancelled":
            return "cancelled"
        if status == "failed_retryable":
            return "retryable_failure"
        return "terminal_failure"

    def _result_artifact_payload(self, run_id: str, *, changed_files: list[str] | None = None) -> dict[str, Any]:
        artifact_payload: dict[str, Any] = {
            "changed_files": changed_files or [],
        }
        for artifact in self.list_artifacts(run_id).items:
            if artifact.kind == "diff_patch":
                artifact_payload["diff_ref"] = artifact.ref
            if artifact.kind == "test_results":
                artifact_payload["test_results_ref"] = artifact.ref
        return artifact_payload

    def _run_result_details(self, run: RunRecord) -> dict[str, Any]:
        details: dict[str, Any] = {
            "workflow_name": run.workflow_name,
            "current_step": run.current_step,
            "attempt_count": run.attempt_count,
            "memory_writes": list(run.metadata.get("memory_writes", [])),
        }
        if run.retry_state is not None:
            details["retry_state"] = run.retry_state.model_dump(mode="json")
        if run.metadata.get("validation_result") is not None:
            details["validation_result"] = run.metadata["validation_result"]
        if run.metadata.get("apply_result") is not None:
            details["apply_result"] = run.metadata["apply_result"]
        return details

    def _workflow_steps(self, workflow_result: dict[str, Any]) -> dict[str, Any]:
        steps = workflow_result.get("steps")
        return steps if isinstance(steps, dict) else {}

    def _workflow_step_result(self, workflow_result: dict[str, Any], step_name: str) -> dict[str, Any] | None:
        step_result = self._workflow_steps(workflow_result).get(step_name)
        return step_result if isinstance(step_result, dict) else None

    def _apply_workflow_memory_context(self, run: RunRecord, workflow_result: dict[str, Any]) -> None:
        recall_memory = self._workflow_step_result(workflow_result, "recall_memory")
        if recall_memory is not None:
            run.metadata["memory_context"] = recall_memory

    def _apply_workflow_result_contract(self, run: RunRecord, workflow_result: dict[str, Any]) -> None:
        finalize_run = self._workflow_step_result(workflow_result, "finalize_run")
        if finalize_run is None:
            return
        result_contract = finalize_run.get("result_contract")
        if isinstance(result_contract, dict):
            run.metadata["result_contract"] = result_contract

    def _apply_workflow_policy_assessment(self, run: RunRecord, workflow_result: dict[str, Any]) -> None:
        policy_step = self._workflow_step_result(workflow_result, "evaluate_policy")
        if policy_step is not None:
            run.metadata["policy_assessment"] = policy_step

    def _apply_workflow_plan(self, run: RunRecord, workflow_result: dict[str, Any]) -> None:
        plan_step = self._workflow_step_result(workflow_result, "plan_change")
        if plan_step is not None:
            run.metadata["workflow_plan"] = plan_step

    def _result_contract(self, run: RunRecord) -> dict[str, Any]:
        result_contract = run.metadata.get("result_contract")
        return result_contract if isinstance(result_contract, dict) else {}

    def _summary_from_contract(self, run: RunRecord, status: RunStatus, default: str) -> str:
        result_contract = self._result_contract(run)
        if status == "completed":
            value = result_contract.get("success_summary")
        elif status == "cancelled":
            value = result_contract.get("cancelled_summary")
        elif status == "failed_retryable":
            value = result_contract.get("retryable_failure_summary")
        else:
            value = result_contract.get("terminal_failure_summary")
        return str(value) if isinstance(value, str) and value else default

    def _append_workflow_memory_read_events(self, run_id: str, workflow_result: dict[str, Any]) -> None:
        recall_memory = self._workflow_step_result(workflow_result, "recall_memory")
        if recall_memory is None:
            return
        reads = recall_memory.get("reads")
        if not isinstance(reads, list):
            return
        for read in reads:
            if not isinstance(read, dict):
                continue
            self._append_event(
                run_id,
                "memory.read",
                step="recall_memory",
                data={
                    "scope_type": read.get("scope_type"),
                    "scope_key": read.get("scope_key"),
                    "path_prefix": read.get("path_prefix"),
                    "memory_ids": read.get("memory_ids", []),
                },
            )

    def _persist_workflow_memory_writes(self, run: RunRecord, workflow_result: dict[str, Any]) -> list[str]:
        persist_outcome = self._workflow_step_result(workflow_result, "persist_outcome")
        if persist_outcome is None:
            return self._persist_outcome_memory(run)
        raw_writes = persist_outcome.get("memory_writes")
        if not isinstance(raw_writes, list):
            return self._persist_outcome_memory(run)
        persisted: list[str] = []
        for item in raw_writes:
            if not isinstance(item, dict):
                continue
            scope_type = str(item.get("scope_type", ""))
            scope_key = str(item.get("scope_key", ""))
            path = str(item.get("path", ""))
            kind = str(item.get("kind", ""))
            if scope_type not in {"run", "subject", "agent", "tenant"} or not scope_key or not path or not kind:
                continue
            content = self._content_for_memory_intent(run, scope_type, scope_key, path, kind)
            if content is None:
                continue
            self._save_memory_record(
                run_id=run.run_id,
                step="persist_outcome",
                scope_type=scope_type,
                scope_key=scope_key,
                path=path,
                kind=kind,
                content=content,
            )
            persisted.append(f"{scope_type}/{scope_key}/{path}")
        return persisted or self._persist_outcome_memory(run)

    def _load_memory_sources(self, request: SubmitTaskRequest) -> dict[str, Any]:
        self._assert_memory_scope_allowed(request.tenant_id, "subject", access="read")
        self._assert_memory_scope_allowed(request.tenant_id, "agent", access="read")
        subject_id = request.input.subject_id or request.input.repo_id
        subject_records = self.store.list_memories("subject", subject_id, tenant_id=request.tenant_id, path_prefix="outcomes/")
        agent_records = self.store.list_memories(
            "agent", "repo_change_request", tenant_id=request.tenant_id, path_prefix="playbooks/"
        )
        return {
            "subject_id": subject_id,
            "subject_records": [record.model_dump(mode="json") for record in subject_records[:5]],
            "agent_records": [record.model_dump(mode="json") for record in agent_records[:5]],
        }

    def _save_memory_record(
        self,
        *,
        run_id: str,
        step: str,
        scope_type: str,
        scope_key: str,
        path: str,
        kind: str,
        content: dict[str, Any],
    ) -> MemoryRecord:
        tenant_id = str(self.get_run(run_id).metadata.get("tenant_id"))
        self._assert_memory_scope_allowed(tenant_id, scope_type, access="write")
        now = self._now()
        memory = MemoryRecord(
            memory_id=self._stable_memory_id(tenant_id, scope_type, scope_key, path),
            tenant_id=tenant_id,
            scope_type=scope_type,
            scope_key=scope_key,
            path=path,
            kind=kind,
            content=content,
            created_at=now,
            updated_at=now,
        )
        self.store.save_memory(memory)
        self._append_event(
            run_id,
            "memory.written",
            step=step,
            data={
                "memory_id": memory.memory_id,
                "scope_type": scope_type,
                "scope_key": scope_key,
                "path": path,
                "kind": kind,
            },
        )
        return memory

    def _persist_outcome_memory(self, run: RunRecord) -> list[str]:
        summary = str(run.metadata.get("result_summary", "Repository change workflow finished."))
        subject_id = str(run.metadata.get("subject_id", run.metadata.get("repo_id", "subject")))
        writes: list[str] = []
        run_path = "outcome/final"
        run_content = {
            "run_id": run.run_id,
            "status": run.status,
            "summary": summary,
            "workflow_name": run.workflow_name,
        }
        self._save_memory_record(
            run_id=run.run_id,
            step="persist_outcome",
            scope_type="run",
            scope_key=run.run_id,
            path=run_path,
            kind="outcome",
            content=run_content,
        )
        writes.append(f"run/{run.run_id}/{run_path}")

        subject_path = "outcomes/latest"
        subject_content = {
            "run_id": run.run_id,
            "status": run.status,
            "summary": summary,
            "repo_id": str(run.metadata.get("repo_id", "")),
            "changed_files": list((run.result.artifacts if run.result is not None else {}).get("changed_files", []))
            if run.result is not None
            else [],
        }
        self._save_memory_record(
            run_id=run.run_id,
            step="persist_outcome",
            scope_type="subject",
            scope_key=subject_id,
            path=subject_path,
            kind="outcome",
            content=subject_content,
        )
        writes.append(f"subject/{subject_id}/{subject_path}")

        if run.status == "completed":
            playbook_path = f"playbooks/{str(run.metadata.get('repo_id', 'repo'))}"
            playbook_content = {
                "summary": f"Successful repo change outcome for {run.metadata.get('repo_id', 'repo')}.",
                "result_summary": summary,
            }
            self._save_memory_record(
                run_id=run.run_id,
                step="persist_outcome",
                scope_type="agent",
                scope_key="repo_change_request",
                path=playbook_path,
                kind="playbook",
                content=playbook_content,
            )
            writes.append(f"agent/repo_change_request/{playbook_path}")
        return writes

    def _content_for_memory_intent(self, run: RunRecord, scope_type: str, scope_key: str, path: str, kind: str) -> dict[str, Any] | None:
        summary = str(run.metadata.get("result_summary", "Repository change workflow finished."))
        if scope_type == "run" and kind == "outcome" and path == "outcome/final" and scope_key == run.run_id:
            return {
                "run_id": run.run_id,
                "status": run.status,
                "summary": summary,
                "workflow_name": run.workflow_name,
            }
        if scope_type == "subject" and kind == "outcome" and path == "outcomes/latest":
            return {
                "run_id": run.run_id,
                "status": run.status,
                "summary": summary,
                "repo_id": str(run.metadata.get("repo_id", "")),
                "changed_files": list((run.result.artifacts if run.result is not None else {}).get("changed_files", []))
                if run.result is not None
                else [],
            }
        expected_playbook_path = f"playbooks/{str(run.metadata.get('repo_id', 'repo'))}"
        if scope_type == "agent" and kind == "playbook" and path == expected_playbook_path and scope_key == "repo_change_request":
            if run.status != "completed":
                return None
            return {
                "summary": f"Successful repo change outcome for {run.metadata.get('repo_id', 'repo')}.",
                "result_summary": summary,
            }
        return {
            "run_id": run.run_id,
            "status": run.status,
            "summary": summary,
        }

    def _set_retry_state(
        self,
        run: RunRecord,
        *,
        retry_class: str,
        failed_step: str,
        failed_tool: str | None = None,
    ) -> None:
        run.retry_state = RetryState(
            retryable=retry_class == "transient",
            retry_class=retry_class,
            failed_step=failed_step,
            failed_tool=failed_tool,
            attempt_count=run.attempt_count,
            max_attempts=None,
            schedule_type="manual" if retry_class == "transient" else None,
            next_retry_at=None,
        )

    def _clear_retry_state(self, run: RunRecord) -> None:
        run.retry_state = None

    def _validate_branch_policy(self, tenant_id: str, branch: str) -> None:
        policy = self._tenant_policy(tenant_id)
        if branch not in policy.allowed_branches:
            raise AgentServiceError(
                "branch_policy_denied",
                "Branch is not allowed by the tenant policy.",
                {"branch": branch, "allowed_branches": sorted(policy.allowed_branches), "tenant_id": tenant_id},
            )

    def _validate_checked_out_branch(self, branch: str, inspection: dict[str, Any]) -> None:
        """The branch asked for has to be the one a write would land on."""
        actual = inspection.get("branch", branch)
        if inspection.get("git_available") and actual != branch:
            raise AgentServiceError(
                "branch_policy_denied",
                "The repository does not have the requested branch checked out.",
                {"branch": branch, "checked_out": actual},
            )

    def _normalize_repo_relative_path(self, relative_path: str) -> str:
        normalized = relative_path.replace("\\", "/").strip()
        if not normalized:
            raise AgentServiceError(
                "file_policy_denied",
                "Execution plan contains an empty file path.",
                {"path": relative_path},
            )
        if ":" in normalized or normalized.startswith("/"):
            raise AgentServiceError(
                "file_policy_denied",
                "Execution plan file paths must be repository-relative.",
                {"path": relative_path},
            )
        path = PurePosixPath(normalized)
        parts = path.parts
        if not parts or parts[-1] in {"", ".", ".."}:
            raise AgentServiceError(
                "file_policy_denied",
                "Execution plan file paths must resolve to a file path.",
                {"path": relative_path},
            )
        if any(part in {".", ".."} for part in parts):
            raise AgentServiceError(
                "file_policy_denied",
                "Execution plan file paths cannot traverse directories.",
                {"path": relative_path},
            )
        if any(is_protected(part) for part in parts):
            raise AgentServiceError(
                "file_policy_denied",
                "Execution plan file path targets a disallowed path class.",
                {"path": relative_path},
            )
        return path.as_posix()

    def _validate_file_policy(self, request: SubmitTaskRequest, plan: ExecutionPlan) -> None:
        normalized_allowed = [self._normalize_repo_relative_path(path) for path in plan.allowed_files]
        normalized_write_paths = [self._normalize_repo_relative_path(path) for path in plan.proposed_writes.keys()]
        if not normalized_write_paths:
            raise AgentServiceError("file_policy_denied", "Execution plan proposes no writes.")
        if len(set(normalized_write_paths)) != len(normalized_write_paths):
            raise AgentServiceError(
                "file_policy_denied",
                "Execution plan writes the same file twice.",
                {"proposed_write_paths": sorted(normalized_write_paths)},
            )
        if sorted(normalized_allowed) != sorted(normalized_write_paths):
            raise AgentServiceError(
                "file_policy_denied",
                "Execution plan allowed_files must exactly match proposed_writes keys after policy normalization.",
                {
                    "allowed_files": sorted(normalized_allowed),
                    "proposed_write_paths": sorted(normalized_write_paths),
                },
            )
        if request.input.target_files:
            normalized_targets = [self._normalize_repo_relative_path(path) for path in request.input.target_files]
            if sorted(normalized_targets) != sorted(normalized_allowed):
                raise AgentServiceError(
                    "file_policy_denied",
                    "Request target_files must exactly match execution_plan.allowed_files.",
                    {
                        "target_files": sorted(normalized_targets),
                        "allowed_files": sorted(normalized_allowed),
                    },
                )
        plan.allowed_files = sorted(normalized_allowed)
        plan.proposed_writes = {
            self._normalize_repo_relative_path(path): content for path, content in plan.proposed_writes.items()
        }

    def _validate_validation_command_policy(self, tenant_id: str, plan: ExecutionPlan) -> None:
        policy = self._tenant_policy(tenant_id)
        for command in plan.validation_commands:
            if any(token in command for token in ["&&", "||", "|", ";", ">", "<"]):
                raise AgentServiceError(
                    "validation_policy_denied",
                    "Validation command uses a disallowed shell control operator.",
                    {"command": command},
                )
            try:
                argv = split_command(command)
            except ValueError as err:
                raise AgentServiceError(
                    "validation_policy_denied",
                    f"Validation command cannot be parsed: {err}.",
                    {"command": command},
                ) from err
            if not argv:
                raise AgentServiceError(
                    "validation_policy_denied",
                    "Validation command cannot be empty.",
                    {"command": command},
                )
            # A name to look up on PATH, or this interpreter. The last part of any other
            # path says nothing about the program it names.
            current_python = Path(sys.executable).name.lower()
            executable = current_python if argv[0] == sys.executable else argv[0].lower()
            allowed_executables = set(policy.allowed_validation_executables)
            allowed_modules = set(policy.allowed_validation_modules)
            if executable in allowed_executables:
                continue
            if executable in {current_python, "python", "python.exe"}:
                if len(argv) >= 3 and argv[1] == "-m" and argv[2] in allowed_modules:
                    continue
            raise AgentServiceError(
                "validation_policy_denied",
                "Validation command is not allowed by the tenant policy.",
                {
                    "command": command,
                    "tenant_id": tenant_id,
                    "allowed_executables": sorted(allowed_executables | {"python", "python.exe", current_python}),
                    "allowed_python_modules": sorted(allowed_modules),
                },
            )

    def _enforce_request_policy(self, request: SubmitTaskRequest, plan: ExecutionPlan) -> None:
        self._validate_branch_policy(request.tenant_id, request.input.branch)
        self._validate_file_policy(request, plan)
        self._validate_validation_command_policy(request.tenant_id, plan)

    def _normalize_execution_plan(self, request: SubmitTaskRequest, inspection: dict[str, Any] | None = None) -> ExecutionPlan:
        plan = request.input.execution_plan.model_copy(deep=True)
        if not plan.allowed_files:
            plan.allowed_files = list(request.input.target_files) or sorted(plan.proposed_writes.keys())
        if not plan.expected_base_commit and inspection is not None:
            base_commit = inspection.get("base_commit")
            if isinstance(base_commit, str) and base_commit:
                plan.expected_base_commit = base_commit
        return plan

    def _execution_plan_from_metadata(self, run: RunRecord) -> ExecutionPlan:
        raw_plan = run.metadata.get("execution_plan")
        if not isinstance(raw_plan, dict):
            raise AgentServiceError(
                "missing_execution_plan",
                "Run metadata does not include an execution plan.",
                {"run_id": run.run_id},
            )
        return ExecutionPlan.model_validate(raw_plan)

    def _guarded_action_from_plan(self, plan: ExecutionPlan) -> dict[str, Any]:
        return {
            "tool_names": ["repo.inspect", "repo.apply_patch", "repo.run_tests"],
            "base_commit": plan.expected_base_commit,
            "allowed_files": sorted(plan.allowed_files),
            "validation_commands": list(plan.validation_commands),
        }

    def _tool_status_from_retry_class(self, retry_class: str) -> RunStatus:
        return "failed_retryable" if retry_class == "transient" else "failed_terminal"

    def _classify_repo_error(self, err: Exception) -> str:
        text = str(err).lower()
        terminal_markers = [
            "does not exist",
            "not a directory",
            "escapes repository root",
            "no proposed writes",
            "protected",
            "could not",
        ]
        if any(marker in text for marker in terminal_markers):
            return "terminal"
        return "transient"

    def _record_tool_invocation(
        self,
        run_id: str,
        *,
        step_name: str,
        tool_name: str,
        status: str,
        retry_class: str,
        side_effect_class: str,
        started_at: datetime,
        completed_at: datetime,
        input_payload: dict[str, Any],
        output_payload: dict[str, Any],
    ) -> None:
        latency_ms = max(0, int((completed_at - started_at).total_seconds() * 1000))
        invocation = ToolInvocationRecord(
            invocation_id=self._new_id("tool"),
            run_id=run_id,
            step_name=step_name,
            tool_name=tool_name,
            status=status,
            retry_class=retry_class,
            side_effect_class=side_effect_class,
            started_at=started_at,
            completed_at=completed_at,
            latency_ms=latency_ms,
            input=input_payload,
            output=output_payload,
        )
        self.store.append_tool_invocation(invocation)

    def _enforce_execution_guardrails(self, run: RunRecord, plan: ExecutionPlan, inspection: dict[str, Any]) -> None:
        allowed_files = sorted(plan.allowed_files)
        proposed_files = sorted(plan.proposed_writes.keys())
        if allowed_files != proposed_files:
            raise AgentServiceError(
                "execution_plan_file_mismatch",
                "Execution plan allowed_files must exactly match proposed_writes keys.",
                {"run_id": run.run_id, "allowed_files": allowed_files, "proposed_files": proposed_files},
            )
        self._validate_checked_out_branch(str(run.metadata["branch"]), inspection)
        inspected_files = inspection.get("candidate_files", [])
        if isinstance(inspected_files, list) and sorted(str(item) for item in inspected_files) != allowed_files:
            raise AgentServiceError(
                "execution_plan_inspection_mismatch",
                "Repo inspection did not run against the exact approved file set.",
                {"run_id": run.run_id, "allowed_files": allowed_files, "inspected_files": inspected_files},
            )
        approval = run.waiting_on.approval_id if run.waiting_on is not None else None
        current_base_commit = inspection.get("base_commit")
        if plan.expected_base_commit and current_base_commit and current_base_commit != plan.expected_base_commit:
            raise AgentServiceError(
                "execution_plan_base_commit_mismatch",
                "Repository HEAD no longer matches the approved execution plan base commit.",
                {
                    "run_id": run.run_id,
                    "expected_base_commit": plan.expected_base_commit,
                    "current_base_commit": current_base_commit,
                    "approval_id": approval,
                },
            )

    def _verify_approval_matches_plan(self, approval: ApprovalRequestRecord, plan: ExecutionPlan) -> None:
        expected_guard = self._guarded_action_from_plan(plan)
        actual_guard = approval.guarded_action if isinstance(approval.guarded_action, dict) else {}
        if expected_guard != actual_guard:
            raise AgentServiceError(
                "approval_guardrail_mismatch",
                "Approved guardrails do not match the execution plan that would run.",
                {
                    "approval_id": approval.approval_id,
                    "expected_guarded_action": expected_guard,
                    "actual_guarded_action": actual_guard,
                },
            )

    def _approval_is_expired(self, approval: ApprovalRequestRecord) -> bool:
        return approval.expires_at is not None and approval.expires_at <= self._now()

    def _mark_approval_expired(self, run: RunRecord, approval: ApprovalRequestRecord) -> ApprovalRequestRecord:
        if approval.status == "expired":
            return approval
        approval.status = "expired"
        approval.decision = "expire"
        approval.decided_by = approval.decided_by or "system"
        approval.decided_at = self._now()
        approval.decision_note = approval.decision_note or "Approval expired before resume."
        self.store.save_approval(approval)
        self._append_event(run.run_id, "approval.expired", step="request_write_approval", data={"approval_id": approval.approval_id})
        return approval

    def _workflow_input(
        self,
        run_id: str,
        request: SubmitTaskRequest,
        plan: ExecutionPlan,
        memory_sources: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        subject_id = request.input.subject_id or request.input.repo_id
        return {
            "task_type": request.task_type,
            "run_id": run_id,
            "repo_id": request.input.repo_id,
            "repo_path": request.input.repo_path,
            "branch": request.input.branch,
            "request_text": request.input.request_text,
            "requester_id": request.input.requester_id,
            "subject_id": subject_id,
            "risk_tolerance": request.input.risk_tolerance,
            "base_commit": plan.expected_base_commit,
            "target_files": list(plan.allowed_files),
            "validation_commands": list(plan.validation_commands),
            "tenant_policy": self._tenant_policy(request.tenant_id).model_dump(mode="json"),
            "memory_sources": memory_sources
            if isinstance(memory_sources, dict)
            else {"subject_id": subject_id, "subject_records": [], "agent_records": []},
        }

    def _artifact_path(self, run_id: str, name: str) -> Path:
        return self.artifacts_root / run_id / name

    def _artifact_path_from_ref(self, run_id: str, ref: str) -> Path:
        prefix = f"artifact://runs/{run_id}/"
        if not ref.startswith(prefix):
            raise AgentServiceError(
                "artifact_ref_invalid",
                "Artifact ref does not belong to the requested run.",
                {"run_id": run_id, "ref": ref},
            )
        relative_name = ref.removeprefix(prefix)
        resolved = (self.artifacts_root / run_id / relative_name).resolve()
        expected_root = (self.artifacts_root / run_id).resolve()
        if not resolved.is_relative_to(expected_root):
            raise AgentServiceError(
                "artifact_ref_invalid",
                "Artifact ref resolves outside the run artifact root.",
                {"run_id": run_id, "ref": ref},
            )
        return resolved

    def _current_step_from_result(self, workflow_result: dict[str, Any]) -> str | None:
        wait = workflow_result.get("wait")
        if isinstance(wait, dict):
            step = wait.get("step")
            if isinstance(step, str):
                return step
        checkpoints = workflow_result.get("checkpoints")
        if isinstance(checkpoints, list) and checkpoints:
            last = checkpoints[-1]
            if isinstance(last, dict):
                step = last.get("step")
                if isinstance(step, str):
                    return step
        steps = workflow_result.get("steps")
        if isinstance(steps, dict):
            completed = [name for name, value in steps.items() if value is not None]
            if completed:
                return completed[-1]
        return None

    def _checkpoint_label_from_result(self, workflow_result: dict[str, Any]) -> str | None:
        checkpoints = workflow_result.get("checkpoints")
        if isinstance(checkpoints, list) and checkpoints:
            last = checkpoints[-1]
            if isinstance(last, dict):
                label = last.get("label")
                if isinstance(label, str):
                    return label
        return None

    def _artifact_records(self, run_id: str, workflow_result: dict[str, Any]) -> list[RunArtifactRecord]:
        artifacts: list[RunArtifactRecord] = []
        steps = workflow_result.get("steps")
        if not isinstance(steps, dict):
            return artifacts
        apply_change = steps.get("apply_change")
        if isinstance(apply_change, dict) and isinstance(apply_change.get("new_head"), str):
            artifacts.append(
                RunArtifactRecord(
                    artifact_id=self._new_id("art"),
                    run_id=run_id,
                    kind="diff_patch",
                    ref=f"artifact://runs/{run_id}/diff.patch",
                )
            )
        validate_change = steps.get("validate_change")
        if isinstance(validate_change, dict):
            artifacts.append(
                RunArtifactRecord(
                    artifact_id=self._new_id("art"),
                    run_id=run_id,
                    kind="test_results",
                    ref=f"artifact://runs/{run_id}/test-results.json",
                )
            )
        return artifacts

    def _tool_artifacts(self, run_id: str, changed_files: list[str], validation_status: dict[str, Any]) -> list[RunArtifactRecord]:
        artifacts: list[RunArtifactRecord] = []
        if changed_files:
            artifacts.append(
                RunArtifactRecord(
                    artifact_id=self._new_id("art"),
                    run_id=run_id,
                    kind="diff_patch",
                    ref=f"artifact://runs/{run_id}/diff.patch",
                )
            )
        artifacts.append(
            RunArtifactRecord(
                artifact_id=self._new_id("art"),
                run_id=run_id,
                kind="test_results",
                ref=f"artifact://runs/{run_id}/test-results.json",
            )
        )
        return artifacts

    def _final_result(self, run_id: str, workflow_result: dict[str, Any]) -> RunResult | None:
        steps = workflow_result.get("steps")
        if not isinstance(steps, dict):
            return None
        finalize_run = steps.get("finalize_run")
        if not isinstance(finalize_run, dict):
            return None
        changed_files = steps.get("apply_change", {}).get("changed_files", []) if isinstance(steps.get("apply_change"), dict) else []
        if not isinstance(changed_files, list):
            changed_files = []
        final_status = self._status_from_resume_result(workflow_result)
        details = {
            "workflow_status": workflow_result.get("status"),
            "graph_id": workflow_result.get("graph_id"),
            "changed_files": [str(item) for item in changed_files],
        }
        final_error = finalize_run.get("error")
        error_message = str(final_error) if final_error is not None else None
        raw_error_code = finalize_run.get("error_code")
        error_code = str(raw_error_code) if raw_error_code is not None else ("workflow_finalize_error" if error_message else None)
        return RunResult(
            result_type=str(finalize_run.get("result_type", "repo_change_result")),
            outcome_status=final_status,
            outcome_class=str(finalize_run.get("outcome_class", self._outcome_class(final_status))),
            summary=str(finalize_run.get("summary", "")),
            error_code=error_code,
            error_message=error_message,
            details=details,
            artifacts=self._result_artifact_payload(run_id, changed_files=[str(item) for item in changed_files]),
        )

    def _execution_result(self, run: RunRecord) -> RunResult | None:
        changed_files = []
        apply_result = run.metadata.get("apply_result")
        if isinstance(apply_result, dict):
            raw_changed = apply_result.get("changed_files", [])
            if isinstance(raw_changed, list):
                changed_files = [str(item) for item in raw_changed]
        result_contract = self._result_contract(run)
        summary = str(run.metadata.get("result_summary", self._summary_from_contract(run, run.status, "Repository change workflow finished.")))
        error_message = run.last_error
        error_code = None
        if run.status != "completed":
            if run.status == "cancelled":
                error_code = "approval_not_granted"
            elif run.status == "failed_retryable":
                error_code = "retryable_execution_failure"
            else:
                error_code = "terminal_execution_failure"
        return RunResult(
            result_type=str(result_contract.get("result_type", "repo_change_result")),
            outcome_status=run.status,
            outcome_class=self._outcome_class(run.status),
            summary=summary,
            error_code=error_code,
            error_message=error_message,
            details=self._run_result_details(run),
            artifacts=self._result_artifact_payload(run.run_id, changed_files=changed_files),
        )

    def _status_from_resume_result(self, workflow_result: dict[str, Any]) -> RunStatus:
        steps = workflow_result.get("steps")
        if isinstance(steps, dict):
            finalize_run = steps.get("finalize_run")
            if isinstance(finalize_run, dict):
                final_status = finalize_run.get("status")
                if final_status == "completed":
                    return "completed"
                if final_status == "cancelled":
                    return "cancelled"
                if final_status == "failed_retryable":
                    return "failed_retryable"
        return "failed_terminal"

    def _create_approval_from_wait(self, run: RunRecord, workflow_result: dict[str, Any]) -> ApprovalRequestRecord:
        plan = self._execution_plan_from_metadata(run)
        steps = workflow_result.get("steps", {})
        approval_step = steps.get("request_write_approval", {}) if isinstance(steps, dict) else {}
        wait = workflow_result.get("wait", {})
        approval_id = str(approval_step.get("approval_id", self._new_id("appr")))
        proposed_files = []
        plan_step = steps.get("plan_change", {}) if isinstance(steps, dict) else {}
        if isinstance(plan_step, dict):
            raw_files = plan_step.get("proposed_files", [])
            if isinstance(raw_files, list):
                proposed_files = [str(item) for item in raw_files]
        deadline_ms = wait.get("deadline_ms") if isinstance(wait, dict) else None
        expires_at = self._now() + timedelta(milliseconds=float(deadline_ms)) if isinstance(deadline_ms, (int, float)) else None
        workflow_guarded_action = approval_step.get("guarded_action")
        guarded_action = workflow_guarded_action if isinstance(workflow_guarded_action, dict) else self._guarded_action_from_plan(
            plan.model_copy(update={"allowed_files": proposed_files or plan.allowed_files})
        )
        default_summary = f"Apply a bounded code patch to {len(proposed_files)} files in {run.metadata['repo_id']} on branch {run.metadata['branch']}."
        return ApprovalRequestRecord(
            approval_id=approval_id,
            run_id=run.run_id,
            step_name="request_write_approval",
            status="pending",
            risk_level=str(approval_step.get("risk_level", "medium")),
            action_summary=str(approval_step.get("action_summary", default_summary)),
            risk_reason=str(approval_step.get("risk_reason", "Repository files will be modified.")),
            guarded_action=guarded_action,
            requested_at=self._now(),
            expires_at=expires_at,
        )

    def _inspect_request_repo(self, request: SubmitTaskRequest) -> dict[str, Any]:
        self.assert_repo_path_allowed(request.tenant_id, request.input.repo_path)
        plan = self._normalize_execution_plan(request)
        self._enforce_request_policy(request, plan)
        try:
            inspection = inspect_repo(
                request.input.repo_path,
                plan.allowed_files,
                plan.proposed_writes,
            )
        except RepoToolError as err:
            raise AgentServiceError("repo_inspection_failed", str(err), {"repo_path": request.input.repo_path}) from err
        self._validate_checked_out_branch(request.input.branch, inspection)
        return inspection

    def _execute_repo_change(self, run: RunRecord) -> tuple[dict[str, Any], dict[str, Any], list[RunArtifactRecord]]:
        repo_path = str(run.metadata["repo_path"])
        plan = self._execution_plan_from_metadata(run)
        proposed_writes = {str(key): str(val) for key, val in plan.proposed_writes.items()}
        validation_commands = [str(item) for item in plan.validation_commands]
        if not proposed_writes:
            raise AgentServiceError(
                "missing_execution_plan_writes",
                "No execution_plan.proposed_writes were provided for approved execution.",
                {"run_id": run.run_id},
            )

        inspect_input = {
            "repo_path": repo_path,
            "target_files": list(plan.allowed_files),
            "proposed_write_paths": sorted(proposed_writes.keys()),
        }
        self._append_event(run.run_id, "tool.started", step="inspect_repo", data={"tool_name": "repo.inspect"})
        inspect_started_at = self._now()
        self.assert_repo_path_allowed(str(run.metadata["tenant_id"]), repo_path)
        try:
            inspection = inspect_repo(repo_path, list(plan.allowed_files), proposed_writes)
        except RepoToolError as err:
            retry_class = self._classify_repo_error(err)
            inspect_completed_at = self._now()
            self._record_tool_invocation(
                run.run_id,
                step_name="inspect_repo",
                tool_name="repo.inspect",
                status=self._tool_status_from_retry_class(retry_class),
                retry_class=retry_class,
                side_effect_class="read_only",
                started_at=inspect_started_at,
                completed_at=inspect_completed_at,
                input_payload=inspect_input,
                output_payload={"error": str(err)},
            )
            raise AgentServiceError("repo_inspection_failed", str(err), {"run_id": run.run_id, "retry_class": retry_class}) from err
        inspect_completed_at = self._now()
        self._record_tool_invocation(
            run.run_id,
            step_name="inspect_repo",
            tool_name="repo.inspect",
            status="succeeded",
            retry_class="none",
            side_effect_class="read_only",
            started_at=inspect_started_at,
            completed_at=inspect_completed_at,
            input_payload=inspect_input,
            output_payload=inspection,
        )
        self._append_event(
            run.run_id,
            "tool.completed",
            step="inspect_repo",
            data={"tool_name": "repo.inspect", "base_commit": inspection.get("base_commit")},
        )
        self._enforce_execution_guardrails(run, plan, inspection)

        self._append_event(run.run_id, "tool.started", step="apply_change", data={"tool_name": "repo.apply_patch"})
        apply_started_at = self._now()
        try:
            apply_result = apply_writes(repo_path, proposed_writes)
        except RepoToolError as err:
            retry_class = self._classify_repo_error(err)
            apply_completed_at = self._now()
            self._record_tool_invocation(
                run.run_id,
                step_name="apply_change",
                tool_name="repo.apply_patch",
                status=self._tool_status_from_retry_class(retry_class),
                retry_class=retry_class,
                side_effect_class="repo_write",
                started_at=apply_started_at,
                completed_at=apply_completed_at,
                input_payload={"repo_path": repo_path, "writes": sorted(proposed_writes.keys())},
                output_payload={"error": str(err)},
            )
            raise AgentServiceError(
                "repo_apply_failed",
                str(err),
                {"run_id": run.run_id, "retry_class": retry_class, "failed_step": "apply_change", "failed_tool": "repo.apply_patch"},
            ) from err
        apply_completed_at = self._now()
        self._record_tool_invocation(
            run.run_id,
            step_name="apply_change",
            tool_name="repo.apply_patch",
            status="succeeded",
            retry_class="none",
            side_effect_class="repo_write",
            started_at=apply_started_at,
            completed_at=apply_completed_at,
            input_payload={"repo_path": repo_path, "writes": sorted(proposed_writes.keys())},
            output_payload={"changed_files": apply_result["changed_files"]},
        )
        self._append_event(
            run.run_id,
            "tool.completed",
            step="apply_change",
            data={"tool_name": "repo.apply_patch", "changed_files": apply_result["changed_files"]},
        )

        diff_path = self._artifact_path(run.run_id, "diff.patch")
        diff_path.parent.mkdir(parents=True, exist_ok=True)
        diff_path.write_text(str(apply_result["diff_patch"]), encoding="utf-8")

        self._append_event(run.run_id, "tool.started", step="validate_change", data={"tool_name": "repo.run_tests"})
        validation_started_at = self._now()
        try:
            validation_result = run_validation_commands(repo_path, validation_commands)
        except RepoToolError as err:
            retry_class = self._classify_repo_error(err)
            validation_completed_at = self._now()
            self._record_tool_invocation(
                run.run_id,
                step_name="validate_change",
                tool_name="repo.run_tests",
                status=self._tool_status_from_retry_class(retry_class),
                retry_class=retry_class,
                side_effect_class="process_exec",
                started_at=validation_started_at,
                completed_at=validation_completed_at,
                input_payload={"repo_path": repo_path, "commands": validation_commands},
                output_payload={"error": str(err)},
            )
            raise AgentServiceError(
                "validation_failed",
                str(err),
                {"run_id": run.run_id, "retry_class": retry_class, "failed_step": "validate_change", "failed_tool": "repo.run_tests"},
            ) from err
        validation_completed_at = self._now()
        overall_status = str(validation_result.get("status", "passed"))
        overall_retry_class = "transient" if overall_status == "failed_retryable" else "none" if overall_status == "passed" else "terminal"
        self._record_tool_invocation(
            run.run_id,
            step_name="validate_change",
            tool_name="repo.run_tests",
            status="succeeded" if overall_status == "passed" else self._tool_status_from_retry_class(overall_retry_class),
            retry_class=overall_retry_class,
            side_effect_class="process_exec",
            started_at=validation_started_at,
            completed_at=validation_completed_at,
            input_payload={"repo_path": repo_path, "commands": validation_commands},
            output_payload={"status": overall_status},
        )
        for check in validation_result.get("checks", []):
            if not isinstance(check, dict):
                continue
            latency_ms = int(check.get("latency_ms", 0))
            completed_at = validation_started_at + timedelta(milliseconds=latency_ms)
            started_at = completed_at - timedelta(milliseconds=latency_ms)
            check_status = str(check.get("status", "failed_terminal"))
            check_retry_class = str(check.get("retry_class", "terminal"))
            self._record_tool_invocation(
                run.run_id,
                step_name="validate_change",
                tool_name="repo.validation_command",
                status="succeeded" if check_status == "succeeded" else check_status,
                retry_class=check_retry_class,
                side_effect_class="process_exec",
                started_at=started_at,
                completed_at=completed_at,
                input_payload={"command": str(check.get("name", ""))},
                output_payload={
                    "exit_code": check.get("exit_code"),
                    "stdout": str(check.get("stdout", "")),
                    "stderr": str(check.get("stderr", "")),
                },
            )
        self._append_event(
            run.run_id,
            "tool.completed",
            step="validate_change",
            data={"tool_name": "repo.run_tests", "status": validation_result["status"]},
        )

        validation_path = self._artifact_path(run.run_id, "test-results.json")
        write_artifact_json(validation_path, validation_result)

        artifacts = self._tool_artifacts(run.run_id, apply_result["changed_files"], validation_result)
        return apply_result, validation_result, artifacts

    def submit_task(self, request: SubmitTaskRequest) -> TaskSubmissionResponse:
        now = self._now()
        task_id = self._new_id("task")
        run_id = self._new_id("run")
        policy = self._tenant_policy(request.tenant_id)
        inspection_started_at = self._now()
        inspection = self._inspect_request_repo(request)
        inspection_completed_at = self._now()
        execution_plan = self._normalize_execution_plan(request, inspection)
        self._enforce_request_policy(request, execution_plan)
        task = TaskRecord(
            task_id=task_id,
            tenant_id=request.tenant_id,
            task_type=request.task_type,
            input=request.model_dump(mode="json")["input"] | {"execution_plan": execution_plan.model_dump(mode="json")},
            created_at=now,
        )
        run = RunRecord(
            run_id=run_id,
            task_id=task.task_id,
            workflow_name="repo_change_request_v1",
            status="received",
            created_at=now,
            updated_at=now,
            metadata={
                "tenant_id": request.tenant_id,
                "repo_id": request.input.repo_id,
                "repo_path": request.input.repo_path,
                "branch": request.input.branch,
                "requester_id": request.input.requester_id,
                "base_commit": execution_plan.expected_base_commit,
                "subject_id": request.input.subject_id or request.input.repo_id,
                "target_files": execution_plan.allowed_files or inspection.get("candidate_files", []),
                "execution_plan": execution_plan.model_dump(mode="json"),
                "tenant_policy": policy.model_dump(mode="json"),
                "inspection": inspection,
            },
        )
        self.store.save_task(task)
        self.store.save_run(run)
        self._clear_retry_state(run)
        self._append_event(run.run_id, "run.received", data={"task_type": request.task_type})
        self._record_tool_invocation(
            run.run_id,
            step_name="inspect_repo",
            tool_name="repo.inspect",
            status="succeeded",
            retry_class="none",
            side_effect_class="read_only",
            started_at=inspection_started_at,
            completed_at=inspection_completed_at,
            input_payload={
                "repo_path": request.input.repo_path,
                "target_files": execution_plan.allowed_files,
                "proposed_write_paths": sorted(execution_plan.proposed_writes.keys()),
            },
            output_payload=inspection,
        )
        run.status = "planned"
        run.updated_at = self._now()
        self.store.save_run(run)
        self._append_event(run.run_id, "run.planned", data={"workflow_name": run.workflow_name})

        run.status = "executing"
        run.updated_at = self._now()
        self.store.save_run(run)
        self._append_event(run.run_id, "step.started", step="intake", data={"workflow_name": run.workflow_name})
        self._append_event(run.run_id, "tool.completed", step="inspect_repo", data=inspection)

        memory_sources = self._load_memory_sources(request)
        runtime_result = self.runtime.start_repo_change_request(self._workflow_input(run.run_id, request, execution_plan, memory_sources))
        if not runtime_result.get("ok"):
            run.status = "failed_terminal"
            run.last_error = str(runtime_result.get("error") or runtime_result.get("errors") or "workflow execution failed")
            self._clear_retry_state(run)
            run.metadata["result_summary"] = run.last_error
            run.result = self._execution_result(run)
            run.metadata["memory_writes"] = self._persist_outcome_memory(run)
            run.updated_at = self._now()
            self.store.save_run(run)
            self._append_event(run.run_id, "run.failed_terminal", data={"error": run.last_error})
            return TaskSubmissionResponse(
                task_id=task.task_id,
                run_id=run.run_id,
                workflow_name=run.workflow_name,
                status=run.status,
                created_at=run.created_at,
            )

        workflow_result = runtime_result["result"]
        self._apply_workflow_memory_context(run, workflow_result)
        self._apply_workflow_policy_assessment(run, workflow_result)
        self._apply_workflow_plan(run, workflow_result)
        self._apply_workflow_result_contract(run, workflow_result)
        self._append_workflow_memory_read_events(run.run_id, workflow_result)
        run.nodus_graph_id = str(workflow_result["graph_id"])
        run.current_step = self._current_step_from_result(workflow_result)
        run.checkpoint_label = self._checkpoint_label_from_result(workflow_result)
        run.nodus_workflow_status = str(workflow_result.get("status", "completed"))
        run.updated_at = self._now()
        self._append_event(run.run_id, "step.completed", step="request_write_approval", data={"graph_id": run.nodus_graph_id})

        if workflow_result.get("status") == "waiting":
            approval = self._create_approval_from_wait(run, workflow_result)
            self.store.save_approval(approval)
            run.status = "waiting_for_approval"
            run.waiting_on = WaitingOn(type="approval", approval_id=approval.approval_id, expires_at=approval.expires_at)
            self.store.save_run(run)
            self._append_event(run.run_id, "checkpoint.created", step=run.current_step, data={"label": run.checkpoint_label})
            self._append_event(run.run_id, "approval.requested", step="request_write_approval", data={"approval_id": approval.approval_id})
        else:
            run.status = self._status_from_resume_result(workflow_result)
            self._clear_retry_state(run)
            run.metadata["result_summary"] = "Workflow completed without entering the approval wait state."
            run.result = self._final_result(run.run_id, workflow_result)
            run.metadata["memory_writes"] = self._persist_workflow_memory_writes(run, workflow_result)
            self.store.save_run(run)
            self._append_event(run.run_id, "run.completed", data={"graph_id": run.nodus_graph_id})

        return TaskSubmissionResponse(
            task_id=task.task_id,
            run_id=run.run_id,
            workflow_name=run.workflow_name,
            status=run.status,
            created_at=run.created_at,
        )

    def get_run(self, run_id: str) -> RunRecord:
        run = self.store.get_run(run_id)
        if run is None:
            raise AgentServiceError("run_not_found", "Run not found.", {"run_id": run_id})
        return run

    def list_runs(
        self,
        *,
        status: str | None = None,
        tenant_id: str | None = None,
        workflow_name: str | None = None,
        repo_id: str | None = None,
        requester_id: str | None = None,
    ) -> RunListResponse:
        items = self.store.list_runs()
        if status is not None:
            items = [item for item in items if item.status == status]
        if tenant_id is not None:
            items = [item for item in items if str(item.metadata.get("tenant_id")) == tenant_id]
        if workflow_name is not None:
            items = [item for item in items if item.workflow_name == workflow_name]
        if repo_id is not None:
            items = [item for item in items if str(item.metadata.get("repo_id")) == repo_id]
        if requester_id is not None:
            items = [item for item in items if str(item.metadata.get("requester_id")) == requester_id]
        return RunListResponse(items=items, next_cursor=None)

    def list_events(self, run_id: str) -> list[RunEventRecord]:
        self.get_run(run_id)
        return self.store.list_events(run_id)

    def list_tool_invocations(self, run_id: str) -> ToolInvocationListResponse:
        self.get_run(run_id)
        return ToolInvocationListResponse(items=self.store.list_tool_invocations(run_id))

    def list_run_memory(self, run_id: str, *, scope_type: MemoryScope | None = None) -> MemoryListResponse:
        run = self.get_run(run_id)
        tenant_id = str(run.metadata.get("tenant_id", ""))
        scope_queries: list[tuple[str, str, str | None]] = []
        if scope_type is None or scope_type == "run":
            self._assert_memory_scope_allowed(tenant_id, "run", access="read")
            scope_queries.append(("run", run.run_id, None))
        subject_id = str(run.metadata.get("subject_id", run.metadata.get("repo_id", "")))
        if subject_id and (scope_type is None or scope_type == "subject"):
            self._assert_memory_scope_allowed(tenant_id, "subject", access="read")
            scope_queries.append(("subject", subject_id, None))
        if scope_type is None or scope_type == "agent":
            self._assert_memory_scope_allowed(tenant_id, "agent", access="read")
            scope_queries.append(("agent", "repo_change_request", None))
        if scope_type == "tenant":
            self._assert_memory_scope_allowed(tenant_id, "tenant", access="read")
            if tenant_id:
                scope_queries.append(("tenant", tenant_id, None))

        items: list[MemoryRecord] = []
        seen: set[str] = set()
        for current_scope_type, scope_key, path_prefix in scope_queries:
            for record in self.store.list_memories(
                current_scope_type, scope_key, tenant_id=tenant_id, path_prefix=path_prefix
            ):
                if record.memory_id in seen:
                    continue
                seen.add(record.memory_id)
                items.append(record)
        items.sort(key=lambda item: item.updated_at, reverse=True)
        return MemoryListResponse(items=items)

    def get_approval(self, approval_id: str) -> ApprovalRequestRecord:
        approval = self.store.get_approval(approval_id)
        if approval is None:
            raise AgentServiceError("approval_not_found", "Approval request not found.", {"approval_id": approval_id})
        return approval

    def list_approvals(self) -> list[ApprovalRequestRecord]:
        return self.store.list_approvals()

    def list_approvals_for_tenant(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        repo_id: str | None = None,
        run_id: str | None = None,
    ) -> ApprovalListResponse:
        approvals = self.store.list_approvals()
        items: list[ApprovalRequestRecord] = []
        for approval in approvals:
            run = self.store.get_run(approval.run_id)
            if run is None:
                continue
            if str(run.metadata.get("tenant_id")) != tenant_id:
                continue
            if status is not None and approval.status != status:
                continue
            if repo_id is not None and str(run.metadata.get("repo_id")) != repo_id:
                continue
            if run_id is not None and approval.run_id != run_id:
                continue
            items.append(approval)
        items.sort(key=lambda item: item.requested_at, reverse=True)
        return ApprovalListResponse(items=items)

    def _resume_with_decision(self, run: RunRecord, approval: ApprovalRequestRecord, decision: str) -> None:
        if run.nodus_graph_id is None:
            raise AgentServiceError("missing_graph_id", "Run has no durable workflow graph id.", {"run_id": run.run_id})
        if approval.status == "pending" and self._approval_is_expired(approval):
            approval = self._mark_approval_expired(run, approval)
            raise AgentServiceError(
                "approval_expired",
                "Approval request has expired and cannot resume execution.",
                {"approval_id": approval.approval_id, "run_id": run.run_id},
            )
        if decision == "approve":
            plan = self._execution_plan_from_metadata(run)
            self._verify_approval_matches_plan(approval, plan)
        run.status = "resuming"
        run.updated_at = self._now()
        self.store.save_run(run)
        self._append_event(run.run_id, "checkpoint.resumed", step=run.current_step, data={"approval_id": approval.approval_id, "decision": decision})

        runtime_result = self.runtime.resume_repo_change_request(
            run.nodus_graph_id,
            decision=decision,
            approval_id=approval.approval_id,
        )
        if not runtime_result.get("ok"):
            run.status = "failed_terminal"
            run.last_error = str(runtime_result.get("error") or "workflow resume failed")
            run.waiting_on = None
            run.metadata["result_summary"] = run.last_error
            run.result = self._execution_result(run)
            run.updated_at = self._now()
            self.store.save_run(run)
            self._append_event(run.run_id, "run.failed_terminal", data={"error": run.last_error})
            return

        workflow_result = runtime_result["result"]
        self._apply_workflow_memory_context(run, workflow_result)
        self._apply_workflow_policy_assessment(run, workflow_result)
        self._apply_workflow_plan(run, workflow_result)
        self._apply_workflow_result_contract(run, workflow_result)
        run.current_step = self._current_step_from_result(workflow_result)
        run.checkpoint_label = self._checkpoint_label_from_result(workflow_result)
        run.nodus_workflow_status = "completed"
        run.waiting_on = None
        run.updated_at = self._now()
        run.status = self._status_from_resume_result(workflow_result)
        if decision != "approve":
            run.metadata["result_summary"] = self._summary_from_contract(run, "cancelled", "Approval rejected or expired before repository mutation.")
            self._clear_retry_state(run)
            run.result = self._execution_result(run)
            run.metadata["memory_writes"] = self._persist_workflow_memory_writes(run, workflow_result)
            self.store.save_run(run)
            self._append_event(run.run_id, "run.cancelled", data={"graph_id": run.nodus_graph_id, "status": run.status})
            return

        try:
            apply_result, validation_result, artifacts = self._execute_repo_change(run)
        except Exception as raised:
            # Anything else that went wrong ends the run too. Left alone it would stay
            # "resuming" for good, with its approval used up.
            err = raised if isinstance(raised, AgentServiceError) else AgentServiceError(
                "execution_failed", f"{type(raised).__name__}: {raised}"
            )
            retry_class = str(err.details.get("retry_class", "terminal"))
            run.status = self._tool_status_from_retry_class(retry_class)
            run.last_error = err.message
            self._set_retry_state(
                run,
                retry_class=retry_class,
                failed_step=str(err.details.get("failed_step", "execute_repo_change")),
                failed_tool=str(err.details.get("failed_tool")) if err.details.get("failed_tool") is not None else None,
            )
            run.metadata["result_summary"] = self._summary_from_contract(run, run.status, err.message)
            run.result = self._execution_result(run)
            run.metadata["memory_writes"] = self._persist_workflow_memory_writes(run, workflow_result)
            run.updated_at = self._now()
            self.store.save_run(run)
            if run.status == "failed_retryable":
                self._append_event(
                    run.run_id,
                    "retry.scheduled",
                    step=run.retry_state.failed_step if run.retry_state is not None else None,
                    data={
                        "retry_class": retry_class,
                        "schedule_type": "manual",
                        "next_retry_at": None,
                        "attempt_count": run.attempt_count,
                        "failed_tool": run.retry_state.failed_tool if run.retry_state is not None else None,
                    },
                )
            self._append_event(run.run_id, f"run.{run.status}", data={"error": err.message})
            return

        run.metadata["apply_result"] = apply_result
        run.metadata["validation_result"] = validation_result
        validation_status = str(validation_result.get("status", "passed"))
        if validation_status != "passed":
            run.status = "failed_retryable" if validation_status == "failed_retryable" else "failed_terminal"
            run.metadata["result_summary"] = self._summary_from_contract(run, run.status, "Repository writes were applied but validation failed.")
            self._set_retry_state(
                run,
                retry_class="transient" if validation_status == "failed_retryable" else "terminal",
                failed_step="validate_change",
                failed_tool="repo.run_tests",
            )
        else:
            run.status = "completed"
            run.metadata["result_summary"] = self._summary_from_contract(run, "completed", "Applied approved repository writes and completed validation.")
            self._clear_retry_state(run)
        self.store.replace_artifacts(run.run_id, artifacts)
        run.result = self._execution_result(run)
        run.metadata["memory_writes"] = self._persist_workflow_memory_writes(run, workflow_result)
        self.store.save_run(run)
        if run.status == "failed_retryable":
            self._append_event(
                run.run_id,
                "retry.scheduled",
                step="validate_change",
                data={
                    "retry_class": "transient",
                    "schedule_type": "manual",
                    "next_retry_at": None,
                    "attempt_count": run.attempt_count,
                    "failed_tool": "repo.run_tests",
                },
            )
        terminal_event = "run.completed" if run.status == "completed" else f"run.{run.status}"
        self._append_event(run.run_id, terminal_event, data={"graph_id": run.nodus_graph_id, "status": run.status})

    def decide_approval(self, run_id: str, payload: ApprovalDecisionRequest, *, decision: str) -> ApprovalDecisionResponse:
        with self._decision_lock:
            run, approval = self._record_decision(run_id, payload, decision)
        if approval.status == "expired":
            self._resume_with_decision(run, approval, "expire")
            raise AgentServiceError(
                "approval_expired",
                "Approval request has expired and cannot resume execution.",
                {"approval_id": approval.approval_id, "run_id": run_id},
            )
        self._resume_with_decision(run, approval, decision)
        return ApprovalDecisionResponse(
            run_id=run_id,
            approval_id=approval.approval_id,
            decision=decision,
            status="accepted",
            resume_started=True,
        )

    def _record_decision(
        self, run_id: str, payload: ApprovalDecisionRequest, decision: str
    ) -> tuple[RunRecord, ApprovalRequestRecord]:
        run = self.get_run(run_id)
        approval = self.get_approval(payload.approval_id)
        if approval.run_id != run_id:
            raise AgentServiceError(
                "approval_conflict",
                "Run is not waiting on the provided approval request.",
                {"run_id": run_id, "approval_id": payload.approval_id},
            )
        if run.status != "waiting_for_approval":
            raise AgentServiceError(
                "run_not_waiting",
                "Run is not waiting for approval.",
                {"run_id": run_id, "status": run.status},
            )
        if approval.status != "pending":
            raise AgentServiceError(
                "approval_already_decided",
                "Approval request has already been decided.",
                {"approval_id": approval.approval_id, "status": approval.status},
            )
        if self._approval_is_expired(approval):
            return run, self._mark_approval_expired(run, approval)
        if decision == "approve":
            plan = self._execution_plan_from_metadata(run)
            self._verify_approval_matches_plan(approval, plan)

        approval.decision = decision
        approval.decided_by = payload.decided_by
        approval.decided_at = self._now()
        approval.decision_note = payload.decision_note
        approval.status = "approved" if decision == "approve" else "rejected"
        self.store.save_approval(approval)
        event_name = "approval.approved" if decision == "approve" else "approval.rejected"
        self._append_event(run_id, event_name, step="request_write_approval", data={"approval_id": approval.approval_id})
        return run, approval

    def list_artifacts(self, run_id: str) -> ArtifactListResponse:
        self.get_run(run_id)
        return ArtifactListResponse(items=self.store.list_artifacts(run_id))

    def get_artifact_content(self, run_id: str, artifact_id: str) -> ArtifactContentResponse:
        self.get_run(run_id)
        artifacts = self.store.list_artifacts(run_id)
        artifact = next((item for item in artifacts if item.artifact_id == artifact_id), None)
        if artifact is None:
            raise AgentServiceError(
                "artifact_not_found",
                "Artifact not found for run.",
                {"run_id": run_id, "artifact_id": artifact_id},
            )
        artifact_path = self._artifact_path_from_ref(run_id, artifact.ref)
        if not artifact_path.exists():
            raise AgentServiceError(
                "artifact_content_missing",
                "Artifact content file is missing.",
                {"run_id": run_id, "artifact_id": artifact_id, "ref": artifact.ref},
            )
        if artifact.kind == "diff_patch":
            return ArtifactContentResponse(
                artifact_id=artifact.artifact_id,
                run_id=artifact.run_id,
                kind=artifact.kind,
                ref=artifact.ref,
                content_text=artifact_path.read_text(encoding="utf-8"),
            )
        if artifact.kind == "test_results":
            return ArtifactContentResponse(
                artifact_id=artifact.artifact_id,
                run_id=artifact.run_id,
                kind=artifact.kind,
                ref=artifact.ref,
                content_json=json.loads(artifact_path.read_text(encoding="utf-8")),
            )
        raise AgentServiceError(
            "artifact_kind_unsupported",
            "Artifact kind is not supported for inline inspection.",
            {"run_id": run_id, "artifact_id": artifact_id, "kind": artifact.kind},
        )

    def get_result(self, run_id: str) -> RunResultResponse:
        run = self.get_run(run_id)
        return RunResultResponse(run_id=run.run_id, status=run.status, result=run.result)
