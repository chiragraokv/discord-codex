# Codex x Discord: Multi-Project Remote Control

**Project planner and technical design**
Status: Planning, v0.1 prototype exists (`/ping`, `/ask`)

---

## 1. Vision

Control OpenAI Codex from Discord, one channel per project. You type a task in `#project-foo`, Codex runs in that project's folder (on your host machine or on a remote server over SSH), streams progress back into the channel, asks for approval when needed, and pings you when it's done.

**Mental model:**

| Discord concept | Maps to |
|---|---|
| Server (guild) | Your personal "mission control" |
| Category `Projects` | Group of all project channels |
| Channel `#my-api` | One project (working directory + target machine + Codex thread) |
| Message in channel | A task / follow-up for Codex |
| Discord thread (optional) | A separate, parallel Codex conversation within the same project |
| Button on a message | Approve / deny a command or file change |

---

## 2. Goals and Non-Goals

### Goals
1. One Discord channel is bound to exactly one project (path + machine).
2. Tasks run either **locally** (on the machine running the bot) or on a **remote server via SSH**.
3. Conversations persist: follow-up messages continue the same Codex thread, even after the bot restarts.
4. Live progress updates (not just a final answer), plus completion notifications.
5. Safe by default: owner-only, sandboxed, approvals surfaced in Discord.
6. Easy project management from Discord itself (`/project add`, `/project list`, ...).
7. Be able to open the same project later in VS Code and continue the work.

### Non-Goals (for now)
- Multi-user access or team permissions (owner-only is a deliberate security choice).
- Replacing VS Code. Discord is a remote control, not an IDE.
- Hosting Codex in the cloud. It runs on your machines.
- Driving the VS Code Codex extension's internal process (see Section 5.4).

---

## 3. Problems with the Current Prototype

The existing `bot.py` is a good proof of concept. These are the gaps this plan closes:

| # | Current behavior | Problem | Fix |
|---|---|---|---|
| 1 | Spawns a new `codex app-server` for every `/ask` | Slow, no memory between asks, thread is thrown away | Long-lived app-server per project; persist and resume `thread_id` |
| 2 | `read_response()` discards any message whose `id` doesn't match | Notifications arriving in between are silently lost | Single background reader loop that dispatches responses, notifications, and server requests |
| 3 | Server-initiated requests (approvals) are ignored | Codex can hang waiting for approval | Handle approval requests and show Discord buttons |
| 4 | Only `agentMessage/delta` collected | No visibility into commands run, files edited, errors | Handle `item/*` events and show a progress feed |
| 5 | Single global working directory | Cannot work on multiple projects | Project registry: channel -> project config |
| 6 | Only local execution | Cannot target servers | `SSHRunner` that pipes app-server stdio through `ssh` |
| 7 | Response truncated to 1800 chars | Loses most of the answer | Chunk into several messages or attach as `.md` file |
| 8 | 300 s hard timeout, replies via interaction followup | Followup webhooks expire after 15 min; long tasks die | Send via channel messages (bot token), configurable watchdog instead of fixed timeout |
| 9 | Slash command only | Awkward for chatting | Plain messages in a project channel = tasks; slash commands for control |
| 10 | No concurrency control | Two tasks could collide in one repo | One active turn per project, others queued |
| 11 | No persistence | Restart loses all state | SQLite for channels, threads, queue, audit log |

---

## 4. Requirements

### 4.1 Functional

**Project management**
- F1. Register a project: name, target (`local` or `ssh`), working directory, optional host/user/key, model, sandbox mode, approval policy.
- F2. Bind a project to a Discord channel (create a new one under a category, or bind an existing channel).
- F3. List, edit, pause, and remove projects.

**Chatting and tasks**
- F4. Any message from the owner in a project channel starts or continues a Codex turn.
- F5. If a turn is running, new messages are queued (or can steer the turn, if supported) and the user is told.
- F6. `/stop` interrupts the current turn.
- F7. `/new` starts a fresh Codex thread for the project; `/resume` lists and resumes previous threads.
- F8. Optional: `/task` in a channel opens a Discord thread, which gets its own Codex thread (parallel work).

