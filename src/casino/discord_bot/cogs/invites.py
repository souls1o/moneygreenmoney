from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands

from casino.container import AppContainer
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.interactions import ack, send_panel
from casino.domain.invite import invite_use_deltas, match_offline_invite_joins
from casino.errors import InviteError
from casino.logging.logger import LogContext, get_logger

SNAPSHOT_OVERLAP = timedelta(minutes=2)
INVITE_USE_RETRIES = 4
INVITE_USE_RETRY_SECONDS = 0.6
INVITE_SETTLE_SECONDS = 20
INVITE_SETTLE_FETCH_LIMIT = 8
DELETED_INVITE_TTL = timedelta(seconds=20)
MISSING_MEMBER_TTL = timedelta(minutes=15)


class InvitesCog(commands.Cog):
    def __init__(self, bot: commands.Bot, container: AppContainer) -> None:
        self.bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)
        self._logger = get_logger("casino.discord.invites")
        self._uses: dict[int, dict[str, int]] = {}
        self._inviters: dict[int, dict[str, str | None]] = {}
        self._vanity_uses: dict[int, int] = {}
        self._deleted_invites: dict[int, dict[str, tuple[datetime, int, str | None]]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._ready: set[int] = set()
        self._queued_joins: dict[int, list[discord.Member]] = {}
        self._pending_invitees: dict[int, set[str]] = {}
        self._missing_members: dict[int, dict[int, datetime]] = {}
        self._settle_task: asyncio.Task[None] | None = None

    async def cog_load(self) -> None:
        if not self._container.invites.enabled:
            return
        self._settle_task = asyncio.create_task(self._settle_loop(), name="invite-settle")

    async def cog_unload(self) -> None:
        if self._settle_task is not None:
            self._settle_task.cancel()
            self._settle_task = None

    @app_commands.command(name="invites", description="Show your valid invites and invite payouts")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def invites(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        if interaction.guild is None:
            raise InviteError("Use `/invites` in the server.")
        await self._container.rate_limits.enforce(f"invites:{interaction.user.id}")
        with LogContext.bind(userId=str(interaction.user.id), guildId=str(interaction.guild.id)):
            if self._container.invites.enabled:
                try:
                    await self._settle_inviter(interaction.guild, str(interaction.user.id))
                except Exception:
                    self._logger.exception(
                        "invite_command_settle_failed",
                        guildId=str(interaction.guild.id),
                        userId=str(interaction.user.id),
                    )
            stats = await self._container.invites.stats(str(interaction.guild.id), str(interaction.user.id))
            config = await self._container.guild_configs.get(str(interaction.guild.id))
            panel = self._embeds.invites(
                interaction.user,
                stats,
                member_role_configured=bool(config.member_role_id),
                event_active=self._container.invites.enabled,
            )
            await send_panel(interaction, panel, ephemeral=True)
            panel.stop()
            if self._container.invites.enabled:
                asyncio.create_task(
                    self._background_settle(interaction.guild),
                    name=f"invite-settle-{interaction.guild.id}",
                )

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if not self._container.invites.enabled:
            return
        for guild in self.bot.guilds:
            self._ready.discard(guild.id)
            try:
                await self._resume_guild(guild)
            except Exception:
                self._logger.exception("invite_resume_failed", guildId=str(guild.id))
                try:
                    await self._refresh_invites(guild)
                    await self._persist_snapshot(guild)
                except Exception:
                    self._logger.exception("invite_resume_refresh_failed", guildId=str(guild.id))
                self._ready.add(guild.id)
                await self._drain_queued_joins(guild)

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        if not self._container.invites.enabled or invite.guild is None:
            return
        async with self._guild_lock(invite.guild.id):
            await self._ensure_cache(invite.guild)
            guild_id = invite.guild.id
            uses = self._uses.setdefault(guild_id, {})
            inviters = self._inviters.setdefault(guild_id, {})
            uses[invite.code] = int(invite.uses or 0)
            inviters[invite.code] = str(invite.inviter.id) if invite.inviter is not None else None
            await self._persist_snapshot(invite.guild)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        if not self._container.invites.enabled or invite.guild is None:
            return
        async with self._guild_lock(invite.guild.id):
            await self._ensure_cache(invite.guild)
            guild_id = invite.guild.id
            uses = int(self._uses.get(guild_id, {}).get(invite.code, invite.uses or 0))
            inviter_id = self._inviters.get(guild_id, {}).get(invite.code)
            if inviter_id is None and invite.inviter is not None:
                inviter_id = str(invite.inviter.id)
            self._uses.get(guild_id, {}).pop(invite.code, None)
            self._inviters.get(guild_id, {}).pop(invite.code, None)
            deleted = self._deleted_invites.setdefault(guild_id, {})
            deleted[invite.code] = (datetime.now(UTC), uses, inviter_id)
            await self._persist_snapshot(invite.guild)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot or not self._container.invites.enabled:
            return
        guild = member.guild
        self._forget_missing_member(guild.id, member.id)
        async with self._guild_lock(guild.id):
            if guild.id not in self._ready:
                queued = self._queued_joins.setdefault(guild.id, [])
                if all(existing.id != member.id for existing in queued):
                    queued.append(member)
                return
            await self._handle_join(member)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if after.bot or not self._container.invites.enabled:
            return
        await self._credit_if_verified(after)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if not self._container.invites.enabled:
            return
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return
        await self._credit_if_verified(interaction.user)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not self._container.invites.enabled:
            return
        if message.guild is None or message.author.bot:
            return
        member = message.author if isinstance(message.author, discord.Member) else message.guild.get_member(message.author.id)
        if member is None:
            return
        await self._credit_if_verified(member)

    async def _resume_guild(self, guild: discord.Guild) -> None:
        async with self._guild_lock(guild.id):
            stored = await self._load_snapshot(guild.id)
            if stored is not None and guild.id not in self._uses:
                self._apply_snapshot(guild.id, stored)
            queued = list(self._queued_joins.get(guild.id, []))
            await self._refresh_invites(guild)
            if stored is not None:
                await self._backfill_offline_joins(guild, stored, extra_members=queued)
            await self._persist_snapshot(guild)
            await self._ensure_member_cache(guild)
            await self._settle_verified(guild)
            await self._container.invites.retry_unpaid(str(guild.id))
            await self._refresh_pending_cache(guild)
            self._ready.add(guild.id)
        await self._drain_queued_joins(guild)

    async def _drain_queued_joins(self, guild: discord.Guild) -> None:
        async with self._guild_lock(guild.id):
            queued = self._queued_joins.pop(guild.id, [])
        for member in queued:
            existing = await self._container.invites.find_join(str(guild.id), str(member.id))
            if existing is None:
                async with self._guild_lock(guild.id):
                    await self._handle_join(member)
                continue
            await self._credit_if_verified(member)

    async def _handle_join(self, member: discord.Member) -> None:
        guild = member.guild
        used = await self._used_invite(guild)
        if used is None:
            await self._persist_snapshot(guild)
            self._logger.warning(
                "invite_join_unmatched",
                guildId=str(guild.id),
                inviteeId=str(member.id),
            )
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
        if join.is_paid():
            self._pending_invitees.get(guild.id, set()).discard(str(member.id))
            return
        self._pending_invitees.setdefault(guild.id, set()).add(str(member.id))
        if await self._member_has_role(guild, member.id):
            paid = await self._container.invites.on_verified(str(guild.id), str(member.id))
            if paid is not None and paid.is_paid():
                self._pending_invitees.get(guild.id, set()).discard(str(member.id))

    async def _backfill_offline_joins(
        self,
        guild: discord.Guild,
        stored: dict,
        extra_members: list[discord.Member] | None = None,
    ) -> None:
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
        if extra_members:
            seen = {member.id for member in members}
            for member in extra_members:
                if member.bot or member.id in seen:
                    continue
                members.append(member)
                seen.add(member.id)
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
        await self._ensure_member_cache(guild)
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
        fetched = await self._fetch_invites(guild)
        if fetched is None:
            return dict(self._uses.get(guild.id, {}))
        uses, inviters = fetched
        self._uses[guild.id] = uses
        self._inviters[guild.id] = inviters
        return dict(uses)

    async def _fetch_invites(
        self, guild: discord.Guild
    ) -> tuple[dict[str, int], dict[str, str | None]] | None:
        try:
            invites = await guild.invites()
        except discord.Forbidden:
            self._logger.warning("invite_list_forbidden", guildId=str(guild.id))
            return None
        except discord.HTTPException:
            self._logger.exception("invite_list_failed", guildId=str(guild.id))
            return None
        uses = {invite.code: int(invite.uses or 0) for invite in invites}
        inviters = {
            invite.code: str(invite.inviter.id) if invite.inviter is not None else None
            for invite in invites
        }
        return uses, inviters

    async def _refresh_vanity(self, guild: discord.Guild) -> None:
        self._vanity_uses[guild.id] = await self._fetch_vanity_uses(guild)

    async def _fetch_vanity_uses(self, guild: discord.Guild) -> int:
        if "VANITY_URL" not in guild.features:
            return 0
        try:
            vanity = await guild.vanity_invite()
        except (discord.Forbidden, discord.HTTPException):
            self._logger.warning("vanity_invite_read_failed", guildId=str(guild.id))
            return int(self._vanity_uses.get(guild.id, 0))
        return int(vanity.uses or 0) if vanity is not None else 0

    async def _ensure_cache(self, guild: discord.Guild) -> None:
        if guild.id in self._uses:
            return
        stored = await self._load_snapshot(guild.id)
        if stored is not None:
            self._apply_snapshot(guild.id, stored)
            return
        await self._refresh_invites(guild)

    def _apply_snapshot(self, guild_id: int, stored: dict) -> None:
        self._uses[guild_id] = {
            str(code): int(uses) for code, uses in dict(stored.get("uses") or {}).items()
        }
        self._inviters[guild_id] = {
            str(code): (str(inviter) if inviter else None)
            for code, inviter in dict(stored.get("inviters") or {}).items()
        }
        self._vanity_uses[guild_id] = int(stored.get("vanity") or 0)

    async def _used_invite(self, guild: discord.Guild) -> tuple[str, str | None] | None:
        await self._ensure_cache(guild)
        before = dict(self._uses.get(guild.id, {}))
        inviters_before = dict(self._inviters.get(guild.id, {}))
        vanity_before = self._vanity_uses.get(guild.id, 0)
        last_uses = before
        last_inviters = inviters_before
        last_vanity = vanity_before
        for attempt in range(INVITE_USE_RETRIES):
            fetched = await self._fetch_invites(guild)
            if fetched is None:
                return None
            after, inviters = fetched
            vanity_uses = await self._fetch_vanity_uses(guild)
            last_uses, last_inviters, last_vanity = after, inviters, vanity_uses
            increased = invite_use_deltas(before, after)
            if len(increased) == 1:
                self._commit_invite_state(guild.id, after, inviters, vanity_uses)
                code = increased[0]
                inviter_id = inviters.get(code) or inviters_before.get(code)
                return code, inviter_id
            if len(increased) > 1:
                self._logger.warning("invite_join_ambiguous", guildId=str(guild.id), codes=increased)
                self._commit_invite_state(guild.id, after, inviters, vanity_uses)
                return None
            if vanity_uses > vanity_before:
                self._commit_invite_state(guild.id, after, inviters, vanity_uses)
                return None
            if attempt + 1 < INVITE_USE_RETRIES:
                await asyncio.sleep(INVITE_USE_RETRY_SECONDS)
        deleted_code = self._recent_deleted_invite(guild.id, last_uses)
        if deleted_code is not None and last_vanity <= vanity_before:
            self._commit_invite_state(guild.id, last_uses, last_inviters, last_vanity)
            deleted_meta = self._deleted_invites.get(guild.id, {}).get(deleted_code)
            inviter_id = (
                last_inviters.get(deleted_code)
                or inviters_before.get(deleted_code)
                or (deleted_meta[2] if deleted_meta is not None else None)
            )
            self._deleted_invites.get(guild.id, {}).pop(deleted_code, None)
            return deleted_code, inviter_id
        self._commit_invite_state(guild.id, last_uses, last_inviters, last_vanity)
        return None

    def _recent_deleted_invite(self, guild_id: int, after_uses: dict[str, int]) -> str | None:
        now = datetime.now(UTC)
        recent = self._deleted_invites.get(guild_id, {})
        alive: dict[str, tuple[datetime, int, str | None]] = {}
        candidates: list[str] = []
        for code, payload in recent.items():
            deleted_at, _uses, _inviter = payload
            if now - deleted_at > DELETED_INVITE_TTL:
                continue
            alive[code] = payload
            if code not in after_uses:
                candidates.append(code)
        self._deleted_invites[guild_id] = alive
        if len(candidates) == 1:
            return candidates[0]
        return None

    def _commit_invite_state(
        self,
        guild_id: int,
        uses: dict[str, int],
        inviters: dict[str, str | None],
        vanity_uses: int,
    ) -> None:
        self._uses[guild_id] = dict(uses)
        self._inviters[guild_id] = dict(inviters)
        self._vanity_uses[guild_id] = int(vanity_uses)

    async def _has_member_role(self, member: discord.Member) -> bool:
        config = await self._container.guild_configs.get(str(member.guild.id))
        if not config.member_role_id:
            return False
        role_id = int(config.member_role_id)
        return any(role.id == role_id for role in member.roles)

    async def _member_has_role(self, guild: discord.Guild, member_id: int) -> bool:
        member = await self._resolve_member(guild, member_id)
        if member is None:
            return False
        return await self._has_member_role(member)

    async def _ensure_member_cache(self, guild: discord.Guild) -> None:
        if guild.chunked:
            return
        try:
            await guild.chunk()
        except Exception:
            self._logger.exception("invite_member_chunk_failed", guildId=str(guild.id))

    async def _resolve_member(
        self,
        guild: discord.Guild,
        member_id: int,
        *,
        fetch: bool = True,
    ) -> discord.Member | None:
        cached = guild.get_member(member_id)
        if cached is not None:
            self._forget_missing_member(guild.id, member_id)
            return cached
        if not fetch or self._is_missing_member(guild.id, member_id):
            return None
        try:
            member = await guild.fetch_member(member_id)
        except discord.NotFound:
            self._remember_missing_member(guild.id, member_id)
            return None
        except discord.HTTPException:
            return None
        self._forget_missing_member(guild.id, member_id)
        return member

    async def _settle_inviter(self, guild: discord.Guild, inviter_id: str) -> None:
        config = await self._container.guild_configs.get(str(guild.id))
        if not config.member_role_id:
            return
        role_id = int(config.member_role_id)
        stats_joins = await self._container.invites.list_for_inviter(str(guild.id), inviter_id)
        for join in stats_joins:
            if join.is_paid():
                continue
            if join.verified_at is not None:
                await self._container.invites.on_verified(str(guild.id), join.invitee_id)
                continue
            member = await self._resolve_member(guild, int(join.invitee_id), fetch=False)
            if member is None:
                continue
            if any(role.id == role_id for role in member.roles):
                await self._container.invites.on_verified(str(guild.id), join.invitee_id)

    async def _background_settle(self, guild: discord.Guild) -> None:
        try:
            await self._settle_verified(guild)
            await self._container.invites.retry_unpaid(str(guild.id))
        except Exception:
            self._logger.exception("invite_background_settle_failed", guildId=str(guild.id))

    async def _settle_verified(self, guild: discord.Guild) -> None:
        config = await self._container.guild_configs.get(str(guild.id))
        if not config.member_role_id:
            return
        await self._ensure_member_cache(guild)
        role_id = int(config.member_role_id)
        fetch_budget = 0 if guild.chunked else INVITE_SETTLE_FETCH_LIMIT
        for join in await self._container.invites.pending_joins(str(guild.id)):
            member_id = int(join.invitee_id)
            fetch = False
            if (
                guild.get_member(member_id) is None
                and fetch_budget > 0
                and not self._is_missing_member(guild.id, member_id)
            ):
                fetch = True
                fetch_budget -= 1
            member = await self._resolve_member(guild, member_id, fetch=fetch)
            if member is None:
                continue
            if any(role.id == role_id for role in member.roles):
                await self._container.invites.on_verified(str(guild.id), join.invitee_id)
        await self._refresh_pending_cache(guild)

    async def _settle_loop(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                for guild in list(self.bot.guilds):
                    await self._settle_verified(guild)
                    await self._container.invites.retry_unpaid(str(guild.id))
            except asyncio.CancelledError:
                raise
            except Exception:
                self._logger.exception("invite_settle_tick_failed")
            await asyncio.sleep(INVITE_SETTLE_SECONDS)

    async def _refresh_pending_cache(self, guild: discord.Guild) -> None:
        pending = await self._container.invites.pending_joins(str(guild.id))
        self._pending_invitees[guild.id] = {join.invitee_id for join in pending if not join.is_paid()}

    async def _credit_if_verified(self, member: discord.Member) -> None:
        pending = self._pending_invitees.get(member.guild.id)
        if pending is not None and str(member.id) not in pending:
            return
        if not await self._has_member_role(member):
            return
        join = await self._container.invites.on_verified(str(member.guild.id), str(member.id))
        if join is not None and join.is_paid():
            self._pending_invitees.setdefault(member.guild.id, set()).discard(str(member.id))

    def _remember_missing_member(self, guild_id: int, member_id: int) -> None:
        self._missing_members.setdefault(guild_id, {})[member_id] = datetime.now(UTC)

    def _forget_missing_member(self, guild_id: int, member_id: int) -> None:
        missing = self._missing_members.get(guild_id)
        if missing is not None:
            missing.pop(member_id, None)

    def _is_missing_member(self, guild_id: int, member_id: int) -> bool:
        missing = self._missing_members.get(guild_id)
        if not missing:
            return False
        seen_at = missing.get(member_id)
        if seen_at is None:
            return False
        if datetime.now(UTC) - seen_at > MISSING_MEMBER_TTL:
            missing.pop(member_id, None)
            return False
        return True

    def _guild_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[guild_id] = lock
        return lock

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
