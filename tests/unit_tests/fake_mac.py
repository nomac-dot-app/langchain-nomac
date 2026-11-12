"""
A fake NoMac whose one Mac is this machine: NoMac's REST answers, as the nomac SDK reads them, for commands run here
and files here. Commands run in bash with this machine's tools (python and python3 from the test environment first on
PATH, as the Mac has them); files are read and written as NoMac's file API does it, relative paths in a workspace
folder. Files over 3 MiB go through upload and download links, as on a Mac.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

from nomac import Mac, NoMac

BASE = "https://nomac.test"
ID = "ses_0123456789abcdef0123456789abcdef"
MAC = f"/api/v1/mac/sessions/{ID}"
FILE_CALL_BYTES = 3 * 1024 * 1024


class FakeMac:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.seen: list[dict[str, Any]] = []
        # Links by token: what each is for and where it is.
        self.links: dict[str, dict[str, Any]] = {}
        # Answers to send instead of the fake's own, by "METHOD path" (path without the query).
        self.override: dict[str, httpx.Response] = {}

    def client(self) -> NoMac:
        return NoMac("nmk_test", base_url=BASE, http_client=httpx.Client(transport=httpx.MockTransport(self)))

    def mac(self) -> Mac:
        return self.client().mac(ID)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = request.content
        seen = {"method": request.method, "path": request.url.path, "params": dict(request.url.params), "headers": request.headers,
                "body": json.loads(body) if body and request.method == "POST" else body}
        self.seen.append(seen)
        key = f"{request.method} {request.url.path}"
        if key in self.override:
            return self.override[key]
        if key == f"POST {MAC}/jobs":
            return self.job(seen["body"])
        if key == f"GET {MAC}/files":
            return self.read(seen["params"]["path"], int(seen["params"].get("max_bytes", 1024 * 1024)))
        if key == f"POST {MAC}/files":
            return self.write(seen["body"])
        if key == f"POST {MAC}/links":
            return self.link(seen["body"])
        if request.url.host == "storage.test":
            return self.storage(request)
        if request.url.path.startswith("/api/v1/mac/links/"):
            return self.follow(request.url.path.split("/")[-1])
        return error(404, "not_found", f"No route {key}")

    # ---- Commands ----------------------------------------------------------------------------------------------------

    def job(self, body: dict[str, Any]) -> httpx.Response:
        argv = list(body["argv"])
        # The Mac runs bash -lc; here this machine's login profile stays out of it.
        if argv[:2] == ["/bin/bash", "-lc"]:
            argv[1] = "-c"
        env = {**os.environ, "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8", **body.get("env", {})}
        process = subprocess.Popen(argv, cwd=self.workspace, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        job: dict[str, Any] = {"id": f"job_{secrets.token_hex(20)}", "state": "exited"}
        try:
            out, err = process.communicate(timeout=body.get("timeout_seconds", 300))
            # A process stopped by a signal has no exit code on NoMac, only the signal's name.
            if process.returncode < 0:
                job.update(exit_code=None, signal=signal.Signals(-process.returncode).name)
            else:
                job["exit_code"] = process.returncode
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            out, err = process.communicate()
            job.update(exit_code=None, signal="SIGTERM", reason="timeout")
        job.update(stdout=out.decode("utf-8", "replace"), stderr=err.decode("utf-8", "replace"))
        return httpx.Response(201, json=job)

    # ---- Files, as NoMac's guest agent reads and writes them ---------------------------------------------------------

    def path(self, value: str) -> Path:
        expanded = os.path.expanduser(value) if value == "~" or value.startswith("~/") else value
        return Path(os.path.normpath(self.workspace / expanded))

    def read(self, value: str, max_bytes: int) -> httpx.Response:
        file = self.path(value)
        try:
            if not file.exists():
                return error(404, "not_found", "File not found.")
            if not file.is_file():
                return error(400, "invalid_path", "That path is not a file.")
            data = file.read_bytes()
        except PermissionError:
            return error(403, "permission_denied", "The Mac user cannot write or read that path.")
        part = data[:max_bytes]
        answer: dict[str, Any] = {"path": str(file), "size": len(data), "truncated": len(part) < len(data)}
        try:
            if b"\0" in part:
                raise UnicodeDecodeError("utf-8", part, 0, 1, "NUL")
            answer.update(encoding="utf8", content=part.decode("utf-8"))
        except UnicodeDecodeError:
            answer.update(encoding="base64", content_base64=base64.b64encode(part).decode())
        return httpx.Response(200, json=answer)

    def write(self, body: dict[str, Any]) -> httpx.Response:
        data = body["content"].encode() if "content" in body else base64.b64decode(body["content_base64"])
        return self.place(body["path"], data)

    def place(self, value: str, data: bytes) -> httpx.Response:
        file = self.path(value)
        if file.is_dir():
            return error(400, "invalid_path", "That path is a folder.")
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            temp = file.parent / f".nomac-{secrets.token_hex(6)}"
            temp.write_bytes(data)
            temp.replace(file)
        except PermissionError:
            return error(403, "permission_denied", "The Mac user cannot write or read that path.")
        except (NotADirectoryError, IsADirectoryError, FileExistsError):
            return error(400, "invalid_path", "That path cannot hold a file.")
        return httpx.Response(200, json={"path": str(file), "size": len(data), "executable": False})

    # ---- Links: uploads and downloads through storage ----------------------------------------------------------------

    def link(self, body: dict[str, Any]) -> httpx.Response:
        token = f"tok_{secrets.token_hex(8)}"
        url = f"{BASE}/f/{token}"
        if body["direction"] == "upload":
            self.links[token] = {"path": body["path"], "state": "waiting_for_upload", "data": None}
            return httpx.Response(201, json={"url": url, "state": "waiting_for_upload", "upload_url": f"https://storage.test/put/{token}"})
        answer = self.read(body["path"], 2 * 1024 * 1024 * 1024)
        if answer.status_code != 200:
            return answer
        self.links[token] = {"path": body["path"], "state": "ready", "data": self.path(body["path"]).read_bytes()}
        return httpx.Response(201, json={"url": url, "state": "ready", "download_url": f"https://storage.test/get/{token}"})

    def storage(self, request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers, "storage links carry no NoMac key"
        kind, token = request.url.path.split("/")[1:3]
        if kind == "put":
            self.links[token]["data"] = request.read()
            return httpx.Response(200)
        return httpx.Response(200, content=self.links[token]["data"])

    def follow(self, token: str) -> httpx.Response:
        link = self.links[token]
        if link["state"] == "waiting_for_upload" and link["data"] is not None:
            placed = self.place(link["path"], link["data"])
            if placed.status_code != 200:
                problem = placed.json()["error"]
                return httpx.Response(200, json={"url": f"{BASE}/f/{token}", "state": "failed", "error": problem})
            link["state"] = "placed"
        return httpx.Response(200, json={"url": f"{BASE}/f/{token}", "state": link["state"]})


def error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message}})