**Feedback**
- F9. Stream progress: current action (running command, editing file), partial agent text, final answer.
- F10. Post a final summary including changed files and a short diff stat.
- F11. Mention the owner on completion, error, or when approval is needed.
- F12. Long outputs are split or attached as files.

**Approvals**
- F13. When Codex requests approval (run command, apply patch), show a message with **Approve**, **Approve for session**, **Deny** buttons. Only the owner can press them.
- F14. Per-project approval policy configurable (strict, on-request, never) with a clear warning for risky modes.

**Utilities**
- F15. `/status` (running/idle, queue length, thread id, target, git branch).
- F16. `/git status`, `/git diff` (read-only helpers run through the same runner).
- F17. `/config` to change model, sandbox, approval policy per project.
- F18. Scheduled digests (optional): daily summary of git activity or open threads per project.

### 4.2 Non-Functional
- **Security:** owner-only, guild-locked, least-privilege sandbox, no secrets in Discord, audit log.
- **Reliability:** auto-restart, reconnect SSH, resume threads after crash.
- **Observability:** structured logs, a `#bot-logs` channel for errors, `/debug` command.
- **Portability:** works on Linux/macOS/Windows hosts; remote targets are Linux.
- **Simplicity:** single Python process, SQLite, no external services.

---

## 5. Architecture

### 5.1 Overview

```
                         Discord
                            |
                  (gateway + REST, bot token)
                            |
                 +----------v-----------+
                 |      Discord Bot      |   discord.py
                 |  (commands, buttons,  |
                 |   message routing)    |
                 +----------+-----------+
                            |
                 +----------v-----------+
                 |   Project Manager     |   registry + SQLite
                 |  channel -> Session   |
                 +----------+-----------+
                            |
              one Session per project (queue + state)
                            |
                 +----------v-----------+
                 |   AppServerClient     |   JSON-RPC over stdio
                 | (reader loop, request |
                 |  futures, events)     |
                 +-----+----------+-----+
                       |          |
              +--------v--+   +---v-----------+
              | LocalRunner|   |   SSHRunner   |
              | spawn      |   | ssh -T host   |
              | codex      |   |  'cd dir &&   |
              | app-server |   |   codex       |
              +-----+------+   |   app-server' |
                    |          +---+-----------+
              Host machine         |
              (project folders)    Remote servers
                                   (project folders)
```

### 5.2 Key design decision: SSH carries the stdio

`codex app-server` speaks JSON-RPC over stdin/stdout. That means the remote case needs no new protocol: run the same command through SSH and treat the SSH process's stdin/stdout exactly like the local process's.

```
LocalRunner  command: ["codex", "app-server"]                       cwd=<workdir>
SSHRunner    command: ["ssh", "-T", "-o", "ServerAliveInterval=30",
                       "user@host", "bash -lc 'cd /srv/app && codex app-server'"]
```

Everything above the runner (client, sessions, Discord UI) is identical for local and remote projects.

### 5.3 Components

| Component | Responsibility |
|---|---|
| `bot.py` | Entry point, Discord client setup, command sync, lifecycle |
| `commands/` | Slash commands: `project`, `status`, `stop`, `new`, `resume`, `config`, `git` |
| `router.py` | `on_message` handler: channel -> project -> session; owner check |
| `projects.py` | Project registry (load/save), channel binding, validation |
| `session.py` | Per-project state machine: idle/running, FIFO queue, current turn, thread id |
| `appserver.py` | `AppServerClient`: spawn via runner, reader loop, `request()`, event dispatch |
| `runners.py` | `LocalRunner`, `SSHRunner` (same interface) |
| `render.py` | Turn events -> Discord messages (progress feed, final answer, chunking, file attach) |
| `approvals.py` | Build approval views (buttons), resolve the pending JSON-RPC request |
| `db.py` | SQLite access (projects, threads, queue, audit) |
| `config.py` | `.env` + defaults + validation |

