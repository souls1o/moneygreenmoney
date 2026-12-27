from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands

from casino.container import AppContainer
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.interactions import ack, send_panel
from casino.domain.invite import match_offline_invite_joins
from casino.errors import InviteError
from casino.logging.logger import LogContext, get_logger

SNAPSHOT_OVERLAP = timedelta(minutes=2)


class InvitesCog(commands.Cog):
    def __init__(self, bot: commands.Bot, container: AppContainer) -> None:
        self.bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)
        self._logger = get_logger("casino.discord.invites")
        self._uses: dict[int, dict[str, int]] = {}
        self._inviters: dict[int, dict[str, str | None]] = {}
        self._vanity_uses: dict[int, int] = {}

    @app_commands.command(name="invites", description="Show your valid invites and invite payouts")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def invites(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        if interaction.guild is None:
            raise InviteError("Use `/invites` in the server.")
        await self._container.rate_limits.enforce(f"invites:{interaction.user.id}")
        with LogContext.bind(userId=str(interaction.user.id), guildId=str(interaction.guild.id)):
            await self._settle_verified(interaction.guild)
            await self._container.invites.retry_unpaid(str(interaction.guild.id))
            stats = await self._container.invites.stats(str(interaction.guild.id), str(interaction.user.id))
            config = await self._container.guild_configs.get(str(interaction.guild.id))
            panel = self._embeds.invites(
                interaction.user,
                stats,
                member_role_configured=bool(config.member_role_id),
            )
            await send_panel(interaction, panel, ephemeral=True)
            panel.stop()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            try:
                await self._resume_guild(guild)
            except Exception:
                self._logger.exception("invite_resume_failed", guildId=str(guild.id))

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        if invite.guild is None:
            return
        guild_id = invite.guild.id
        uses = self._uses.setdefault(guild_id, {})
        inviters = self._inviters.setdefault(guild_id, {})
        uses[invite.code] = int(invite.uses or 0)
        inviters[invite.code] = str(invite.inviter.id) if invite.inviter is not None else None
        await self._persist_snapshot(invite.guild)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        if invite.guild is None:
            return
        guild_id = invite.guild.id
        self._uses.get(guild_id, {}).pop(invite.code, None)
        self._inviters.get(guild_id, {}).pop(invite.code, None)
        await self._persist_snapshot(invite.guild)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        guild = member.guild
        used = await self._used_invite(guild)
        if used is None:
            await self._persist_snapshot(guild)
            return
        code, inviter_id = used
        bot_user_id = str(self.bot.user.id) if self.bot.user is not None else None
        join = await self._container.invites.record_join(
            str(guild.id),
            str(member.id),
            code,
            inviter_id,
            bot_user_id=bot_user_id,
        )
        await self._persist_snapshot(guild)
        if join is None:
            return
        if await self._has_member_role(member):
            await self._container.invites.on_verified(str(guild.id), str(member.id))

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if after.bot:
            return
        if not await self._role_just_added(before, after):
            return
        await self._container.invites.on_verified(str(after.guild.id), str(after.id))

    async def _resume_guild(self, guild: discord.Guild) -> None:
        stored = await self._load_snapshot(guild.id)
        await self._refresh_invites(guild)
        if stored is not None:
            await self._backfill_offline_joins(guild, stored)
        await self._persist_snapshot(guild)
        await self._settle_verified(guild)
        await self._container.invites.retry_unpaid(str(guild.id))

    async def _backfill_offline_joins(self, guild: discord.Guild, stored: dict) -> None:
        before_uses = {str(code): int(uses) for code, uses in dict(stored.get("uses") or {}).items()}
        inviters = {
            str(code): (str(inviter) if inviter else None)
            for code, inviter in dict(stored.get("inviters") or {}).items()
        }
        inviters.update(self._inviters.get(guild.id, {}))
        vanity_before = int(stored.get("vanity") or 0)
        vanity_delta = max(self._vanity_uses.get(guild.id, 0) - vanity_before, 0)
        saved_at = _parse_snapshot_time(stored.get("savedAt"))
        if saved_at is None:
            return
        members = await self._recent_members(guild, saved_at)
        unmatched: list[str] = []
        for member in members:
            existing = await self._container.invites.find_join(str(guild.id), str(member.id))
            if existing is not None:
                continue
            unmatched.append(str(member.id))
        matches = match_offline_invite_joins(
            before_uses=before_uses,
            after_uses=dict(self._uses.get(guild.id, {})),
            inviters=inviters,
            member_ids=unmatched,
            vanity_delta=vanity_delta,
        )
        if unmatched and not matches:
            self._logger.warning(
                "invite_offline_join_ambiguous",
                guildId=str(guild.id),
                members=unmatched,
                vanityDelta=vanity_delta,
            )
            return
        bot_user_id = str(self.bot.user.id) if self.bot.user is not None else None
        for invitee_id, code, inviter_id in matches:
            join = await self._container.invites.record_join(
                str(guild.id),
                invitee_id,
                code,
                inviter_id,
                bot_user_id=bot_user_id,
            )
            if join is None:
                continue
            self._logger.info(
                "invite_offline_join_recorded",
                guildId=str(guild.id),
                inviteeId=invitee_id,
                inviterId=join.inviter_id,
                code=code,
            )

    async def _recent_members(
        self, guild: discord.Guild, saved_at: datetime | None
    ) -> list[discord.Member]:
        if not guild.chunked:
            try:
                await guild.chunk()
            except Exception:
                self._logger.exception("invite_member_chunk_failed", guildId=str(guild.id))
        cutoff = None if saved_at is None else saved_at - SNAPSHOT_OVERLAP
        found: list[discord.Member] = []
        for member in guild.members:
            if member.bot or member.joined_at is None:
                continue
            joined_at = member.joined_at
            if joined_at.tzinfo is None:
                joined_at = joined_at.replace(tzinfo=UTC)
            if cutoff is not None and joined_at < cutoff:
                continue
            found.append(member)
        found.sort(key=lambda member: member.joined_at or datetime.min.replace(tzinfo=UTC))
        return found

    async def _refresh_invites(self, guild: discord.Guild) -> None:
        await self._snapshot_invites(guild)
        await self._refresh_vanity(guild)

    async def _snapshot_invites(self, guild: discord.Guild) -> dict[str, int]:
        try:
            invites = await guild.invites()
        except discord.Forbidden:
            self._logger.warning("invite_list_forbidden", guildId=str(guild.id))
            return dict(self._uses.get(guild.id, {}))
        except discord.HTTPException:
            self._logger.exception("invite_list_failed", guildId=str(guild.id))
            return dict(self._uses.get(guild.id, {}))
        self._uses[guild.id] = {invite.code: int(invite.uses or 0) for invite in invites}
        self._inviters[guild.id] = {
            invite.code: str(invite.inviter.id) if invite.inviter is not None else None
            for invite in invites
        }
        return dict(self._uses[guild.id])

    async def _refresh_vanity(self, guild: discord.Guild) -> None:
        if "VANITY_URL" not in guild.features:
            self._vanity_uses[guild.id] = 0
            return
        try:
            vanity = await guild.vanity_invite()
        except (discord.Forbidden, discord.HTTPException):
            return
        self._vanity_uses[guild.id] = int(vanity.uses or 0) if vanity is not None else 0

    async def _used_invite(self, guild: discord.Guild) -> tuple[str, str | None] | None:
        before = dict(self._uses.get(guild.id, {}))
        inviters_before = dict(self._inviters.get(guild.id, {}))
        vanity_before = self._vanity_uses.get(guild.id, 0)
        after = await self._snapshot_invites(guild)
        increased = [code for code, uses in after.items() if uses > before.get(code, 0)]
        for code in before:
            if code not in after:
                increased.append(code)
        vanity_increased = False
        if "VANITY_URL" in guild.features:
            try:
                vanity = await guild.vanity_invite()
                vanity_uses = int(vanity.uses or 0) if vanity is not None else 0
                vanity_increased = vanity_uses > vanity_before
                self._vanity_uses[guild.id] = vanity_uses
            except (discord.Forbidden, discord.HTTPException):
                self._logger.warning("vanity_invite_read_failed", guildId=str(guild.id))
        if len(increased) == 1:
            code = increased[0]
            inviter_id = self._inviters.get(guild.id, {}).get(code) or inviters_before.get(code)
            return code, inviter_id
        if len(increased) > 1:
            self._logger.warning("invite_join_ambiguous", guildId=str(guild.id), codes=increased)
            return None
        if vanity_increased:
            return None
        return None

    async def _has_member_role(self, member: discord.Member) -> bool:
        config = await self._container.guild_configs.get(str(member.guild.id))
        if not config.member_role_id:
            return False
        role = member.guild.get_role(int(config.member_role_id))
        return role is not None and role in member.roles

    async def _role_just_added(self, before: discord.Member, after: discord.Member) -> bool:
        config = await self._container.guild_configs.get(str(after.guild.id))
        if not config.member_role_id:
            return False
        role_id = int(config.member_role_id)
        before_ids = {role.id for role in before.roles}
        after_ids = {role.id for role in after.roles}
        return role_id in after_ids and role_id not in before_ids

    async def _settle_verified(self, guild: discord.Guild) -> None:
        config = await self._container.guild_configs.get(str(guild.id))
        if not config.member_role_id:
            return
        role = guild.get_role(int(config.member_role_id))
        if role is None:
            return
        for join in await self._container.invites.pending_joins(str(guild.id)):
            member = guild.get_member(int(join.invitee_id))
            if member is None:
                try:
                    member = await guild.fetch_member(int(join.invitee_id))
                except (discord.NotFound, discord.HTTPException):
                    continue
            if role in member.roles:
                await self._container.invites.on_verified(str(guild.id), join.invitee_id)

    def _snapshot_key(self, guild_id: int) -> str:
        return f"invite_snapshot:{guild_id}"

    async def _load_snapshot(self, guild_id: int) -> dict | None:
        stored = await self._container.cursors.get(self._snapshot_key(guild_id))
        if stored is None or not stored.value:
            return None
        try:
            payload = json.loads(stored.value)
        except json.JSONDecodeError:
            self._logger.warning("invite_snapshot_invalid", guildId=str(guild_id))
            return None
        return payload if isinstance(payload, dict) else None

    async def _persist_snapshot(self, guild: discord.Guild) -> None:
        payload = {
            "uses": dict(self._uses.get(guild.id, {})),
            "inviters": dict(self._inviters.get(guild.id, {})),
            "vanity": int(self._vanity_uses.get(guild.id, 0)),
            "savedAt": datetime.now(UTC).isoformat(),
        }
        await self._container.cursors.set(
            self._snapshot_key(guild.id),
            json.dumps(payload, separators=(",", ":")),
            datetime.now(UTC),
        )


def _parse_snapshot_time(raw: object) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed
