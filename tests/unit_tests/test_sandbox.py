"""NoMacSandbox against the fake NoMac (fake_mac.py): what it asks NoMac, and how it reads each answer."""

from __future__ import annotations

import base64
import os
import shlex
import sys

import httpx
import pytest
from deepagents.backends.protocol import ASYNC_GREP_TIMEOUT, FileDownloadResponse, FileUploadResponse, SandboxBackendProtocol
from fake_mac import ID, MAC, FakeMac

from langchain_nomac import NoMacSandbox
from langchain_nomac.sandbox import _grep_command

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake Mac runs commands in bash")
# The fake's Mac is this machine: grep there must be macOS's.
macos = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS's grep")


@pytest.fixture
def fake(tmp_path) -> FakeMac:
    return FakeMac(tmp_path)


@pytest.fixture
def sandbox(fake: FakeMac) -> NoMacSandbox:
    return NoMacSandbox(mac=fake.mac())


def jobs(fake: FakeMac) -> list[dict]:
    return [seen["body"] for seen in fake.seen if seen["method"] == "POST" and seen["path"] == f"{MAC}/jobs"]


def test_it_is_a_sandbox_backend_named_by_its_mac(sandbox: NoMacSandbox) -> None:
    assert isinstance(sandbox, SandboxBackendProtocol)
    assert sandbox.id == ID
    assert sandbox.mac.id == ID


def test_a_command_runs_in_a_login_shell_with_stderr_in_its_place(fake: FakeMac, sandbox: NoMacSandbox) -> None:
    result = sandbox.execute("echo one; echo two >&2; echo three; exit 3")
    assert result.output == "one\ntwo\nthree\n"
    assert result.exit_code == 3
    assert result.truncated is False
    body = jobs(fake)[0]
    assert body["argv"] == ["/bin/bash", "-lc", "exec 2>&1\necho one; echo two >&2; echo three; exit 3"]
    assert body["timeout_seconds"] == 1800


@pytest.mark.parametrize(("timeout", "seconds"), [(None, 1800), (20, 20), (0, 3600), (7200, 3600)])
def test_a_timeout_is_the_commands_time_on_the_mac_an_hour_at_most(fake: FakeMac, sandbox: NoMacSandbox, timeout, seconds) -> None:
    sandbox.execute("true", timeout=timeout)
    assert jobs(fake)[0]["timeout_seconds"] == seconds


def test_the_sandbox_timeout_is_the_default(fake: FakeMac) -> None:
    NoMacSandbox(mac=fake.mac(), timeout=90).execute("true")
    assert jobs(fake)[0]["timeout_seconds"] == 90


def test_a_command_stopped_at_its_timeout_answers_124_with_what_it_printed(fake: FakeMac, sandbox: NoMacSandbox) -> None:
    fake.override[f"POST {MAC}/jobs"] = httpx.Response(201, json={"id": f"job_{'a' * 40}", "state": "exited", "exit_code": None, "signal": "SIGTERM",
                                                                    "reason": "timeout", "stdout": "building\n", "stderr": ""})
    result = sandbox.execute("make", timeout=60)
    assert result.exit_code == 124
    assert result.output == "building\n\nCommand timed out after 60 seconds"


def test_a_command_that_ends_itself_at_its_timeout_still_answers_124(fake: FakeMac, sandbox: NoMacSandbox) -> None:
    fake.override[f"POST {MAC}/jobs"] = httpx.Response(201, json={"id": f"job_{'a' * 40}", "state": "exited", "exit_code": 143, "reason": "timeout",
                                                                    "stdout": "", "stderr": ""})
    assert sandbox.execute("trap 'exit 143' TERM; sleep 9", timeout=5).exit_code == 124


def test_a_shell_stopped_by_a_signal_answers_128_and_its_number(sandbox: NoMacSandbox) -> None:
    result = sandbox.execute("echo before; kill -SEGV $$")
    assert result.exit_code == 128 + 11
    assert result.output == "before\n\n[The command was stopped by SIGSEGV.]"
    # A command's own crash is the shell's exit code, as bash reports it.
    assert sandbox.execute("sh -c 'kill -KILL $$'; echo $?").output.splitlines()[-1] == "137"


def test_a_command_whose_output_is_gone_still_answers_its_exit_code(fake: FakeMac, sandbox: NoMacSandbox) -> None:
    job = f"job_{'b' * 40}"
    fake.override[f"POST {MAC}/jobs"] = httpx.Response(201, json={"id": job, "state": "exited", "exit_code": 0, "stdout": "", "stdout_more": True})
    fake.override[f"GET {MAC}/jobs/{job}/output"] = httpx.Response(410, json={"error": {"code": "output_expired", "message": "Gone."}})
    result = sandbox.execute("true")
    assert result.exit_code == 0
    assert "output_expired" in result.output


