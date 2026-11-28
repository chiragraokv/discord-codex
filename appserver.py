"""JSON-lines Codex app-server client with one reader for every message kind."""
from __future__ import annotations

import asyncio
import itertools
import json


class AppServerClient:
    def __init__(self, runner, on_event=None, on_server_request=None):
        self.runner, self.on_event = runner, on_event or self._noop
        self.on_server_request = on_server_request or self._deny
        self._ids = itertools.count(1); self._pending = {}; self.proc = None
        self._reader = None; self._stderr = None

    async def _noop(self, method, params): pass
    async def _deny(self, request_id, method, params):
        return {"decision": "decline"}

    async def start(self):
        self.proc = await self.runner.spawn()
        self._reader = asyncio.create_task(self._read_loop())
        self._stderr = asyncio.create_task(self._drain_stderr())
        await self.request("initialize", {"clientInfo": {"name": "discord_codex_bot", "title": "Discord Codex Bot", "version": "0.2.0"}})
        await self.notify("initialized", {})

    async def _send(self, obj):
        if not self.proc or not self.proc.stdin: raise RuntimeError("app-server is not running")
        self.proc.stdin.write((json.dumps(obj) + "\n").encode()); await self.proc.stdin.drain()

    async def request(self, method, params=None, timeout=60):
        rid = next(self._ids); fut = asyncio.get_running_loop().create_future(); self._pending[rid] = fut
        await self._send({"method": method, "id": rid, "params": params or {}})
        return await asyncio.wait_for(fut, timeout)

    async def notify(self, method, params=None): await self._send({"method": method, "params": params or {}})

    async def _read_loop(self):
        try:
            while True:
                line = await self.proc.stdout.readline()
                if not line: break
                try: msg = json.loads(line)
                except json.JSONDecodeError: continue
                if "method" in msg and "id" in msg:
                    asyncio.create_task(self._handle_request(msg))
                elif "method" in msg:
                    await self.on_event(msg["method"], msg.get("params", {}))
                elif "id" in msg:
                    future = self._pending.pop(msg["id"], None)
                    if future and not future.done():
                        if "error" in msg: future.set_exception(RuntimeError(str(msg["error"])))
                        else: future.set_result(msg.get("result"))
        finally:
            error = RuntimeError("app-server exited")
            for future in self._pending.values():
                if not future.done(): future.set_exception(error)
            self._pending.clear()
            await self.on_event("_process/exited", {})

    async def _handle_request(self, msg):
        try:
            result = await self.on_server_request(msg["id"], msg["method"], msg.get("params", {}))
            await self._send({"id": msg["id"], "result": result})
        except Exception as exc:
            await self._send({"id": msg["id"], "error": {"code": -32000, "message": str(exc)}})

    async def _drain_stderr(self):
        if self.proc.stderr:
            while await self.proc.stderr.readline(): pass

    async def close(self):
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try: await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError: self.proc.kill(); await self.proc.wait()
        for task in (self._reader, self._stderr):
            if task and not task.done(): task.cancel()
