"""
LangChain's standard sandbox tests (SandboxIntegrationTests, langchain-tests) for NoMacSandbox, live or offline.

Seven of them assert a contract deepagents 0.7 has replaced, and fail for every BaseSandbox provider: glob answers
absolute paths of files only, and write() replaces an existing file, as deepagents documents and its own backends do.
langchain-ai/langchain#40283 aligns them with deepagents; until it ships they are expected failures here (strict, so a
fixed suite says so), and the tests below check the contract deepagents documents instead.
"""

from __future__ import annotations

import pytest
from deepagents.backends.protocol import SandboxBackendProtocol
from langchain_tests.integration_tests import SandboxIntegrationTests

STALE = ("langchain-tests asserts the sandbox contract deepagents 0.7 replaced (glob answers absolute paths of files only; "
         "write() replaces a file); every BaseSandbox fails it. Fixed upstream by langchain-ai/langchain#40283.")


class NoMacStandardTests(SandboxIntegrationTests):
    """The standard suite with its stale tests marked, and deepagents' current contract checked in their place."""

    @pytest.mark.xfail(reason=STALE, strict=True)
    def test_glob(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        super().test_glob(sandbox_backend, sandbox_test_root)

    @pytest.mark.xfail(reason=STALE, strict=True)
    def test_glob_basic_pattern(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        super().test_glob_basic_pattern(sandbox_backend, sandbox_test_root)

    @pytest.mark.xfail(reason=STALE, strict=True)
    def test_glob_with_directories(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        super().test_glob_with_directories(sandbox_backend, sandbox_test_root)

    @pytest.mark.xfail(reason=STALE, strict=True)
    def test_glob_hidden_files_explicitly(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        super().test_glob_hidden_files_explicitly(sandbox_backend, sandbox_test_root)

    @pytest.mark.xfail(reason=STALE, strict=True)
    def test_glob_with_character_class(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        super().test_glob_with_character_class(sandbox_backend, sandbox_test_root)

    @pytest.mark.xfail(reason=STALE, strict=True)
    def test_glob_with_question_mark(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        super().test_glob_with_question_mark(sandbox_backend, sandbox_test_root)

    @pytest.mark.xfail(reason=STALE, strict=True)
    def test_write_existing_file_fails(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        super().test_write_existing_file_fails(sandbox_backend, sandbox_test_root)

    # ---- deepagents' contract in their place ---------------------------------------------------------------------------

    def test_glob_answers_absolute_paths_of_files(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        base = self.sandbox_path("glob_contract", root_dir=sandbox_test_root)
        sandbox_backend.execute(f"mkdir -p '{base}/dir1/sub'")
        for name in ("file1.txt", "file2.txt", "file10.txt", "fileA.txt", "x.py", ".hidden", "dir1/sub/deep.txt"):
            assert sandbox_backend.write(f"{base}/{name}", "content").error is None

        def paths(pattern: str) -> list[str]:
            result = sandbox_backend.glob(pattern, path=base)
            assert result.error is None
            assert result.matches is not None
            assert all(not match["is_dir"] for match in result.matches), "glob answers files only"
            return sorted(match["path"] for match in result.matches)

        assert paths("*.py") == [f"{base}/x.py"]
        assert paths("file[1-2].txt") == [f"{base}/file1.txt", f"{base}/file2.txt"]
        assert paths("file?.txt") == [f"{base}/file1.txt", f"{base}/file2.txt", f"{base}/fileA.txt"]
        assert paths(".*") == [f"{base}/.hidden"]
        assert f"{base}/dir1/sub/deep.txt" in paths("**/*.txt")
        assert f"{base}/dir1" not in paths("*")

    def test_write_replaces_an_existing_file(self, sandbox_backend: SandboxBackendProtocol, sandbox_test_root: str) -> None:
        path = self.sandbox_path("replaced.txt", root_dir=sandbox_test_root)
        assert sandbox_backend.write(path, "First content").error is None
        assert sandbox_backend.write(path, "Second content").error is None
        assert sandbox_backend.execute(f"cat '{path}'").output.strip() == "Second content"
