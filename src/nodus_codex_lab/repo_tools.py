from __future__ import annotations

import difflib
import json
import os
from pathlib import Path
import shlex
import subprocess
import time
from typing import Any


class RepoToolError(Exception):
    pass


def _safe_repo_root(repo_path: str) -> Path:
    root = Path(repo_path).resolve()
    if not root.exists():
        raise RepoToolError(f"Repository path does not exist: {repo_path}")
    if not root.is_dir():
        raise RepoToolError(f"Repository path is not a directory: {repo_path}")
    return root


def _safe_target_path(repo_root: Path, relative_path: str) -> Path:
    target = (repo_root / relative_path).resolve()
    if os.path.commonpath([str(repo_root), str(target)]) != str(repo_root):
        raise RepoToolError(f"Target path escapes repository root: {relative_path}")
    return target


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
    working_tree_clean = True
    git_available = False
    git_dir = repo_root / ".git"
    if git_dir.exists():
        git_available = True
        head_result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if head_result.returncode == 0:
            git_head = head_result.stdout.strip()
        status_result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if status_result.returncode == 0:
            working_tree_clean = status_result.stdout.strip() == ""

    return {
        "candidate_files": candidate_files,
        "file_details": files,
        "git_available": git_available,
        "working_tree_clean": working_tree_clean,
        "base_commit": git_head,
    }


def apply_writes(repo_path: str, writes: dict[str, str]) -> dict[str, Any]:
    repo_root = _safe_repo_root(repo_path)
    if not writes:
        raise RepoToolError("No proposed writes were provided.")

    changed_files: list[str] = []
    diffs: list[str] = []
    for relative_path, new_content in writes.items():
        target = _safe_target_path(repo_root, relative_path)
        old_content = target.read_text(encoding="utf-8") if target.exists() else ""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(new_content, encoding="utf-8")
        changed_files.append(relative_path)
        diff_lines = difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{relative_path}",
            tofile=f"b/{relative_path}",
        )
        diffs.append("".join(diff_lines))

    return {
        "changed_files": changed_files,
        "diff_patch": "".join(diffs),
    }


def run_validation_commands(repo_path: str, commands: list[str]) -> dict[str, Any]:
    repo_root = _safe_repo_root(repo_path)
    results: list[dict[str, Any]] = []
    for command in commands:
        started = time.perf_counter()
        try:
            argv = shlex.split(command, posix=False)
            proc = subprocess.run(
                argv,
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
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
        except FileNotFoundError as err:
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
                    "stdout": err.stdout or "",
                    "stderr": err.stderr or str(err),
                    "latency_ms": latency_ms,
                }
            )
            return {"status": "failed_retryable", "checks": results}
    return {"status": "passed", "checks": results}


def write_artifact_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
