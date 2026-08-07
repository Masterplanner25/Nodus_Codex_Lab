# Repo Change Request Workflow Spec

## Purpose

Define the first concrete V1 workflow family for the workflow-native agent service.

This spec chooses a narrow operational use case:

- task type: `repo_change_request`
- goal: inspect a repository task, prepare a bounded code change, require approval before write actions, apply the change, and return a durable run record

This is the right first use case because it forces the platform to prove:

- read-only tool execution before approval
- approval gating before irreversible or externally visible writes
- resume after wait
- durable memory reads and writes with audit visibility
- step-level retries and audit history

## Product Boundary

The workflow handles small, bounded repository work requests such as:

- update a config value
- fix a targeted bug in one area
- add a narrow feature in an existing module
- edit docs tied to a code change

The workflow does not handle:

- open-ended autonomous product work
- multi-repo coordination
- multi-agent planning
- long-running human conversation loops
- arbitrary shell access without policy

## Task Definition

### Task Type

- `repo_change_request`

### Required Inputs

```json
{
  "tenant_id": "tenant_acme",
  "task_type": "repo_change_request",
  "input": {
    "repo_id": "repo_123",
    "repo_path": "C:\\dev\\service-a",
    "branch": "main",
    "request_text": "Add a 30 second timeout to outbound webhook delivery and update tests.",
    "requester_id": "user_42"
  }
}
```

### Optional Inputs

```json
{
  "input": {
    "base_commit": "abc123",
    "target_files": ["src/webhooks.py", "tests/test_webhooks.py"],
    "acceptance_criteria": [
      "Timeout is configurable",
      "Tests cover timeout behavior"
    ],
    "risk_tolerance": "medium",
    "approval_mode": "required_before_write",
    "subject_id": "service-a:webhooks"
  }
}
```

### Input Rules

- `repo_path` must resolve to a registered workspace for the tenant.
- `request_text` is the human task statement and is required.
- `approval_mode` defaults to `required_before_write`.
- `subject_id` defaults to `repo_id` when omitted.

## Workflow Outcome

The workflow produces one of these terminal outcomes:

- `completed`
- `failed_terminal`
- `cancelled`

On success, the run returns:

```json
{
  "result_type": "repo_change_result",
  "summary": "Added outbound webhook timeout support and updated tests.",
  "artifacts": {
    "changed_files": ["src/webhooks.py", "tests/test_webhooks.py"],
    "diff_ref": "artifact://runs/run_123/diff.patch",
    "test_results_ref": "artifact://runs/run_123/test-results.json"
  },
  "approval": {
    "required": true,
    "approval_id": "appr_456",
    "decision": "approve"
  },
  "memory_writes": [
    "subject/service-a:webhooks/outcomes/latest",
    "agent/repo_change_request/playbooks/webhook_timeout"
  ]
}
```

## Workflow Graph

The first workflow family is:

1. `intake`
2. `classify_request`
3. `evaluate_policy`
4. `recall_memory`
5. `inspect_repo`
6. `plan_change`
7. `request_write_approval`
8. `wait_for_approval`
9. `apply_change`
10. `validate_change`
11. `finalize_run`
12. `persist_outcome`

## Step Spec

### 1. `intake`

Purpose:
- validate task envelope
- normalize workflow input

Input:
- task request payload

Output:

```json
{
  "repo_id": "repo_123",
  "repo_path": "C:\\dev\\service-a",
  "branch": "main",
  "request_text": "Add a 30 second timeout to outbound webhook delivery and update tests.",
  "requester_id": "user_42",
  "subject_id": "service-a:webhooks",
  "risk_tolerance": "medium"
}
```

Failure policy:
- validation errors are terminal
- no retries

Audit requirements:
- record normalized input
- record rejected fields if validation fails

### 2. `classify_request`

Purpose:
- classify task intent
- determine workflow policy profile
- determine whether the task is within V1 scope

Input:
- normalized intake output

Output:

```json
{
  "task_class": "bounded_repo_edit",
  "scope_status": "supported",
  "needs_write_approval": true,
  "tool_profile": "repo_edit_standard",
  "estimated_risk": "medium"
}
```

Failure policy:
- unsupported scope is terminal
- no retries for policy denial

Audit requirements:
- record classifier decision and policy profile

### 3. `evaluate_policy`

Purpose:
- compute the workflow-visible policy assessment from tenant policy input and normalized request data
- make branch and validation policy reasoning explicit in workflow state and audit output
- derive approval risk from policy context rather than treating it as a host-only concern

