# Security Policy

## Supported versions

Only the current `master`. This is an evaluation project with no releases.

## What it protects, and how

- **Files change only after an approval**, inside the tenant's workspace, on the branch asked
  for, and never in `.git`, a virtual environment or any directory starting with a dot.
- **A validation command** is a program the tenant's policy names, or one of the Python modules
  it lists. It runs without a shell, for ten minutes at most.
- **One tenant does not see another's runs, approvals or memory.**

## Before reporting: what is by design

- **There is no login.** `X-Tenant-Id` and `decided_by` are whatever the caller says they are,
  so tenants are kept apart by agreement and not by proof. The service answers only to loopback
  names; `NODUS_CODEX_LAB_HOSTS` adds others, and needs authentication in front.
- **An approved change runs its own code.** Validating one with `pytest` runs the tests it
  wrote, with your permissions and no sandbox. Read the proposed files before approving: they
  are in the run's `metadata.execution_plan`.

A way to write without an approval, outside the workspace or into a protected directory, or to
run a program the policy does not name, is a vulnerability: please report it.

## Reporting a vulnerability

Please **do not** open a public GitHub issue. Use
[private vulnerability reporting](https://github.com/Masterplanner25/Nodus_Codex_Lab/security/advisories/new).

Include a description, steps to reproduce, and the potential impact. A vulnerability in
[Nodus](https://github.com/Masterplanner25/Nodus) itself belongs to that repository.
