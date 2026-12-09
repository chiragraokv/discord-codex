# Codex Discord Controller

Control Codex projects from a private Discord server. Each Discord channel can be bound to one local or SSH project. Messages from the configured owner are sent to Codex, and follow-up messages continue the saved Codex thread.

## Requirements

- Python 3.10+
- A Discord bot application and token
- Codex CLI installed and authenticated on the local machine
- For SSH projects: SSH access to the target machine, with Codex installed there

## Install

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set at least:

```env
DISCORD_BOT_TOKEN=your_bot_token
DISCORD_OWNER_ID=your_discord_user_id
DISCORD_GUILD_ID=your_server_id
DB_PATH=./data/bot.sqlite3
CODEX_BIN=codex
# Command available on SSH targets (usually just `codex`)
SSH_CODEX_BIN=codex
```

`DISCORD_OWNER_ID` is the only Discord user allowed to submit tasks or use commands. Do not commit `.env` or share the bot token. If the token has been exposed, revoke it in the Discord Developer Portal and create a new one.

For local projects, optionally restrict directories with:

```env
ALLOWED_ROOTS=/home/me/code,/srv
```

An empty `ALLOWED_ROOTS` allows any existing local directory that the bot process can access.

## Discord setup

1. Create an application and bot at the Discord Developer Portal.
2. Enable the **Message Content Intent** under Bot settings.
3. Invite the bot to your server with these permissions:
   - View Channels
   - Send Messages
   - Read Message History
   - Add Reactions
   - Use Slash Commands
   - Attach Files (recommended for future long-output handling)
4. Copy your user ID and server ID into `.env`.
5. Keep the server and project channels private.

## Start the bot

From this directory:

```bash
venv/bin/python bot.py
```

The bot synchronizes its slash commands to `DISCORD_GUILD_ID`. On startup it creates the SQLite database configured by `DB_PATH`.

## Register a local project

Create or choose a private Discord text channel, then run this command in that channel:

```text
/project add name:my-api kind:local workdir:/home/me/code/my-api
```

The directory must exist. If `ALLOWED_ROOTS` is configured, it must be inside one of those roots.

Now send an ordinary message in the channel:

```text
Add rate limiting to the login endpoint and update the tests.
```

The bot queues the task, starts Codex, shows a progress message, and posts the final response. A later message in the same channel continues the saved Codex thread.

Messages may include Discord attachments. The bot copies them into the project's
`.discord-attachments/<message-id>/` directory (including for SSH projects) and
adds their paths to the Codex prompt. To retrieve a generated file or image from
the project, the agent can include `DISCORD_UPLOAD: relative/path/to/file` in its
final response and the bot will automatically upload that file or image. The
manual `/download path/to/file` command is also available. Attachment and
download sizes default to 25 MB and can be changed with `MAX_ATTACHMENT_MB` and
`MAX_DOWNLOAD_MB`.

Prefix a message with `//` to make it a personal note that the bot ignores.

## Register an SSH project

Configure an SSH alias in `~/.ssh/config` first. Example:

```sshconfig
Host dev-box
  HostName 203.0.113.10
  User deploy
  IdentityFile ~/.ssh/codexbot_ed25519
  IdentitiesOnly yes
  BatchMode yes
```

Verify that the non-interactive connection works:

```bash
ssh dev-box 'cd /srv/my-api && codex --version'
```

The SSH project runner changes to `workdir` itself and starts `codex app-server`.
Do not rely on an interactive `RemoteCommand` or `RequestTTY yes` for the bot
connection. If the remote Codex executable is not on `PATH`, set
`SSH_CODEX_BIN` to its remote absolute path; `CODEX_BIN` is used only for local
projects.

Register it in Discord:

```text
/project add name:remote-api kind:ssh workdir:/srv/my-api host:dev-box
```

The bot runs `codex app-server` through SSH, so Codex edits files on the remote machine. The remote user must be able to access and write the working directory.

## Commands

| Command | Purpose |
|---|---|
| `/ping` | Check that the bot is online |
| `/project add` | Bind the current channel to a local or SSH project |
| `/project list` | List registered projects |
| `/status` | Show the current project, thread, queue, and running state |
| `/stop` | Request interruption of the active Codex turn |
| `/new` | Start a fresh Codex thread for the current project |
| `/models` | List models available to the current project and their effort levels |
| `/config show` | Show the current model, effort, and goal settings |
| `/config set` | Set the model and/or reasoning effort for the current project |
| `/goal set` | Set a persistent goal included with future tasks |
| `/goal show` / `/goal clear` | View or clear the persistent goal |

When Codex requests approval, the bot shows owner-only **Approve**, **Approve for session**, and **Deny** buttons. Approval requests time out to denial.

### Model, effort, and persistent goals

In a registered project channel, use `/models` to see the models available to the Codex account and the reasoning effort levels supported by each model. Configure the current project with `/config set`; for example, select a model and effort together, then use `/new` to start a fresh thread with the new settings. `/config show` displays the saved project settings.

Use `/goal set` to define a persistent project goal. The goal is included with every future task for that project, so Codex can keep the broader objective in mind across Discord messages. Use `/goal clear` to remove it.

## Safety notes

This bot can execute Codex actions on your machines. Use a private server and keep the owner ID configured correctly.

- Keep the default sandbox as `workspace-write`.
- Review approval requests before accepting them.
- Use a dedicated non-root SSH account.
- Do not run the bot with access to unrelated secrets.
- Avoid editing the same repository simultaneously from Discord and VS Code.
- Use separate branches for risky or long-running work.

The bot stores project configuration, Codex thread IDs, queued tasks, and audit records in SQLite. SSH credentials are not stored in the database; use SSH config, keys, or an agent.

## Troubleshooting

### Slash commands do not appear

Confirm `DISCORD_GUILD_ID` is correct, the bot was invited with the `applications.commands` scope, and restart the bot so it can synchronize commands.

### Messages are ignored

Check that:

- The sender matches `DISCORD_OWNER_ID`.
- Message Content Intent is enabled in the Developer Portal.
- The channel was registered with `/project add`.
- The message does not start with `//`.

### Codex cannot start

Run `which codex` and `codex --version` as the same operating-system user that runs the bot. For SSH targets, test the command through non-interactive SSH and ensure the remote shell can find Codex.

### A project path is rejected

For local projects, the path must exist and must be inside one of the directories listed in `ALLOWED_ROOTS`. Use an absolute path.

### Resetting local state

Stop the bot and remove the configured SQLite database only if you intentionally want to forget project bindings and saved thread IDs. This does not delete project files.

## Development checks

```bash
venv/bin/python -m compileall -q .
```

The existing `test_codex.py` is an optional live smoke test; it starts a real Codex app-server and therefore requires a working Codex installation and authentication.
