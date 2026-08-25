from __future__ import annotations

from pathlib import Path
from typing import Any

from nodus.tooling.runner import resume_workflow, run_workflow_code
from nodus.vm.vm import VM


class WorkflowRuntime:
    timeout_ms = 5000

    def __init__(self, project_root: Path, workflow_path: Path) -> None:
        self.project_root = project_root
        self.workflow_path = workflow_path

    def _template(self) -> str:
        return self.workflow_path.read_text(encoding="utf-8")

    def _to_nodus_literal(self, value: Any) -> str:
        if value is None:
            return "nil"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, int) and not isinstance(value, bool):
            return f"{value}i"
        if isinstance(value, float):
            return repr(value)
        if isinstance(value, str):
            escaped = (
                value.replace("\\", "\\\\")
                .replace("\"", "\\\"")
                .replace("\n", "\\n")
                .replace("\r", "\\r")
                .replace("\t", "\\t")
            )
            return f"\"{escaped}\""
        if isinstance(value, list):
            return "[" + ", ".join(self._to_nodus_literal(item) for item in value) + "]"
        if isinstance(value, dict):
            parts = [f"\"{key}\": {self._to_nodus_literal(val)}" for key, val in value.items()]
            return "{" + ", ".join(parts) + "}"
        raise TypeError(f"Unsupported Nodus literal value: {type(value)!r}")

    def render_workflow_code(self, workflow_input: dict[str, Any]) -> str:
        template = self._template()
        workflow_marker = "workflow repo_change_request_v1 {"
        _prefix, suffix = template.split(workflow_marker, 1)
        input_literal = self._to_nodus_literal(workflow_input)
        return f"let workflow_input = {input_literal}\n\n{workflow_marker}{suffix}"

    def start_repo_change_request(self, workflow_input: dict[str, Any]) -> dict[str, Any]:
        code = self.render_workflow_code(workflow_input)
        vm = VM([], {}, code_locs=[], source_path=str(self.workflow_path))
        result, _vm = run_workflow_code(
            vm,
            code,
            filename=str(self.workflow_path),
            workflow_name="repo_change_request_v1",
            project_root=str(self.project_root),
            timeout_ms=self.timeout_ms,
        )
        return result

    def resume_repo_change_request(
        self,
        graph_id: str,
        *,
        decision: str,
        approval_id: str,
    ) -> dict[str, Any]:
        result, _vm = resume_workflow(
            graph_id,
            resume_payload={"decision": decision, "approval_id": approval_id},
            event_type="approval.decision",
            correlation_key=graph_id,
            timeout_ms=self.timeout_ms,
        )
        return result
