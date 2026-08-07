# Agent Service Notes

## Goal

Build a workflow-native agent service where Nodus is the execution layer for durable runs that require:

- retries
- approvals
- memory
- pause/resume
- auditability

This file is the short working contract. The fuller planning document lives at [docs/workflow-native-agent-service-plan.md](/C:/dev/codexnodus/docs/workflow-native-agent-service-plan.md).

## V1 Intent

Prove one narrow vertical slice:

1. submit a task
2. run a Nodus workflow
3. call tools
4. read/write memory
5. pause for approval
6. resume safely
7. finish with a durable run record

Request contract note:

- `execution_plan` is required for write-stage execution
- legacy top-level write and validation fields were removed before first adoption
- current V1 policy is intentionally narrow, but now enforced through tenant policy objects rather than hard-coded global checks

## Chosen First Use Case

The first concrete workflow family is `repo_change_request`.

Why this one:

- it is operationally real
- it stays narrow
- it requires read-only discovery before writes
- it forces an approval gate before repository mutation
- it exercises resume, retries, memory, and auditability in one flow

Concrete specs live in:

- [docs/repo-change-request-workflow-spec.md](/C:/dev/codexnodus/docs/repo-change-request-workflow-spec.md)
- [docs/repo-change-request-api-contract.md](/C:/dev/codexnodus/docs/repo-change-request-api-contract.md)

## Scope Boundaries

In scope:

- one service
- one workflow family
- durable run state
- tool execution with retry policy
- approval wait/resume
- memory integration
- inspection APIs, including approval and memory inspection
- tenant-scoped API enforcement with tenant policy objects for repo roots, branches, validation commands, and memory scopes

Out of scope:

- multi-agent coordination
- general workflow authoring platform
- UI-heavy product work
- plugin marketplace
- distributed cluster scheduling

## Architecture Rules

Nodus owns:

- workflow logic
- execution sequencing
- checkpoints and waits
- retries inside a run
- resume continuation
- tool orchestration
- memory access from workflow code
- memory context shaping and terminal memory-write intent planning

Host service owns:

- API surface
- auth and tenancy
- persistent storage
- approval persistence
- worker lifecycle
- observability
- risk policy enforcement
- raw memory fetch/persist primitives for the workflow runtime boundary

## Required Run States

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

Rules:

- waits only happen through explicit workflow constructs
- resumes only happen from persisted external events
- terminal states are immutable

## Non-Negotiable Contracts

### Tools

Every tool must define:

- input schema
- output schema
- timeout
- retry class
- side-effect class
- approval requirement
- idempotency expectation

### Memory

Status:

- implemented with persisted host-backed storage in the current vertical slice

Allowed scopes:

- `run`
- `agent`
- `subject`
- `tenant`

Important memory reads/writes must be visible in run history.

### Approvals

Every approval request must include:

- action summary
- risk reason
- exact guarded action
- expiry/deadline
- explicit reject path

## First Workflow Shape

1. intake
2. classify or route
3. recall memory
4. execute tool steps
5. request approval if required
6. wait
7. resume
8. finalize
9. persist outcome and memory

## Success Criteria

V1 is successful when a task can:

- survive process interruption
- pause at approval
- resume correctly
- retry safe steps
- produce a complete audit trail

If that works, the service has a valid core.
