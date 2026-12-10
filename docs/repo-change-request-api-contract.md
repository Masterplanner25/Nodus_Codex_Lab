# Repo Change Request API Contract

## Purpose

Define the smallest control-plane API for the first concrete workflow family:

- workflow: `repo_change_request`
- approval mode: required before repository writes

This API is intentionally narrow. It is designed to support:

- task submission
- run inspection
- approval decisions
- durable approval-driven resume driven by persisted events

V1 implementation notes:

- `execution_plan` is the canonical write contract
- legacy `proposed_writes` and `validation_commands` are rejected
- approval decisions are resumed inline by the service before the HTTP response returns
- generic non-approval `/resume` is deferred and is not part of the implemented V1 surface
- branch, repo-root, validation-command, and memory-scope enforcement come from installed tenant policy objects
- execution-plan file paths must be repository-relative and must not target disallowed path classes such as `.git` or virtualenv directories
- the default tenant policy keeps validation commands narrowed to Python/pytest forms rather than arbitrary local process execution

## Design Rules

- clients interact with runs through stable API resources, not internal workflow details
- approval decisions are durable business events
- resume is host-driven and should rarely be called directly by end users
- all responses must expose enough data to explain what the run is doing now
- every API request must include `X-Tenant-Id`

## Resource Model

Primary resources:

- `Task`
- `Run`
- `ApprovalRequest`
- `MemoryRecord`
- `RunEvent`
- `RunArtifact`

## `POST /tasks`

Submit a new repository change request.

### Request

```json
{
  "tenant_id": "tenant_acme",
  "task_type": "repo_change_request",
  "input": {
    "repo_id": "repo_123",
    "repo_path": "C:\\dev\\service-a",
    "branch": "main",
    "request_text": "Add a 30 second timeout to outbound webhook delivery and update tests.",
    "requester_id": "user_42",
    "base_commit": "abc123",
    "target_files": ["src/webhooks.py", "tests/test_webhooks.py"],
    "acceptance_criteria": [
      "Timeout is configurable",
      "Tests cover timeout behavior"
    ],
    "risk_tolerance": "medium",
    "approval_mode": "required_before_write",
    "subject_id": "service-a:webhooks",
    "execution_plan": {
      "expected_base_commit": "abc123",
      "allowed_files": ["src/webhooks.py", "tests/test_webhooks.py"],
      "proposed_writes": {
        "src/webhooks.py": "...replacement file content...",
        "tests/test_webhooks.py": "...replacement test content..."
      },
      "validation_commands": [
        "python -m pytest tests/test_webhooks.py -q"
      ]
    }
  }
}
```

### Response

```json
{
  "task_id": "task_123",
  "run_id": "run_123",
  "workflow_name": "repo_change_request_v1",
  "status": "received",
  "created_at": "2026-06-21T17:58:00Z"
}
```

### Validation Rules

- `task_type` must equal `repo_change_request`
- `repo_id`, `repo_path`, `branch`, `request_text`, and `requester_id` are required
- `input.execution_plan` is the canonical V1 execution contract
- legacy `proposed_writes` and `validation_commands` are rejected
- unknown top-level fields are rejected
- `X-Tenant-Id` must match body `tenant_id`
- the caller tenant must have an installed tenant policy
- `repo_path` must resolve under one of the tenant policy workspace roots
- `branch` must satisfy the tenant policy branch allow-list
- `target_files`, `execution_plan.allowed_files`, and `execution_plan.proposed_writes` keys must match exactly after policy normalization
- validation commands must satisfy the tenant policy allow-list

### Error Cases

- `400` invalid payload
- `401` missing tenant header
- `403` tenant mismatch, missing tenant policy, or repo path outside the allowed tenant workspace roots or inside a protected directory such as `.git`
- idempotency-key support is deferred

## Current V1 Policy

The shipped default policy object for `tenant_acme` is:

### Branches

- allowed branches: `main`

### File Paths

- file paths must be repository-relative
- file paths cannot contain `.` or `..` traversal segments
- file paths cannot target disallowed path classes such as `.git`, `.nodus`, `.venv`, `venv`, or `__pycache__`
- `target_files` must exactly match `execution_plan.allowed_files`
- `execution_plan.allowed_files` must exactly match `execution_plan.proposed_writes` keys

### Validation Commands

Allowed forms:

- `pytest ...`
- `python -m py_compile ...`
- `python -m pytest ...`
- `python -m unittest ...`

Also allowed:

- the current interpreter path in place of `python`

Disallowed:

- arbitrary executables
- shell control operators such as `&&`, `||`, `|`, `;`, `>`, and `<`

## `GET /runs/{run_id}`

