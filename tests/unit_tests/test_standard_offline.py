"""
LangChain's standard sandbox tests offline: NoMacSandbox and the nomac SDK against a fake NoMac whose Mac is this
machine (fake_mac.py). On a Mac this checks the suite's commands against macOS's own tools (BSD grep, for one) without
a NoMac Mac; the live run is tests/integration_tests. The suite writes under /tmp/test_sandbox_ops, removed after.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fake_mac import FakeMac
from standard import NoMacStandardTests

from langchain_nomac import NoMacSandbox

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the fake's Mac is this machine, so it must be a Mac")


class TestNoMacSandboxOffline(NoMacStandardTests):
    @pytest.fixture(scope="class")
    def sandbox(self, tmp_path_factory: pytest.TempPathFactory) -> Iterator[NoMacSandbox]:
        fake = FakeMac(tmp_path_factory.mktemp("workspace"))
        try:
            yield NoMacSandbox(mac=fake.mac())
        finally:
            shutil.rmtree(Path(self.sandbox_root_dir), ignore_errors=True)
