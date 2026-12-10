"""What a request may not do, and what must survive."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nodus_codex_lab import api, repo_tools
from nodus_codex_lab.models import ApprovalDecisionRequest, SubmitTaskRequest, TenantPolicy
from nodus_codex_lab.repo_tools import RepoToolError, apply_writes, run_validation_commands, split_command
from nodus_codex_lab.service import AgentService, AgentServiceError

REPO = Path(__file__).resolve().parents[1]


def policy(name, root):
    return TenantPolicy(
        tenant_id=name, workspace_roots=[str(root)], allowed_branches=["main"],
        allowed_validation_modules=["py_compile"], allowed_validation_executables=["pytest"],
        readable_memory_scopes=["run", "subject", "agent"], writable_memory_scopes=["run", "subject", "agent"],
    )


def make_project(root):
    (root / "workflows").mkdir(parents=True)
    workflow = "workflows/repo_change_request_v1.nd"
    (root / workflow).write_bytes((REPO / workflow).read_bytes())
    (root / "repo").mkdir()
    (root / "repo" / "hello.py").write_bytes(b"VALUE = 1\n")
    return root


@pytest.fixture()
def project(tmp_path):
    return make_project(tmp_path / "project")


@pytest.fixture()
def service(project):
    return AgentService(project, {n: policy(n, project) for n in ("a", "b")})


def request(repo, files=None, commands=(), tenant="a", allowed=(), **more):
    files = files if files is not None else {"hello.py": "VALUE = 2\n"}
    return SubmitTaskRequest.model_validate({
        "tenant_id": tenant, "task_type": "repo_change_request",
        "input": {
            "repo_id": "r", "repo_path": str(repo), "branch": "main", "request_text": "x",
            "requester_id": "u", "subject_id": "shared", **more,
            "execution_plan": {"proposed_writes": files, "validation_commands": list(commands),
                               "allowed_files": list(allowed)},
        },
    })


def decide(service, run_id, decision="approve"):
    approval = service.get_run(run_id).waiting_on.approval_id
    service.decide_approval(run_id, ApprovalDecisionRequest(approval_id=approval, decided_by="m"), decision=decision)
    return service.get_run(run_id)


def run(service, *args, **kwargs):
    return decide(service, service.submit_task(request(*args, **kwargs)).run_id)


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x", *args], cwd=repo, check=True, capture_output=True)


def git_repo(repo, branch="main"):
    git(repo, "init", "-q", "-b", branch)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "x")


# -- where a change may be written -------------------------------------------

@pytest.mark.parametrize("inside", [".git", ".git/hooks", "venv", "Venv", ".nodus"])
def test_a_protected_directory_is_not_a_repository(service, project, inside):
    folder = project / "repo" / inside
    folder.mkdir(parents=True)
    with pytest.raises(AgentServiceError) as err:
        service.submit_task(request(folder, {"pre-commit": "evil"}))
    assert err.value.code == "tenant_repo_access_denied"


def test_the_service_checks_the_path_itself(service, tmp_path):
    # It was only the HTTP layer that did.
    (tmp_path / "elsewhere").mkdir()
    for path in (tmp_path / "elsewhere", "Z:\\nowhere", "/"):
        with pytest.raises(AgentServiceError) as err:
            service.submit_task(request(path))
        assert err.value.code == "tenant_repo_access_denied"


@pytest.mark.parametrize("path", [".git/x", ".GIT/x", "venv/x", "VENV/x", "venv./x", "a/__pycache__/x", "../x", "/x", "C:/x"])
def test_a_protected_path_is_refused(service, project, path):
    with pytest.raises(AgentServiceError) as err:
        service.submit_task(request(project / "repo", {path: "evil"}))
    assert err.value.code == "file_policy_denied"


@pytest.mark.skipif(os.name != "nt", reason="short names are a Windows feature")
def test_a_short_name_for_git_is_refused(project):
    repo = project / "repo"
    git_repo(repo)
    if not (repo / "GIT~1").exists():
        pytest.skip("short names are off on this volume")
    with pytest.raises(RepoToolError, match="protected"):
        apply_writes(str(repo), {"GIT~1/hooks/x": "evil"})


@pytest.mark.skipif(os.name == "nt", reason="making a link needs a privilege on Windows")
@pytest.mark.parametrize("target", [".git", "../.."])
def test_a_link_is_judged_by_where_it_leads(project, target):
    repo = project / "repo"
    git_repo(repo)
    (repo / "link").symlink_to(repo / target, target_is_directory=True)
    with pytest.raises(RepoToolError):
        apply_writes(str(repo), {"link/x": "evil"})


def test_the_branch_has_to_be_the_one_checked_out(service, project):
    repo = project / "repo"
    git_repo(repo, "feature")
    with pytest.raises(AgentServiceError) as err:
        service.submit_task(request(repo))
    assert err.value.code == "branch_policy_denied"


def test_switching_branch_after_approval_is_asked_for_stops_the_write(service, project):
    repo = project / "repo"
    git_repo(repo)
    run_id = service.submit_task(request(repo)).run_id
    git(repo, "checkout", "-qb", "feature")
    assert decide(service, run_id).status == "failed_terminal"
    assert (repo / "hello.py").read_bytes() == b"VALUE = 1\n"


def test_a_folder_inside_a_git_repository_is_checked_too(service, project):
    git_repo(project, "feature")
    with pytest.raises(AgentServiceError) as err:
        service.submit_task(request(project / "repo"))
    assert err.value.code == "branch_policy_denied"


# -- a change can be approved, once, and is what was approved ----------------

@pytest.mark.parametrize("files, allowed", [
    ({"hello.py": "x"}, []),                      # no git, so no base commit
    ({"b.py": "x", "a.py": "y"}, ["b.py", "a.py"]),
    ({"sub\\c.py": "x"}, ["sub/c.py"]),
])
def test_an_ordinary_change_can_be_approved(service, project, files, allowed):
    result = run(service, project / "repo", files, allowed=allowed)
    assert result.status == "completed", result.last_error
    for path, text in files.items():
        assert (project / "repo" / path.replace("\\", "/")).read_text() == text


@pytest.mark.parametrize("files", [{}, {"a/b.py": "x", "a\\b.py": "y"}])
def test_a_change_with_nothing_or_two_contents_is_refused(service, project, files):
    with pytest.raises(AgentServiceError) as err:
        service.submit_task(request(project / "repo", files))
    assert err.value.code == "file_policy_denied"


def test_a_file_is_written_byte_for_byte(service, project):
    text = "a\nb\r\n\u00e9"
    assert run(service, project / "repo", {"hello.py": text}).status == "completed"
    assert (project / "repo" / "hello.py").read_bytes() == text.encode("utf-8")


def test_a_binary_file_can_be_replaced(service, project):
    (project / "repo" / "hello.py").write_bytes(b"\xff\xfe\x00")
    assert run(service, project / "repo").status == "completed"


def test_a_write_that_fails_changes_nothing(service, project):
    repo = project / "repo"
    result = run(service, repo, {"hello.py": "new", "sub/new.py": "new"})
    assert result.status == "completed"
    (repo / "hello.py").write_bytes(b"old")
    run_id = service.submit_task(request(repo, {"hello.py": "newer", "q.py": "x", "zzz/f": "x"})).run_id
    (repo / "zzz").write_text("a file where a folder is needed")
    result = decide(service, run_id)
    assert result.status == "failed_terminal" and result.result is not None
    assert (repo / "hello.py").read_bytes() == b"old" and not (repo / "q.py").exists()


def test_an_unexpected_failure_ends_the_run(service, project, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("nodus_codex_lab.service.run_validation_commands", broken)
    result = run(service, project / "repo")
    assert result.status == "failed_terminal" and "boom" in result.last_error


def test_approving_four_times_at_once_counts_once(service, project):
    run_id = service.submit_task(request(project / "repo")).run_id
    barrier, outcomes = threading.Barrier(4), []

    def go():
        barrier.wait()
        try:
            decide(service, run_id)
            outcomes.append("accepted")
        except (AgentServiceError, AttributeError):     # already decided, or no longer waiting
            outcomes.append("refused")

    threads = [threading.Thread(target=go) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["accepted", "refused", "refused", "refused"]
    types = [event.type for event in service.list_events(run_id)]
    assert types.count("approval.approved") == 1 and types.count("run.completed") == 1


def test_runs_at_once_leave_standard_output_alone(service, project):
    before = sys.stdout
    threads = [threading.Thread(target=service.submit_task, args=(request(project / "repo"),)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sys.stdout is before
    assert len(service.list_runs(status="waiting_for_approval").items) == 8


# -- validation commands -----------------------------------------------------

@pytest.mark.parametrize("command", [
    "/tmp/evil/pytest", "evil/pytest", "evil\\python.exe -m py_compile x", "\\\\evil\\share\\python.exe -m py_compile x",
    "python -c pass", "python", 'python -m "unterminated',
])
def test_a_program_is_named_not_located(service, project, command):
    with pytest.raises(AgentServiceError) as err:
        service.submit_task(request(project / "repo", commands=[command]))
    assert err.value.code == "validation_policy_denied"


@pytest.mark.parametrize("quote", ["", '"'])
def test_the_command_checked_is_the_command_run(service, project, quote):
    command = f"{quote}{sys.executable}{quote} -m py_compile hello.py"
    result = run(service, project / "repo", commands=[command])
    assert result.status == "completed", result.metadata["validation_result"]


def test_an_interpreter_path_may_have_spaces(monkeypatch):
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\Python\python.exe")
    for quote in ("", '"'):
        assert split_command(f"{quote}{sys.executable}{quote} -m x") == [sys.executable, "-m", "x"]


def test_a_command_that_never_ends_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(repo_tools, "VALIDATION_TIMEOUT_SECONDS", 1)
    (tmp_path / "slow.py").write_text("print('started', flush=True)\nimport time\ntime.sleep(60)\n")
    result = run_validation_commands(str(tmp_path), [f"{sys.executable} slow.py"])
    assert result["status"] == "failed_retryable"
    assert isinstance(result["checks"][0]["stdout"], str)


def test_output_in_no_known_encoding_is_kept(tmp_path):
    (tmp_path / "raw.py").write_text("import sys\nsys.stdout.buffer.write(bytes(range(128, 256)))\n")
    assert run_validation_commands(str(tmp_path), [f"{sys.executable} raw.py"])["status"] == "passed"


# -- tenants and callers -----------------------------------------------------

def test_one_tenants_memory_is_not_anothers(service, project):
    repo = project / "repo"
    assert run(service, repo, tenant="a").status == "completed"
    theirs = service.submit_task(request(repo, tenant="b"))
    assert service.list_run_memory(theirs.run_id).items == []
    assert service.get_run(theirs.run_id).metadata["memory_context"]["subject_memories"] == []

    mine = service.submit_task(request(repo, tenant="a"))
    assert service.get_run(mine.run_id).metadata["memory_context"]["subject_memories"]
    decide(service, theirs.run_id)      # b's outcome does not replace a's
    assert {m.tenant_id for m in service.list_run_memory(mine.run_id).items} == {"a"}
    assert [m.content["run_id"] for m in service.list_run_memory(mine.run_id, scope_type="subject").items] != [theirs.run_id]


@pytest.fixture()
def client(service, monkeypatch):
    monkeypatch.setattr(api, "service", service)
    return lambda host: TestClient(api.app, base_url=f"http://{host}")


@pytest.mark.parametrize("host, status", [("localhost:8000", 200), ("127.0.0.1", 200), ("evil.example", 400), ("localhost.evil.example", 400)])
def test_only_loopback_names_are_answered(client, host, status):
    assert client(host).get("/runs", headers={"X-Tenant-Id": "a"}).status_code == status


def test_a_refusal_does_not_say_which_tenant_to_claim(client, service, project):
    run_id = service.submit_task(request(project / "repo")).run_id
    response = client("localhost").get(f"/runs/{run_id}", headers={"X-Tenant-Id": "b"})
    assert response.status_code == 403
    assert "expected_tenant_id" not in response.text


# -- a restart ---------------------------------------------------------------

WORKER = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import test_hardening as h
project, action, run_id = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
service = h.AgentService(project, {"a": h.policy("a", project)})
if action == "submit":
    print("RESULT", service.submit_task(h.request(project / "repo")).run_id)
else:
    result = h.decide(service, run_id, action)
    print("RESULT", result.status, result.last_error)
"""


@pytest.mark.parametrize("action, status, content", [("approve", "completed", b"VALUE = 2\n"), ("reject", "cancelled", b"VALUE = 1\n")])
def test_a_waiting_run_survives_a_restart_from_another_directory(project, tmp_path, action, status, content):
    env = {k: v for k, v in os.environ.items() if not k.startswith("NODUS_")}
    env["PYTHONPATH"] = str(REPO / "src")

    def step(folder, *args):
        (tmp_path / folder).mkdir()
        proc = subprocess.run(
            [sys.executable, "-c", WORKER, str(REPO / "tests"), str(project), *args],
            cwd=tmp_path / folder, env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert list((tmp_path / folder).iterdir()) == []     # nothing left where it started
        return proc.stdout.split("RESULT ")[1].strip()

    run_id = step("first", "submit", "-")
    assert step("second", action, run_id).split()[0] == status
    assert (project / "repo" / "hello.py").read_bytes() == content
