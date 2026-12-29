from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from casino.container import AppContainer
from casino.domain.rain import rain_status_texts
from casino.discord_bot.cogs.admin import AdminCog
from casino.discord_bot.cogs.affiliate import AffiliateCog
from casino.discord_bot.cogs.balance import BalanceCog
from casino.discord_bot.cogs.help import HelpCog
from casino.discord_bot.cogs.blackjack import BlackjackCog
from casino.discord_bot.cogs.coinflip import CoinflipCog
from casino.discord_bot.cogs.dice import DiceCog
from casino.discord_bot.cogs.invites import InvitesCog
from casino.discord_bot.cogs.invest import InvestCog
from casino.discord_bot.cogs.baccarat import BaccaratCog
from casino.discord_bot.cogs.limbo import LimboCog
from casino.discord_bot.cogs.mines import MinesCog
from casino.discord_bot.cogs.hilo import HiloCog
from casino.discord_bot.cogs.videopoker import VideoPokerCog
from casino.discord_bot.cogs.rocket import RocketCog
from casino.discord_bot.cogs.tower import TowerCog
from casino.discord_bot.cogs.target import TargetCog
from casino.discord_bot.cogs.profile import ProfileCog
from casino.discord_bot.cogs.rank import RankCog
from casino.discord_bot.cogs.rain import RainCog
from casino.discord_bot.cogs.settings import SettingsCog
from casino.discord_bot.cogs.support import SupportCog
from casino.discord_bot.cogs.verification import VerificationCog
from casino.discord_bot.cogs.weekly import WeeklyCog
from casino.discord_bot.presentation.admin_alerts import AdminChannelPresenter
from casino.discord_bot.presentation.errors import DiscordErrorPresenter
from casino.discord_bot.presentation.interactions import send_panel
from casino.discord_bot.presentation.notifications import GameNotificationPresenter
from casino.discord_bot.presentation.baccarat import BaccaratPresenter
from casino.discord_bot.presentation.jackpot import JackpotPresenter
from casino.discord_bot.presentation.public_logs import PublicLogPresenter
from casino.discord_bot.presentation.wager_race import WagerRacePresenter
from casino.discord_bot.presentation.wager_ranks import WagerRankPresenter
from casino.discord_bot.presentation.rain import RainPresenter
from casino.discord_bot.presentation.table import GameTablePresenter
from casino.discord_bot.presentation.tickets import TicketPresenter
from casino.logging.logger import get_logger


