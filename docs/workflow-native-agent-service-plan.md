# Workflow-Native Agent Service Plan

## Purpose

Build a small agent service where Nodus is the durable execution layer for long-running, stateful tasks that need:

- retries
- approval gates
- memory
- resumability
- inspectable run history

Current implementation note:

- the implemented V1 contract is narrower than this planning document
- the current source of truth for the shipped `repo_change_request` slice is [docs/repo-change-request-api-contract.md](/C:/dev/codexnodus/docs/repo-change-request-api-contract.md)
- generic non-approval resume and external memory backend integration remain deferred

The first release should prove one thing: Nodus can own durable agent execution better than an ad hoc Python workflow.

## V1 Scope

In scope:

- single agent-service
- one primary workflow family
- durable run state
- retryable tool steps
- approval gate
- memory read/write
- resume after wait
- run inspection API

Out of scope:

- multi-agent delegation
- marketplace/plugin ecosystem
- broad package management
- user-authored arbitrary workflows
- distributed scheduler cluster
- rich UI
- generalized policy engine

## Milestones

### 1. Product Definition

Define the first task type and the exact run lifecycle.

Deliverables:

- one-page product brief
- task input schema
- run state model
- success metrics

Exit criteria:

- everyone can answer what a run is
- everyone can answer when a run pauses, retries, resumes, and ends

### 2. Execution Contract

Define what Nodus is responsible for vs what the host service is responsible for.

Deliverables:

- execution model spec
- workflow authoring constraints
- retry semantics
- checkpoint/resume semantics

Exit criteria:

- "resume" has one precise meaning
- side effects are classified
- replay rules are explicit

### 3. Architecture Baseline

Design the runtime host, persistence, memory, approval, and tool boundaries.

Deliverables:

- architecture doc
- data ownership map
- failure-mode map
- event model

Exit criteria:

- every persistent artifact has an owner
- every external action flows through a defined boundary

### 4. API Design

Define the smallest useful control-plane interface.

Deliverables:

- submit-task API
- get-run API
- list-runs API
- approve/reject API
- resume API
- event/log inspection shape

Exit criteria:

- a client can submit, inspect, approve, and resume without internal knowledge

### 5. Workflow Design

Design one end-to-end workflow family.

Deliverables:

- workflow step graph
- step types and schemas
- approval-trigger rules
- retry policy matrix
- memory usage plan

Exit criteria:

- every step has inputs, outputs, failure policy, and audit expectations

### 6. Operational Readiness Plan

Define what must exist before implementation is considered safe.

Deliverables:

- observability checklist
- security boundary checklist
- test strategy
- rollout plan

Exit criteria:

- failures can be diagnosed
- unsafe actions cannot happen silently

## Text Architecture

```text
[Client / Caller]
    |
    v
[Control Plane API]
    - submit task
    - inspect run
    - approve/reject
    - resume
    |
    v
[Run Store / Metadata Store]
    - task request
    - run status
    - checkpoints
    - approvals
    - tool logs
    |
    +------------------------+
    |                        |
    v                        v
[Execution Host]         [Approval Service]
    - loads Nodus            - stores decisions
    - starts workflow        - emits resume events
    - persists waits         - records approver identity
    - handles retries
    - resumes runs
    |
    +-----------+-----------+-----------+
    |           |           |           |
    v           v           v           v
[Tool Layer] [Memory]   [Event Bus] [Observability]
    - typed      - recall     - state      - traces
    - risk       - write      changes      - metrics
    - timeout    - scoped     - run        - audit logs
    - approval                 events
```

## Responsibility Split

Nodus owns:

- workflow definition
- execution sequencing
- retry behavior inside a run
- wait/checkpoint behavior
- resume continuation
- memory access from workflow code
- tool call orchestration

Host service owns:

- HTTP/API surface
- auth and tenancy
- persistent storage choices
- approval persistence and identity
- worker lifecycle
- monitoring/export
- policy enforcement around sensitive tools
- re-supplying any host-injected globals and effect handlers when resuming a durable run in a fresh process

## V1 Workflow Shape

Use one strict pattern first:

1. intake
2. classify/route
3. recall memory
4. execute tool step(s)
5. request approval if needed
6. wait
7. resume on decision
8. finalize result
9. persist outcome and memory

That is enough to exercise the full stack.

## Proposed Run State Machine

```text
received
planned
executing
waiting_for_approval
waiting_for_external_input
resuming
completed
failed_retryable
failed_terminal
cancelled
```

Rules:

- `executing -> waiting_*` only through explicit workflow wait/checkpoint
- `waiting_* -> resuming` only through persisted external event
- `failed_retryable` must include retry schedule and attempt count
- terminal states are immutable