### 5.4 About VS Code SSH

You mentioned working via a VS Code SSH setup. Important points:

- The VS Code Codex extension runs its **own** Codex process inside VS Code. A separate bot cannot safely attach to that process or "type into" it.
- The clean way to get the same workflow is to have the bot run Codex **in the same folders** (over SSH) that you open in VS Code Remote-SSH. Both tools then operate on the same files.
- Codex keeps session history on the machine where it runs (under `~/.codex`). So a thread started from Discord can generally be resumed later with `codex resume` in a terminal on that machine. Verify exact behavior on your Codex version.
- Practical rule: **avoid having Discord and VS Code edit the same repo at the same instant.** Use `/status` to see whether a turn is running, and use git branches per task for safety.

### 5.5 Process lifecycle

- **Lazy start:** app-server for a project starts on first message.
- **Idle timeout:** shut it down after N minutes of inactivity (default 30) to free resources; restart and `thread/resume` on next message.
- **Crash handling:** if the process exits mid-turn, mark the turn failed, post the error, and restart on next message.
- **SSH drop:** same as crash; the thread's history is on the remote disk, so resume works.

---

## 6. Codex App Server Protocol Notes

The prototype already uses these. Confirm exact names and fields against your installed version by generating the schema:

```bash
codex app-server generate-ts --out ./schema
# or
codex app-server generate-json-schema --out ./schema
```

**Message kinds on the stdout stream** (one JSON object per line):

| Kind | Shape | How to handle |
|---|---|---|
| Response | has `id`, and `result` or `error` | Resolve the matching pending future |
| Notification | has `method`, no `id` | Dispatch to the event handler |
| Server request | has `method` **and** `id` | Needs a reply from us (this is how approvals arrive) |

**Requests the bot sends:**

| Method | Purpose |
|---|---|
| `initialize` then `initialized` | Handshake (already implemented) |
| `thread/start` | New conversation; pass `cwd`, model, sandbox, approval policy if supported |
| `thread/resume` | Continue a stored thread by id |
| `turn/start` | Send a prompt on a thread |
| `turn/interrupt` | Stop the running turn (for `/stop`) |

**Events the bot should handle:**

| Event | Use in UI |
|---|---|
| `item/agentMessage/delta` | Stream assistant text |
| `item/started` / `item/completed` | Show "running `npm test`", "edited `src/app.py`" |
| `turn/completed` | Finish: post summary, notify owner, start next queued task |
| Approval requests (command execution, file change) | Show buttons, reply with the decision |
| Errors / warnings | Post to channel, log |

> Treat approval decision values (for example accept / accept for session / decline / cancel) and field names as "to be verified" from the generated schema before coding Phase 3.

---

## 7. Data Model (SQLite)

```sql
CREATE TABLE projects (
  id              INTEGER PRIMARY KEY,
  name            TEXT UNIQUE NOT NULL,
  channel_id      INTEGER UNIQUE,            -- Discord channel
  kind            TEXT NOT NULL,             -- 'local' | 'ssh'
  workdir         TEXT NOT NULL,             -- absolute path on the target
  ssh_host        TEXT,                      -- alias from ~/.ssh/config preferred
  ssh_user        TEXT,
  ssh_port        INTEGER,
  model           TEXT,
  sandbox         TEXT DEFAULT 'workspace-write',
  approval_policy TEXT DEFAULT 'on-request',
  idle_minutes    INTEGER DEFAULT 30,
  paused          INTEGER DEFAULT 0,
  created_at      TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE threads (
  id          INTEGER PRIMARY KEY,
  project_id  INTEGER NOT NULL REFERENCES projects(id),
  codex_thread_id TEXT NOT NULL,
  discord_thread_id INTEGER,                 -- if bound to a Discord thread
  title       TEXT,
  is_active   INTEGER DEFAULT 1,
  created_at  TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE queue (
  id          INTEGER PRIMARY KEY,
  project_id  INTEGER NOT NULL,
  prompt      TEXT NOT NULL,
  author_id   INTEGER NOT NULL,
  status      TEXT DEFAULT 'pending',        -- pending|running|done|failed|cancelled
  created_at  TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE audit (
  id          INTEGER PRIMARY KEY,
  ts          TEXT DEFAULT CURRENT_TIMESTAMP,
  project_id  INTEGER,
  actor_id    INTEGER,
  action      TEXT,                          -- task|approve|deny|stop|config|...
  detail      TEXT
);
```

