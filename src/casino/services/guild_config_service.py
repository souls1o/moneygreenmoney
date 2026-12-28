from __future__ import annotations

from decimal import Decimal

from casino.domain.enums import GameType, GuildConfigSlot
from casino.domain.records import GuildConfigRecord
from casino.domain.wager_ranks import remove_wager_rank, upsert_wager_rank
from casino.logging.logger import get_logger
from casino.repositories.guild_config_repository import GuildConfigRepository
from casino.utils.clock import Clock


class GuildConfigService:
    def __init__(self, repository: GuildConfigRepository, clock: Clock) -> None:
        self._configs = repository
        self._clock = clock
        self._logger = get_logger("casino.guild_config")

    async def get(self, guild_id: str) -> GuildConfigRecord:
        return await self._configs.get(guild_id)

    async def set_slot(
        self, guild_id: str, slot: GuildConfigSlot, channel_id: str | None
    ) -> GuildConfigRecord:
        config = await self._configs.set_slot(guild_id, slot, channel_id, self._clock.now())
        self._logger.info(
            "guild_config_updated",
            guildId=guild_id,
            slot=slot.value,
            channelId=channel_id,
        )
        return config

    async def outcomes_channel_id(self, guild_id: str, game_type: GameType) -> str | None:
        config = await self.get(guild_id)
        return config.outcomes_channel_id(game_type)

    async def category_id(self, guild_id: str, game_type: GameType) -> str | None:
        config = await self.get(guild_id)
        return config.category_id(game_type)

    async def take_next_table_number(self, guild_id: str) -> int:
        number = await self._configs.take_next_table_number(guild_id)
        self._logger.info("table_number_allocated", guildId=guild_id, tableNumber=number)
        return number

    async def set_pf_message(self, guild_id: str, message_id: str) -> GuildConfigRecord:
        config = await self._configs.set_pf_message(guild_id, message_id, self._clock.now())
        self._logger.info("provably_fair_panel_stored", guildId=guild_id, messageId=message_id)
        return config

    async def set_verify_message(self, guild_id: str, message_id: str) -> GuildConfigRecord:
        config = await self._configs.set_verify_message(guild_id, message_id, self._clock.now())
        self._logger.info("verify_panel_stored", guildId=guild_id, messageId=message_id)
        return config

    async def take_next_ticket_number(self, guild_id: str) -> int:
        number = await self._configs.take_next_ticket_number(guild_id)
        self._logger.info("ticket_number_allocated", guildId=guild_id, ticketNumber=number)
        return number

    async def set_support_message(self, guild_id: str, message_id: str) -> GuildConfigRecord:
        config = await self._configs.set_support_message(guild_id, message_id, self._clock.now())
        self._logger.info("support_panel_stored", guildId=guild_id, messageId=message_id)
        return config

    async def set_wager_race_prizes(
        self,
        guild_id: str,
        *,
        first_usd,
        second_usd,
        third_usd,
        fourth_fifth_usd,
    ) -> GuildConfigRecord:
        config = await self._configs.set_wager_race_prizes(
            guild_id,
            first_usd=first_usd,
            second_usd=second_usd,
            third_usd=third_usd,
            fourth_fifth_usd=fourth_fifth_usd,
            now=self._clock.now(),
        )
        self._logger.info("wager_race_prizes_updated", guildId=guild_id)
        return config

    async def set_staff_commands(
        self,
        guild_id: str,
        *,
        admin_commands: list[str] | None = None,
        support_commands: list[str] | None = None,
    ) -> GuildConfigRecord:
        config = await self._configs.set_staff_commands(
            guild_id,
            admin_commands=admin_commands,
            support_commands=support_commands,
            now=self._clock.now(),
        )
        self._logger.info(
            "guild_staff_commands_updated",
            guildId=guild_id,
            adminCommands=admin_commands,
            supportCommands=support_commands,
        )
        return config

    async def set_wager_rank(self, guild_id: str, role_id: str, wager_usd: Decimal) -> GuildConfigRecord:
        config = await self.get(guild_id)
        ranks = upsert_wager_rank(list(config.wager_ranks), role_id, wager_usd)
        stored = await self._configs.set_wager_ranks(guild_id, ranks, self._clock.now())
        self._logger.info("wager_rank_saved", guildId=guild_id, roleId=role_id, wagerUsd=str(wager_usd))
        return stored

    async def remove_wager_rank(self, guild_id: str, role_id: str) -> GuildConfigRecord:
        config = await self.get(guild_id)
        ranks = remove_wager_rank(list(config.wager_ranks), role_id)
        stored = await self._configs.set_wager_ranks(guild_id, ranks, self._clock.now())
        self._logger.info("wager_rank_removed", guildId=guild_id, roleId=role_id)
        return stored

    async def set_wager_race_message(self, guild_id: str, message_id: str) -> GuildConfigRecord:
        config = await self._configs.set_wager_race_message(guild_id, message_id, self._clock.now())
        self._logger.info("wager_race_panel_stored", guildId=guild_id, messageId=message_id)
        return config

    async def list_wager_race_guild_ids(self) -> list[str]:
        return await self._configs.list_wager_race_guild_ids()

    async def set_jackpot_message(self, guild_id: str, message_id: str) -> GuildConfigRecord:
        config = await self._configs.set_jackpot_message(guild_id, message_id, self._clock.now())
        self._logger.info("jackpot_panel_stored", guildId=guild_id, messageId=message_id)
        return config

    async def set_baccarat_message(self, guild_id: str, message_id: str) -> GuildConfigRecord:
        config = await self._configs.set_baccarat_message(guild_id, message_id, self._clock.now())
        self._logger.info("baccarat_panel_stored", guildId=guild_id, messageId=message_id)
        return config
