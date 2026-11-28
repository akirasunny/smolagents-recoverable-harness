"""Workspace reads and POSIX process limits for trusted, application-configured test commands."""

import math
import os
import selectors
import signal
import stat
import subprocess
import time
from pathlib import Path
from threading import Event

from smolagents.tools import Tool


def sensitive(part):
    return part in {".git", ".aws", ".ssh", ".codex", ".agents"} or part == ".env" or part.startswith(".env.")


class SandboxDenied(ValueError):
    pass


class Sandbox:
    """Commands map model-visible names to fixed argv lists with absolute executables."""

    def __init__(self, workspace, commands, *, timeout=30.0, output_limit=65536, environment=None, cancellation=None):
        self.workspace = Path(workspace).resolve(strict=True)
        if not self.workspace.is_dir() or not math.isfinite(timeout) or timeout <= 0 or output_limit <= 0:
            raise ValueError("Expected a workspace directory and positive timeout and output limits")
        self.commands = {}
        for name, argv in commands.items():
            if isinstance(argv, str) or not argv or not Path(argv[0]).is_absolute():
                raise ValueError("Each test command requires an argv sequence with an absolute executable")
            self.commands[name] = tuple(argv)
        self.timeout = timeout
        self.output_limit = output_limit
        self.environment = dict(environment or {})
        self.cancellation = cancellation if cancellation is not None else Event()

    def resolve_file(self, path):
        relative = Path(path)
        # Reject traversal as written, even if normalization would bring it back inside the workspace.
        if relative.is_absolute() or ".." in relative.parts:
            raise SandboxDenied("Expected a workspace-relative path without traversal")
        try:
            target = (self.workspace / relative).resolve(strict=True)
            # A workspace symlink may point outside. Check containment after following it.
            resolved = target.relative_to(self.workspace)
        except (ValueError, OSError, RuntimeError) as error:
            raise SandboxDenied("Path is unavailable or outside the workspace") from error
        # Check both names so a harmless-looking alias cannot expose a sensitive file.
        for part in (*relative.parts, *resolved.parts):
            if sensitive(part):
                raise SandboxDenied("Sensitive path")
        if not target.is_file():
            raise SandboxDenied("Expected a regular file")
        return resolved

    def read_file(self, path):
        relative = self.resolve_file(path)
        # Open each resolved component relative to its parent, refusing symlink substitutions.
        directory = os.open(self.workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in relative.parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise SandboxDenied("Expected a regular file")
                data = stream.read(self.output_limit + 1)
        finally:
            os.close(directory)
        return {"text": data[: self.output_limit].decode(errors="replace"), "truncated": len(data) > self.output_limit}

    def write_target(self, path):
        relative = Path(path)
        if (
            not relative.parts
            or relative.is_absolute()
            or ".." in relative.parts
            or any(sensitive(p) for p in relative.parts)
        ):
            raise SandboxDenied("Invalid workspace write target")
        target = self.workspace / relative
        if target.parent.resolve(strict=True) != target.parent or target.is_symlink():
            raise SandboxDenied("Write path contains a symlink")
        if target.exists() and not target.is_file():
            raise SandboxDenied("Expected a regular file")
        return relative

    def write_file(self, path, text):
        from uuid import uuid4

        relative = self.write_target(path)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        directory = os.open(self.workspace, flags)
        try:
            for part in relative.parts[:-1]:
                child = os.open(part, flags, dir_fd=directory)
                os.close(directory)
                directory = child
            temp = ".harness-" + uuid4().hex
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    try:
                        mode = os.stat(relative.name, dir_fd=directory, follow_symlinks=False).st_mode
                    except FileNotFoundError:
                        pass
                    else:
                        os.fchmod(stream.fileno(), stat.S_IMODE(mode) & 0o777)
                    stream.write(text)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, relative.name, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temp, dir_fd=directory)
                except FileNotFoundError:
                    pass
        finally:
            os.close(directory)
        return {"written": str(relative)}

    def command(self, name):
        if name not in self.commands:
            raise SandboxDenied("Unknown configured test command")
        return self.commands[name]

    def run_test(self, command):
        # The model selects a configured name. Only the application's fixed argv reaches Popen.
        argv = self.command(command)
        if self.cancellation.is_set():
            raise InterruptedError("Test cancelled")
        deadline = time.monotonic() + self.timeout
        output = bytearray()
        truncated = False
        with subprocess.Popen(
            argv,
            cwd=self.workspace,
            # Supply the complete child environment so parent credentials stay private by default.
            env=self.environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while selector.get_map() or process.poll() is None:
                        if self.cancellation.is_set():
                            raise InterruptedError("Test cancelled")
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("Test timed out")
                        # Wake periodically to enforce cancellation and timeout even when the command is silent.
                        for _, _events in selector.select(min(remaining, 0.05)):
                            chunk = os.read(process.stdout.fileno(), 65536)
                            if not chunk:
                                selector.unregister(process.stdout)
                            # Keep draining excess output so a full pipe cannot stall the child.
                            available = self.output_limit - len(output)
                            truncated |= len(chunk) > available
                            output.extend(chunk[:available])
            finally:
                try:
                    # On timeout, cancellation, or normal exit, kill any remaining members of the new process group.
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        return {"exit_code": process.returncode, "output": output.decode(errors="replace"), "truncated": truncated}


class ReadFile(Tool):
    name = "read_file"
    description = "Read a text file inside the workspace."
    inputs = {"path": {"type": "string", "description": "Workspace-relative file path"}}
    output_type = "object"

    def __init__(self, sandbox):
        super().__init__()
        self.sandbox = sandbox

    def forward(self, path: str) -> dict:
        return self.sandbox.read_file(path)


class RunTest(Tool):
    name = "run_test"
    description = "Run a configured test command by name."
    inputs = {"command": {"type": "string", "description": "Configured test command name"}}
    output_type = "object"

    def __init__(self, sandbox):
        super().__init__()
        self.sandbox = sandbox
        self.description += " Available commands: " + ", ".join(sandbox.commands)

    def forward(self, command: str) -> dict:
        return self.sandbox.run_test(command)


class WriteFile(Tool):
    name = "write_file"
    description = "Request approval to write a UTF-8 workspace file."
    inputs = {
        "path": {"type": "string", "description": "Workspace-relative path"},
        "text": {"type": "string", "description": "Full replacement content"},
    }
    output_type = "object"

    def forward(self, path: str, text: str) -> dict:
        raise RuntimeError("A durable approval claim is required")