SSH credentials are **not** stored in the database. Use `~/.ssh/config` host aliases and key files or an agent.

---

## 8. Discord UX Design

### 8.1 Server layout

```
CONTROL (category)
  #bot-logs        errors, startup, SSH failures
  #bot-admin       /project add, /project list
PROJECTS (category)
  #my-api          local, /home/me/code/my-api
  #website         ssh: prod-box:/srv/website
  #ml-experiments  ssh: gpu-server:/data/exp
```

Make the whole server private. Only you (and the bot) have access.

### 8.2 Command set

| Command | Description |
|---|---|
| `/project add` | Register project (name, target, path, host...) and create/bind channel |
| `/project list` | Show all projects, targets, state |
| `/project edit` | Change path, host, model, sandbox, approval policy |
| `/project remove` | Unbind and delete registration (never deletes files) |
| `/project pause` / `resume` | Temporarily block tasks |
| `/status` | State of this channel's project |
| `/stop` | Interrupt the running turn |
| `/new` | Start a new Codex thread |
| `/resume` | Pick a previous thread (autocomplete) |
| `/queue` | Show or clear queued tasks |
| `/config` | Model, sandbox, approval policy for this project |
| `/git status` / `/git diff` | Read-only repo helpers |
| `/ping` | Existing health check, now also reports connected projects |

Plain text in a project channel: **a task**. Prefix with `//` to have the bot ignore a message (for your own notes).

### 8.3 Message flow for one task

1. You write: "Add rate limiting to the login endpoint and update tests."
2. Bot adds a reaction (hourglass) and replies with a **status message**: `Working... (thread abc123)`.
3. The status message is edited every ~2 seconds with the latest action: `Running: pytest tests/auth` / `Editing: api/login.py`.
4. If approval is needed: a new message with the command or diff summary and buttons; the owner is mentioned.
5. On completion: the status message is finalized, then the final answer is posted (chunked or attached), plus `git diff --stat`.
6. The next queued task, if any, starts.

### 8.4 Discord constraints to design around

- Message limit: 2000 characters; embed description 4096. Split on paragraph boundaries; use code fences carefully across chunks; fall back to a `.md` attachment above ~6000 characters.
- Rate limits: editing a message too often gets throttled. Batch edits to roughly one every 1.5 to 2 seconds.
- Interaction tokens expire after 15 minutes. Long tasks must report through normal channel messages, not slash command followups.
- Reading normal messages requires the **Message Content** privileged intent (enable in the Developer Portal; the prototype uses `Intents.none()`).

---

## 9. Security Model

This bot can run commands on your machines from a chat app, so treat it as high-risk software.

| Risk | Mitigation |
|---|---|
| Someone else gains access to the channel | Private server; strict `OWNER_ID` check on every message, command, and button; ignore all other users |
| Bot token leaked | `.env` outside the repo, never logged; rotate immediately if exposed |
| Codex executes destructive commands | Default sandbox `workspace-write`; approval policy `on-request`; avoid `danger-full-access`; work on git branches |
| Prompt injection via repo content or web pages | Keep approvals on for network access and for commands outside the workspace; read diffs before approving |
| Over-permissive SSH | Dedicated SSH key for the bot; non-root remote user; `~/.ssh/config` with `IdentitiesOnly yes`; strict host key checking; limit the key with `from=` restrictions where practical |
| Secrets pasted into chat | Warn in docs; scrub obvious secret patterns from logs; never echo environment variables |
| Path escape | Validate each project `workdir` is an absolute path in an allowlist of roots |
| Runaway tasks | Per-turn watchdog (default 30 min, configurable), `/stop`, max queue length |
| Audit | Record every task, approval, config change in `audit` table |

