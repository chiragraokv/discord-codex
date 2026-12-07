"""Process runners. Both local and SSH targets expose identical stdio."""
from __future__ import annotations

import asyncio
import shlex


class Runner:
    async def spawn(self):
        raise NotImplementedError


class LocalRunner(Runner):
    def __init__(self, workdir, codex_bin="codex"):
        self.workdir, self.codex_bin = str(workdir), codex_bin

    async def spawn(self):
        return await asyncio.create_subprocess_exec(
            self.codex_bin, "app-server", cwd=self.workdir,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=10 * 1024 * 1024)


class SSHRunner(Runner):
    def __init__(self, host, workdir, codex_bin="codex", user=None, port=None, key=None):
        self.host, self.workdir, self.codex_bin = host, str(workdir), codex_bin
        self.user, self.port, self.key = user, port, key

    async def spawn(self):
        destination = f"{self.user}@{self.host}" if self.user else self.host
        remote = f"cd {shlex.quote(self.workdir)} && {shlex.quote(self.codex_bin)} app-server"
        # Override an interactive SSH alias's RemoteCommand. The app-server
        # protocol must receive the command below over stdin/stdout directly.
        args = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "RemoteCommand=none", "-o", "ServerAliveInterval=30"]
        if self.port: args += ["-p", str(self.port)]
        if self.key: args += ["-i", str(self.key)]
        args += [destination, f"bash -lc {shlex.quote(remote)}"]
        return await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=10 * 1024 * 1024)
