from __future__ import annotations

from decimal import Decimal

import discord

from casino.container import AppContainer
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.logging.logger import get_logger
from casino.utils.money import SolAmount


class PublicLogPresenter:
    """Posts public wager-race and tip logs. Failures never undo the underlying action."""

    def __init__(self, bot: discord.Client, container: AppContainer) -> None:
        self._bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)
        self._logger = get_logger("casino.discord.public_logs")

    async def tip_sent(
        self,
        guild_id: str | None,
        sender_id: str,
        recipient_id: str,
        amount: SolAmount,
        *,
        amount_usd: Decimal | None = None,
    ) -> None:
        if not guild_id:
            return
        try:
            config = await self._container.guild_configs.get(guild_id)
            if not config.tips_channel_id:
                return
            usd = amount_usd
            if usd is None:
                quote = await self._container.price.get_quote(allow_stale=True)
                usd = self._container.math.sol_to_fiat(amount, quote.sol_price("USD"))
            panel = self._embeds.tip_log(sender_id, recipient_id, amount, amount_usd=usd)
            await self._post(config.tips_channel_id, panel)
        except Exception:
            self._logger.exception(
                "tip_log_failed",
                guildId=guild_id,
                senderId=sender_id,
                recipientId=recipient_id,
            )

    async def _post(self, channel_id: str, panel) -> None:
        try:
            channel = self._bot.get_channel(int(channel_id))
            if channel is None:
                channel = await self._bot.fetch_channel(int(channel_id))
            if not isinstance(channel, discord.abc.Messageable):
                self._logger.warning("public_log_channel_missing", channelId=channel_id)
                return
            await channel.send(**panel.send_kwargs())
        finally:
            panel.stop()
