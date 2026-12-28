from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from casino.container import AppContainer
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.interactions import ack, send_panel
from casino.errors import ValidationError
from casino.logging.logger import LogContext


class RankCog(commands.Cog):
    def __init__(self, bot: commands.Bot, container: AppContainer) -> None:
        self.bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)

    @app_commands.command(name="rank", description="Show wager rank, progress, and rank rewards")
    @app_commands.describe(member="Another player to inspect")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def rank(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        await ack(interaction, ephemeral=False)
        if interaction.guild is None:
            raise ValidationError("Use `/rank` in the server.")
        target = member or interaction.user
        await self._container.rate_limits.enforce(f"rank:{interaction.user.id}")
        with LogContext.bind(userId=str(target.id), guildId=str(interaction.guild.id)):
            user = await self._container.users.get_or_create(str(target.id))
            stats = await self._container.games.profile_stats(str(target.id))
            wagered = stats.wagered_usd if stats.wagered_usd >= user.total_wagered_usd else user.total_wagered_usd
            await self._container.rank_rewards.pay_earned(
                str(interaction.guild.id),
                str(target.id),
                wagered,
            )
            config = await self._container.guild_configs.get(str(interaction.guild.id))
            panel = self._embeds.wager_rank(
                target,
                wagered_usd=wagered,
                ranks=list(config.wager_ranks),
                guild=interaction.guild,
            )
            await send_panel(interaction, panel, ephemeral=False)
            panel.stop()
