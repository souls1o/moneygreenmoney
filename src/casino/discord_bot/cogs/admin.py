from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from casino.container import AppContainer
from casino.discord_bot.presentation.builder import CasinoPanel
from casino.discord_bot.presentation.config_view import build_admin_config
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.interactions import ack, send_panel
from casino.discord_bot.staff import can_use_staff_command, require_staff_command
from casino.domain.enums import GameType, GuildConfigSlot, UserRole
from casino.domain.invite import parse_discord_ids
from casino.domain.records import UserRecord
from casino.errors import InviteError
from casino.logging.logger import LogContext, get_logger
from casino.utils.money import SolAmount


class AdminCog(commands.Cog):
    admin = app_commands.Group(
        name="admin",
        description="House administration",
        default_permissions=None,
        allowed_installs=app_commands.AppInstallationType(guild=True, user=False),
        allowed_contexts=app_commands.AppCommandContext(guild=True, dm_channel=False, private_channel=False),
    )

    def __init__(self, bot: commands.Bot, container: AppContainer) -> None:
        self.bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)

    def _role_ids(self, interaction: discord.Interaction) -> list[int]:
        if isinstance(interaction.user, discord.Member):
            return [role.id for role in interaction.user.roles]
        return []

    async def _guard(self, interaction: discord.Interaction, command: str) -> None:
        await require_staff_command(interaction, self._container, command)

    async def _can_manage_house(self, interaction: discord.Interaction) -> bool:
        return await can_use_staff_command(interaction, self._container, "reset_housestats")

    @admin.command(name="credit", description="Credit SOL to a player")
    @app_commands.describe(member="Player", amount_sol="SOL amount", reason="Ledger reason")
    async def credit(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount_sol: str,
        reason: str,
    ) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:credit")
        with LogContext.bind(userId=str(member.id)):
            user = await self._container.admin.adjust(
                target_discord_id=str(member.id),
                amount=SolAmount.parse(amount_sol),
                credit=True,
                reason=reason,
                actor_id=str(interaction.user.id),
            )
            await send_panel(
                interaction,
                self._embeds.success(
                    "Credited",
                    f"{member.mention} now has `{self._container.math.format_sol(user.sol_balance)} SOL`.",
                ),
            )

    @admin.command(name="debit", description="Debit SOL from a player")
    @app_commands.describe(member="Player", amount_sol="SOL amount", reason="Ledger reason")
    async def debit(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount_sol: str,
        reason: str,
    ) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:debit")
        with LogContext.bind(userId=str(member.id)):
            user = await self._container.admin.adjust(
                target_discord_id=str(member.id),
                amount=SolAmount.parse(amount_sol),
                credit=False,
                reason=reason,
                actor_id=str(interaction.user.id),
            )
            await send_panel(
                interaction,
                self._embeds.success(
                    "Debited",
                    f"{member.mention} now has `{self._container.math.format_sol(user.sol_balance)} SOL`.",
                ),
            )

    @admin.command(name="cancel", description="Force-cancel an open coinflip")
    @app_commands.describe(game_id="Coinflip game ID")
    async def cancel(self, interaction: discord.Interaction, game_id: str) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:cancel")
        await self._container.admin.cancel_game(game_id.strip(), str(interaction.user.id))
        await send_panel(
            interaction,
            self._embeds.success("Cancelled", f"Game `{game_id}` was refunded."),
        )

    @admin.command(name="expire", description="Auto-flip full tables that have waited an hour")
    async def expire(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:expire")
        count = await self._container.admin.expire_games()
        await send_panel(
            interaction,
            self._embeds.success("Auto-flip pass", f"Resolved `{count}` full tables."),
        )

    @admin.command(name="remove-weekly", description="Remove a player from the current weekly race leaderboard")
    @app_commands.describe(member="Player to remove from this week's race. Works even if they left the server.")
    async def remove_weekly(self, interaction: discord.Interaction, member: discord.User) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:remove-weekly")
        if interaction.guild_id is None:
            await send_panel(interaction, self._embeds.error("Use this command in a server."))
            return
        with LogContext.bind(userId=str(member.id), guildId=str(interaction.guild_id)):
            race = await self._container.wager_races.remove_from_leaderboard(
                str(interaction.guild_id),
                str(member.id),
            )
            from casino.discord_bot.bot import CasinoBot

            if isinstance(self.bot, CasinoBot):
                await self.bot.wager_race.on_open(race)
            await send_panel(
                interaction,
                self._embeds.success(
                    "Removed from weekly race",
                    f"{member.mention} is off this week's leaderboard. Their later wagers will not count until the next race.",
                ),
            )

    @admin.command(
        name="fix-invites",
        description="Credit missed invites for one inviter from Discord's joined-by list",
    )
    @app_commands.describe(
        inviter="Player whose invites should be repaired",
        members="Paste every member Discord shows as joined by this inviter. Mentions or IDs both work.",
    )
    async def fix_invites(
        self,
        interaction: discord.Interaction,
        inviter: discord.User,
        members: str,
    ) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:fix-invites")
        if not self._container.invites.enabled:
            await send_panel(interaction, self._embeds.error("The invite event has ended."))
            return
        if interaction.guild is None:
            await send_panel(interaction, self._embeds.error("Use this command in a server."))
            return
        invitee_ids = parse_discord_ids(members)
        if not invitee_ids:
            await send_panel(
                interaction,
                self._embeds.error("Paste the member mentions or IDs Discord shows for this inviter."),
            )
            return
        with LogContext.bind(userId=str(inviter.id), guildId=str(interaction.guild.id)):
            credited: list[str] = []
            already: list[str] = []
            waiting: list[str] = []
            skipped: list[tuple[str, str | None]] = []
            for invitee_id in invitee_ids:
                if invitee_id == str(inviter.id):
                    continue
                existing = await self._container.invites.find_join(str(interaction.guild.id), invitee_id)
                if existing is not None and existing.is_paid() and existing.inviter_id == str(inviter.id):
                    already.append(invitee_id)
                    continue
                if existing is not None and existing.is_paid() and existing.inviter_id != str(inviter.id):
                    skipped.append((invitee_id, existing.inviter_id))
                    continue
                verified = await self._invitee_has_member_role(interaction.guild, int(invitee_id))
                try:
                    join = await self._container.invites.repair_invite(
                        str(interaction.guild.id),
                        str(inviter.id),
                        invitee_id,
                        verified=verified,
                    )
                except InviteError:
                    latest = await self._container.invites.find_join(str(interaction.guild.id), invitee_id)
                    credited_to = latest.inviter_id if latest is not None and latest.is_paid() else None
                    skipped.append((invitee_id, credited_to))
                    continue
                if join.is_paid() and (existing is None or not existing.is_paid()):
                    credited.append(invitee_id)
                elif join.is_paid():
                    already.append(invitee_id)
                else:
                    waiting.append(invitee_id)
            stats = await self._container.invites.stats(str(interaction.guild.id), str(inviter.id))
            lines = [
                f"{inviter.mention} now has **{stats.valid_invites}** valid invites.",
                f"Newly credited: {self._mention_ids(credited)}",
                f"Already counted: {self._mention_ids(already)}",
            ]
            if waiting:
                lines.append(f"Waiting on Member role: {self._mention_ids(waiting)}")
            if skipped:
                lines.append("Skipped, already credited to someone else:")
                for invitee_id, credited_to in skipped:
                    if credited_to:
                        lines.append(f"<@{invitee_id}> was credited to <@{credited_to}>")
                    else:
                        lines.append(f"<@{invitee_id}>")
            panel = self._embeds.success("Invites repaired", "\n".join(lines))
            panel.allowed_mentions = discord.AllowedMentions(users=True, roles=False, everyone=False)
            await send_panel(interaction, panel)

    def _mention_ids(self, user_ids: list[str]) -> str:
        if not user_ids:
            return "none"
        return " ".join(f"<@{user_id}>" for user_id in user_ids)

    async def _invitee_has_member_role(self, guild: discord.Guild, invitee_id: int) -> bool:
        config = await self._container.guild_configs.get(str(guild.id))
        if not config.member_role_id:
            return False
        member = guild.get_member(invitee_id)
        if member is None:
            try:
                member = await guild.fetch_member(invitee_id)
            except (discord.NotFound, discord.HTTPException):
                return False
        role_id = int(config.member_role_id)
        return any(role.id == role_id for role in member.roles)

    @admin.command(name="house", description="Show house treasury")
    async def house(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:house")
        treasury = await self._container.admin.house_treasury()
        await send_panel(
            interaction,
            self._embeds.house(
                treasury.sol_balance_lamports,
                treasury.total_fees_collected_lamports,
            ),
            )

    @app_commands.command(name="check_balance", description="Check a member's casino balance")
    @app_commands.describe(member="Member whose balance to inspect")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def check_balance(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await ack(interaction)
        await self._guard(interaction, "check_balance")
        with LogContext.bind(userId=str(member.id)):
            user = await self._container.users.get(str(member.id))
            quote = await self._container.price.get_quote(allow_stale=True)
            registered = user is not None
            if user is None:
                user = UserRecord(discord_id=str(member.id), deposit_memo="")
            panel = self._embeds.admin_player_balance(
                user,
                quote,
                member=member.mention,
                registered=registered,
            )
            await send_panel(interaction, panel)
            panel.stop()

    @app_commands.command(
        name="credit_deposit",
        description="Scan a member's deposit address and credit any missed on-chain deposit",
    )
    @app_commands.describe(member="Member who deposited but was not credited")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def credit_deposit(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await ack(interaction)
        try:
            await self._guard(interaction, "credit_deposit")
            with LogContext.bind(userId=str(member.id)):
                user = await self._container.users.get_or_create(str(member.id))
                credited = await self._container.deposits.reconcile_user(user.discord_id)
                if credited is None:
                    await send_panel(
                        interaction,
                        self._embeds.error(
                            "No uncredited deposit was found on that member's deposit address."
                        ),
                    )
                    return
                quote = None
                try:
                    quote = await self._container.price.get_quote(allow_stale=True)
                except Exception:
                    quote = self._container.price.peek_cache()
                usd = ""
                if quote is not None:
                    fiat = self._container.math.sol_to_fiat(
                        credited.sol_balance, quote.sol_price("USD")
                    )
                    usd = f" ({self._container.math.format_fiat_symbol(fiat, 'USD')})"
                await send_panel(
                    interaction,
                    self._embeds.success(
                        "Deposit credited",
                        (
                            f"{member.mention} now has "
                            f"`{self._container.math.format_sol(credited.sol_balance)} SOL`{usd}."
                        ),
                    ),
                )
        except Exception as exc:
            get_logger(self.__class__.__name__).exception("credit_deposit_failed")
            await send_panel(
                interaction,
                self._embeds.error(f"Could not scan that deposit address: {exc}"),
            )

    @app_commands.command(
        name="complete_withdrawal",
        description="Pay an already-debited withdrawal from the super wallet if it never landed on-chain",
    )
    @app_commands.describe(member="Member who was debited but did not receive SOL")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def complete_withdrawal(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await ack(interaction)
        try:
            await self._guard(interaction, "complete_withdrawal")
            with LogContext.bind(userId=str(member.id)):
                result = await self._container.withdrawals.complete_unconfirmed(str(member.id))
                await send_panel(
                    interaction,
                    self._embeds.success(
                        "Withdrawal sent",
                        (
                            f"Paid `{self._container.math.format_sol(result.amount)} SOL` "
                            f"to `{result.destination}` for {member.mention}.\n"
                            f"Signature `{result.signature}`."
                        ),
                    ),
                )
        except Exception as exc:
            get_logger(self.__class__.__name__).exception("complete_withdrawal_failed")
            await send_panel(
                interaction,
                self._embeds.error(f"Could not complete that withdrawal: {exc}"),
            )

    @app_commands.command(name="housestats", description="Show house balance, super wallet, and timeframe stats")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def housestats(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        role_ids = self._role_ids(interaction)
        config = None
        if interaction.guild_id is not None:
            config = await self._container.guild_configs.get(str(interaction.guild_id))
        administrator = isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator
        if not (
            self._container.permissions.can_view_house_stats(interaction.user.id, role_ids, config)
            or self._container.permissions.can_use_staff_command(
                interaction.user.id,
                role_ids,
                "housestats",
                config,
                administrator=administrator,
            )
        ):
            self._container.permissions.require_house_stats_viewer(interaction.user.id, role_ids, config)
        report = await self._container.house_stats.snapshot()
        await send_panel(
            interaction,
            self._embeds.house_stats(
                report,
                actions=await self._can_manage_house(interaction),
            ),
        )

    @app_commands.command(name="reset_housestats", description="Reset house stats windows and lifetime fees")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def reset_housestats(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        await self._guard(interaction, "reset_housestats")
        await self._container.admin.reset_house_stats(str(interaction.user.id))
        await send_panel(
            interaction,
            self._embeds.success(
                "House stats reset",
                "Timeframe stats and lifetime fees start from now. The house book balance was not changed.",
            ),
        )

    @app_commands.command(name="clear_housebal", description="Set the house book SOL balance to zero")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def clear_housebal(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        await self._guard(interaction, "clear_housebal")
        treasury = await self._container.admin.clear_house_balance(str(interaction.user.id))
        await send_panel(
            interaction,
            self._embeds.success(
                "House book cleared",
                f"House book is now `{self._container.math.format_sol(SolAmount.from_lamports(treasury.sol_balance_lamports))} SOL`.",
            ),
        )

    @admin.command(name="fund-house", description="Add SOL to house reserves for call-bot")
    @app_commands.describe(amount_sol="SOL amount to add to reserves")
    async def fund_house(self, interaction: discord.Interaction, amount_sol: str) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:fund-house")
        treasury = await self._container.admin.fund_house(
            SolAmount.parse(amount_sol),
            str(interaction.user.id),
        )
        await send_panel(
            interaction,
            self._embeds.house(
                treasury.sol_balance_lamports,
                treasury.total_fees_collected_lamports,
            ),
        )

    @admin.command(name="config", description="Set lobby, outcomes, roles, PF, and admin alert channels")
    async def config(self, interaction: discord.Interaction) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:config")
        if interaction.guild_id is None:
            await send_panel(interaction, self._embeds.error("Use this command in a server."))
            return
        config = await self._container.guild_configs.get(str(interaction.guild_id))
        panel = build_admin_config(self._container, self._embeds, config, guild=interaction.guild)
        await send_panel(interaction, panel)

    @admin.command(name="post", description="Send casino embeds to a channel")
    @app_commands.describe(
        embed="Which embed to send",
        channel="Destination channel. Leave empty to use configured channels or this channel.",
    )
    @app_commands.choices(
        embed=[
            app_commands.Choice(name="How to play", value="howto"),
            app_commands.Choice(name="Coinflip how to play", value="coinflip"),
            app_commands.Choice(name="Open coinflips header", value="open_coinflips"),
            app_commands.Choice(name="Open dice header", value="open_dice"),
            app_commands.Choice(name="Coinflip outcomes header", value="coinflip_outcomes"),
            app_commands.Choice(name="Dice header", value="dice"),
            app_commands.Choice(name="Dice outcomes header", value="dice_outcomes"),
            app_commands.Choice(name="Blackjack outcomes header", value="blackjack_outcomes"),
            app_commands.Choice(name="Target outcomes header", value="target_outcomes"),
            app_commands.Choice(name="Jackpot panel", value="jackpot"),
            app_commands.Choice(name="Jackpot history header", value="jackpot_history"),
            app_commands.Choice(name="Baccarat panel", value="baccarat"),
            app_commands.Choice(name="Baccarat history header", value="baccarat_history"),
            app_commands.Choice(name="Wager race panel", value="wager_race"),
            app_commands.Choice(name="Wager race logs header", value="wager_race_history"),
            app_commands.Choice(name="Tips log header", value="tips"),
            app_commands.Choice(name="Provably fair panel", value="provably_fair"),
            app_commands.Choice(name="Verify panel", value="verify"),
            app_commands.Choice(name="Support panel", value="support"),
            app_commands.Choice(name="Deposit alerts header", value="deposits"),
            app_commands.Choice(name="Withdrawal alerts header", value="withdrawals"),
            app_commands.Choice(name="House ledger header", value="house_ledger"),
            app_commands.Choice(name="All configured channels", value="all_configured"),
        ]
    )
    async def post(
        self,
        interaction: discord.Interaction,
        embed: app_commands.Choice[str],
        channel: discord.TextChannel | None = None,
    ) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:post")
        if interaction.guild is None:
            await send_panel(interaction, self._embeds.error("Use this command in a server."))
            return
        here = interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None
        posted = await self._post_embeds(interaction.guild, embed.value, channel, here)
        if not posted:
            await interaction.followup.send(
                **self._embeds.error(
                    "Nothing was posted. Set channels in `/admin config` or pass a text channel."
                ).send_kwargs(ephemeral=True)
            )
            return
        await interaction.followup.send(
            **self._embeds.success("Posted", "\n".join(posted)).send_kwargs(ephemeral=True)
        )

    async def _post_embeds(
        self,
        guild: discord.Guild,
        kind: str,
        explicit: discord.TextChannel | None,
        fallback: discord.TextChannel | None,
    ) -> list[str]:
        config = await self._container.guild_configs.get(str(guild.id))
        chosen = str(explicit.id) if explicit else None
        here = str(fallback.id) if fallback else None
        jobs: list[tuple[str | None, CasinoPanel]] = []
        if kind == "all_configured":
            jobs = [
                (config.listing_channel_id(GameType.COINFLIP), self._embeds.channel_open_coinflips()),
                (config.listing_channel_id(GameType.DICE), self._embeds.channel_open_dice()),
                (config.coinflip_outcomes_channel_id, self._embeds.channel_outcomes("coinflip")),
                (config.dice_outcomes_channel_id, self._embeds.channel_outcomes("dice")),
                (config.blackjack_outcomes_channel_id, self._embeds.channel_outcomes("blackjack")),
                (config.target_outcomes_channel_id, self._embeds.channel_outcomes("target")),
                (config.jackpot_history_channel_id, self._embeds.channel_outcomes("jackpot")),
                (config.baccarat_history_channel_id, self._embeds.channel_outcomes("baccarat")),
                (config.wager_race_history_channel_id, self._embeds.channel_wager_race_history()),
                (config.tips_channel_id, self._embeds.channel_tips()),
                (config.deposit_alerts_channel_id, self._embeds.channel_deposit_alerts()),
                (config.withdrawal_alerts_channel_id, self._embeds.channel_withdrawal_alerts()),
                (config.house_ledger_channel_id, self._embeds.channel_house_ledger()),
            ]
        elif kind == "howto":
            jobs = [(chosen or here, self._embeds.howto())]
        elif kind == "coinflip":
            jobs = [(chosen or here, self._embeds.channel_coinflip())]
        elif kind == "open_coinflips":
            jobs = [(chosen or config.listing_channel_id(GameType.COINFLIP), self._embeds.channel_open_coinflips())]
        elif kind == "open_dice":
            jobs = [(chosen or config.listing_channel_id(GameType.DICE), self._embeds.channel_open_dice())]
        elif kind == "coinflip_outcomes":
            jobs = [(chosen or config.coinflip_outcomes_channel_id, self._embeds.channel_outcomes("coinflip"))]
        elif kind == "dice":
            jobs = [(chosen or here, self._embeds.channel_dice())]
        elif kind == "dice_outcomes":
            jobs = [(chosen or config.dice_outcomes_channel_id, self._embeds.channel_outcomes("dice"))]
        elif kind == "blackjack_outcomes":
            jobs = [(chosen or config.blackjack_outcomes_channel_id, self._embeds.channel_outcomes("blackjack"))]
        elif kind == "target_outcomes":
            jobs = [(chosen or config.target_outcomes_channel_id, self._embeds.channel_outcomes("target"))]
        elif kind == "jackpot_history":
            jobs = [(chosen or config.jackpot_history_channel_id, self._embeds.channel_outcomes("jackpot"))]
        elif kind == "baccarat_history":
            jobs = [(chosen or config.baccarat_history_channel_id, self._embeds.channel_outcomes("baccarat"))]
        elif kind == "wager_race_history":
            jobs = [(chosen or config.wager_race_history_channel_id, self._embeds.channel_wager_race_history())]
        elif kind == "tips":
            jobs = [(chosen or config.tips_channel_id, self._embeds.channel_tips())]
        elif kind == "deposits":
            jobs = [(chosen or config.deposit_alerts_channel_id, self._embeds.channel_deposit_alerts())]
        elif kind == "withdrawals":
            jobs = [(chosen or config.withdrawal_alerts_channel_id, self._embeds.channel_withdrawal_alerts())]
        elif kind == "house_ledger":
            jobs = [(chosen or config.house_ledger_channel_id, self._embeds.channel_house_ledger())]

        posted: list[str] = []
        for channel_id, payload in jobs:
            if not channel_id:
                continue
            destination = guild.get_channel(int(channel_id))
            if not isinstance(destination, discord.TextChannel):
                continue
            try:
                await destination.send(**payload.send_kwargs())
                payload.stop()
            except discord.HTTPException:
                continue
            posted.append(f"{payload.title} → {destination.mention}")
        if kind in {"provably_fair", "all_configured"}:
            pf_line = await self._post_provably_fair(guild, chosen if kind == "provably_fair" else None)
            if pf_line:
                posted.append(pf_line)
        if kind in {"verify", "all_configured"}:
            verify_line = await self._post_verify(guild, chosen if kind == "verify" else None)
            if verify_line:
                posted.append(verify_line)
        if kind in {"support", "all_configured"}:
            support_line = await self._post_support(guild, chosen if kind == "support" else None)
            if support_line:
                posted.append(support_line)
        if kind in {"jackpot", "all_configured"}:
            jackpot_line = await self._post_jackpot(guild, chosen if kind == "jackpot" else None)
            if jackpot_line:
                posted.append(jackpot_line)
        if kind in {"baccarat", "all_configured"}:
            baccarat_line = await self._post_baccarat(guild, chosen if kind == "baccarat" else None)
            if baccarat_line:
                posted.append(baccarat_line)
        if kind in {"wager_race", "all_configured"}:
            race_line = await self._post_wager_race(guild, chosen if kind == "wager_race" else None)
            if race_line:
                posted.append(race_line)
        return posted

    async def _post_provably_fair(self, guild: discord.Guild, override_channel_id: str | None) -> str | None:
        from casino.discord_bot.bot import CasinoBot

        if override_channel_id:
            config = await self._container.guild_configs.get(str(guild.id))
            if config.provably_fair_channel_id != override_channel_id:
                await self._container.guild_configs.set_slot(
                    str(guild.id), GuildConfigSlot.PROVABLY_FAIR, override_channel_id
                )
        if not isinstance(self.bot, CasinoBot):
            return None
        message = await self.bot.tables.ensure_provably_fair_panel(str(guild.id))
        if message is None:
            return None
        channel = message.channel
        mention = channel.mention if isinstance(channel, discord.TextChannel) else "provably fair"
        return f"Provably fair → {mention}"

    async def _post_verify(self, guild: discord.Guild, override_channel_id: str | None) -> str | None:
        from casino.discord_bot.cogs.verification import VerificationCog

        if override_channel_id:
            config = await self._container.guild_configs.get(str(guild.id))
            if config.verify_channel_id != override_channel_id:
                await self._container.guild_configs.set_slot(
                    str(guild.id), GuildConfigSlot.VERIFY, override_channel_id
                )
        cog = self.bot.get_cog("VerificationCog")
        if not isinstance(cog, VerificationCog):
            return None
        message = await cog.ensure_panel(str(guild.id))
        if message is None:
            return None
        channel = message.channel
        mention = channel.mention if isinstance(channel, discord.TextChannel) else "verify"
        return f"Verify → {mention}"

    async def _post_support(self, guild: discord.Guild, override_channel_id: str | None) -> str | None:
        from casino.discord_bot.bot import CasinoBot

        if override_channel_id:
            config = await self._container.guild_configs.get(str(guild.id))
            if config.support_channel_id != override_channel_id:
                await self._container.guild_configs.set_slot(
                    str(guild.id), GuildConfigSlot.SUPPORT, override_channel_id
                )
        if not isinstance(self.bot, CasinoBot):
            return None
        message = await self.bot.tickets.ensure_panel(str(guild.id))
        if message is None:
            return None
        channel = message.channel
        mention = channel.mention if isinstance(channel, discord.TextChannel) else "support"
        return f"Support → {mention}"

    async def _post_jackpot(self, guild: discord.Guild, override_channel_id: str | None) -> str | None:
        from casino.discord_bot.bot import CasinoBot

        if override_channel_id:
            config = await self._container.guild_configs.get(str(guild.id))
            if config.jackpot_channel_id != override_channel_id:
                await self._container.guild_configs.set_slot(
                    str(guild.id), GuildConfigSlot.JACKPOT, override_channel_id
                )
        if not isinstance(self.bot, CasinoBot):
            return None
        message = await self.bot.jackpots.ensure(str(guild.id), channel_id=override_channel_id)
        if message is None:
            return None
        channel = message.channel
        mention = channel.mention if isinstance(channel, discord.TextChannel) else "jackpot"
        return f"Jackpot → {mention}"

    async def _post_baccarat(self, guild: discord.Guild, override_channel_id: str | None) -> str | None:
        from casino.discord_bot.bot import CasinoBot

        if override_channel_id:
            config = await self._container.guild_configs.get(str(guild.id))
            if config.baccarat_channel_id != override_channel_id:
                await self._container.guild_configs.set_slot(
                    str(guild.id), GuildConfigSlot.BACCARAT, override_channel_id
                )
        if not isinstance(self.bot, CasinoBot):
            return None
        message = await self.bot.baccarat_tables.ensure(str(guild.id), channel_id=override_channel_id)
        if message is None:
            return None
        channel = message.channel
        mention = channel.mention if isinstance(channel, discord.TextChannel) else "baccarat"
        return f"Baccarat → {mention}"

    async def _post_wager_race(self, guild: discord.Guild, override_channel_id: str | None) -> str | None:
        from casino.discord_bot.bot import CasinoBot

        if override_channel_id:
            config = await self._container.guild_configs.get(str(guild.id))
            if config.wager_race_channel_id != override_channel_id:
                await self._container.guild_configs.set_slot(
                    str(guild.id), GuildConfigSlot.WAGER_RACE, override_channel_id
                )
        if not isinstance(self.bot, CasinoBot):
            return None
        message = await self.bot.wager_race.ensure(str(guild.id), channel_id=override_channel_id)
        if message is None:
            return None
        channel = message.channel
        mention = channel.mention if isinstance(channel, discord.TextChannel) else "wager race"
        return f"Wager race → {mention}"

    @admin.command(name="grant-role", description="Grant founder or moderator")
    @app_commands.describe(member="Player", role="founder or moderator")
    @app_commands.choices(
        role=[
            app_commands.Choice(name="founder", value="founder"),
            app_commands.Choice(name="moderator", value="moderator"),
        ]
    )
    async def grant_role(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        role: app_commands.Choice[str],
    ) -> None:
        await ack(interaction)
        await self._guard(interaction, "admin:grant-role")
        updated = await self._container.admin.grant_role(str(member.id), UserRole(role.value))
        await send_panel(
            interaction,
            self._embeds.success(
                "Role granted",
                f"{member.mention} roles: {', '.join(r.value for r in updated.roles)}",
            ),
        )
