"""A NoMac Mac as a Deep Agents sandbox: commands and files on a cloud Mac with Xcode, over NoMac's API."""

from __future__ import annotations

import asyncio
import shlex
from pathlib import PurePosixPath

from deepagents.backends.protocol import (
    ASYNC_GREP_TIMEOUT,
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
    GrepResult,
    WriteResult,
)
from deepagents.backends.sandbox import BaseSandbox, _build_grep_cmd, _parse_grep_output
from nomac import Mac, NoMacError

DEFAULT_TIMEOUT = 30 * 60
"""How long a command may run when execute() is given no timeout, in seconds."""

LONGEST_TIMEOUT = 60 * 60
"""The longest a command may run on a NoMac Mac, in seconds; timeout=0 asks for it."""

TIMED_OUT = 124
"""The exit code of a command stopped at its timeout, as GNU timeout reports it."""

# macOS's signal numbers, for the exit code of a command stopped by one (128 and its number, as a shell reports it).
SIGNALS = {"SIGHUP": 1, "SIGINT": 2, "SIGQUIT": 3, "SIGILL": 4, "SIGTRAP": 5, "SIGABRT": 6, "SIGEMT": 7, "SIGFPE": 8, "SIGKILL": 9,
           "SIGBUS": 10, "SIGSEGV": 11, "SIGSYS": 12, "SIGPIPE": 13, "SIGALRM": 14, "SIGTERM": 15, "SIGXCPU": 24, "SIGXFSZ": 25,
           "SIGUSR1": 30, "SIGUSR2": 31}

# NoMac's file errors as the protocol's error codes; the protocol's own names pass as they are.
FILE_ERRORS = {
    "not_found": "file_not_found",
    "file_not_found": "file_not_found",
    "permission_denied": "permission_denied",
    "invalid_path": "invalid_path",
    "is_directory": "is_directory",
}