def test_files_go_up_and_come_back_byte_for_byte_in_order(fake: FakeMac, sandbox: NoMacSandbox, tmp_path) -> None:
    files = [(str(tmp_path / "a" / "one.bin"), bytes(range(256))), (str(tmp_path / "two.txt"), "héllo\r\n".encode())]
    assert sandbox.upload_files(files) == [FileUploadResponse(path=path) for path, _ in files]
    assert sandbox.download_files([path for path, _ in files]) == [FileDownloadResponse(path=path, content=data) for path, data in files]
    writes = [seen["body"] for seen in fake.seen if seen["method"] == "POST" and seen["path"] == f"{MAC}/files"]
    assert base64.b64decode(writes[0]["content_base64"]) == bytes(range(256))


def test_relative_paths_are_refused_without_asking_nomac(fake: FakeMac, sandbox: NoMacSandbox) -> None:
    assert sandbox.upload_files([("rel.txt", b"x")]) == [FileUploadResponse(path="rel.txt", error="invalid_path")]
    assert sandbox.download_files(["rel/x.txt"]) == [FileDownloadResponse(path="rel/x.txt", error="invalid_path")]
    assert fake.seen == []


def test_nomacs_file_errors_are_the_protocols(fake: FakeMac, sandbox: NoMacSandbox, tmp_path) -> None:
    (tmp_path / "folder").mkdir()
    locked = tmp_path / "locked.txt"
    locked.write_text("secret")
    locked.chmod(0)
    try:
        answers = sandbox.download_files([str(tmp_path / "missing.txt"), str(tmp_path / "folder"), str(locked)])
    finally:
        locked.chmod(0o644)
    errors = [answer.error for answer in answers]
    assert errors[:2] == ["file_not_found", "is_directory"]
    assert errors[2] == ("permission_denied" if os.geteuid() != 0 else None)
    assert sandbox.upload_files([(str(tmp_path / "folder"), b"x")]) == [FileUploadResponse(path=str(tmp_path / "folder"), error="is_directory")]


def test_a_refusal_the_protocol_has_no_name_for_is_in_nomacs_words(fake: FakeMac, sandbox: NoMacSandbox) -> None:
    fake.override[f"POST {MAC}/files"] = httpx.Response(409, json={"error": {"code": "mac_ended", "message": "The Mac has stopped."}})
    assert sandbox.upload_files([("/tmp/x.txt", b"x")]) == [FileUploadResponse(path="/tmp/x.txt", error="mac_ended: The Mac has stopped.")]


def test_write_is_one_call_that_makes_the_folders(fake: FakeMac, sandbox: NoMacSandbox, tmp_path) -> None:
    path = str(tmp_path / "deep" / "er" / "file.txt")
    assert sandbox.write(path, "content").error is None
    assert [(seen["method"], seen["path"]) for seen in fake.seen] == [("POST", f"{MAC}/files")]
    assert sandbox.write(path, "replaced").path == path
    assert sandbox.read(path).file_data["content"] == "replaced"
    assert sandbox.write("relative.txt", "x").error == "Failed to write file 'relative.txt': invalid_path"


@macos
async def test_async_calls_take_the_same_way(sandbox: NoMacSandbox, tmp_path) -> None:
    path = str(tmp_path / "async.txt")
    assert (await sandbox.awrite(path, "needle\nhay\n")).error is None
    assert (await sandbox.aexecute(f"cat '{path}'")).output == "needle\nhay\n"
    found = await sandbox.agrep("needle", path=str(tmp_path))
    assert found.error is None
    assert found.matches == [{"path": path, "line": 1, "text": "needle"}]


def test_grep_asks_macos_grep_for_nul_after_each_file_name() -> None:
    assert _grep_command("needle", "/src", None, None, (".hg",)) == "grep -rOHnFI --null --exclude-dir=.hg -e needle -- /src 2>/dev/null || true"
    assert _grep_command("a b", None, "[ab].txt", 5, ()) == "grep -rOHnFI --null '--include=[ab].txt' -e 'a b' -- . 2>/dev/null | head -n 6 || true"
    # The pattern and the path are the caller's, word for word; a root named as an excluded folder is still searched.
    assert shlex.split(_grep_command("grep -rHnFZ ", "/x/.hg", "*.py", None, (".hg",)))[:-3] == [
        "grep", "-rOHnFI", "--null", "--include=*.py", "-e", "grep -rHnFZ ", "--", "/x/.hg"]
    # A glob with a folder is matched by deepagents' own Python script.
    assert _grep_command("needle", "/src", "src/**/*.py", None, ()).startswith("python3 -c")


@macos
def test_grep_searches_a_root_that_is_a_symbolic_link(sandbox: NoMacSandbox, tmp_path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "f.txt").write_text("needle\n")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    found = sandbox.grep("needle", path=str(tmp_path / "link"))
    assert found.matches == [{"path": f"{tmp_path}/link/f.txt", "line": 1, "text": "needle"}]


@macos
def test_grep_past_its_time_is_stopped_on_the_mac_and_an_error(fake: FakeMac, sandbox: NoMacSandbox) -> None:
    fake.override[f"POST {MAC}/jobs"] = httpx.Response(201, json={"id": f"job_{'c' * 40}", "state": "exited", "exit_code": None, "reason": "timeout",
                                                                    "stdout": "", "stderr": ""})
    found = sandbox.grep("needle", path="/")
    assert found.error is not None and "timed out" in found.error
    assert fake.seen[0]["body"]["timeout_seconds"] == ASYNC_GREP_TIMEOUT