Current implementation:
- the host still enforces hard boundaries such as repo-root containment and request rejection
- the workflow now computes a `policy_assessment` object and persists it into run metadata
- current workflow assessment includes tenant id, branch-allowed view, validation-command count, readable memory scopes, target file count, and a derived risk label

Output:

```json
{
  "tenant_id": "tenant_acme",
  "branch_allowed": true,
  "allowed_branches": ["main"],
  "validation_command_count": 1,
  "allowed_validation_modules": ["py_compile", "pytest", "unittest"],
  "allowed_validation_executables": ["pytest"],
  "target_file_count": 1,
  "readable_memory_scopes": ["run", "subject", "agent"],
  "derived_risk": "medium",
  "enforcement_boundary": "host_enforced_workflow_assessed"
}
```

Failure policy:
- policy computation failure inside the workflow is terminal
- host-side hard-boundary failures still reject the request before workflow execution

Audit requirements:
- record workflow-visible policy assessment in run metadata

### 4. `recall_memory`

Purpose:
- load prior relevant patterns and outcomes before planning
- the current implementation uses a host-backed persisted memory store and passes raw records into the workflow

Current implementation:
- reads `subject/<subject_id>/outcomes/*`
- reads `agent/repo_change_request/playbooks/*`
- the workflow now shapes `memory_context` from raw records and declares the `memory.read` descriptors
- emits `memory.read` events for each recalled scope

Output:

```json
{
  "subject_memories": [
    {
      "memory_id": "mem_1",
      "kind": "outcome",
      "summary": "Previous webhook timeout change required test fixture updates."
    }
  ],
  "agent_memories": [
    {
      "memory_id": "mem_2",
      "kind": "playbook",
      "summary": "Prefer config-backed timeout values over inline constants."
    }
  ]
}
```

Failure policy:
- memory backend failure is currently treated as terminal host failure for the run

Retry policy:
- up to 3 attempts
- exponential backoff

Audit requirements:
- record recalled scope and memory ids through `memory.read` events

### 5. `inspect_repo`

Purpose:
- gather local repository context using read-only tools
- identify candidate files, tests, and constraints

Tool calls:
- `repo.read_tree`
- `repo.read_file`
- `repo.search_text`
- `repo.git_status`

Input:
- intake output
- classification output
- recalled memory

Output:

```json
{
  "candidate_files": ["src/webhooks.py", "tests/test_webhooks.py", "config.py"],
  "repo_constraints": [
    "Webhook timeout currently hardcoded",
    "Tests exist for retry behavior"
  ],
  "working_tree_clean": true,
  "base_commit": "abc123"
}
```

Failure policy:
- transient filesystem or tool host failures are retryable
- dirty worktree is terminal for V1 unless explicitly allowed by policy

Retry policy:
- up to 2 attempts for transient read failures

Audit requirements:
- record tool calls and selected files

### 6. `plan_change`

Purpose:
- generate the bounded execution plan
- identify proposed edits and validations
- prepare approval payload
- make the workflow-authored plan a first-class audit artifact, distinct from the host-enforced execution plan

Input:
- all prior outputs

Output:

```json
{
  "plan_summary": "Make webhook timeout configurable, thread the value through delivery code, and add tests for timeout handling.",
  "proposed_files": ["src/webhooks.py", "tests/test_webhooks.py", "config.py"],
  "validation_plan": [
    "Run focused tests for webhook delivery",
    "Run formatter if files require it"
  ],
  "execution_contract": {
    "base_commit": "abc123",
    "allowed_files": ["src/webhooks.py", "tests/test_webhooks.py", "config.py"],
    "validation_commands": ["python -m pytest tests/test_webhooks.py -q"]
  },
  "policy_assessment": {
    "tenant_id": "tenant_acme",
    "branch_allowed": true
  },
  "write_actions": [
    {
      "tool_name": "repo.apply_patch",
      "side_effect_class": "reversible_write"
    }
  ],
  "external_actions": []
}
```

Failure policy:
- planning/model errors are retryable only if explicitly classified transient
- unsupported or ambiguous plan is terminal in V1

Retry policy:
- 1 automatic retry for transient planner failure

Audit requirements:
- record proposed files
- persist the workflow-authored plan in run metadata
- record exact write action summary used for approval

### 7. `request_write_approval`

Purpose:
- create the approval request before any write tool is used

Approval trigger:
- always required for V1 before any repository mutation

Approval payload:

