"""Project registry and validated project configuration."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class Project:
    id: int; name: str; channel_id: int | None; kind: str; workdir: str
    ssh_host: str | None = None; ssh_user: str | None = None; ssh_port: int | None = None
    ssh_key: str | None = None; model: str | None = None; sandbox: str = "workspace-write"
    approval_policy: str = "on-request"; reasoning_effort: str = "medium"
    goal: str | None = None; idle_minutes: int = 30; paused: bool = False

    @classmethod
    def from_row(cls, row): return row_to_project(row)


def row_to_project(row):
    if not row: return None
    data = dict(row)
    data["paused"] = bool(data.get("paused"))
    allowed = {field for field in Project.__dataclass_fields__}
    return Project(**{key: value for key, value in data.items() if key in allowed})


class ProjectRegistry:
    def __init__(self, db, config): self.db, self.config = db, config

    async def by_channel(self, channel_id): return row_to_project(await self.db.fetchone("SELECT * FROM projects WHERE channel_id=?", (channel_id,)))
    async def by_name(self, name): return row_to_project(await self.db.fetchone("SELECT * FROM projects WHERE name=?", (name,)))
    async def all(self): return [row_to_project(r) for r in await self.db.fetchall("SELECT * FROM projects ORDER BY name")]

    async def add(self, name, kind, workdir, channel_id=None, **kwargs):
        if kind not in ("local", "ssh"): raise ValueError("kind must be local or ssh")
        path = self.config.validate_workdir(workdir) if kind == "local" else Path(workdir).as_posix()
        if kind == "ssh" and not kwargs.get("ssh_host"): raise ValueError("ssh_host is required for SSH projects")
        await self.db.execute("""INSERT INTO projects(name,channel_id,kind,workdir,ssh_host,ssh_user,ssh_port,ssh_key,model,sandbox,approval_policy,reasoning_effort,goal,idle_minutes)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (name, channel_id, kind, str(path), kwargs.get("ssh_host"), kwargs.get("ssh_user"), kwargs.get("ssh_port"), kwargs.get("ssh_key"), kwargs.get("model"), kwargs.get("sandbox", self.config.default_sandbox), kwargs.get("approval_policy", self.config.default_approval), kwargs.get("reasoning_effort", "medium"), kwargs.get("goal"), kwargs.get("idle_minutes", self.config.idle_shutdown_minutes)))
        return await self.by_name(name)

    async def update_settings(self, project_id, *, model=None, reasoning_effort=None):
        project = await self.db.fetchone("SELECT * FROM projects WHERE id=?", (project_id,))
        if not project:
            raise ValueError("Project not found")
        new_model = project["model"] if model is None else model
        new_effort = project["reasoning_effort"] if reasoning_effort is None else reasoning_effort
        await self.db.execute("UPDATE projects SET model=?, reasoning_effort=? WHERE id=?", (new_model, new_effort, project_id))
        return await self.by_name(project["name"])

    async def set_goal(self, project_id, goal):
        await self.db.execute("UPDATE projects SET goal=? WHERE id=?", (goal, project_id))
        row = await self.db.fetchone("SELECT name FROM projects WHERE id=?", (project_id,))
        return await self.by_name(row["name"]) if row else None