**Rule of thumb:** a project in `danger-full-access` + `never ask` mode should require a typed confirmation in `/config` and show a persistent warning in the channel topic.

---

## 10. Configuration

### 10.1 `.env`

```env
DISCORD_BOT_TOKEN=...
DISCORD_OWNER_ID=123456789012345678
DISCORD_GUILD_ID=123456789012345678
DISCORD_PROJECTS_CATEGORY_ID=123456789012345678
DISCORD_LOG_CHANNEL_ID=123456789012345678

DB_PATH=./data/bot.sqlite3
ALLOWED_ROOTS=/home/me/code,/srv
DEFAULT_SANDBOX=workspace-write
DEFAULT_APPROVAL=on-request
TURN_TIMEOUT_MINUTES=30
IDLE_SHUTDOWN_MINUTES=30
CODEX_BIN=codex
```

### 10.2 Optional `projects.yaml` (seed file, imported into SQLite on first run)

```yaml
projects:
  - name: my-api
    kind: local
    workdir: /home/me/code/my-api

  - name: website
    kind: ssh
    ssh_host: prod-box          # alias in ~/.ssh/config
    workdir: /srv/website
    sandbox: workspace-write
    approval_policy: on-request

  - name: ml-experiments
    kind: ssh
    ssh_host: gpu-server
    workdir: /data/exp
    model: gpt-5-codex          # example; use whatever your account supports
```

### 10.3 `~/.ssh/config` (on the bot host)

```
Host prod-box
  HostName 203.0.113.10
  User deploy
  IdentityFile ~/.ssh/codexbot_ed25519
  IdentitiesOnly yes
  ServerAliveInterval 30
  ServerAliveCountMax 3
  ControlMaster auto
  ControlPath ~/.ssh/cm-%r@%h:%p
  ControlPersist 10m
```

### 10.4 Remote server prerequisites (each SSH target)

- Codex CLI installed and authenticated (`codex login` or API key) for the same user the bot connects as.
- `codex` is on the PATH for **non-interactive** SSH. A common gotcha: tools installed through nvm or shell profiles are not loaded by `ssh host cmd`. The `bash -lc '...'` wrapper in the runner handles most cases; otherwise set an absolute path in `CODEX_BIN` per project.
- The `workdir` exists and the user can write to it.
- `git` installed (for `/git` helpers and diff summaries).

---

## 11. Code Skeletons

These are shapes, not final code. They show the three structural changes that matter most.

### 11.1 Runner interface

```python
# runners.py
import asyncio, shlex

class Runner:
    async def spawn(self) -> asyncio.subprocess.Process: ...

class LocalRunner(Runner):
    def __init__(self, workdir, codex_bin="codex"):
        self.workdir, self.codex_bin = workdir, codex_bin

    async def spawn(self):
        return await asyncio.create_subprocess_exec(
            self.codex_bin, "app-server",
            cwd=self.workdir,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=10 * 1024 * 1024,
        )

class SSHRunner(Runner):
    def __init__(self, host, workdir, codex_bin="codex"):
        self.host, self.workdir, self.codex_bin = host, workdir, codex_bin

    async def spawn(self):
        remote = f"cd {shlex.quote(self.workdir)} && {shlex.quote(self.codex_bin)} app-server"
        return await asyncio.create_subprocess_exec(
            "ssh", "-T", "-o", "BatchMode=yes", self.host,
            f"bash -lc {shlex.quote(remote)}",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=10 * 1024 * 1024,
        )
```

### 11.2 App-server client with a single reader loop