## Core Data Model

### TaskRequest

- `task_id`
- `tenant_id`
- `task_type`
- `input`
- `priority`
- `submitted_at`

### Run

- `run_id`
- `task_id`
- `workflow_name`
- `status`
- `current_step`
- `attempt_count`
- `created_at`
- `updated_at`

### Checkpoint

- `checkpoint_id`
- `run_id`
- `label`
- `state_blob`
- `resume_contract`
- `created_at`

### ApprovalRequest

- `approval_id`
- `run_id`
- `step_name`
- `risk_level`
- `action_summary`
- `requested_at`
- `decision_status`
- `decided_by`
- `decided_at`
- `decision_note`

### ToolInvocation

- `invocation_id`
- `run_id`
- `step_name`
- `tool_name`
- `input`
- `output`
- `status`
- `latency_ms`
- `side_effect_class`

### MemoryRecord

- `memory_id`
- `scope_type`
- `scope_key`
- `path`
- `content`
- `embedding_ref`
- `created_at`
- `updated_at`

## Tool Contract

Every tool must declare:

- `name`
- `input_schema`
- `output_schema`
- `timeout_ms`
- `retry_class`
- `side_effect_class`
- `approval_policy`
- `idempotency_expectation`

Risk classes:

- `read_only`
- `reversible_write`
- `irreversible_write`
- `external_communication`
- `privileged_system`

Policy rule:

- approval should be attached to tool class, not only workflow logic

## Memory Contract

Keep memory narrow in V1.

Supported scopes:

- `run`
- `agent`
- `subject`
- `tenant`

Supported operations:

- structured lookup
- semantic recall
- write/update
- outcome recording

Constraint:

- important memory reads and writes must be visible in run history

## Approval Contract

An approval request must include:

- plain-language summary
- exact action to be taken
- why approval is required
- deadline/expiry
- consequences of reject

Decision outcomes:

- approve
- reject
- expire

Each outcome must map to an explicit workflow path.

## Retry Model

Retry categories:

- transient dependency error
- remote rate limit
- timeout
- validation error
- policy denial
- fatal logic error

Rules:

- only idempotent or explicitly retry-safe steps auto-retry
- approval waits never auto-retry
- irreversible side effects need stronger replay protection

## API Draft

### `POST /tasks`

- submit a new task
- returns `task_id`, `run_id`, initial status

### `GET /runs/{run_id}`

- returns current run snapshot

### `GET /runs`

- filter by status, workflow, tenant, date

### `GET /runs/{run_id}/events`

- returns ordered execution events

### `POST /runs/{run_id}/approve`

- approve the current approval request

### `POST /runs/{run_id}/reject`

- reject the current approval request

### `POST /runs/{run_id}/resume`

- resume with external payload if the run is waiting

### `GET /approvals/{approval_id}`

- approval detail

## Example Run Snapshot

```json
{
  "run_id": "run_123",
  "workflow": "task_triage",
  "status": "waiting_for_approval",
  "current_step": "send_final_action",
  "attempt_count": 2,
  "checkpoint_label": "pre_send",
  "waiting_on": {
    "type": "approval",
    "approval_id": "appr_456"
  }
}
```

## Observability Requirements

Must-have signals:

- run started/completed/failed
- step started/completed/failed
- tool invoked/completed/failed
- retry scheduled
- approval requested/decided
- checkpoint created/resumed
- memory read/write
- external wait entered/exited

Must-have debugging questions:

- what step is this run in
- why is it waiting
- what was the last side effect
- what can be retried safely
- what payload will resume it

## V1 Test Strategy

1. state transition tests
2. retry policy tests
3. approval wait/resume tests
4. resume after process restart tests
5. tool idempotency tests
6. memory scope tests
7. failure classification tests

Critical scenario tests:

- process dies after checkpoint creation
- approval arrives late
- tool times out then retries
- memory write succeeds but next step fails
- reject path terminates correctly

## Major Design Risks

1. Resume semantics are underspecified.
2. Tool side effects are not modeled strongly enough.
3. Memory becomes hidden mutable state.
4. Approval is treated as an afterthought.
5. Workflow definitions become too flexible too early.

## Recommended First Use Case

Pick one operationally real but bounded task, such as:

- document-based action recommendation
- support escalation workflow
- incident triage and remediation proposal
- change request preparation with approval before execution

Avoid a general autonomous agent as V1. Too broad.

## Definition of Success for V1

A user submits a task, the service starts a Nodus workflow, calls tools, reads memory, pauses for approval, survives interruption, resumes correctly, and produces a complete auditable run record.

If that works reliably, the platform is real.
