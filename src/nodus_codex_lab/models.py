from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


RunStatus = Literal[
    "received",
    "planned",
    "executing",
    "waiting_for_approval",
    "waiting_for_external_input",
    "resuming",
    "completed",
    "failed_retryable",
    "failed_terminal",
    "cancelled",
]

ApprovalDecision = Literal["approve", "reject", "expire"]
ApprovalStatus = Literal["pending", "approved", "rejected", "expired"]
HostExecutionStatus = Literal["succeeded", "failed_retryable", "failed_terminal"]
RetryClass = Literal["none", "transient", "terminal"]
SideEffectClass = Literal["read_only", "repo_write", "process_exec"]
MemoryScope = Literal["run", "agent", "subject", "tenant"]
RetryScheduleType = Literal["manual", "automatic"]
ResultOutcomeClass = Literal["success", "cancelled", "retryable_failure", "terminal_failure"]


class ExecutionPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_base_commit: str | None = None
    allowed_files: list[str] = Field(default_factory=list)
    proposed_writes: dict[str, str] = Field(default_factory=dict)
    validation_commands: list[str] = Field(default_factory=list)


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_id: str
    repo_path: str
    branch: str
    request_text: str
    requester_id: str
    base_commit: str | None = None
    target_files: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    risk_tolerance: str = "medium"
    approval_mode: str = "required_before_write"
    subject_id: str | None = None
    execution_plan: ExecutionPlan


class SubmitTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    task_type: Literal["repo_change_request"]
    input: TaskInput


class TaskRecord(BaseModel):
    task_id: str
    tenant_id: str
    task_type: str
    input: dict[str, Any]
    created_at: datetime


class WaitingOn(BaseModel):
    type: str
    approval_id: str | None = None
    expires_at: datetime | None = None


class MemoryRecord(BaseModel):
    memory_id: str
    # None on a record written before memory was kept per tenant; nobody is shown it.
    tenant_id: str | None = None
    scope_type: MemoryScope
    scope_key: str
    path: str
    kind: str
    content: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class TenantPolicy(BaseModel):
    tenant_id: str
    workspace_roots: list[str] = Field(default_factory=list)
    allowed_branches: list[str] = Field(default_factory=list)
    allowed_validation_modules: list[str] = Field(default_factory=list)
    allowed_validation_executables: list[str] = Field(default_factory=list)
    readable_memory_scopes: list[MemoryScope] = Field(default_factory=list)
    writable_memory_scopes: list[MemoryScope] = Field(default_factory=list)


class RunResult(BaseModel):
    result_type: str
    outcome_status: RunStatus
    outcome_class: ResultOutcomeClass
    summary: str
    error_code: str | None = None
    error_message: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, Any] = Field(default_factory=dict)


class RetryState(BaseModel):
    retryable: bool
    retry_class: RetryClass
    failed_step: str | None = None
    failed_tool: str | None = None
    attempt_count: int = 1
    max_attempts: int | None = None
    schedule_type: RetryScheduleType | None = None
    next_retry_at: datetime | None = None


class RunRecord(BaseModel):
    run_id: str
    task_id: str
    workflow_name: str
    status: RunStatus
    current_step: str | None = None
    attempt_count: int = 1
    created_at: datetime
    updated_at: datetime
    checkpoint_label: str | None = None
    waiting_on: WaitingOn | None = None
    nodus_graph_id: str | None = None
    nodus_workflow_status: str | None = None
    last_error: str | None = None
    retry_state: RetryState | None = None
    result: RunResult | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ApprovalRequestRecord(BaseModel):
    approval_id: str
    run_id: str
    step_name: str
    status: ApprovalStatus
    risk_level: str
    action_summary: str
    risk_reason: str
    guarded_action: dict[str, Any]
    requested_at: datetime
    expires_at: datetime | None = None
    decision: ApprovalDecision | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_note: str | None = None


class RunEventRecord(BaseModel):
    event_id: str
    run_id: str
    timestamp: datetime
    type: str
    step: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class RunArtifactRecord(BaseModel):
    artifact_id: str
    run_id: str
    kind: str
    ref: str


class ToolInvocationRecord(BaseModel):
    invocation_id: str
    run_id: str
    step_name: str
    tool_name: str
    status: HostExecutionStatus
    retry_class: RetryClass
    side_effect_class: SideEffectClass
    started_at: datetime
    completed_at: datetime
    latency_ms: int
    input: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)


class TaskSubmissionResponse(BaseModel):
    task_id: str
    run_id: str
    workflow_name: str
    status: RunStatus
    created_at: datetime


class ApprovalDecisionRequest(BaseModel):
    approval_id: str
    decided_by: str
    decision_note: str | None = None


class ApprovalDecisionResponse(BaseModel):
    run_id: str
    approval_id: str
    decision: ApprovalDecision
    status: Literal["accepted"]
    resume_started: bool


class RunListResponse(BaseModel):
    items: list[RunRecord]
    next_cursor: str | None = None


class RunEventsResponse(BaseModel):
    items: list[RunEventRecord]


class ApprovalListResponse(BaseModel):
    items: list[ApprovalRequestRecord]


class ArtifactListResponse(BaseModel):
    items: list[RunArtifactRecord]


class ArtifactContentResponse(BaseModel):
    artifact_id: str
    run_id: str
    kind: str
    ref: str
    content_text: str | None = None
    content_json: dict[str, Any] | None = None


class MemoryListResponse(BaseModel):
    items: list[MemoryRecord]


class ToolInvocationListResponse(BaseModel):
    items: list[ToolInvocationRecord]


class RunResultResponse(BaseModel):
    run_id: str
    status: RunStatus
    result: RunResult | None = None


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(BaseModel):
    error: ErrorBody