```python
# appserver.py
import asyncio, json, itertools

class AppServerClient:
    def __init__(self, runner, on_event, on_server_request):
        self.runner = runner
        self.on_event = on_event                  # async (method, params)
        self.on_server_request = on_server_request  # async (id, method, params) -> result
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self.proc = None

    async def start(self):
        self.proc = await self.runner.spawn()
        self._reader = asyncio.create_task(self._read_loop())
        self._stderr = asyncio.create_task(self._drain_stderr())
        await self.request("initialize", {"clientInfo": {
            "name": "discord_codex_bot", "title": "Discord Codex Bot", "version": "0.2.0"}})
        await self.notify("initialized", {})

    async def _send(self, obj):
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method, params, timeout=60):
        rid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self._send({"method": method, "id": rid, "params": params})
        return await asyncio.wait_for(fut, timeout)

    async def notify(self, method, params):
        await self._send({"method": method, "params": params})

    async def _read_loop(self):
        try:
            while True:
                line = await self.proc.stdout.readline()
                if not line:
                    break
                msg = json.loads(line)
                if "method" in msg and "id" in msg:          # server request (approval)
                    asyncio.create_task(self._handle_server_request(msg))
                elif "method" in msg:                         # notification
                    await self.on_event(msg["method"], msg.get("params", {}))
                elif "id" in msg:                             # response
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(str(msg["error"])))
                        else:
                            fut.set_result(msg.get("result"))
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("app-server exited"))
            await self.on_event("_process/exited", {})

    async def _handle_server_request(self, msg):
        result = await self.on_server_request(msg["id"], msg["method"], msg.get("params", {}))
        await self._send({"id": msg["id"], "result": result})
```

### 11.3 Session with queue (one turn at a time)

```python
# session.py (sketch)
class ProjectSession:
    def __init__(self, project, channel, db):
        self.project, self.channel, self.db = project, channel, db
        self.client = None
        self.thread_id = None
        self.queue = asyncio.Queue()
        self.current_turn = None
        self.worker = asyncio.create_task(self._worker())

    async def submit(self, prompt, author):
        await self.queue.put(prompt)

    async def _ensure_client(self):
        if self.client and self.client.proc.returncode is None:
            return
        runner = make_runner(self.project)
        self.client = AppServerClient(runner, self._on_event, self._on_approval)
        await self.client.start()
        stored = self.db.active_thread(self.project.id)
        if stored:
            await self.client.request("thread/resume", {"threadId": stored})
            self.thread_id = stored
        else:
            res = await self.client.request("thread/start", {})   # add cwd/model/sandbox per schema
            self.thread_id = res["thread"]["id"]
            self.db.save_thread(self.project.id, self.thread_id)

    async def _worker(self):
        while True:
            prompt = await self.queue.get()
            await self._ensure_client()
            self.current_turn = asyncio.Event()
            await self.client.request("turn/start", {
                "threadId": self.thread_id,
                "input": [{"type": "text", "text": prompt}]})
            await asyncio.wait_for(self.current_turn.wait(), self.timeout)  # set on turn/completed
```

### 11.4 Message router

```python
# bot.py (sketch)
intents = discord.Intents.default()
intents.message_content = True            # also enable in Developer Portal

@bot.event
async def on_message(message):
    if message.author.id != OWNER_ID or message.guild is None:
        return
    if message.content.startswith("//"):
        return
    project = registry.by_channel(message.channel.id)
    if not project:
        return
    session = sessions.get_or_create(project)
    await session.submit(message.content, message.author.id)
```

---

## 12. Project Structure

```
codex-discord/
  README.md
  .env.example
  requirements.txt            # discord.py, python-dotenv, aiosqlite, pyyaml
  projects.example.yaml
  data/                       # sqlite db (gitignored)
  src/
    bot.py
    config.py
    db.py
    projects.py
    router.py
    session.py
    appserver.py
    runners.py
    render.py
    approvals.py
    commands/
      project.py
      control.py              # status, stop, new, resume, queue
      config_cmd.py
      git_cmd.py
  tests/
    fake_appserver.py         # scripted JSON-RPC peer for tests
    test_client.py
    test_render.py
    test_session.py
  deploy/
    codex-discord.service     # systemd unit
    README.md
```

