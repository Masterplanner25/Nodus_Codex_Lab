from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import tempfile
import unittest
import sys
import gc
from unittest.mock import patch

from nodus_codex_lab.models import ApprovalDecisionRequest, ExecutionPlan, MemoryRecord, SubmitTaskRequest, TenantPolicy
from nodus_codex_lab.service import AgentService, AgentServiceError


class AgentServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        project_root = Path(self.temp_dir.name)
        self.repo_root = project_root / "repo"
        self.repo_root.mkdir(parents=True, exist_ok=True)
        self.repo_root.joinpath("hello.py").write_text("VALUE = 1\n", encoding="utf-8")
        workflows_dir = project_root / "workflows"
        workflows_dir.mkdir(parents=True, exist_ok=True)
        source_workflow = Path(__file__).resolve().parents[1] / "workflows" / "repo_change_request_v1.nd"
        workflows_dir.joinpath("repo_change_request_v1.nd").write_text(source_workflow.read_text(encoding="utf-8"), encoding="utf-8")
        self.service = AgentService(project_root)

    def tearDown(self) -> None:
        del self.service
        gc.collect()
        self.temp_dir.cleanup()

    def _restart_service(self) -> AgentService:
        del self.service
        gc.collect()
        self.service = AgentService(Path(self.temp_dir.name))
        return self.service

    def _policy(self, tenant_id: str, **overrides: object) -> TenantPolicy:
        base = {
            "tenant_id": tenant_id,
            "workspace_roots": [str(Path(self.temp_dir.name).resolve())],
            "allowed_branches": ["main"],
            "allowed_validation_modules": ["py_compile", "pytest", "unittest"],
            "allowed_validation_executables": ["pytest"],
            "readable_memory_scopes": ["run", "subject", "agent", "tenant"],
            "writable_memory_scopes": ["run", "subject", "agent"],
        }
        base.update(overrides)
        return TenantPolicy.model_validate(base)

    def _submit_payload(self) -> SubmitTaskRequest:
        return SubmitTaskRequest.model_validate(
            {
                "tenant_id": "tenant_acme",
                "task_type": "repo_change_request",
                "input": {
                    "repo_id": "repo_123",
                    "repo_path": str(self.repo_root),
                    "branch": "main",
                    "request_text": "Add a 30 second timeout to outbound webhook delivery and update tests.",
                    "requester_id": "user_42",
                    "base_commit": "abc123",
                    "target_files": ["hello.py"],
                    "subject_id": "service-a:webhooks",
                    "execution_plan": {
                        "expected_base_commit": "abc123",
                        "allowed_files": ["hello.py"],
                        "proposed_writes": {
                            "hello.py": "VALUE = 2\n"
                        },
                        "validation_commands": [
                            f"{sys.executable} -m py_compile hello.py"
                        ],
                    },
                },
            }
        )

    def _approve_run(self, run_id: str, approval_id: str) -> None:
        self.service.decide_approval(
            run_id,
            ApprovalDecisionRequest(
                approval_id=approval_id,
                decided_by="manager_7",
                decision_note="Proceed",
            ),
            decision="approve",
        )

    def _seed_memory(self, *, scope_type: str, scope_key: str, path: str, kind: str, content: dict[str, object]) -> None:
        now = datetime.now(UTC)
        memory = MemoryRecord(
            memory_id=self.service._stable_memory_id("tenant_acme", scope_type, scope_key, path),
            tenant_id="tenant_acme",
            scope_type=scope_type,
            scope_key=scope_key,
            path=path,
            kind=kind,
            content=content,
            created_at=now,
            updated_at=now,
        )
        self.service.store.save_memory(memory)

    def test_submit_creates_waiting_run_and_approval(self) -> None:
        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)
        self.assertEqual(run.status, "waiting_for_approval")
        self.assertIsNotNone(run.waiting_on)
        assert run.waiting_on is not None
        approval = self.service.get_approval(run.waiting_on.approval_id)
        self.assertEqual(approval.status, "pending")
        self.assertEqual(approval.risk_level, "medium")
        self.assertEqual(
            approval.action_summary,
            "Apply a bounded code patch to 1 files in repo_123 on branch main",
        )
        self.assertEqual(
            approval.guarded_action,
            {
                "tool_names": ["repo.inspect", "repo.apply_patch", "repo.run_tests"],
                "base_commit": "abc123",
                "allowed_files": ["hello.py"],
                "validation_commands": [f"{sys.executable} -m py_compile hello.py"],
            },
        )
        self.assertEqual(run.metadata["policy_assessment"]["tenant_id"], "tenant_acme")
        self.assertTrue(run.metadata["policy_assessment"]["branch_allowed"])
        self.assertEqual(run.metadata["policy_assessment"]["validation_command_count"], 1)
        self.assertEqual(run.metadata["policy_assessment"]["enforcement_boundary"], "host_enforced_workflow_assessed")
        self.assertEqual(run.metadata["workflow_plan"]["plan_summary"], "Prepare a bounded repository change after approval.")
        self.assertEqual(run.metadata["workflow_plan"]["execution_contract"]["allowed_files"], ["hello.py"])
        self.assertEqual(
            run.metadata["workflow_plan"]["execution_contract"]["validation_commands"],
            [f"{sys.executable} -m py_compile hello.py"],
        )

    def test_memory_recall_and_terminal_writes_are_persisted_and_audited(self) -> None:
        self._seed_memory(
            scope_type="subject",
            scope_key="service-a:webhooks",
            path="outcomes/previous",
            kind="outcome",
            content={"summary": "Previous timeout change touched fixtures."},
        )
        self._seed_memory(
            scope_type="agent",
            scope_key="repo_change_request",
            path="playbooks/webhooks",
            kind="playbook",
            content={"summary": "Prefer config-backed timeout values."},
        )

        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)
        memory_context = run.metadata["memory_context"]
        self.assertEqual(memory_context["subject_memories"][0]["summary"], "Previous timeout change touched fixtures.")
        self.assertEqual(memory_context["agent_memories"][0]["summary"], "Prefer config-backed timeout values.")

        pre_events = self.service.list_events(response.run_id)
        self.assertEqual([item.type for item in pre_events].count("memory.read"), 2)

        assert run.waiting_on is not None
        self._approve_run(run.run_id, run.waiting_on.approval_id)

        completed_run = self.service.get_run(run.run_id)
        self.assertEqual(completed_run.status, "completed")
        self.assertEqual(
            completed_run.metadata["memory_writes"],
            [
                f"run/{run.run_id}/outcome/final",
                "subject/service-a:webhooks/outcomes/latest",
                "agent/repo_change_request/playbooks/repo_123",
            ],
        )
        run_memories = self.service.store.list_memories("run", run.run_id, tenant_id="tenant_acme", path_prefix="outcome/")
        self.assertEqual(len(run_memories), 1)
        self.assertEqual(run_memories[0].content["status"], "completed")
        subject_memories = self.service.store.list_memories("subject", "service-a:webhooks", tenant_id="tenant_acme", path_prefix="outcomes/")
        self.assertEqual(subject_memories[0].path, "outcomes/latest")
        self.assertEqual(subject_memories[0].content["run_id"], run.run_id)
        agent_memories = self.service.store.list_memories("agent", "repo_change_request", tenant_id="tenant_acme", path_prefix="playbooks/")
        self.assertTrue(any(item.path == "playbooks/repo_123" for item in agent_memories))

        final_events = self.service.list_events(run.run_id)
        self.assertEqual([item.type for item in final_events].count("memory.written"), 3)

    def test_list_run_memory_returns_related_scopes_and_supports_filtering(self) -> None:
        self._seed_memory(
            scope_type="subject",
            scope_key="service-a:webhooks",
            path="outcomes/previous",
            kind="outcome",
            content={"summary": "Previous timeout change touched fixtures."},
        )
        self._seed_memory(
            scope_type="agent",
            scope_key="repo_change_request",
            path="playbooks/webhooks",
            kind="playbook",
            content={"summary": "Prefer config-backed timeout values."},
        )
        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)
        assert run.waiting_on is not None
        self._approve_run(run.run_id, run.waiting_on.approval_id)

        all_memory = self.service.list_run_memory(run.run_id).items
        all_scopes = {item.scope_type for item in all_memory}
        self.assertEqual(all_scopes, {"run", "subject", "agent"})

        run_memory = self.service.list_run_memory(run.run_id, scope_type="run").items
        self.assertEqual([item.scope_type for item in run_memory], ["run"])
        self.assertEqual(run_memory[0].scope_key, run.run_id)

        subject_memory = self.service.list_run_memory(run.run_id, scope_type="subject").items
        self.assertTrue(all(item.scope_type == "subject" for item in subject_memory))
        self.assertTrue(any(item.path == "outcomes/latest" for item in subject_memory))

        agent_memory = self.service.list_run_memory(run.run_id, scope_type="agent").items
        self.assertTrue(all(item.scope_type == "agent" for item in agent_memory))
        self.assertTrue(any(item.path == "playbooks/repo_123" for item in agent_memory))

    def test_submit_round_trips_execution_plan(self) -> None:
        payload = self._submit_payload()
        payload.input.execution_plan = ExecutionPlan(
            expected_base_commit="plan_commit_1",
            allowed_files=["hello.py"],
            proposed_writes={"hello.py": "VALUE = 3\n"},
            validation_commands=[f"{sys.executable} -m py_compile hello.py"],
        )
        response = self.service.submit_task(payload)

        task = self.service.store.get_task(response.task_id)
        run = self.service.get_run(response.run_id)
        assert task is not None
        self.assertEqual(task.input["execution_plan"], payload.input.execution_plan.model_dump(mode="json"))
        self.assertEqual(run.metadata["execution_plan"], payload.input.execution_plan.model_dump(mode="json"))

    def test_submit_rejects_removed_legacy_fields(self) -> None:
        with self.assertRaises(Exception) as ctx:
            SubmitTaskRequest.model_validate(
                {
                    "tenant_id": "tenant_acme",
                    "task_type": "repo_change_request",
                    "input": {
                        "repo_id": "repo_123",
                        "repo_path": str(self.repo_root),
                        "branch": "main",
                        "request_text": "legacy shape",
                        "requester_id": "user_42",
                        "proposed_writes": {"hello.py": "VALUE = 2\n"},
                        "validation_commands": [f"{sys.executable} -m py_compile hello.py"],
                    },
                }
            )
        self.assertIn("execution_plan", str(ctx.exception))

    def test_submit_rejects_disallowed_branch(self) -> None:
        payload = self._submit_payload()
        payload.input.branch = "feature/test"

        with self.assertRaises(AgentServiceError) as ctx:
            self.service.submit_task(payload)

        self.assertEqual(ctx.exception.code, "branch_policy_denied")

    def test_submit_uses_tenant_specific_branch_policy(self) -> None:
        feature_policy = self._policy("tenant_acme", allowed_branches=["main", "feature/test"])
        del self.service
        gc.collect()
        self.service = AgentService(Path(self.temp_dir.name), tenant_policies={"tenant_acme": feature_policy})
        payload = self._submit_payload()
        payload.input.branch = "feature/test"

        response = self.service.submit_task(payload)
        run = self.service.get_run(response.run_id)
        self.assertEqual(run.metadata["tenant_policy"]["allowed_branches"], ["main", "feature/test"])

    def test_submit_rejects_disallowed_file_path_class(self) -> None:
        payload = self._submit_payload()
        payload.input.target_files = [".git/config"]
        payload.input.execution_plan.allowed_files = [".git/config"]
        payload.input.execution_plan.proposed_writes = {".git/config": "forbidden\n"}

        with self.assertRaises(AgentServiceError) as ctx:
            self.service.submit_task(payload)

        self.assertEqual(ctx.exception.code, "file_policy_denied")

    def test_submit_rejects_target_files_execution_plan_mismatch(self) -> None:
        payload = self._submit_payload()
        payload.input.target_files = ["other.py"]

        with self.assertRaises(AgentServiceError) as ctx:
            self.service.submit_task(payload)

        self.assertEqual(ctx.exception.code, "file_policy_denied")

    def test_submit_rejects_disallowed_validation_command(self) -> None:
        payload = self._submit_payload()
        payload.input.execution_plan.validation_commands = ["powershell -Command Get-ChildItem"]

        with self.assertRaises(AgentServiceError) as ctx:
            self.service.submit_task(payload)

        self.assertEqual(ctx.exception.code, "validation_policy_denied")

    def test_submit_uses_tenant_specific_validation_policy(self) -> None:
        python_only = self._policy("tenant_acme", allowed_validation_modules=["py_compile"], allowed_validation_executables=[])
        del self.service
        gc.collect()
        self.service = AgentService(Path(self.temp_dir.name), tenant_policies={"tenant_acme": python_only})
        payload = self._submit_payload()
        payload.input.execution_plan.validation_commands = [f"{sys.executable} -m py_compile hello.py"]

        response = self.service.submit_task(payload)
        self.assertEqual(self.service.get_run(response.run_id).metadata["tenant_policy"]["allowed_validation_modules"], ["py_compile"])

    def test_list_run_memory_respects_tenant_memory_scope_policy(self) -> None:
        restricted_policy = self._policy(
            "tenant_acme",
            readable_memory_scopes=["run", "subject", "agent"],
            writable_memory_scopes=["run", "subject", "agent"],
        )
        del self.service
        gc.collect()
        self.service = AgentService(Path(self.temp_dir.name), tenant_policies={"tenant_acme": restricted_policy})
        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)

        with self.assertRaises(AgentServiceError) as ctx:
            self.service.list_run_memory(run.run_id, scope_type="tenant")

        self.assertEqual(ctx.exception.code, "memory_scope_access_denied")

    def test_approval_guard_mismatch_rejected(self) -> None:
        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)
        self.assertIsNotNone(run.waiting_on)
        assert run.waiting_on is not None
        approval = self.service.get_approval(run.waiting_on.approval_id)
        approval.guarded_action["allowed_files"] = ["other.py"]
        self.service.store.save_approval(approval)

        with self.assertRaises(AgentServiceError) as ctx:
            self._approve_run(run.run_id, approval.approval_id)

        self.assertEqual(ctx.exception.code, "approval_guardrail_mismatch")
        unchanged = self.service.get_approval(approval.approval_id)
        self.assertEqual(unchanged.status, "pending")
        self.assertEqual(self.service.get_run(run.run_id).status, "waiting_for_approval")

    def test_base_commit_drift_fails_before_write(self) -> None:
        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)
        self.assertIsNotNone(run.waiting_on)
        assert run.waiting_on is not None
        approval_id = run.waiting_on.approval_id
        run.metadata["execution_plan"]["expected_base_commit"] = "expected_base"
        run.metadata["base_commit"] = "expected_base"
        self.service.store.save_run(run)
        approval = self.service.get_approval(approval_id)
        approval.guarded_action["base_commit"] = "expected_base"
        self.service.store.save_approval(approval)

        drifted_inspection = {
            "candidate_files": ["hello.py"],
            "file_details": [{"path": "hello.py", "exists": True, "size_bytes": 10}],
            "git_available": True,
            "working_tree_clean": True,
            "base_commit": "drifted_base",
        }
        with patch("nodus_codex_lab.service.inspect_repo", return_value=drifted_inspection):
            self._approve_run(run.run_id, approval_id)

        updated_run = self.service.get_run(run.run_id)
        self.assertEqual(updated_run.status, "failed_terminal")
        self.assertEqual(self.repo_root.joinpath("hello.py").read_text(encoding="utf-8"), "VALUE = 1\n")
        invocations = self.service.list_tool_invocations(run.run_id).items
        self.assertEqual(invocations[1].tool_name, "repo.inspect")
        self.assertEqual(invocations[1].status, "succeeded")
        self.assertEqual(invocations[1].output["base_commit"], "drifted_base")

    def test_validation_failure_produces_failed_terminal(self) -> None:
        payload = self._submit_payload()
        payload.input.execution_plan.proposed_writes = {"hello.py": "def broken(:\n"}
        response = self.service.submit_task(payload)
        run = self.service.get_run(response.run_id)
        assert run.waiting_on is not None

        self._approve_run(run.run_id, run.waiting_on.approval_id)

        updated_run = self.service.get_run(run.run_id)
        self.assertEqual(updated_run.status, "failed_terminal")
        invocations = self.service.list_tool_invocations(run.run_id).items
        self.assertEqual([item.tool_name for item in invocations], ["repo.inspect", "repo.inspect", "repo.apply_patch", "repo.run_tests", "repo.validation_command"])
        self.assertEqual(invocations[3].status, "failed_terminal")
        self.assertEqual(invocations[4].status, "failed_terminal")

    def test_retryable_validation_failure_produces_failed_retryable(self) -> None:
        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)
        assert run.waiting_on is not None
        validation_result = {
            "status": "failed_retryable",
            "checks": [
                {
                    "name": "transient_check",
                    "status": "failed_retryable",
                    "retry_class": "transient",
                    "exit_code": None,
                    "stdout": "",
                    "stderr": "timed out",
                    "latency_ms": 25,
                }
            ],
        }

        with patch("nodus_codex_lab.service.run_validation_commands", return_value=validation_result):
            self._approve_run(run.run_id, run.waiting_on.approval_id)

        updated_run = self.service.get_run(run.run_id)
        self.assertEqual(updated_run.status, "failed_retryable")
        self.assertIsNotNone(updated_run.retry_state)
        assert updated_run.retry_state is not None
        self.assertTrue(updated_run.retry_state.retryable)
        self.assertEqual(updated_run.retry_state.retry_class, "transient")
        self.assertEqual(updated_run.retry_state.failed_step, "validate_change")
        self.assertEqual(updated_run.retry_state.failed_tool, "repo.run_tests")
        self.assertEqual(updated_run.retry_state.schedule_type, "manual")
        events = self.service.list_events(run.run_id)
        self.assertEqual(events[-2].type, "retry.scheduled")
        self.assertEqual(events[-2].data["retry_class"], "transient")
        self.assertEqual(events[-2].data["event_category"], "retry")
        self.assertEqual(events[-2].data["event_action"], "scheduled")
        self.assertEqual(events[-1].type, "run.failed_retryable")
        self.assertEqual(events[-1].data["event_category"], "run")
        self.assertEqual(events[-1].data["event_action"], "failed_retryable")
        invocations = self.service.list_tool_invocations(run.run_id).items
        self.assertEqual(invocations[3].status, "failed_retryable")
        self.assertEqual(invocations[4].retry_class, "transient")
        self.assertIsNotNone(updated_run.result)
        assert updated_run.result is not None
        self.assertEqual(updated_run.result.outcome_status, "failed_retryable")
        self.assertEqual(updated_run.result.outcome_class, "retryable_failure")
        self.assertEqual(updated_run.result.error_code, "retryable_execution_failure")
        self.assertEqual(updated_run.result.summary, "Repository writes were applied but validation failed.")
        self.assertIn("validation_result", updated_run.result.details)

    def test_expired_approval_cannot_resume_execution(self) -> None:
        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)
        self.assertIsNotNone(run.waiting_on)
        assert run.waiting_on is not None
        approval = self.service.get_approval(run.waiting_on.approval_id)
        approval.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        self.service.store.save_approval(approval)

        with self.assertRaises(AgentServiceError) as ctx:
            self._approve_run(run.run_id, approval.approval_id)

        self.assertEqual(ctx.exception.code, "approval_expired")
        expired = self.service.get_approval(approval.approval_id)
        self.assertEqual(expired.status, "expired")
        updated_run = self.service.get_run(run.run_id)
        self.assertEqual(updated_run.status, "cancelled")
        self.assertIsNotNone(updated_run.result)
        assert updated_run.result is not None
        self.assertEqual(updated_run.result.outcome_status, "cancelled")
        self.assertEqual(updated_run.result.outcome_class, "cancelled")
        self.assertEqual(updated_run.result.error_code, "approval_not_granted")

    def test_approve_completes_run(self) -> None:
        response = self.service.submit_task(self._submit_payload())
        run = self.service.get_run(response.run_id)
        assert run.waiting_on is not None
        decision = ApprovalDecisionRequest(approval_id=run.waiting_on.approval_id, decided_by="manager_7", decision_note="Proceed")
        approval_response = self.service.decide_approval(run.run_id, decision, decision="approve")
        self.assertEqual(approval_response.decision, "approve")
        self.assertTrue(approval_response.resume_started)
        updated_run = self.service.get_run(run.run_id)
        self.assertEqual(updated_run.status, "completed")
        self.assertIsNotNone(updated_run.result)
        assert updated_run.result is not None
        self.assertEqual(updated_run.result.summary, "Applied approved repository writes and completed validation.")
        self.assertEqual(updated_run.result.outcome_status, "completed")
        self.assertEqual(updated_run.result.outcome_class, "success")
        self.assertIsNone(updated_run.result.error_code)
        self.assertEqual(updated_run.metadata["result_contract"]["success_summary"], "Applied approved repository writes and completed validation.")
        self.assertEqual(self.repo_root.joinpath("hello.py").read_text(encoding="utf-8"), "VALUE = 2\n")
        artifacts = self.service.list_artifacts(run.run_id).items
        self.assertTrue(any(item.kind == "diff_patch" for item in artifacts))
        self.assertTrue(any(item.kind == "test_results" for item in artifacts))
        invocations = self.service.list_tool_invocations(run.run_id).items
        self.assertEqual([item.tool_name for item in invocations], ["repo.inspect", "repo.inspect", "repo.apply_patch", "repo.run_tests", "repo.validation_command"])
        self.assertTrue(all(item.run_id == run.run_id for item in invocations))
        events = self.service.list_events(run.run_id)
        self.assertTrue(all("event_category" in item.data and "event_action" in item.data and "run_id" in item.data for item in events))

    def test_list_runs_supports_v1_metadata_filters(self) -> None:
        response = self.service.submit_task(self._submit_payload())

        by_status = self.service.list_runs(status="waiting_for_approval").items
        self.assertEqual([item.run_id for item in by_status], [response.run_id])

        by_tenant = self.service.list_runs(tenant_id="tenant_acme").items
        self.assertEqual([item.run_id for item in by_tenant], [response.run_id])

        by_workflow = self.service.list_runs(workflow_name="repo_change_request_v1").items
        self.assertEqual([item.run_id for item in by_workflow], [response.run_id])

        by_repo = self.service.list_runs(repo_id="repo_123").items
        self.assertEqual([item.run_id for item in by_repo], [response.run_id])

        by_requester = self.service.list_runs(requester_id="user_42").items
        self.assertEqual([item.run_id for item in by_requester], [response.run_id])

    def test_restart_path_resumes_from_persisted_approval_without_replaying_preapproval_work(self) -> None:
        response = self.service.submit_task(self._submit_payload())
        run_before_restart = self.service.get_run(response.run_id)
        assert run_before_restart.waiting_on is not None
        approval_id = run_before_restart.waiting_on.approval_id
        graph_id = run_before_restart.nodus_graph_id
        checkpoint_label = run_before_restart.checkpoint_label

        pre_restart_invocations = self.service.list_tool_invocations(response.run_id).items
        self.assertEqual([item.tool_name for item in pre_restart_invocations], ["repo.inspect"])
        pre_restart_events = self.service.list_events(response.run_id)
        self.assertEqual([item.type for item in pre_restart_events].count("run.received"), 1)
        self.assertEqual([item.type for item in pre_restart_events].count("checkpoint.created"), 1)

        restarted_service = self._restart_service()
        run_after_restart = restarted_service.get_run(response.run_id)
        self.assertEqual(run_after_restart.status, "waiting_for_approval")
        self.assertEqual(run_after_restart.nodus_graph_id, graph_id)
        self.assertEqual(run_after_restart.checkpoint_label, checkpoint_label)
        self.assertIsNotNone(run_after_restart.waiting_on)
        assert run_after_restart.waiting_on is not None
        self.assertEqual(run_after_restart.waiting_on.approval_id, approval_id)

        persisted_approval = restarted_service.get_approval(approval_id)
        self.assertEqual(persisted_approval.status, "pending")
        self.assertIsNone(persisted_approval.decision)

        approval_response = restarted_service.decide_approval(
            response.run_id,
            ApprovalDecisionRequest(
                approval_id=approval_id,
                decided_by="manager_7",
                decision_note="Proceed after restart",
            ),
            decision="approve",
        )

        self.assertTrue(approval_response.resume_started)
        completed_run = restarted_service.get_run(response.run_id)
        self.assertEqual(completed_run.status, "completed")
        self.assertEqual(self.repo_root.joinpath("hello.py").read_text(encoding="utf-8"), "VALUE = 2\n")

        final_approval = restarted_service.get_approval(approval_id)
        self.assertEqual(final_approval.status, "approved")
        self.assertEqual(final_approval.decided_by, "manager_7")
        self.assertEqual(final_approval.decision_note, "Proceed after restart")

        invocations = restarted_service.list_tool_invocations(response.run_id).items
        self.assertEqual(
            [item.tool_name for item in invocations],
            ["repo.inspect", "repo.inspect", "repo.apply_patch", "repo.run_tests", "repo.validation_command"],
        )
        self.assertEqual([item.tool_name for item in invocations].count("repo.inspect"), 2)
        self.assertEqual([item.tool_name for item in invocations].count("repo.apply_patch"), 1)

        events = restarted_service.list_events(response.run_id)
        event_types = [item.type for item in events]
        self.assertEqual(event_types.count("run.received"), 1)
        self.assertEqual(event_types.count("run.planned"), 1)
        self.assertEqual(event_types.count("checkpoint.created"), 1)
        self.assertEqual(event_types.count("checkpoint.resumed"), 1)
        self.assertEqual(event_types.count("approval.requested"), 1)
        self.assertEqual(event_types.count("approval.approved"), 1)
        self.assertEqual(event_types.count("run.completed"), 1)


if __name__ == "__main__":
    unittest.main()