```json
{
  "approval_type": "repo_write",
  "risk_level": "medium",
  "action_summary": "Apply a bounded code patch to 3 files in repo_123 on branch main.",
  "risk_reason": "Repository files will be modified.",
  "guarded_action": {
    "tool_names": ["repo.inspect", "repo.apply_patch", "repo.run_tests"],
    "base_commit": "abc123",
    "allowed_files": ["src/webhooks.py", "tests/test_webhooks.py", "config.py"]
  },
  "expires_at": "2026-06-28T00:00:00Z",
  "reject_consequence": "Run terminates without changing repository contents."
}
```

Current implementation:
- the workflow now authors `risk_level`, `action_summary`, `risk_reason`, and `guarded_action`
- the host persists that approval payload and still verifies `guarded_action` against the approved execution plan before resume

Failure policy:
- approval persistence failure is retryable
- invalid approval contract is terminal

Retry policy:
- up to 3 attempts for persistence or event publication failure

Audit requirements:
- persist approval record
- link approval id into run state

### 8. `wait_for_approval`

Purpose:
- checkpoint and suspend run until persisted decision event arrives

Behavior:
- create checkpoint label `pre_write_approval`
- set run state to `waiting_for_approval`
- resume only from persisted decision event

Resume inputs:

```json
{
  "approval_id": "appr_456",
  "decision": "approve"
}
```

Decision branches:
- `approve` -> `apply_change`
- `reject` -> terminal cancelled-style business outcome under `cancelled`
- `expire` -> terminal under `failed_terminal` or `cancelled` by policy choice; V1 should use `cancelled`

Failure policy:
- wait itself does not retry

Audit requirements:
- record checkpoint creation
- record decision event used to resume

### 9. `apply_change`

Purpose:
- execute repository write actions after approval

Tool calls:
- `repo.apply_patch`
- optional `repo.write_file`
- optional `repo.format_files`

Input guards:
- current repo head must still match approved `base_commit` unless policy allows rebase/replan
- allowed write set must be a subset of approved `allowed_files`

Output:

```json
{
  "changed_files": ["src/webhooks.py", "tests/test_webhooks.py", "config.py"],
  "new_head": "def456",
  "diff_ref": "artifact://runs/run_123/diff.patch"
}
```

Failure policy:
- patch conflict is terminal and requires new task submission
- transient tool host failure is retryable
- write outside approved file set is terminal policy failure

Retry policy:
- at most 1 retry for retry-safe patch application failures
- no auto-retry after partial unclassified write

Audit requirements:
- record exact files changed
- record artifact ref for diff

### 10. `validate_change`

Purpose:
- verify the approved change after write

Tool calls:
- `repo.run_tests`
- `repo.run_formatter_check`
- optional `repo.run_typecheck`

Output:

```json
{
  "validation_status": "passed",
  "checks": [
    {"name": "pytest tests/test_webhooks.py", "status": "passed", "latency_ms": 1830}
  ],
  "test_results_ref": "artifact://runs/run_123/test-results.json"
}
```

Failure policy:
- transient runner failure is retryable
- deterministic test failure is terminal

Retry policy:
- up to 2 retries for timeout or infra failure
- no retry for assertion failures unless policy explicitly classifies flaky tests

Audit requirements:
- record commands, exit status, and artifact refs

### 11. `finalize_run`

Purpose:
- construct final user-facing result
- classify outcome success or failure
- define the workflow-owned result contract that the host later hydrates with external execution facts

Output:

```json
{
  "result_type": "repo_change_result",
  "summary": "Added configurable webhook timeout and updated focused tests.",
  "status": "completed",
  "outcome_class": "success",
  "error_code": null,
  "result_contract": {
    "result_type": "repo_change_result",
    "success_summary": "Applied approved repository writes and completed validation.",
    "cancelled_summary": "Approval rejected or expired before repository mutation.",
    "retryable_failure_summary": "Repository writes were applied but validation failed.",
    "terminal_failure_summary": "Workflow finished with terminal error."
  }
}
```

Failure policy:
- terminal if result construction fails unexpectedly
- 1 retry allowed for transient serialization failure

Audit requirements:
- record final summary and result payload
- persist workflow-authored result contract in run metadata

### 12. `persist_outcome`

Purpose:
- write durable memory and outcome records after terminal completion
- declare the durable memory-write intents after terminal completion

Current implementation:
- the workflow now declares `memory_writes` intents
- the host persists those intents after terminal status is known and hydrates final content from actual run outcome
- writes `run/<run_id>/outcome/final`
- writes `subject/<subject_id>/outcomes/latest`
- writes `agent/repo_change_request/playbooks/<repo_id>` on successful completion
- emits `memory.written` events for persisted records

