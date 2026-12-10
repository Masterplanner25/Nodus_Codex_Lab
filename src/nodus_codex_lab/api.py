from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .models import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalListResponse,
    ApprovalRequestRecord,
    ArtifactContentResponse,
    ArtifactListResponse,
    ErrorBody,
    ErrorEnvelope,
    MemoryListResponse,
    RunEventsResponse,
    RunListResponse,
    RunRecord,
    RunResultResponse,
    SubmitTaskRequest,
    TaskSubmissionResponse,
    ToolInvocationListResponse,
)
from .service import AgentService, AgentServiceError


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


service = AgentService(_project_root())
app = FastAPI(title="Nodus Codex Lab", version="0.1.0")
# There is no login, so this is for loopback only. A web page can reach loopback too, by
# pointing its own name at 127.0.0.1; its requests then carry that name as the host.
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=os.environ.get("NODUS_CODEX_LAB_HOSTS", "127.0.0.1,localhost").split(","),
)


def _http_error(err: AgentServiceError, status_code: int) -> HTTPException:
    envelope = ErrorEnvelope(error=ErrorBody(code=err.code, message=err.message, details=err.details))
    return HTTPException(status_code=status_code, detail=envelope.model_dump(mode="json"))


def _tenant_header(x_tenant_id: str | None) -> str:
    if x_tenant_id is None or not x_tenant_id.strip():
        raise _http_error(
            AgentServiceError("missing_tenant_header", "X-Tenant-Id header is required."),
            401,
        )
    return x_tenant_id


def _assert_tenant_match(expected_tenant_id: str, actual_tenant_id: str, *, resource_type: str, resource_id: str) -> None:
    if expected_tenant_id != actual_tenant_id:
        raise _http_error(
            AgentServiceError(
                "tenant_access_denied",
                "Tenant is not authorized to access this resource.",
                {
                    "tenant_id": actual_tenant_id,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                },
            ),
            403,
        )


@app.post("/tasks", response_model=TaskSubmissionResponse)
def post_tasks(payload: SubmitTaskRequest, x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id")) -> TaskSubmissionResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        _assert_tenant_match(payload.tenant_id, tenant_id, resource_type="task_submission", resource_id=payload.task_type)
        return service.submit_task(payload)
    except AgentServiceError as err:
        status_code = 403 if err.code in {"tenant_access_denied", "tenant_repo_access_denied", "tenant_policy_not_found"} else 400
        raise _http_error(err, status_code) from err


@app.get("/runs/{run_id}", response_model=RunRecord)
def get_run(run_id: str, x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id")) -> RunRecord:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return run
    except AgentServiceError as err:
        raise _http_error(err, 404) from err


@app.get("/runs", response_model=RunListResponse)
def list_runs(
    status: str | None = Query(default=None),
    tenant_id: str | None = Query(default=None),
    workflow_name: str | None = Query(default=None),
    repo_id: str | None = Query(default=None),
    requester_id: str | None = Query(default=None),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> RunListResponse:
    caller_tenant_id = _tenant_header(x_tenant_id)
    if tenant_id is not None and tenant_id != caller_tenant_id:
        _assert_tenant_match(tenant_id, caller_tenant_id, resource_type="run_list", resource_id="runs")
    return service.list_runs(
        status=status,
        tenant_id=caller_tenant_id,
        workflow_name=workflow_name,
        repo_id=repo_id,
        requester_id=requester_id,
    )


@app.get("/runs/{run_id}/events", response_model=RunEventsResponse)
def list_run_events(run_id: str, x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id")) -> RunEventsResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return RunEventsResponse(items=service.list_events(run_id))
    except AgentServiceError as err:
        raise _http_error(err, 404) from err


@app.get("/runs/{run_id}/tool-invocations", response_model=ToolInvocationListResponse)
def list_run_tool_invocations(run_id: str, x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id")) -> ToolInvocationListResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return service.list_tool_invocations(run_id)
    except AgentServiceError as err:
        raise _http_error(err, 404) from err


@app.get("/runs/{run_id}/memory", response_model=MemoryListResponse)
def list_run_memory(
    run_id: str,
    scope_type: str | None = Query(default=None),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> MemoryListResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return service.list_run_memory(run_id, scope_type=scope_type)
    except AgentServiceError as err:
        status_code = 403 if err.code == "memory_scope_access_denied" else 404
        raise _http_error(err, status_code) from err


@app.get("/runs/{run_id}/artifacts", response_model=ArtifactListResponse)
def list_run_artifacts(run_id: str, x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id")) -> ArtifactListResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return service.list_artifacts(run_id)
    except AgentServiceError as err:
        raise _http_error(err, 404) from err


@app.get("/runs/{run_id}/artifacts/{artifact_id}", response_model=ArtifactContentResponse)
def get_run_artifact_content(
    run_id: str,
    artifact_id: str,
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> ArtifactContentResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return service.get_artifact_content(run_id, artifact_id)
    except AgentServiceError as err:
        raise _http_error(err, 404) from err


@app.get("/runs/{run_id}/result", response_model=RunResultResponse)
def get_run_result(run_id: str, x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id")) -> RunResultResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return service.get_result(run_id)
    except AgentServiceError as err:
        raise _http_error(err, 404) from err


@app.get("/approvals/{approval_id}", response_model=ApprovalRequestRecord)
def get_approval(approval_id: str, x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id")) -> ApprovalRequestRecord:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        approval = service.get_approval(approval_id)
        run = service.get_run(approval.run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="approval", resource_id=approval_id)
        return approval
    except AgentServiceError as err:
        raise _http_error(err, 404) from err


@app.get("/approvals", response_model=ApprovalListResponse)
def list_approvals(
    status: str | None = Query(default=None),
    repo_id: str | None = Query(default=None),
    run_id: str | None = Query(default=None),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> ApprovalListResponse:
    tenant_id = _tenant_header(x_tenant_id)
    return service.list_approvals_for_tenant(
        tenant_id,
        status=status,
        repo_id=repo_id,
        run_id=run_id,
    )


@app.post("/runs/{run_id}/approve", response_model=ApprovalDecisionResponse)
def approve_run(
    run_id: str,
    payload: ApprovalDecisionRequest,
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> ApprovalDecisionResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return service.decide_approval(run_id, payload, decision="approve")
    except AgentServiceError as err:
        raise _http_error(err, 409) from err


@app.post("/runs/{run_id}/reject", response_model=ApprovalDecisionResponse)
def reject_run(
    run_id: str,
    payload: ApprovalDecisionRequest,
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> ApprovalDecisionResponse:
    try:
        tenant_id = _tenant_header(x_tenant_id)
        run = service.get_run(run_id)
        _assert_tenant_match(str(run.metadata.get("tenant_id")), tenant_id, resource_type="run", resource_id=run_id)
        return service.decide_approval(run_id, payload, decision="reject")
    except AgentServiceError as err:
        raise _http_error(err, 409) from err