class NoMacSandbox(BaseSandbox):
    """
    A NoMac Mac as a Deep Agents sandbox: macOS with Xcode, Homebrew, Python and Node, for an agent to build and run
    anything Apple's platforms need. Commands run as the Mac's user agent in a login shell (bash -lc), stdout and
    stderr together in the order they were written. Files are read and written by NoMac's file API, any size up to
    2 GiB. File listing, reading, editing, glob and grep come from BaseSandbox, which runs them with the Mac's
    python3; grep is adapted to macOS's grep.

    Start the Mac with the nomac SDK and stop it when the agent is done: mac.stop() deletes it and everything outside
    ~/drive, and ~/drive is saved for the next Mac. A command on a Mac that has stopped raises nomac.NoMacError; file
    calls answer it as each file's error.
    """

    def __init__(self, *, mac: Mac, timeout: int = DEFAULT_TIMEOUT) -> None:
        """
        Args:
            mac: A started NoMac Mac (nomac.NoMac().macs.start(), then mac.wait_until_ready()), or one by its id
                (nomac.NoMac().mac(id), also with a Mac's own token).
            timeout: How long a command may run when execute() is given no timeout, in seconds (30 minutes by
                default, an hour at most).
        """
        self._mac = mac
        self._timeout = timeout

    @property
    def mac(self) -> Mac:
        """The NoMac Mac: its session, screen, desktop links and stop()."""
        return self._mac

    @property
    def id(self) -> str:
        """The Mac's session id (ses_...)."""
        return self._mac.id

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        """
        Runs a shell command on the Mac and waits for its end.

        Args:
            command: A bash command line: pipes, &&, globs, heredocs.
            timeout: How long the command may run, in seconds: the sandbox's timeout when None, an hour (NoMac's
                longest) when 0 or more than an hour. A command stopped there answers exit code 124.

        Returns:
            ExecuteResponse: its output (stdout and stderr together), exit code, and whether NoMac kept only the
            start and end of an output past 8 MiB (truncated). A shell stopped by a signal answers 128 and the
            signal's number.

        Raises:
            nomac.NoMacError: when the command could not run: the Mac has stopped (its time limit, idle timeout,
                spend cap or the credit's end), or NoMac could not be reached. Its code and message say which.
        """
        seconds = self._seconds(timeout)
        # One stream: stderr into stdout, so errors stay next to what they belong to.
        result = self._mac.run(f"exec 2>&1\n{command}", timeout_seconds=seconds, timeout=seconds + 300)
        output = result.stdout + result.stderr
        if result.output_error:
            output += f"\n[The command ended, but its output could not be read: {result.output_error}.]"
        if result.job.get("reason") == "timeout":
            return ExecuteResponse(output=f"{output}\nCommand timed out after {seconds} seconds", exit_code=TIMED_OUT, truncated=result.truncated)
        stopped_by = result.job.get("signal")
        if result.exit_code is None and isinstance(stopped_by, str) and stopped_by:
            # The shell itself was stopped by a signal: its code as a shell reports it, 128 and the signal's number.
            return ExecuteResponse(output=f"{output}\n[The command was stopped by {stopped_by}.]", exit_code=128 + SIGNALS.get(stopped_by, 0),
                                   truncated=result.truncated)
        return ExecuteResponse(output=output, exit_code=result.exit_code, truncated=result.truncated)

    def _seconds(self, timeout: int | None) -> int:
        seconds = self._timeout if timeout is None else timeout
        return LONGEST_TIMEOUT if seconds <= 0 else min(seconds, LONGEST_TIMEOUT)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        """
        Writes each file at its absolute path, its folders made and a file there replaced. Each answer says whether
        that file was written: invalid_path for a relative path or a folder, permission_denied where the Mac's user
        cannot write.
        """
        return [self._upload(path, content) for path, content in files]

    def _upload(self, path: str, content: bytes) -> FileUploadResponse:
        if not path.startswith("/"):
            return FileUploadResponse(path=path, error="invalid_path")
        try:
            self._mac.files.write(path, bytes(content))
        except NoMacError as error:
            return FileUploadResponse(path=path, error=self._file_error(path, error))
        return FileUploadResponse(path=path, error=None)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        """
        Reads each file at its absolute path, byte for byte. Each answer has the file's bytes or why not:
        file_not_found, is_directory, permission_denied, or invalid_path for a relative path.
        """
        return [self._download(path) for path in paths]

    def _download(self, path: str) -> FileDownloadResponse:
        if not path.startswith("/"):
            return FileDownloadResponse(path=path, content=None, error="invalid_path")
        try:
            return FileDownloadResponse(path=path, content=self._mac.files.read_bytes(path), error=None)
        except NoMacError as error:
            return FileDownloadResponse(path=path, content=None, error=self._file_error(path, error))

    def _file_error(self, path: str, error: NoMacError) -> str:
        """NoMac's refusal of a file as the protocol's error, or in NoMac's words when the protocol has no name for it."""
        code = FILE_ERRORS.get(error.code)
        if code is None:
            return f"{error.code}: {error.message}"
        # NoMac answers invalid_path for a folder too.
        if code == "invalid_path" and self._is_directory(path):
            return "is_directory"
        return code

    def _is_directory(self, path: str) -> bool:
        try:
            return self.execute(f"test -d {shlex.quote(path)}").exit_code == 0
        except NoMacError:
            return False

    def write(self, file_path: str, content: str) -> WriteResult:
        """Writes a text file, creating it or replacing it, with its folders: one call, as NoMac makes the folders."""
        response = self._upload(file_path, content.encode("utf-8"))
        if response.error:
            return WriteResult(error=f"Failed to write file '{file_path}': {response.error}")
        return WriteResult(path=file_path)

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        """Async version of `write`."""
        return await asyncio.to_thread(self.write, file_path, content)

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None, *, max_count: int | None = None) -> GrepResult:
        """
        Searches files for a literal string, as BaseSandbox does, with macOS's grep. A search past
        ASYNC_GREP_TIMEOUT seconds is stopped on the Mac and answered as an error.
        """
        result = self.execute(_grep_command(pattern, path, glob, max_count, self.grep_exclude_dirs), timeout=ASYNC_GREP_TIMEOUT)
        return _parse_grep_output(result, path, max_count)

    async def agrep(self, pattern: str, path: str | None = None, glob: str | None = None, *, max_count: int | None = None) -> GrepResult:
        """Async version of `grep`."""
        return await asyncio.to_thread(self.grep, pattern, path, glob, max_count=max_count)


def _grep_command(pattern: str, path: str | None, glob: str | None, max_count: int | None, exclude_dirs: tuple[str, ...]) -> str:
    """
    BaseSandbox's grep command for macOS's grep (BSD), whose flags differ from GNU grep's: there -Z means decompress,
    --null puts the NUL after each file name that GNU grep's -Z does, and -O follows a symbolic link named as the
    search root (macOS's /tmp is one) as GNU grep's -r does. -I leaves binary files out, as GNU grep (which reports
    them on stderr) does. A glob with a folder in it is matched by BaseSandbox's own Python script, as before.
    """
    if glob and "/" in glob:
        return _build_grep_cmd(pattern, path, glob, max_count, exclude_dirs=exclude_dirs)
    # A search rooted at an excluded folder still searches it, as in BaseSandbox.
    root = PurePosixPath(path or ".").name
    args = ["grep", "-rOHnFI", "--null", *(f"--exclude-dir={name}" for name in exclude_dirs if name != root),
            *([f"--include={glob}"] if glob else []), "-e", pattern, "--", path or "."]
    command = f"{shlex.join(args)} 2>/dev/null"
    # One record past the cap tells the parser the result was cut (truncated), as BaseSandbox does.
    return f"{command} | head -n {int(max_count) + 1} || true" if max_count is not None else f"{command} || true"