Return the current durable run snapshot.

Request requirements:

- `X-Tenant-Id` must match the run's tenant

### Response

```json
{
  "run_id": "run_123",
  "task_id": "task_123",
  "workflow_name": "repo_change_request_v1",
  "status": "waiting_for_approval",
  "current_step": "wait_for_approval",
  "attempt_count": 1,
  "created_at": "2026-06-21T17:58:00Z",
  "updated_at": "2026-06-21T18:01:12Z",
  "checkpoint_label": "pre_write_approval",
  "waiting_on": {
    "type": "approval",
    "approval_id": "appr_456",
    "expires_at": "2026-06-28T00:00:00Z"
  },
  "retry_state": null,
  "result": null
}
```

### Required Semantics

- `status` must be one of the agreed run states
- `current_step` must reflect the durable workflow position, not an inferred estimate
- `waiting_on` must be present only for waiting states
- `retry_state` must be present for retryable failure states and absent otherwise

## `GET /runs`

List runs with basic filtering.

Request requirements:

- `X-Tenant-Id` is required
- results are always scoped to the caller tenant
- if query `tenant_id` is supplied, it must match `X-Tenant-Id`

### Query Params

- `tenant_id`
- `status`
- `workflow_name`
- `repo_id`
- `requester_id`

Deferred from implemented V1:

- `created_after`
- `created_before`
- `limit`
- `cursor`

### Response

```json
{
  "items": [
    {
      "run_id": "run_123",
      "task_id": "task_123",
      "workflow_name": "repo_change_request_v1",
      "status": "completed",
      "current_step": "persist_outcome",
      "created_at": "2026-06-21T17:58:00Z",
      "updated_at": "2026-06-21T18:08:20Z"
    }
  ],
  "next_cursor": null
}
```

## `GET /runs/{run_id}/events`

Return ordered audit events for the run.

Request requirements:

- `X-Tenant-Id` must match the run's tenant

### Response

```json
{
  "items": [
    {
      "event_id": "evt_1",
      "timestamp": "2026-06-21T17:58:00Z",
      "type": "run.received",
      "step": null,
      "data": {
        "event_category": "run",
        "event_action": "received",
        "run_id": "run_123",
        "task_type": "repo_change_request"
      }
    },
    {
      "event_id": "evt_2",
      "timestamp": "2026-06-21T17:59:02Z",
      "type": "tool.completed",
      "step": "inspect_repo",
      "data": {
        "event_category": "tool",
        "event_action": "completed",
        "run_id": "run_123",
        "step_name": "inspect_repo",
        "tool_name": "repo.inspect",
        "base_commit": "abc123"
      }
    },
    {
      "event_id": "evt_3",
      "timestamp": "2026-06-21T18:01:12Z",
      "type": "approval.requested",
      "step": "request_write_approval",
      "data": {
        "event_category": "approval",
        "event_action": "requested",
        "run_id": "run_123",
        "step_name": "request_write_approval",
        "approval_id": "appr_456"
      }
    }
  ]
}
```

### Event Requirements

Must include events for:

- run lifecycle transitions
- step started/completed/failed
- tool invoked/completed/failed
- retry scheduled
- checkpoint created/resumed
- approval requested/approved/rejected/expired

No memory-event types are deferred in the current V1 slice.

Every event payload now includes a normalized envelope:

- `data.event_category`
- `data.event_action`
- `data.run_id`
- `data.step_name` when the event is step-scoped

### Retry Exposure

When a run reaches `failed_retryable`, the API exposes:

- `run.retry_state.retryable`
- `run.retry_state.retry_class`
- `run.retry_state.failed_step`
- `run.retry_state.failed_tool`
- `run.retry_state.attempt_count`
- `run.retry_state.schedule_type`
- `run.retry_state.next_retry_at`

Current implementation note:

- the current slice exposes retryability and scheduling metadata but does not run an automatic retry worker
- `schedule_type` is currently `manual`
- `next_retry_at` is currently `null`

## `GET /approvals`

List approval requests with tenant-scoped filtering.

Request requirements:

- `X-Tenant-Id` is required
- results are always scoped to the caller tenant

### Query Params

- `status`
- `repo_id`
- `run_id`

Deferred from implemented V1:

- `requested_after`
- `requested_before`
- `limit`
- `cursor`

### Response

