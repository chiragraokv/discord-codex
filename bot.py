"""Discord entry point for the multi-project Codex controller."""
from __future__ import annotations
import io
import discord
from discord import app_commands
from discord.ext import commands
from config import Config
from db import Database
from projects import ProjectRegistry
from session import ProjectSession
from appserver import AppServerClient
from runners import LocalRunner, SSHRunner

class CodexBot(commands.Bot):
    def __init__(self, config):
        intents = discord.Intents.default(); intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self.config, self.db = config, Database(config.db_path); self.registry = None; self.sessions = {}
    async def setup_hook(self):
        await self.db.open(); self.registry = ProjectRegistry(self.db, self.config)
        guild = discord.Object(id=self.config.guild_id); self.tree.copy_global_to(guild=guild); await self.tree.sync(guild=guild)
    async def close(self):
        for session in list(self.sessions.values()): await session.close()
        await self.db.close(); await super().close()
    async def session_for(self, project, channel):
        if project.id not in self.sessions: self.sessions[project.id] = ProjectSession(project, channel, self.db, self.config)
        return self.sessions[project.id]
    async def on_ready(self): print(f"Connected as {self.user}")
    async def on_message(self, message):
        if message.author.bot or message.author.id != self.config.owner_id or not message.guild: return
        if message.content.startswith("//"): return
        project = await self.registry.by_channel(message.channel.id)
        if not project: return
        try:
            session = await self.session_for(project, message.channel); was_busy = session.busy
            attachment_context = await session.ingest_attachments(message.attachments, message.id)
            prompt = attachment_context + (message.content or "Please inspect the attached file(s) and proceed.")
            await session.submit(prompt, message.author.id); await message.add_reaction("⏳")
            if was_busy: await message.channel.send("Queued behind the active Codex turn.")
        except Exception as exc: await message.channel.send(f"Could not queue task: `{str(exc)[:1500]}`")

    async def model_catalog(self, project):
        """Ask the target Codex app-server which models are available."""
        if project.kind == "ssh":
            runner = SSHRunner(project.ssh_host, project.workdir, self.config.ssh_codex_bin, project.ssh_user, project.ssh_port, project.ssh_key)
        else:
            runner = LocalRunner(project.workdir, self.config.codex_bin)
        client = AppServerClient(runner)
        await client.start()
        try:
            models = []
            cursor = None
            while True:
                params = {"includeHidden": False, "limit": 100}
                if cursor: params["cursor"] = cursor
                result = await client.request("model/list", params)
                models.extend(result.get("data", []))
                cursor = result.get("nextCursor")
                if not cursor: break
            return models
        finally:
            await client.close()

def owner_only(interaction): return interaction.user.id == interaction.client.config.owner_id