class CasinoBot(commands.Bot):
    def __init__(self, container: AppContainer) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True
        intents.message_content = True
        intents.presences = True
        super().__init__(command_prefix="!", intents=intents)
        self.tree.allowed_installs = app_commands.AppInstallationType(guild=True, user=False)
        self.tree.allowed_contexts = app_commands.AppCommandContext(
            guild=True, dm_channel=False, private_channel=False
        )
        self.container = container
        self.notifications = GameNotificationPresenter(self, container)
        self.admin_alerts = AdminChannelPresenter(self, container)
        self.tables = GameTablePresenter(self, container, self.notifications, self.admin_alerts)
        self.rains = RainPresenter(self, container)
        self.jackpots = JackpotPresenter(self, container)
        self.baccarat_tables = BaccaratPresenter(self, container)
        self.wager_race = WagerRacePresenter(self, container)
        self.wager_ranks = WagerRankPresenter(self, container)
        container.user_repository.set_stats_listener(self.wager_ranks.schedule_user)
        self.public_logs = PublicLogPresenter(self, container)
        self.tickets = TicketPresenter(self, container)
        container.deposits.set_listeners(
            on_credited=self.admin_alerts.on_player_deposit,
        )
        container.withdrawals.set_listener(self.admin_alerts.on_withdrawal)
        self._errors = DiscordErrorPresenter()
        self._logger = get_logger("casino.discord")
        self._presence_status_texts: dict[int, tuple[str, ...]] = {}

    async def setup_hook(self) -> None:
        from casino.discord_bot.cogs.router import ComponentRouterCog

        self.container.expiry_worker.set_listener(self.tables.on_resolved)
        self.container.expiry_worker.set_channel_listener(self.tables.on_table_cleared)
        self.container.rain_worker.set_listener(self.rains.on_settled)
        self.container.jackpot_worker.set_listeners(
            on_settled=self.jackpots.on_settled,
            on_reset=self.jackpots.on_reset,
        )
        self.container.baccarat_worker.set_listeners(
            on_settled=self.baccarat_tables.on_settled,
            on_reset=self.baccarat_tables.on_reset,
        )
        self.container.wager_race_worker.set_listeners(
            on_settled=self.wager_race.on_settled,
            on_open=self.wager_race.on_open,
        )
        await self.add_cog(BalanceCog(self, self.container))
        await self.add_cog(HelpCog(self, self.container))
        await self.add_cog(CoinflipCog(self, self.container))
        await self.add_cog(DiceCog(self, self.container))
        await self.add_cog(BlackjackCog(self, self.container))
        await self.add_cog(TargetCog(self, self.container))
        await self.add_cog(LimboCog(self, self.container))
        await self.add_cog(MinesCog(self, self.container))
        await self.add_cog(BaccaratCog(self, self.container))
        await self.add_cog(TowerCog(self, self.container))
        await self.add_cog(RocketCog(self, self.container))
        await self.add_cog(HiloCog(self, self.container))
        await self.add_cog(VideoPokerCog(self, self.container))
        await self.add_cog(ProfileCog(self, self.container))
        await self.add_cog(RankCog(self, self.container))
        await self.add_cog(AffiliateCog(self, self.container))
        await self.add_cog(InvitesCog(self, self.container))
        await self.add_cog(WeeklyCog(self, self.container))
        await self.add_cog(InvestCog(self, self.container))
        await self.add_cog(SettingsCog(self, self.container))
        await self.add_cog(AdminCog(self, self.container))
        await self.add_cog(RainCog(self, self.container))
        await self.add_cog(VerificationCog(self, self.container))
        await self.add_cog(SupportCog(self, self.container))
        await self.add_cog(ComponentRouterCog(self, self.container))
        self.tree.on_error = self.on_app_command_error
        global_synced = await self.tree.sync()
        guild_id = self.container.settings.discord_guild_id
        guild_count = 0
        if guild_id:
            guild = discord.Object(id=guild_id)
            # Guild copies of the same global commands show twice in the home server.
            self.tree.clear_commands(guild=guild)
            guild_count = len(await self.tree.sync(guild=guild))
        self._logger.info(
            "commands_synced",
            globalCount=len(global_synced),
            guildCount=guild_count,
        )

    def remember_presence_texts(self, member: discord.Member | discord.User | None) -> None:
        if member is None:
            return
        texts = rain_status_texts(member)
        if texts:
            self._presence_status_texts[member.id] = texts

    def remembered_presence_texts(self, user_id: int) -> tuple[str, ...]:
        return self._presence_status_texts.get(user_id, ())

    async def on_presence_update(self, before: discord.Member, after: discord.Member) -> None:
        self.remember_presence_texts(after)

    async def on_disconnect(self) -> None:
        self._logger.warning("discord_disconnected")

    async def on_resumed(self) -> None:
        self._logger.info("discord_resumed")

    async def on_ready(self) -> None:
        self._logger.info("discord_ready", user=str(self.user), userId=str(self.user.id) if self.user else None)
        try:
            await self.rains.resume()
        except Exception:
            self._logger.exception("rain_resume_failed")
        try:
            await self.jackpots.resume()
        except Exception:
            self._logger.exception("jackpot_resume_failed")
        try:
            await self.baccarat_tables.resume()
        except Exception:
            self._logger.exception("baccarat_resume_failed")
        try:
            await self.wager_race.resume()
        except Exception:
            self._logger.exception("wager_race_resume_failed")
        try:
            await self.tables.resume()
        except Exception:
            self._logger.exception("game_resume_failed")

    async def on_member_join(self, member: discord.Member) -> None:
        user = await self.container.users.get(str(member.id))
        if user is None:
            return
        await self.wager_ranks.sync_member(member, user)

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError
    ) -> None:
        root = error.original if isinstance(error, discord.app_commands.CommandInvokeError) else error
        self._logger.warning("command_error", error=str(root), userId=str(interaction.user.id))
        panel = self._errors.panel_for(root)
        try:
            await send_panel(interaction, panel, ephemeral=True)
        except discord.HTTPException:
            self._logger.warning("command_error_unacked", userId=str(interaction.user.id))
