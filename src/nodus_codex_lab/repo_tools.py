from __future__ import annotations

import difflib
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time
from typing import Any


#: How long one validation command may run.
VALIDATION_TIMEOUT_SECONDS = 600

#: Directories no change may write into, besides any that starts with a dot.
PROTECTED_DIRECTORIES = frozenset({"venv", "__pycache__"})


class RepoToolError(Exception):
    pass


def is_protected(part: str) -> bool:
    """Whether a path component is off limits: git's or the runtime's own files.

    Compared as Windows would: it ignores case and trailing dots and spaces.
    """
    return part.startswith(".") or part.casefold().rstrip(". ") in PROTECTED_DIRECTORIES


def split_command(command: str) -> list[str]:
    """Split a validation command into argv, tolerating spaces in the interpreter path.

    `shlex.split(..., posix=False)` breaks an unquoted Windows interpreter
    path on its spaces, so `C:\\Program Files\\Python\\python.exe -m pytest`
    yields `argv[0] == "C:\\Program"`. So recognise the running interpreter's own
    path as a prefix (quoted or bare) first, and otherwise strip the quotes shlex
    leaves on a quoted argv[0].

    The policy check and the code that runs the command both use this, so what is
    checked is what runs.
    """
    stripped = command.strip()
    exe = sys.executable
    for candidate in (f'"{exe}"', exe):
        rest = stripped[len(candidate):]
        if stripped.lower().startswith(candidate.lower()) and (not rest or rest[0].isspace()):
            return [exe, *shlex.split(rest, posix=False)]
    argv = shlex.split(stripped, posix=False)
    if argv:
        argv[0] = argv[0].strip('"')
    return argv


def _safe_repo_root(repo_path: str) -> Path:
    root = Path(repo_path).resolve()
    if not root.exists():
        raise RepoToolError(f"Repository path does not exist: {repo_path}")
    if not root.is_dir():
        raise RepoToolError(f"Repository path is not a directory: {repo_path}")
    return root


def _safe_target_path(repo_root: Path, relative_path: str) -> Path:
    target = (repo_root / relative_path).resolve()
    if target == repo_root or not target.is_relative_to(repo_root):
        raise RepoToolError(f"Target path escapes repository root: {relative_path}")
    # On the resolved path: a link, or a Windows short name such as GIT~1, can
    # spell a protected directory another way.
    if any(is_protected(part) for part in target.relative_to(repo_root).parts):
        raise RepoToolError(f"Target path is protected: {relative_path}")
    return target


def _git(repo_root: Path, *args: str) -> str | None:
    """What a git command prints, or None if it fails."""
    try:
        proc = subprocess.run(
            ["git", *args], cwd=repo_root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
        )
    except OSError:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def inspect_repo(repo_path: str, target_files: list[str], proposed_writes: dict[str, str]) -> dict[str, Any]:
    repo_root = _safe_repo_root(repo_path)
    candidate_files = target_files or sorted(proposed_writes.keys())
    files: list[dict[str, Any]] = []
    for relative_path in candidate_files:
        target = _safe_target_path(repo_root, relative_path)
        files.append(
            {
                "path": relative_path,
                "exists": target.exists(),
                "size_bytes": target.stat().st_size if target.exists() else 0,
            }
        )

    git_head = None
    git_branch = None
    working_tree_clean = True
    git_available = _git(repo_root, "rev-parse", "--git-dir") is not None
    if git_available:
        git_head = _git(repo_root, "rev-parse", "--verify", "--quiet", "HEAD")
        git_branch = _git(repo_root, "symbolic-ref", "--quiet", "--short", "HEAD")
        working_tree_clean = _git(repo_root, "status", "--porcelain") == ""
    elif any((folder / ".git").exists() for folder in (repo_root, *repo_root.parents)):
        # Not knowing the branch must not read as there being none to check.
        raise RepoToolError(f"git could not read the repository: {repo_path}")

    return {
        "candidate_files": candidate_files,
        "file_details": files,
        "git_available": git_available,
        "working_tree_clean": working_tree_clean,
        "base_commit": git_head,
        "branch": git_branch,
    }