---

## 13. Roadmap

Each phase ends with something usable. Time estimates assume part-time work.

### Phase 0: Prep (about 1 hour)
- [ ] Enable **Message Content** intent in the Discord Developer Portal.
- [ ] Bot invite with permissions: View Channels, Send Messages, Manage Channels, Read Message History, Attach Files, Add Reactions, Use Slash Commands, Create Public/Private Threads.
- [ ] Generate and review the App Server schema (`generate-ts` / `generate-json-schema`).
- [ ] Create the private Discord server, categories, and `#bot-logs`.
- [ ] Create a dedicated SSH key and test `ssh host 'codex --version'` for each server.

### Phase 1: Refactor core (1 to 2 days)
- [ ] Split `bot.py` into modules per Section 12.
- [ ] Implement `AppServerClient` with the reader loop (Section 11.2).
- [ ] Implement `LocalRunner`.
- [ ] Persistent app-server per project; stop re-spawning per request.
- [ ] Remove the 1800-char truncation: chunking helper + file attachment fallback.
- [ ] Send results as channel messages instead of interaction followups.
- **Exit criteria:** two consecutive `/ask` calls in one project share a thread and context.

### Phase 2: Projects and channels (1 to 2 days)
- [ ] SQLite schema and `db.py`.
- [ ] `/project add|list|edit|remove|pause|resume`.
- [ ] Channel creation under the Projects category, or bind existing channel.
- [ ] `on_message` router: chat in a project channel starts tasks.
- [ ] Persist `thread_id` and `thread/resume` on restart.
- [ ] `/status`, `/new`, `/stop`.
- **Exit criteria:** three projects with three channels work independently; restarting the bot keeps conversations.

### Phase 3: Live feedback and approvals (2 to 3 days)
- [ ] Handle `item/*` events; edit a rolling status message (throttled).
- [ ] Final answer rendering + `git diff --stat` summary.
- [ ] Approval requests -> Discord buttons -> JSON-RPC reply.
- [ ] Owner mentions on completion, error, approval needed.
- [ ] Per-project FIFO queue with `/queue`.
- [ ] Turn watchdog replaces the fixed 300 s timeout.
- **Exit criteria:** a multi-step task with one approval completes entirely from Discord, with visible progress.

### Phase 4: SSH targets (2 to 3 days)
- [ ] `SSHRunner` with `bash -lc` wrapper and `BatchMode`.
- [ ] Health check on `/project add` (SSH reachable, `codex` found, workdir exists, git present).
- [ ] Reconnect logic and clear error messages (auth failed, host unreachable, codex not found).
- [ ] Control master config documented.
- [ ] Verify thread resume after a dropped SSH connection.
- **Exit criteria:** a remote project behaves like a local one, including after killing the SSH process mid-turn.

### Phase 5: Hardening (1 to 2 days)
- [ ] Allowlisted roots; path validation.
- [ ] Audit log; `/audit` command (last N actions).
- [ ] `/config` for sandbox, approval, model, with confirmation for risky modes.
- [ ] Idle shutdown; max queue size; rate-limit aware renderer.
- [ ] Errors mirrored to `#bot-logs`.
- [ ] systemd unit; restart on failure.

### Phase 6: Nice-to-haves (ongoing)
- [ ] Discord threads = parallel Codex threads per task.
- [ ] `/git` helpers (status, diff, log, branch).
- [ ] Attach files from Discord into the workdir (images, logs) as task context.
- [ ] Daily digest per project (commits, open threads, failed tasks).
- [ ] Webhook intake (CI failure -> task: "investigate this failure").
- [ ] Branch-per-task mode: auto-create `codex/<slug>` before a task and show a PR-ready summary.
- [ ] `/usage` showing turns per day, durations.
- [ ] Slash command autocomplete for project names, thread history.

---