```json
{
  "items": [
    {
      "approval_id": "appr_456",
      "run_id": "run_123",
      "step_name": "request_write_approval",
      "status": "pending",
      "risk_level": "medium",
      "action_summary": "Apply a bounded code patch to 3 files in repo_123 on branch main.",
      "risk_reason": "Repository files will be modified.",
      "guarded_action": {
        "tool_names": ["repo.inspect", "repo.apply_patch", "repo.run_tests"],
        "base_commit": "abc123",
        "allowed_files": ["src/webhooks.py", "tests/test_webhooks.py", "config.py"]
      },
      "requested_at": "2026-06-21T18:01:12Z",
      "expires_at": "2026-06-28T00:00:00Z",
      "decision": null
    }
  ]
}
```

## `GET /approvals/{approval_id}`

Return approval details.

Request requirements:

- `X-Tenant-Id` must match the tenant of the run linked to the approval

### Response

```json
{
  "approval_id": "appr_456",
  "run_id": "run_123",
  "step_name": "request_write_approval",
  "status": "pending",
  "risk_level": "medium",
  "action_summary": "Apply a bounded code patch to 3 files in repo_123 on branch main.",
  "risk_reason": "Repository files will be modified.",
  "guarded_action": {
    "tool_names": ["repo.inspect", "repo.apply_patch", "repo.run_tests"],
    "base_commit": "abc123",
    "allowed_files": ["src/webhooks.py", "tests/test_webhooks.py", "config.py"]
  },
  "requested_at": "2026-06-21T18:01:12Z",
  "expires_at": "2026-06-28T00:00:00Z",
  "decision": null
}
```

## `POST /runs/{run_id}/approve`

Approve the active approval request for the run.

### Request

```json
{
  "approval_id": "appr_456",
  "decided_by": "manager_7",
  "decision_note": "Proceed"
}
```

### Response

```json
{
  "run_id": "run_123",
  "approval_id": "appr_456",
  "decision": "approve",
  "status": "accepted",
  "resume_started": true
}
```

### Semantics

- this endpoint persists the approval decision
- this endpoint resumes workflow execution inline before the response returns
- the response confirms that decision persistence and resume start were accepted; callers should inspect the run for resulting terminal state
- `X-Tenant-Id` must match the run's tenant

### Error Cases

- `404` run or approval not found
- `409` run is not waiting on that approval
- `409` approval already decided

## `POST /runs/{run_id}/reject`

Reject the active approval request for the run.

### Request

```json
{
  "approval_id": "appr_456",
  "decided_by": "manager_7",
  "decision_note": "Do not modify this branch."
}
```

### Response

```json
{
  "run_id": "run_123",
  "approval_id": "appr_456",
  "decision": "reject",
  "status": "accepted",
  "resume_started": true
}
```

### Semantics

- rejection resumes the workflow onto its explicit reject path
- the expected terminal run state for V1 is `cancelled`
- `X-Tenant-Id` must match the run's tenant

## `GET /runs/{run_id}/tool-invocations`

Return persisted host-side tool execution history for the run.

Request requirements:

- `X-Tenant-Id` must match the run's tenant

```json
{
  "items": [
    {
      "invocation_id": "tool_1",
      "run_id": "run_123",
      "step_name": "inspect_repo",
      "tool_name": "repo.inspect",
      "status": "succeeded",
      "retry_class": "none",
      "side_effect_class": "read_only",
      "latency_ms": 12
    }
  ]
}
```

### Semantics

- this endpoint exposes host-side inspection, apply, and validation calls
- it does not expose internal Nodus VM operations as separate tool invocations

## `GET /runs/{run_id}/memory`

Return memory records relevant to the run.

Request requirements:

- `X-Tenant-Id` must match the run's tenant

### Query Params

- `scope_type`

Supported values:

- `run`
- `subject`
- `agent`
- `tenant`

When omitted, the endpoint returns the run-related `run`, `subject`, and `agent` memories together.

### Response

```json
{
  "items": [
    {
      "memory_id": "mem_123",
      "scope_type": "subject",
      "scope_key": "service-a:webhooks",
      "path": "outcomes/latest",
      "kind": "outcome",
      "content": {
        "run_id": "run_123",
        "status": "completed",
        "summary": "Applied approved repository writes and completed validation."
      }
    }
  ]
}
```

### Semantics

- this endpoint exposes persisted memory records already associated with the run's related scopes
- in the current slice that means `run/<run_id>/*`, `subject/<subject_id>/*`, and `agent/repo_change_request/*`
- the Nodus workflow now shapes memory context and declares terminal memory-write intents; the host only supplies raw records and persists approved writes
- readable scopes are enforced by the installed tenant policy object
- `tenant` filtering is reserved for future tenant memory once that scope is populated

## `GET /runs/{run_id}/artifacts`

List durable artifacts produced by the run.

Request requirements:

- `X-Tenant-Id` must match the run's tenant

### Response