def install_commands(bot):
    @bot.tree.command(name="ping", description="Check whether the bot is online")
    async def ping(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        await interaction.response.send_message(f"Pong! Latency: {bot.latency * 1000:.0f} ms")
    group = app_commands.Group(name="project", description="Manage Codex projects")
    @group.command(name="list", description="List registered projects")
    async def project_list(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        projects = await bot.registry.all(); text = "\n".join(f"{p.name}: {p.kind} {p.workdir} {'(paused)' if p.paused else ''}" for p in projects) or "No projects registered."
        await interaction.response.send_message(text[:1900], ephemeral=True)
    @group.command(name="add", description="Register a project for this channel")
    @app_commands.describe(name="Project name", kind="local or ssh", workdir="Target working directory", host="SSH host for remote projects")
    async def project_add(interaction, name: str, kind: str, workdir: str, host: str = None):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        try:
            project = await bot.registry.add(name, kind, workdir, interaction.channel_id, ssh_host=host)
            await interaction.response.send_message(f"Registered `{project.name}` in this channel.")
        except Exception as exc: await interaction.response.send_message(f"Could not register project: `{exc}`", ephemeral=True)
    bot.tree.add_command(group)

    @bot.tree.command(name="models", description="List models and their supported reasoning effort levels")
    async def models(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.followup.send("No project is bound to this channel.", ephemeral=True)
        try:
            catalog = await bot.model_catalog(project)
            if not catalog: return await interaction.followup.send("No models were returned by Codex.", ephemeral=True)
            lines = []
            for model in catalog:
                efforts = ", ".join(option.get("reasoningEffort", "?") for option in model.get("supportedReasoningEfforts", [])) or "default"
                marker = " (default)" if model.get("isDefault") else ""
                lines.append(f"`{model.get('model') or model.get('id')}`{marker} — {model.get('displayName', 'Unnamed')} [effort: {efforts}]")
            text = "Available models:\n" + "\n".join(lines)
            await interaction.followup.send(text[:1900], ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Could not list models: `{str(exc)[:1400]}`", ephemeral=True)

    config_group = app_commands.Group(name="config", description="Configure the current Codex project")

    @config_group.command(name="show", description="Show model, effort, and persistent goal settings")
    async def config_show(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.response.send_message("No project is bound to this channel.", ephemeral=True)
        model = project.model or "Codex default from config.toml"
        goal = project.goal or "not set"
        await interaction.response.send_message(f"Project `{project.name}`\nModel: `{model}`\nEffort: `{project.reasoning_effort}`\nGoal: {goal[:1200]}", ephemeral=True)

    @config_group.command(name="set", description="Set the model and/or reasoning effort")
    @app_commands.describe(model="Model ID from /models", effort="Reasoning effort supported by that model")
    async def config_set(interaction, model: str = None, effort: str = None):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.followup.send("No project is bound to this channel.", ephemeral=True)
        if model is None and effort is None: return await interaction.followup.send("Set at least one of `model` or `effort`.", ephemeral=True)
        try:
            catalog = await bot.model_catalog(project)
            requested_model = model or project.model
            selected = next((item for item in catalog if requested_model and requested_model in {item.get("model"), item.get("id")}), None)
            if model and not selected:
                return await interaction.followup.send("That model is not in `/models`. Use the model ID exactly as displayed.", ephemeral=True)
            if effort:
                effort = effort.lower()
                effort_options = (selected or {}).get("supportedReasoningEfforts")
                if effort_options is None:
                    effort_options = [option for item in catalog for option in item.get("supportedReasoningEfforts", [])]
                efforts = {item.get("reasoningEffort") for item in effort_options}
                if efforts and effort not in efforts:
                    return await interaction.followup.send(f"Unsupported effort `{effort}` for this model. Available: {', '.join(sorted(efforts))}", ephemeral=True)
            updated = await bot.registry.update_settings(project.id, model=model, reasoning_effort=effort)
            session = bot.sessions.get(project.id)
            if session: session.project = updated
            await interaction.followup.send(f"Updated `{updated.name}`: model=`{updated.model or 'Codex default'}`, effort=`{updated.reasoning_effort}`. Use `/new` to apply it to a fresh thread.", ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Could not update settings: `{str(exc)[:1400]}`", ephemeral=True)

    bot.tree.add_command(config_group)

    goal_group = app_commands.Group(name="goal", description="Manage the persistent project goal")

    @goal_group.command(name="set", description="Set a goal included with every future task")
    @app_commands.describe(text="The goal Codex should keep pursuing for this project")
    async def goal_set(interaction, text: str):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.response.send_message("No project is bound to this channel.", ephemeral=True)
        text = text.strip()
        if not text: return await interaction.response.send_message("The goal cannot be empty.", ephemeral=True)
        if len(text) > 4000: return await interaction.response.send_message("Keep the goal under 4000 characters.", ephemeral=True)
        updated = await bot.registry.set_goal(project.id, text)
        session = bot.sessions.get(project.id)
        if session: session.project = updated
        await interaction.response.send_message(f"Persistent goal set for `{updated.name}`. It will be included with future tasks.", ephemeral=True)

    @goal_group.command(name="show", description="Show the current persistent project goal")
    async def goal_show(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.response.send_message("No project is bound to this channel.", ephemeral=True)
        await interaction.response.send_message(project.goal or "No persistent goal is set.", ephemeral=True)

    @goal_group.command(name="clear", description="Clear the persistent project goal")
    async def goal_clear(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.response.send_message("No project is bound to this channel.", ephemeral=True)
        updated = await bot.registry.set_goal(project.id, None)
        session = bot.sessions.get(project.id)
        if session: session.project = updated
        await interaction.response.send_message(f"Persistent goal cleared for `{updated.name}`.", ephemeral=True)

    bot.tree.add_command(goal_group)
    @bot.tree.command(name="status", description="Show this project's status")
    async def status(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.response.send_message("No project is bound to this channel.", ephemeral=True)
        session = bot.sessions.get(project.id); state = 'running' if session and session.busy else 'idle'
        await interaction.response.send_message(f"`{project.name}` target={project.kind} thread={session.thread_id if session else 'not started'} state={state} queue={session.queue.qsize() if session else 0}")

    @bot.tree.command(name="download", description="Upload a project file into Discord")
    @app_commands.describe(path="Relative path inside the project's workdir")
    async def download(interaction, path: str):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.response.send_message("No project is bound to this channel.", ephemeral=True)
        await interaction.response.defer()
        try:
            session = await bot.session_for(project, interaction.channel)
            data, filename = await session.read_project_file(path)
            await interaction.followup.send(file=discord.File(io.BytesIO(data), filename=filename))
        except Exception as exc:
            await interaction.followup.send(f"Could not download `{path}`: `{str(exc)[:1400]}`", ephemeral=True)
    @bot.tree.command(name="stop", description="Interrupt the active Codex turn")
    async def stop(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id); session = bot.sessions.get(project.id) if project else None
        if session: await session.stop()
        await interaction.response.send_message("Stop requested.")
    @bot.tree.command(name="new", description="Start a fresh Codex thread")
    async def new(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.response.send_message("No project is bound to this channel.", ephemeral=True)
        await (await bot.session_for(project, interaction.channel)).new_thread(); await interaction.response.send_message("Started a fresh Codex thread.")

def main():
    config = Config.from_env(); bot = CodexBot(config); install_commands(bot); bot.run(config.token)

if __name__ == "__main__": main()
