"""A per-project FIFO worker and persistent Codex thread."""
from __future__ import annotations
import asyncio
from dataclasses import dataclass
import discord
from appserver import AppServerClient
from runners import LocalRunner, SSHRunner

@dataclass
class Task:
    prompt: str
    author_id: int
    status_message: object | None = None

class ProjectSession:
    def __init__(self, project, channel, db, config):
        self.project, self.channel, self.db, self.config = project, channel, db, config
        self.client = None; self.thread_id = None; self.current = None
        self.queue = asyncio.Queue(maxsize=50); self._done = asyncio.Event(); self._done.set()
        self._worker_task = asyncio.create_task(self._worker()); self._response = []; self._last_action = "starting"
    @property
    def busy(self): return self.current is not None
    async def submit(self, prompt, author_id):
        if self.project.paused: raise RuntimeError("This project is paused")
        task = Task(prompt, author_id)
        try: self.queue.put_nowait(task)
        except asyncio.QueueFull: raise RuntimeError("Project queue is full")
        await self.db.execute("INSERT INTO queue(project_id,prompt,author_id) VALUES(?,?,?)", (self.project.id, prompt, author_id))
        return task
    def _runner(self):
        p = self.project
        if p.kind == "ssh": return SSHRunner(p.ssh_host, p.workdir, self.config.ssh_codex_bin, p.ssh_user, p.ssh_port, p.ssh_key)
        return LocalRunner(p.workdir, self.config.codex_bin)
    async def _ensure_client(self):
        if self.client and self.client.proc and self.client.proc.returncode is None: return
        self.client = AppServerClient(self._runner(), self._event, self._approval); await self.client.start()
        stored = await self.db.fetchone("SELECT codex_thread_id FROM threads WHERE project_id=? AND is_active=1 ORDER BY id DESC LIMIT 1", (self.project.id,))
        if stored:
            self.thread_id = stored["codex_thread_id"]; await self.client.request("thread/resume", {"threadId": self.thread_id})
        else:
            params = {"cwd": self.project.workdir}
            if self.project.model: params["model"] = self.project.model
            if self.project.goal: params["baseInstructions"] = self.project.goal
            result = await self.client.request("thread/start", params); self.thread_id = result["thread"]["id"]
            await self.db.execute("INSERT INTO threads(project_id,codex_thread_id) VALUES(?,?)", (self.project.id, self.thread_id))
    async def _worker(self):
        while True:
            task = await self.queue.get(); self.current = task; self._response = []; self._done.clear()
            try:
                task.status_message = await self.channel.send(f"Working on your Codex task for `{self.project.name}`...")
                await self._ensure_client()
                prompt = task.prompt
                if self.project.goal:
                    prompt = ("Persistent project goal:\n" + self.project.goal +
                              "\n\nApply this goal while working on the following task.\n" + task.prompt)
                turn = {"threadId": self.thread_id, "input": [{"type": "text", "text": prompt}]}
                if self.project.model: turn["model"] = self.project.model
                if self.project.reasoning_effort: turn["effort"] = self.project.reasoning_effort
                await self.client.request("turn/start", turn)
                await asyncio.wait_for(self._done.wait(), self.config.turn_timeout_minutes * 60)
                from render import send_long
                if task.status_message:
                    await task.status_message.edit(content="Codex finished.")
                await send_long(self.channel, f"<@{task.author_id}>\n{''.join(self._response) or 'Codex completed without a text response.'}")
                await self.db.execute("UPDATE queue SET status='done' WHERE project_id=? AND prompt=? AND status='pending'", (self.project.id, task.prompt))
            except asyncio.CancelledError: raise
            except Exception as exc:
                if task.status_message:
                    await task.status_message.edit(content="Codex task failed.")
                await self.channel.send(f"<@{task.author_id}> Codex error: `{str(exc)[:1500]}`")
                await self.db.execute("UPDATE queue SET status='failed' WHERE project_id=? AND prompt=? AND status='pending'", (self.project.id, task.prompt))
            finally: self.current = None; self.queue.task_done()
    async def _event(self, method, params):
        if method == "item/agentMessage/delta": self._response.append(params.get("delta", ""))
        elif method == "item/started": self._last_action = str(params.get("item", "running"))[:180]
        elif method == "turn/completed": self._done.set()
        elif method == "_process/exited" and self.current: self._done.set()
    async def _approval(self, request_id, method, params):
        decision = asyncio.get_running_loop().create_future()
        session = self

        class ApprovalView(discord.ui.View):
            def __init__(self): super().__init__(timeout=300)
            async def interaction_check(self, interaction):
                if interaction.user.id != session.config.owner_id:
                    await interaction.response.send_message("Unauthorized.", ephemeral=True)
                    return False
                return True
            async def choose(self, interaction, value):
                if not decision.done(): decision.set_result({"decision": value})
                await interaction.response.edit_message(content=f"Approval decision: {value}", view=None)
                self.stop()
            @discord.ui.button(label="Approve", style=discord.ButtonStyle.success)
            async def approve(self, interaction, button): await self.choose(interaction, "accept")
            @discord.ui.button(label="Approve for session", style=discord.ButtonStyle.primary)
            async def approve_session(self, interaction, button): await self.choose(interaction, "acceptForSession")
            @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger)
            async def deny(self, interaction, button): await self.choose(interaction, "decline")

        await self.channel.send(f"<@{self.config.owner_id}> Approval required for `{method}`.", view=ApprovalView())
        try: return await asyncio.wait_for(decision, 300)
        except asyncio.TimeoutError: return {"decision": "decline"}
    async def stop(self):
        if self.client and self.current and self.thread_id: await self.client.request("turn/interrupt", {"threadId": self.thread_id})
    async def new_thread(self):
        await self.db.execute("UPDATE threads SET is_active=0 WHERE project_id=?", (self.project.id,))
        self.thread_id = None
        if self.client: await self.client.close(); self.client = None
    async def close(self):
        self._worker_task.cancel()
        try: await self._worker_task
        except asyncio.CancelledError: pass
        if self.client: await self.client.close()