## 14. Testing Strategy

| Level | What | How |
|---|---|---|
| Unit | Chunking, rendering, queue logic, path validation | pytest |
| Protocol | Client handles interleaved responses, notifications, server requests | `fake_appserver.py` that replays scripted JSON lines |
| Integration (local) | Real `codex app-server` on a scratch repo | Manual + scripted smoke test |
| Integration (SSH) | Real remote host | Use a throwaway VM/container; test SSH drop mid-turn |
| Discord | Buttons, edits, rate limits | A private test guild; manual checklist |
| Failure drills | Kill app-server, kill SSH, restart bot mid-turn, deny approval, `/stop` | Run before declaring each phase done |

### Acceptance checklist (v1.0)
- [ ] Message in `#project-a` runs in project A's folder only.
- [ ] Message in an SSH project runs on that server, not locally.
- [ ] A second message while busy is queued, not lost.
- [ ] Bot restart -> next message continues the previous thread.
- [ ] Approval buttons work and only the owner can use them.
- [ ] Any non-owner message or button press is ignored and logged.
- [ ] A 10,000-character answer is delivered completely.
- [ ] `/stop` halts a running turn within a few seconds.
- [ ] No secrets appear in logs.

---

## 15. Deployment

**Where the bot runs:** one always-on machine. If it is a laptop, remember that sleep disconnects the bot and kills running tasks. A small always-on box or one of your servers is better; the bot then reaches other servers over SSH.

**Process management (Linux example):**

```ini
# deploy/codex-discord.service
[Unit]
Description=Codex Discord Bot
After=network-online.target

[Service]
User=me
WorkingDirectory=/home/me/codex-discord
EnvironmentFile=/home/me/codex-discord/.env
ExecStart=/home/me/codex-discord/.venv/bin/python src/bot.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Run Codex and the bot as a normal user, not root. On macOS use `launchd`; on Windows use Task Scheduler or NSSM.

---

## 16. Risks and Open Questions

| # | Item | Notes / Decision needed |
|---|---|---|
| 1 | Protocol drift | App Server is evolving; pin the Codex version, regenerate the schema on upgrades, keep the client thin |
| 2 | Which machine hosts the bot | Always-on host vs. laptop; affects reliability |
| 3 | Concurrent VS Code and Discord edits | Mitigate via `/status`, branches per task; consider a soft lock file in the workdir |
| 4 | Approval policy defaults | Start strict (`on-request` + `workspace-write`); loosen per project deliberately |
| 5 | Steering a running turn | If the protocol supports it, new messages during a turn could steer instead of queue; decide after reading the schema |
| 6 | Remote auth for Codex | Per-server `codex login` vs. API key via environment; avoid putting keys in the bot's config |
| 7 | Windows remote targets | Out of scope for v1 (Linux/macOS targets only) |
| 8 | Discord message content intent verification | Bots in under 100 servers can enable it freely; fine for a personal server |
| 9 | Large diffs in chat | Attach as `.diff`/`.md` file, never inline |
| 10 | Cost / rate limits of the Codex account | Add `/usage` later; consider per-day task caps |

---

## 17. Quick Start Summary (when v1 is done)

1. Install Codex on the host and each server; log in.
2. Add SSH aliases for servers; test `ssh alias 'codex --version'`.
3. Fill `.env`, run the bot.
4. In `#bot-admin`: `/project add name:my-api kind:local path:/home/me/code/my-api`.
5. In `#website`'s creation: `/project add name:website kind:ssh host:prod-box path:/srv/website`.
6. Go to the project's channel and type a task. Watch the progress, approve when asked, read the summary.
7. Open the same folder in VS Code Remote-SSH whenever you want to review or continue by hand.

---

## 18. Next Step

The best first deliverable is **Phase 1 + Phase 2** together: the refactored client with a persistent app-server, the SQLite project registry, and channel-based routing for local projects. That alone turns the prototype into a usable multi-project tool; SSH and approvals then slot in behind the same interfaces.