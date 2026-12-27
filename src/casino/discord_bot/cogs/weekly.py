from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from casino.container import AppContainer
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.interactions import ack, send_panel
from casino.errors import ValidationError
from casino.logging.logger import LogContext


class WeeklyCog(commands.Cog):
    def __init__(self, bot: commands.Bot, container: AppContainer) -> None:
        self.bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)

    @app_commands.command(name="weekly", description="Show your place in the weekly wager race")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def weekly(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        if interaction.guild is None:
            raise ValidationError("Use `/weekly` in the server.")
        await self._container.rate_limits.enforce(f"weekly:{interaction.user.id}")
        user_id = str(interaction.user.id)
        with LogContext.bind(userId=user_id, guildId=str(interaction.guild.id)):
            race = await self._container.wager_races.live_for_guild(str(interaction.guild.id))
            panel = self._embeds.weekly_race(race, user_id, viewer_id=user_id)
            await send_panel(interaction, panel, ephemeral=True)
            panel.stop()
