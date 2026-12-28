from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from casino.container import AppContainer
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.help_view import build_help_panel, can_see_admin_help
from casino.discord_bot.presentation.interactions import ack, send_panel
from casino.logging.logger import LogContext


class HelpCog(commands.Cog):
    def __init__(self, bot: commands.Bot, container: AppContainer) -> None:
        self.bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)

    @app_commands.command(name="help", description="Show casino commands by category")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def help(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        with LogContext.bind(userId=str(interaction.user.id)):
            panel = build_help_panel(
                self._embeds,
                owner_id=str(interaction.user.id),
                admin=await can_see_admin_help(interaction, self._container),
            )
            await send_panel(interaction, panel, ephemeral=True)
            panel.stop()
