from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from casino.container import AppContainer
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.interactions import ack, send_panel
from casino.errors import InviteError
from casino.logging.logger import LogContext, get_logger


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
                await self._refresh_invites(guild)
                await self._settle_verified(guild)
                await self._container.invites.retry_unpaid(str(guild.id))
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

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        guild = member.guild
        used = await self._used_invite(guild)
        if used is None:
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
                continue
            if role in member.roles:
                await self._container.invites.on_verified(str(guild.id), join.invitee_id)