```json
{
  "items": [
    {
      "artifact_id": "art_1",
      "kind": "diff_patch",
      "ref": "artifact://runs/run_123/diff.patch"
    },
    {
      "artifact_id": "art_2",
      "kind": "test_results",
      "ref": "artifact://runs/run_123/test-results.json"
    }
  ]
}
```

## `GET /runs/{run_id}/artifacts/{artifact_id}`

Return inline content for a durable artifact produced by the run.

Request requirements:

- `X-Tenant-Id` must match the run's tenant

Supported artifact kinds:

- `diff_patch`
- `test_results`

### Response

```json
{
  "artifact_id": "art_1",
  "run_id": "run_123",
  "kind": "diff_patch",
  "ref": "artifact://runs/run_123/diff.patch",
  "content_text": "--- a/src/webhooks.py\n+++ b/src/webhooks.py\n...",
  "content_json": null
}
```

For JSON artifacts:

```json
{
  "artifact_id": "art_2",
  "run_id": "run_123",
  "kind": "test_results",
  "ref": "artifact://runs/run_123/test-results.json",
  "content_text": null,
  "content_json": {
    "status": "passed",
    "checks": []
  }
}
```

### Semantics

- artifact content is resolved from the run-owned artifact ref
- only known artifact kinds are exposed inline in the current slice

## `GET /runs/{run_id}/result`

Return final result payload when present.

Request requirements:

- `X-Tenant-Id` must match the run's tenant

### Response

```json
{
  "run_id": "run_123",
  "status": "completed",
  "result": {
    "result_type": "repo_change_result",
    "outcome_status": "completed",
    "outcome_class": "success",
    "summary": "Added configurable webhook timeout and updated focused tests.",
    "error_code": null,
    "error_message": null,
    "details": {
      "workflow_name": "repo_change_request_v1",
      "current_step": "finalize_run",
      "attempt_count": 1
    },
    "artifacts": {
      "changed_files": ["src/webhooks.py", "tests/test_webhooks.py", "config.py"],
      "diff_ref": "artifact://runs/run_123/diff.patch",
      "test_results_ref": "artifact://runs/run_123/test-results.json"
    }
  }
}
```

### Result Semantics

- `result.outcome_status` mirrors the terminal run status represented by the result
- `result.outcome_class` normalizes terminal outcomes to one of `success`, `cancelled`, `retryable_failure`, or `terminal_failure`
- `result.error_code` and `result.error_message` are populated for non-success outcomes
- `result.details` carries normalized execution context instead of forcing callers to inspect arbitrary run metadata

## State Model

Allowed statuses:

- `received`
- `planned`
- `executing`
- `waiting_for_approval`
- `waiting_for_external_input`
- `resuming`
- `completed`
- `failed_retryable`
- `failed_terminal`
- `cancelled`

### Workflow-Specific Expectations

- `waiting_for_approval` means checkpoint `pre_write_approval` already exists
- `resuming` means a persisted approval decision or external event is being applied
- `completed`, `failed_terminal`, and `cancelled` are immutable terminal states

## Idempotency and Concurrency

### Submission

- idempotency keys are deferred and not implemented in V1

### Approval Decisions

- decision endpoints must be idempotent for the same decision payload
- conflicting second decisions must return `409`

### Resume Protection

- approval resume is executed inline in the current service process
- broader queued resume coordination is deferred until non-approval waits exist

## Authorization Shape

Minimum authorization checks:

- every request requires `X-Tenant-Id`
- submit requires header/body tenant match
- submit requires an installed tenant policy object
- submit rejects repo paths outside the tenant policy workspace roots
- run, approval, event, artifact, tool-invocation, result, and memory inspection are tenant-scoped
- memory inspection also enforces tenant policy scope permissions

## Error Envelope

All non-2xx responses should use:

```json
{
  "error": {
    "code": "approval_conflict",
    "message": "Run is not waiting on the provided approval request.",
    "details": {
      "run_id": "run_123",
      "approval_id": "appr_999"
    }
  }
}
```

## Minimal Event Types

- `run.received`
- `run.planned`
- `run.state_changed`
- `step.started`
- `step.completed`
- `step.failed`
- `tool.started`
- `tool.completed`
- `tool.failed`
- `retry.scheduled`
- `checkpoint.created`
- `checkpoint.resumed`
- `approval.requested`
- `approval.approved`
- `approval.rejected`
- `approval.expired`
- `run.completed`
- `run.failed_terminal`
- `run.cancelled`

## Deferred API Surface

Do not add in V1:

- generic workflow authoring APIs
- batch submission
- generic non-approval `POST /runs/{run_id}/resume`
- branching or replay APIs
- PR creation APIs
- arbitrary shell execution endpoints

The first API should remain tightly coupled to the first workflow family.