def apply_writes(repo_path: str, writes: dict[str, str]) -> dict[str, Any]:
    repo_root = _safe_repo_root(repo_path)
    if not writes:
        raise RepoToolError("No proposed writes were provided.")

    # Read everything first, so that a file that cannot be read stops the change
    # before any of it is made.
    targets: dict[str, tuple[Path, bytes | None]] = {}
    for relative_path in writes:
        target = _safe_target_path(repo_root, relative_path)
        try:
            targets[relative_path] = (target, target.read_bytes() if target.exists() else None)
        except OSError as err:
            raise RepoToolError(f"Could not read {relative_path}: {err}") from err

    diffs: list[str] = []
    for relative_path, new_content in writes.items():
        old_content = (targets[relative_path][1] or b"").decode("utf-8", "replace")
        diffs.append("".join(difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{relative_path}",
            tofile=f"b/{relative_path}",
        )))

    started: list[str] = []
    try:
        for relative_path, new_content in writes.items():
            target = targets[relative_path][0]
            target.parent.mkdir(parents=True, exist_ok=True)
            started.append(relative_path)
            # Bytes: text mode would turn every newline into CRLF on Windows, which
            # is not what was approved.
            target.write_bytes(new_content.encode("utf-8"))
    except (OSError, UnicodeEncodeError) as err:
        _undo([targets[path] for path in started])
        raise RepoToolError(f"Could not write {relative_path}, so no file was changed: {err}") from err

    return {
        "changed_files": list(writes),
        "diff_patch": "".join(diffs),
    }


def _undo(targets: list[tuple[Path, bytes | None]]) -> None:
    for target, old in targets:
        try:
            if old is not None:
                target.write_bytes(old)
            elif target.is_file():
                target.unlink()
        except OSError:
            pass  # the write that failed, which is why this is running


def run_validation_commands(repo_path: str, commands: list[str]) -> dict[str, Any]:
    repo_root = _safe_repo_root(repo_path)
    results: list[dict[str, Any]] = []
    for command in commands:
        started = time.perf_counter()
        try:
            proc = subprocess.run(
                split_command(command),
                cwd=repo_root,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=VALIDATION_TIMEOUT_SECONDS,
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            status = "succeeded" if proc.returncode == 0 else "failed_terminal"
            results.append(
                {
                    "name": command,
                    "status": status,
                    "retry_class": "none" if proc.returncode == 0 else "terminal",
                    "exit_code": proc.returncode,
                    "stdout": proc.stdout,
                    "stderr": proc.stderr,
                    "latency_ms": latency_ms,
                }
            )
            if proc.returncode != 0:
                return {"status": "failed_terminal", "checks": results}
        except (OSError, ValueError) as err:
            latency_ms = int((time.perf_counter() - started) * 1000)
            results.append(
                {
                    "name": command,
                    "status": "failed_terminal",
                    "retry_class": "terminal",
                    "exit_code": None,
                    "stdout": "",
                    "stderr": str(err),
                    "latency_ms": latency_ms,
                }
            )
            return {"status": "failed_terminal", "checks": results}
        except subprocess.TimeoutExpired as err:
            latency_ms = int((time.perf_counter() - started) * 1000)
            results.append(
                {
                    "name": command,
                    "status": "failed_retryable",
                    "retry_class": "transient",
                    "exit_code": None,
                    "stdout": _text(err.stdout),
                    "stderr": _text(err.stderr) or str(err),
                    "latency_ms": latency_ms,
                }
            )
            return {"status": "failed_retryable", "checks": results}
    return {"status": "passed", "checks": results}


def _text(output: str | bytes | None) -> str:
    """A timed-out command's output, which Python gives as bytes on some platforms."""
    return output.decode("utf-8", "replace") if isinstance(output, bytes) else output or ""


def write_artifact_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
