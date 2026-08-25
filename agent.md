# Nodus Codex Lab Contract

## Purpose

This repo exists to test whether Codex can work effectively in Nodus under realistic agent-style workflow conditions.

It is not primarily a product repo. It is a proving ground for:

- Nodus workflow authoring
- durable pause/resume behavior
- approval-gated execution
- memory usage and auditability
- host/runtime boundary design
- Codex skill, docs, and ecosystem feedback

This file is the short working contract. The broader planning context lives in [docs/workflow-native-agent-service-plan.md](/C:/dev/codexnodus/docs/workflow-native-agent-service-plan.md).

## Current Slice

The shipped vertical slice is `repo_change_request`.

It proves one narrow path:

1. submit a task
2. run a Nodus workflow
3. inspect and plan a bounded repo change
4. read/write memory
5. pause for approval before mutation
6. resume safely
7. finish with a durable run record, artifacts, and audit trail

The detailed current specs live in:

- [docs/repo-change-request-workflow-spec.md](/C:/dev/codexnodus/docs/repo-change-request-workflow-spec.md)
- [docs/repo-change-request-api-contract.md](/C:/dev/codexnodus/docs/repo-change-request-api-contract.md)

## Contract Notes

- `execution_plan` is required for write-stage execution
- legacy top-level write and validation fields were removed before first adoption
- generic non-approval resume is still deferred
- the current V1 policy is intentionally narrow and enforced through tenant policy objects

## Scope Boundaries

In scope:

- one service
- one workflow family
- durable run state
- tool execution with retry policy
- approval wait/resume
- memory integration
- inspection APIs for runs, approvals, artifacts, tool invocations, and memory
- tenant-scoped policy enforcement for repo roots, branches, validation commands, and memory scopes

Out of scope:

- multi-agent coordination
- general workflow authoring platform
- UI-heavy product work
- plugin marketplace
- distributed cluster scheduling

## Architecture Boundary

Nodus owns:

- workflow logic
- execution sequencing
- checkpoints and waits
- retries inside a run
- resume continuation
- policy assessment
- planning structure
- approval shaping
- result contracts
- memory context shaping
- terminal memory-write intent planning

Host service owns:

- API surface
- auth and tenancy
- persistent storage
- approval persistence and identity
- worker lifecycle
- observability
- tool execution
- artifact persistence
- hard security enforcement
- raw memory fetch/persist primitives at the workflow runtime boundary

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

Important memory reads and writes must be visible in run history.

### Approvals

Every approval request must include:

- action summary
- risk reason
- exact guarded action
- expiry/deadline
- explicit reject path

## Success Criteria

This repo is doing its job if it makes the real Nodus and Codex issues visible:

- language ergonomics problems
- workflow authoring traps
- resume/durability edge cases
- packaging or versioning mismatches
- skill and documentation gaps
- host/workflow boundary mistakes

For the current vertical slice, success means a task can:

- survive process interruption
- pause at approval
- resume correctly
- retry safe steps
- produce a complete audit trail

If that works reliably, the slice is valid and the repo is generating useful feedback into the broader Nodus ecosystem.