Output:

```json
{
  "memory_writes": [
    "run/run_123/outcome/final",
    "subject/service-a:webhooks/outcomes/latest"
  ]
}
```

Failure policy:
- memory backend failure is currently treated as terminal host failure for the run

Retry policy:
- up to 3 attempts

Audit requirements:
- record paths written and write outcome

## Tool Contract for This Workflow

### Required Tool Set

- `repo.read_tree`
- `repo.read_file`
- `repo.search_text`
- `repo.git_status`
- `repo.apply_patch`
- `repo.write_file`
- `repo.format_files`
- `repo.run_tests`
- `repo.run_formatter_check`
- `repo.run_typecheck`
- `approval.request`

### Tool Policy Matrix

| Tool | Side effect class | Retry class | Approval required |
| --- | --- | --- | --- |
| `repo.read_tree` | `read_only` | transient-safe | no |
| `repo.read_file` | `read_only` | transient-safe | no |
| `repo.search_text` | `read_only` | transient-safe | no |
| `repo.git_status` | `read_only` | transient-safe | no |
| `repo.apply_patch` | `reversible_write` | guarded-write | yes |
| `repo.write_file` | `reversible_write` | guarded-write | yes |
| `repo.format_files` | `reversible_write` | guarded-write | yes |
| `repo.run_tests` | `read_only` | transient-safe | yes in V1 because it executes after approved write stage |
| `repo.run_formatter_check` | `read_only` | transient-safe | yes in V1 because it executes after approved write stage |
| `repo.run_typecheck` | `read_only` | transient-safe | yes in V1 because it executes after approved write stage |
| `approval.request` | `external_communication` | retry-safe | no |

Note:
- V1 uses a single approval gate for the whole post-approval write-and-validate phase.
- A later version can separate write approval from post-write command execution approval if needed.

## Memory Plan

Status:

- implemented in the current host/service slice for `run`, `subject`, and `agent` scopes

### Scopes Used

- `run`
- `subject`
- `agent`
- optional `tenant`

### Read Behavior

- `run` memory is for in-run artifacts and is not used for cross-run recall
- `subject` memory carries prior outcomes for the same repo area
- `agent` memory stores reusable execution playbooks and lessons
- `tenant` memory carries policy overlays only

### Write Behavior

Write only:

- final outcome summary
- validated reusable playbook notes
- important failure outcomes worth future recall

Do not write:

- raw model chain-of-thought
- noisy intermediate drafts
- unapproved speculative actions

## Retry Model

### Retryable

- read-only repo tool timeouts
- approval persistence/event publication failures
- test runner infrastructure failures

### Not Retryable

- invalid task input
- unsupported request class
- policy denial
- dirty worktree under default V1 policy
- patch conflict against changed head
- deterministic test failures
- writes outside approved file set

## Resume Contract

Resume for this workflow means:

- the host receives a persisted external approval decision event
- the host loads the latest durable checkpoint for the run
- Nodus resumes from `pre_write_approval`
- only the post-wait path executes
- pre-approval read and planning steps are not replayed as live side effects

Cross-process note:

- with `nodus-lang 4.0.7+`, imported Nodus modules are rebound when a waiting workflow is resumed in a fresh process
- host-injected globals and effect handlers are not reconstructed from workflow source and must be re-registered by the host runtime before resume

The persisted approval record includes:

- `approval_id`
- `decision`

Current implementation note:

- the Nodus resume payload currently contains `approval_id` and `decision`
- approver identity and decision note are durably stored by the host on the approval record and run events

## State Transitions

Expected state path for happy case:

`received -> planned -> executing -> waiting_for_approval -> resuming -> executing -> completed`

Expected state path for rejection:

`received -> planned -> executing -> waiting_for_approval -> resuming -> cancelled`

Expected state path for retryable tool failure:

`executing -> failed_retryable -> executing`

## Success Metrics

V1 is successful for this workflow when:

- a bounded repo task finishes with a complete audit record
- approval blocks every repo write
- a process interruption after checkpoint does not lose the run
- resume does not repeat pre-approval live work
- host-side tool execution, approval history, and memory reads/writes are visible in run history

## Explicit Non-Goals

- branch creation
- pull request creation
- cross-repo changes
- autonomous scope expansion
- background follow-up conversations

Those can be added after the core durable run path is proven.
