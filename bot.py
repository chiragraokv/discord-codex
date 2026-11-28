"""Discord entry point for the multi-project Codex controller."""
from __future__ import annotations
import discord
from discord import app_commands
from discord.ext import commands
from config import Config
from db import Database
from projects import ProjectRegistry
from session import ProjectSession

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
            await session.submit(message.content, message.author.id); await message.add_reaction("⏳")
            if was_busy: await message.channel.send("Queued behind the active Codex turn.")
        except Exception as exc: await message.channel.send(f"Could not queue task: `{str(exc)[:1500]}`")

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
    @bot.tree.command(name="status", description="Show this project's status")
    async def status(interaction):
        if not owner_only(interaction): return await interaction.response.send_message("Unauthorized.", ephemeral=True)
        project = await bot.registry.by_channel(interaction.channel_id)
        if not project: return await interaction.response.send_message("No project is bound to this channel.", ephemeral=True)
        session = bot.sessions.get(project.id); state = 'running' if session and session.busy else 'idle'
        await interaction.response.send_message(f"`{project.name}` target={project.kind} thread={session.thread_id if session else 'not started'} state={state} queue={session.queue.qsize() if session else 0}")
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
