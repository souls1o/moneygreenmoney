from __future__ import annotations

import asyncio
from decimal import Decimal

import discord

from casino.container import AppContainer
from casino.domain.records import UserRecord
from casino.domain.wager_ranks import earned_wager_ranks, wager_rank_for, wager_rank_role_ids
from casino.logging.logger import get_logger


class WagerRankPresenter:
    """Assigns the highest earned wager-rank Discord role after lifetime wager changes."""

    def __init__(self, bot: discord.Client, container: AppContainer) -> None:
        self._bot = bot
        self._container = container
        self._logger = get_logger("casino.discord.wager_ranks")
        self._locks: dict[str, asyncio.Lock] = {}

    def schedule_user(self, user: UserRecord) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self.sync_user(user), name=f"wager-rank-{user.discord_id}")

    async def sync_user(self, user: UserRecord) -> None:
        guild = self._guild()
        if guild is None:
            return
        member = guild.get_member(int(user.discord_id))
        if member is None:
            try:
                member = await guild.fetch_member(int(user.discord_id))
            except (discord.NotFound, discord.HTTPException):
                return
        await self.sync_member(member, user)

    async def sync_member(self, member: discord.Member, user: UserRecord | Decimal) -> None:
        if member.bot:
            return
        if isinstance(user, Decimal):
            loaded = await self._container.users.get(str(member.id))
            if loaded is None:
                return
            user = loaded
        lock = self._locks.setdefault(str(member.id), asyncio.Lock())
        async with lock:
            config = await self._container.guild_configs.get(str(member.guild.id))
            ranks = list(config.wager_ranks)
            if not ranks:
                return
            earned = wager_rank_for(ranks, user.total_wagered_usd)
            tracked = wager_rank_role_ids(ranks)
            current_ids = {str(role.id) for role in member.roles}
            to_remove = [
                role
                for role in member.roles
                if str(role.id) in tracked and (earned is None or str(role.id) != earned.role_id)
            ]
            to_add = None
            if earned is not None and earned.role_id not in current_ids:
                to_add = member.guild.get_role(int(earned.role_id))
            try:
                if to_remove:
                    await member.remove_roles(*to_remove, reason="Wager rank updated")
                if to_add is not None:
                    await member.add_roles(to_add, reason="Wager rank reached")
            except discord.HTTPException:
                self._logger.exception(
                    "wager_rank_sync_failed",
                    guildId=str(member.guild.id),
                    userId=str(member.id),
                )
            unpaid = [
                rank
                for rank in earned_wager_ranks(ranks, user.total_wagered_usd)
                if rank.role_id not in set(user.paid_wager_rank_ids)
            ]
            if not unpaid:
                return
            try:
                await self._container.rank_rewards.pay_earned(
                    str(member.guild.id),
                    str(member.id),
                    user.total_wagered_usd,
                )
            except Exception:
                self._logger.exception(
                    "wager_rank_reward_failed",
                    guildId=str(member.guild.id),
                    userId=str(member.id),
                )

    async def strip_role(self, guild: discord.Guild, role_id: str) -> None:
        role = guild.get_role(int(role_id))
        if role is None:
            return
        members = list(role.members)
        for member in members:
            if member.bot:
                continue
            try:
                await member.remove_roles(role, reason="Wager rank removed")
            except discord.HTTPException:
                self._logger.exception(
                    "wager_rank_strip_failed",
                    guildId=str(guild.id),
                    userId=str(member.id),
                    roleId=role_id,
                )

    async def sync_guild(self, guild: discord.Guild) -> int:
        synced = 0
        members = list(guild.members)
        if not guild.chunked:
            try:
                members = [member async for member in guild.fetch_members(limit=None)]
            except discord.HTTPException:
                self._logger.exception("wager_rank_member_fetch_failed", guildId=str(guild.id))
                members = list(guild.members)
        for index, member in enumerate(members, start=1):
            if member.bot:
                continue
            user = await self._container.users.get(str(member.id))
            if user is None:
                continue
            await self.sync_member(member, user)
            synced += 1
            if index % 25 == 0:
                await asyncio.sleep(0)
        return synced

    def _guild(self) -> discord.Guild | None:
        guild_id = self._container.settings.discord_guild_id
        if guild_id is None:
            return self._bot.guilds[0] if self._bot.guilds else None
        return self._bot.get_guild(int(guild_id))
