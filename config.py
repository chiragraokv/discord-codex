"""Environment-backed configuration for the Discord controller."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int = 0) -> int:
    return int(os.getenv(name, str(default)))


@dataclass(frozen=True)
class Config:
    token: str
    owner_id: int
    guild_id: int
    db_path: Path
    allowed_roots: tuple[Path, ...]
    projects_category_id: int = 0
    log_channel_id: int = 0
    codex_bin: str = "codex"
    ssh_codex_bin: str = "codex"
    default_sandbox: str = "workspace-write"
    default_approval: str = "on-request"
    turn_timeout_minutes: int = 30
    idle_shutdown_minutes: int = 30
    max_attachment_mb: int = 25
    max_download_mb: int = 25

    @classmethod
    def from_env(cls) -> "Config":
        token = os.getenv("DISCORD_BOT_TOKEN", "")
        if not token:
            raise RuntimeError("Missing DISCORD_BOT_TOKEN in .env")
        roots = tuple(Path(p).expanduser().resolve() for p in os.getenv("ALLOWED_ROOTS", "").split(",") if p.strip())
        return cls(token, _int("DISCORD_OWNER_ID"), _int("DISCORD_GUILD_ID"),
                   Path(os.getenv("DB_PATH", "./data/bot.sqlite3")).expanduser(), roots,
                   _int("DISCORD_PROJECTS_CATEGORY_ID"), _int("DISCORD_LOG_CHANNEL_ID"),
                   os.getenv("CODEX_BIN", "codex"), os.getenv("SSH_CODEX_BIN", "codex"),
                   os.getenv("DEFAULT_SANDBOX", "workspace-write"), os.getenv("DEFAULT_APPROVAL", "on-request"),
                   _int("TURN_TIMEOUT_MINUTES", 30),
                   _int("IDLE_SHUTDOWN_MINUTES", 30),
                   _int("MAX_ATTACHMENT_MB", 25), _int("MAX_DOWNLOAD_MB", 25))

    def validate_workdir(self, workdir: str) -> Path:
        path = Path(workdir).expanduser().resolve()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError(f"Working directory does not exist: {path}")
        if self.allowed_roots and not any(path == root or root in path.parents for root in self.allowed_roots):
            raise ValueError(f"Working directory is outside ALLOWED_ROOTS: {path}")
        return path
