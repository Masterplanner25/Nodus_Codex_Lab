from __future__ import annotations

import gc
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from codexnodus_agent_service import api as api_module
from codexnodus_agent_service.models import TenantPolicy
from codexnodus_agent_service.service import AgentService


class AgentServiceApiTests(unittest.TestCase):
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

        self.project_root = project_root
        self._bind_service(AgentService(project_root))

    def _bind_service(self, service: AgentService) -> None:
        if hasattr(self, "client"):
            self.client.close()
        if hasattr(self, "service_patcher"):
            self.service_patcher.stop()
        self.service = service
        self.service_patcher = patch.object(api_module, "service", self.service)
        self.service_patcher.start()
        self.client = TestClient(api_module.app)

    def _policy(self, tenant_id: str, **overrides: object) -> TenantPolicy:
        base = {
            "tenant_id": tenant_id,
            "workspace_roots": [str(self.project_root.resolve())],
            "allowed_branches": ["main"],
            "allowed_validation_modules": ["py_compile", "pytest", "unittest"],
            "allowed_validation_executables": ["pytest"],
            "readable_memory_scopes": ["run", "subject", "agent", "tenant"],
            "writable_memory_scopes": ["run", "subject", "agent"],
        }
        base.update(overrides)
        return TenantPolicy.model_validate(base)

    def tearDown(self) -> None:
        self.client.close()
        self.service_patcher.stop()
        del self.service
        gc.collect()
        self.temp_dir.cleanup()

    def _tenant_headers(self, tenant_id: str = "tenant_acme") -> dict[str, str]:
        return {"X-Tenant-Id": tenant_id}

    def _submit_payload(self) -> dict[str, object]:
        return {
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
                        "hello.py": "VALUE = 2\n",
                    },
                    "validation_commands": [
                        f"{sys.executable} -m py_compile hello.py",
                    ],
                },
            },
        }

    def test_post_tasks_and_get_run_round_trip(self) -> None:
        response = self.client.post("/tasks", json=self._submit_payload(), headers=self._tenant_headers())
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["workflow_name"], "repo_change_request_v1")
        self.assertEqual(body["status"], "waiting_for_approval")

        run_response = self.client.get(f"/runs/{body['run_id']}", headers=self._tenant_headers())
        self.assertEqual(run_response.status_code, 200)
        run = run_response.json()
        self.assertEqual(run["status"], "waiting_for_approval")
        self.assertEqual(run["metadata"]["requester_id"], "user_42")
        self.assertEqual(run["metadata"]["policy_assessment"]["tenant_id"], "tenant_acme")
        self.assertTrue(run["metadata"]["policy_assessment"]["branch_allowed"])
        self.assertEqual(run["metadata"]["policy_assessment"]["validation_command_count"], 1)
        self.assertEqual(run["metadata"]["workflow_plan"]["plan_summary"], "Prepare a bounded repository change after approval.")
        self.assertEqual(run["metadata"]["workflow_plan"]["execution_contract"]["allowed_files"], ["hello.py"])

    def test_post_tasks_rejects_removed_legacy_fields(self) -> None:
        payload = self._submit_payload()
        payload["input"]["execution_plan"] = None
        payload["input"]["proposed_writes"] = {"hello.py": "VALUE = 2\n"}
        payload["input"]["validation_commands"] = [f"{sys.executable} -m py_compile hello.py"]

        response = self.client.post("/tasks", json=payload, headers=self._tenant_headers())
        self.assertEqual(response.status_code, 422)
        detail = response.json()["detail"]
        detail_text = str(detail)
        self.assertIn("execution_plan", detail_text)
        self.assertIn("proposed_writes", detail_text)

    def test_list_runs_supports_locked_v1_filters(self) -> None:
        submit = self.client.post("/tasks", json=self._submit_payload(), headers=self._tenant_headers())
        self.assertEqual(submit.status_code, 200)
        run_id = submit.json()["run_id"]

        response = self.client.get(
            "/runs",
            params={
                "status": "waiting_for_approval",
                "tenant_id": "tenant_acme",
                "workflow_name": "repo_change_request_v1",
                "repo_id": "repo_123",
                "requester_id": "user_42",
            },
            headers=self._tenant_headers(),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual([item["run_id"] for item in body["items"]], [run_id])
        self.assertIsNone(body["next_cursor"])

    def test_approve_returns_resume_started_and_completes_run(self) -> None:
        submit = self.client.post("/tasks", json=self._submit_payload(), headers=self._tenant_headers())
        self.assertEqual(submit.status_code, 200)
        run_id = submit.json()["run_id"]

        run = self.client.get(f"/runs/{run_id}", headers=self._tenant_headers()).json()
        approval_id = run["waiting_on"]["approval_id"]

        approval_response = self.client.post(
            f"/runs/{run_id}/approve",
            json={
                "approval_id": approval_id,
                "decided_by": "manager_7",
                "decision_note": "Proceed",
            },
            headers=self._tenant_headers(),
        )
        self.assertEqual(approval_response.status_code, 200)
        self.assertEqual(
            approval_response.json(),
            {
                "run_id": run_id,
                "approval_id": approval_id,
                "decision": "approve",
                "status": "accepted",
                "resume_started": True,
            },
        )

        completed_run = self.client.get(f"/runs/{run_id}", headers=self._tenant_headers()).json()
        self.assertEqual(completed_run["status"], "completed")
        self.assertEqual(completed_run["result"]["summary"], "Applied approved repository writes and completed validation.")
        self.assertEqual(completed_run["result"]["outcome_status"], "completed")
        self.assertEqual(completed_run["result"]["outcome_class"], "success")
        self.assertIsNone(completed_run["result"]["error_code"])
        self.assertEqual(self.repo_root.joinpath("hello.py").read_text(encoding="utf-8"), "VALUE = 2\n")

        tool_invocations = self.client.get(f"/runs/{run_id}/tool-invocations", headers=self._tenant_headers())
        self.assertEqual(tool_invocations.status_code, 200)
        tool_names = [item["tool_name"] for item in tool_invocations.json()["items"]]
        self.assertEqual(
            tool_names,
            ["repo.inspect", "repo.inspect", "repo.apply_patch", "repo.run_tests", "repo.validation_command"],
        )
        events = self.client.get(f"/runs/{run_id}/events", headers=self._tenant_headers())
        self.assertEqual(events.status_code, 200)
        event_items = events.json()["items"]
        event_types = [item["type"] for item in event_items]
        self.assertIn("memory.read", event_types)
        self.assertIn("memory.written", event_types)
        self.assertTrue(
            all(
                "event_category" in item["data"] and "event_action" in item["data"] and "run_id" in item["data"]
                for item in event_items
            )
        )

        memory_response = self.client.get(f"/runs/{run_id}/memory", headers=self._tenant_headers())
        self.assertEqual(memory_response.status_code, 200)
        memory_items = memory_response.json()["items"]
        self.assertEqual({item["scope_type"] for item in memory_items}, {"run", "subject", "agent"})

        subject_memory = self.client.get(
            f"/runs/{run_id}/memory",
            params={"scope_type": "subject"},
            headers=self._tenant_headers(),
        )
        self.assertEqual(subject_memory.status_code, 200)
        subject_items = subject_memory.json()["items"]
        self.assertTrue(all(item["scope_type"] == "subject" for item in subject_items))
        self.assertTrue(any(item["path"] == "outcomes/latest" for item in subject_items))

        artifacts = self.client.get(f"/runs/{run_id}/artifacts", headers=self._tenant_headers())
        self.assertEqual(artifacts.status_code, 200)
        artifact_items = artifacts.json()["items"]
        diff_artifact = next(item for item in artifact_items if item["kind"] == "diff_patch")
        test_artifact = next(item for item in artifact_items if item["kind"] == "test_results")

        diff_content = self.client.get(
            f"/runs/{run_id}/artifacts/{diff_artifact['artifact_id']}",
            headers=self._tenant_headers(),
        )
        self.assertEqual(diff_content.status_code, 200)
        diff_body = diff_content.json()
        self.assertEqual(diff_body["kind"], "diff_patch")
        self.assertIn("hello.py", diff_body["content_text"])
        self.assertIsNone(diff_body["content_json"])

        test_content = self.client.get(
            f"/runs/{run_id}/artifacts/{test_artifact['artifact_id']}",
            headers=self._tenant_headers(),
        )
        self.assertEqual(test_content.status_code, 200)
        test_body = test_content.json()
        self.assertEqual(test_body["kind"], "test_results")
        self.assertEqual(test_body["content_json"]["status"], "passed")
        self.assertIsNone(test_body["content_text"])

    def test_retryable_failure_is_exposed_in_run_state_and_events(self) -> None:
        submit = self.client.post("/tasks", json=self._submit_payload(), headers=self._tenant_headers())
        self.assertEqual(submit.status_code, 200)
        run_id = submit.json()["run_id"]
        run = self.client.get(f"/runs/{run_id}", headers=self._tenant_headers()).json()
        approval_id = run["waiting_on"]["approval_id"]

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
        with patch("codexnodus_agent_service.service.run_validation_commands", return_value=validation_result):
            approval_response = self.client.post(
                f"/runs/{run_id}/approve",
                json={
                    "approval_id": approval_id,
                    "decided_by": "manager_7",
                    "decision_note": "Proceed",
                },
                headers=self._tenant_headers(),
            )
        self.assertEqual(approval_response.status_code, 200)

        updated_run = self.client.get(f"/runs/{run_id}", headers=self._tenant_headers())
        self.assertEqual(updated_run.status_code, 200)
        retry_state = updated_run.json()["retry_state"]
        self.assertEqual(updated_run.json()["status"], "failed_retryable")
        self.assertEqual(updated_run.json()["result"]["summary"], "Repository writes were applied but validation failed.")
        self.assertEqual(updated_run.json()["result"]["outcome_status"], "failed_retryable")
        self.assertEqual(updated_run.json()["result"]["outcome_class"], "retryable_failure")
        self.assertEqual(updated_run.json()["result"]["error_code"], "retryable_execution_failure")
        self.assertTrue(retry_state["retryable"])
        self.assertEqual(retry_state["retry_class"], "transient")
        self.assertEqual(retry_state["failed_step"], "validate_change")
        self.assertEqual(retry_state["failed_tool"], "repo.run_tests")
        self.assertEqual(retry_state["schedule_type"], "manual")

        events = self.client.get(f"/runs/{run_id}/events", headers=self._tenant_headers())
        self.assertEqual(events.status_code, 200)
        event_items = events.json()["items"]
        event_types = [item["type"] for item in event_items]
        self.assertIn("retry.scheduled", event_types)
        retry_event = next(item for item in event_items if item["type"] == "retry.scheduled")
        self.assertEqual(retry_event["data"]["event_category"], "retry")
        self.assertEqual(retry_event["data"]["event_action"], "scheduled")

    def test_not_found_errors_use_documented_envelope(self) -> None:
        response = self.client.get("/runs/run_missing", headers=self._tenant_headers())
        self.assertEqual(response.status_code, 404)
        body = response.json()
        self.assertEqual(body["detail"]["error"]["code"], "run_not_found")
        self.assertEqual(body["detail"]["error"]["details"]["run_id"], "run_missing")

    def test_missing_tenant_header_is_rejected(self) -> None:
        response = self.client.get("/runs/run_missing")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"]["error"]["code"], "missing_tenant_header")

    def test_cross_tenant_run_read_is_forbidden(self) -> None:
        submit = self.client.post("/tasks", json=self._submit_payload(), headers=self._tenant_headers())
        self.assertEqual(submit.status_code, 200)
        run_id = submit.json()["run_id"]

        response = self.client.get(f"/runs/{run_id}", headers=self._tenant_headers("tenant_other"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"]["error"]["code"], "tenant_access_denied")

    def test_list_approvals_supports_filters_and_tenant_scoping(self) -> None:
        submit = self.client.post("/tasks", json=self._submit_payload(), headers=self._tenant_headers())
        self.assertEqual(submit.status_code, 200)
        run_id = submit.json()["run_id"]

        run = self.client.get(f"/runs/{run_id}", headers=self._tenant_headers()).json()
        approval_id = run["waiting_on"]["approval_id"]

        approvals = self.client.get("/approvals", headers=self._tenant_headers())
        self.assertEqual(approvals.status_code, 200)
        approval_items = approvals.json()["items"]
        self.assertEqual([item["approval_id"] for item in approval_items], [approval_id])

        by_status = self.client.get("/approvals", params={"status": "pending"}, headers=self._tenant_headers())
        self.assertEqual(by_status.status_code, 200)
        self.assertEqual([item["approval_id"] for item in by_status.json()["items"]], [approval_id])

        by_repo = self.client.get("/approvals", params={"repo_id": "repo_123"}, headers=self._tenant_headers())
        self.assertEqual(by_repo.status_code, 200)
        self.assertEqual([item["approval_id"] for item in by_repo.json()["items"]], [approval_id])

        by_run = self.client.get("/approvals", params={"run_id": run_id}, headers=self._tenant_headers())
        self.assertEqual(by_run.status_code, 200)
        self.assertEqual([item["approval_id"] for item in by_run.json()["items"]], [approval_id])

        other_tenant = self.client.get("/approvals", headers=self._tenant_headers("tenant_other"))
        self.assertEqual(other_tenant.status_code, 200)
        self.assertEqual(other_tenant.json()["items"], [])

    def test_restart_path_resume_works_through_http_boundary(self) -> None:
        submit = self.client.post("/tasks", json=self._submit_payload(), headers=self._tenant_headers())
        self.assertEqual(submit.status_code, 200)
        run_id = submit.json()["run_id"]
        run_before_restart = self.client.get(f"/runs/{run_id}", headers=self._tenant_headers())
        self.assertEqual(run_before_restart.status_code, 200)
        approval_id = run_before_restart.json()["waiting_on"]["approval_id"]

        pre_restart_tools = self.client.get(f"/runs/{run_id}/tool-invocations", headers=self._tenant_headers())
        self.assertEqual(pre_restart_tools.status_code, 200)
        self.assertEqual(
            [item["tool_name"] for item in pre_restart_tools.json()["items"]],
            ["repo.inspect"],
        )

        self._bind_service(AgentService(self.project_root))

        approval_response = self.client.post(
            f"/runs/{run_id}/approve",
            json={
                "approval_id": approval_id,
                "decided_by": "manager_7",
                "decision_note": "Proceed after restart",
            },
            headers=self._tenant_headers(),
        )
        self.assertEqual(approval_response.status_code, 200)
        self.assertTrue(approval_response.json()["resume_started"])

        completed_run = self.client.get(f"/runs/{run_id}", headers=self._tenant_headers())
        self.assertEqual(completed_run.status_code, 200)
        self.assertEqual(completed_run.json()["status"], "completed")

        tool_invocations = self.client.get(f"/runs/{run_id}/tool-invocations", headers=self._tenant_headers())
        self.assertEqual(tool_invocations.status_code, 200)
        self.assertEqual(
            [item["tool_name"] for item in tool_invocations.json()["items"]],
            ["repo.inspect", "repo.inspect", "repo.apply_patch", "repo.run_tests", "repo.validation_command"],
        )

        events = self.client.get(f"/runs/{run_id}/events", headers=self._tenant_headers())
        self.assertEqual(events.status_code, 200)
        event_types = [item["type"] for item in events.json()["items"]]
        for singleton_event in (
            "run.received",
            "run.planned",
            "checkpoint.created",
            "checkpoint.resumed",
            "approval.requested",
            "approval.approved",
            "run.completed",
        ):
            self.assertEqual(event_types.count(singleton_event), 1)

        self.assertEqual(self.repo_root.joinpath("hello.py").read_text(encoding="utf-8"), "VALUE = 2\n")

    def test_submit_rejects_repo_path_outside_workspace_root(self) -> None:
        outside_dir = tempfile.TemporaryDirectory()
        try:
            outside_repo = Path(outside_dir.name) / "repo"
            outside_repo.mkdir(parents=True, exist_ok=True)
            outside_repo.joinpath("hello.py").write_text("VALUE = 1\n", encoding="utf-8")
            payload = self._submit_payload()
            payload["input"]["repo_path"] = str(outside_repo)
            response = self.client.post("/tasks", json=payload, headers=self._tenant_headers())
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["detail"]["error"]["code"], "tenant_repo_access_denied")
        finally:
            outside_dir.cleanup()

    def test_submit_rejects_disallowed_branch_policy(self) -> None:
        payload = self._submit_payload()
        payload["input"]["branch"] = "feature/test"

        response = self.client.post("/tasks", json=payload, headers=self._tenant_headers())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["error"]["code"], "branch_policy_denied")

    def test_submit_honors_tenant_specific_branch_policy(self) -> None:
        feature_policy = self._policy("tenant_acme", allowed_branches=["main", "feature/test"])
        self._bind_service(AgentService(self.project_root, tenant_policies={"tenant_acme": feature_policy}))
        payload = self._submit_payload()
        payload["input"]["branch"] = "feature/test"

        response = self.client.post("/tasks", json=payload, headers=self._tenant_headers())
        self.assertEqual(response.status_code, 200)

    def test_memory_endpoint_rejects_scope_denied_by_tenant_policy(self) -> None:
        restricted_policy = self._policy(
            "tenant_acme",
            readable_memory_scopes=["run", "subject", "agent"],
            writable_memory_scopes=["run", "subject", "agent"],
        )
        self._bind_service(AgentService(self.project_root, tenant_policies={"tenant_acme": restricted_policy}))
        submit = self.client.post("/tasks", json=self._submit_payload(), headers=self._tenant_headers())
        self.assertEqual(submit.status_code, 200)
        run_id = submit.json()["run_id"]

        response = self.client.get(
            f"/runs/{run_id}/memory",
            params={"scope_type": "tenant"},
            headers=self._tenant_headers(),
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"]["error"]["code"], "memory_scope_access_denied")

    def test_submit_rejects_disallowed_validation_command_policy(self) -> None:
        payload = self._submit_payload()
        payload["input"]["execution_plan"]["validation_commands"] = ["powershell -Command Get-ChildItem"]

        response = self.client.post("/tasks", json=payload, headers=self._tenant_headers())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["error"]["code"], "validation_policy_denied")


if __name__ == "__main__":
    unittest.main()
