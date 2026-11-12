"""
LangChain's standard sandbox tests against a live NoMac Mac, about 6 minutes of Mac time:

  NOMAC_API_KEY=nmk_... uv run --group test pytest tests/integration_tests

NOMAC_BASE_URL runs it against another NoMac (https://nomac.app by default). The Mac starts without a drive, so the
account keeps nothing, and is stopped however the run ends.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from standard import NoMacStandardTests

from langchain_nomac import NoMacSandbox
from nomac import NoMac


class TestNoMacSandboxStandard(NoMacStandardTests):
    @pytest.fixture(scope="class")
    def sandbox(self) -> Iterator[NoMacSandbox]:
        if not os.environ.get("NOMAC_API_KEY"):
            pytest.skip("Set NOMAC_API_KEY to run the standard tests on a NoMac Mac.")
        client = NoMac(base_url=os.environ.get("NOMAC_BASE_URL") or "https://nomac.app")
        mac = client.macs.start(access={"drive": "none"},
                                limits={"max_duration_seconds": 1800, "idle_timeout_seconds": 300, "spend_cap_microunits": "1000000"})
        try:
            mac.wait_until_ready()
            yield NoMacSandbox(mac=mac)
        finally:
            mac.stop()
            client.close()

    def test_a_command_past_its_timeout_answers_124(self, sandbox_backend: NoMacSandbox) -> None:
        result = sandbox_backend.execute("echo started; sleep 30", timeout=3)
        assert result.exit_code == 124
        assert result.output.startswith("started\n")
        assert result.output.endswith("Command timed out after 3 seconds")

    def test_a_file_that_starts_with_a_byte_order_mark_comes_back_whole(self, sandbox_backend: NoMacSandbox, sandbox_test_root: str) -> None:
        path = self.sandbox_path("bom.txt", root_dir=sandbox_test_root)
        data = b"\xef\xbb\xbfname,value\n"
        assert sandbox_backend.upload_files([(path, data)])[0].error is None
        assert sandbox_backend.execute(f"wc -c < '{path}'").output.strip() == str(len(data))
        assert sandbox_backend.download_files([path])[0].content == data

    def test_the_mac_has_xcode_and_python(self, sandbox_backend: NoMacSandbox) -> None:
        result = sandbox_backend.execute("sw_vers -productName && xcodebuild -version | head -1 && python --version && whoami")
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        assert lines[0] == "macOS"
        assert lines[1].startswith("Xcode ")
        assert lines[2].startswith("Python 3.")
        assert lines[3] == "agent"
