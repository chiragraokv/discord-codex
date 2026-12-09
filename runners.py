"""Process runners. Both local and SSH targets expose identical stdio."""
from __future__ import annotations

import asyncio
import shlex
from pathlib import Path


class Runner:
    async def spawn(self):
        raise NotImplementedError

    async def upload_bytes(self, data: bytes, remote_path: str):
        raise NotImplementedError

    async def download_bytes(self, remote_path: str) -> bytes:
        raise NotImplementedError


class LocalRunner(Runner):
    def __init__(self, workdir, codex_bin="codex"):
        self.workdir, self.codex_bin = str(workdir), codex_bin

    async def spawn(self):
        return await asyncio.create_subprocess_exec(
            self.codex_bin, "app-server", cwd=self.workdir,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=10 * 1024 * 1024)

    async def upload_bytes(self, data: bytes, remote_path: str):
        path = Path(remote_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    async def download_bytes(self, remote_path: str) -> bytes:
        return Path(remote_path).read_bytes()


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

    def _ssh_args(self):
        destination = f"{self.user}@{self.host}" if self.user else self.host
        args = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "RemoteCommand=none"]
        if self.port: args += ["-p", str(self.port)]
        if self.key: args += ["-i", str(self.key)]
        return args, destination

    async def upload_bytes(self, data: bytes, remote_path: str):
        args, destination = self._ssh_args()
        quoted = shlex.quote(str(remote_path))
        process = await asyncio.create_subprocess_exec(
            *args, destination, f"mkdir -p $(dirname -- {quoted}) && cat > {quoted}",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        _, stderr = await process.communicate(data)
        if process.returncode != 0:
            raise RuntimeError(f"SSH upload failed: {stderr.decode(errors='replace')[:500]}")

    async def download_bytes(self, remote_path: str) -> bytes:
        args, destination = self._ssh_args()
        quoted = shlex.quote(str(remote_path))
        process = await asyncio.create_subprocess_exec(
            *args, destination, f"cat -- {quoted}",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        data, stderr = await process.communicate()
        if process.returncode != 0:
            raise FileNotFoundError(stderr.decode(errors='replace')[:500])
        return data
