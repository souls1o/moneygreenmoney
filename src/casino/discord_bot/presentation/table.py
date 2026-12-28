from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import discord

from casino.container import AppContainer
from casino.discord_bot.installs import is_inline_game
from casino.discord_bot.presentation.admin_alerts import AdminChannelPresenter
from casino.discord_bot.presentation.builder import CasinoPanel
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.notifications import GameNotificationPresenter
from casino.domain.enums import GameStatus
from casino.domain.records import DicePlayResult, GameRecord, is_house_seat
from casino.domain.limbo import (
    LIMBO_CRASH_SECONDS,
    LIMBO_CRASH_STEP,
    LIMBO_START,
    limbo_crash_at,
)
from casino.domain.target import target_draw_frames, target_draw_interval
from casino.errors import GameError
from casino.logging.logger import get_logger
from casino.utils.channel_names import GameChannelNamer

COMPLETED_RESUME_WINDOW = timedelta(minutes=15)


class GameTablePresenter:
    """Creates private table channels and mirrors game state to listing, outcomes, and PF."""

    def __init__(
        self,
        bot: discord.Client,
        container: AppContainer,
        notifications: GameNotificationPresenter | None = None,
        admin_alerts: AdminChannelPresenter | None = None,
    ) -> None:
        self._bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)
        self._notifications = notifications
        self._admin_alerts = admin_alerts
        self._namer = GameChannelNamer()
        self._logger = get_logger("casino.discord.table")
        self._dice_locks: dict[str, asyncio.Lock] = {}
        self._limbo_redealt: set[str] = set()
        self._blackjack_redealt: set[str] = set()
        self._resume_lock = asyncio.Lock()
        self._did_completed_resume = False

    async def resume(self) -> None:
        async with self._resume_lock:
            settled_ids: set[str] = set()
            try:
                settled = await self._container.games.finalize_awaiting_coinflips()
            except Exception:
                self._logger.exception("coinflip_resume_failed")
                settled = []
            for game in settled:
                settled_ids.add(game.game_id)
                try:
                    await self._present_recovered_game(game, post_outcomes=True)
                except Exception:
                    self._logger.exception("coinflip_resume_present_failed", gameId=game.game_id)
            live = await self._container.games.list_live_games()
            for game in live:
                if game.game_id in settled_ids:
                    continue
                try:
                    if game.is_dice() and game.status is GameStatus.ACTIVE:
                        turn = game.current_turn_id()
                        if turn is not None and is_house_seat(turn):
                            await self._advance_house_turns(game)
                            game = await self._container.games.get(game.game_id)
                            if game.status is GameStatus.COMPLETED:
                                continue
                    await self._refresh_live_game(game)
                except Exception:
                    self._logger.exception("game_resume_refresh_failed", gameId=game.game_id)
            # Discord fires on_ready again after gateway reconnects. Redrawing hours of
            # finished games on every reconnect saturates Discord HTTP and makes the bot
            # look offline until the edits finish.
            if self._did_completed_resume:
                return
            since = datetime.now(UTC) - COMPLETED_RESUME_WINDOW
            try:
                recent = await self._container.games.list_completed_since(since)
            except Exception:
                self._logger.exception("completed_resume_list_failed")
                return
            for game in recent:
                if game.game_id in settled_ids:
                    continue
                try:
                    await self._present_recovered_game(game, post_outcomes=False)
                except Exception:
                    self._logger.exception("completed_resume_refresh_failed", gameId=game.game_id)
            self._did_completed_resume = True

    async def _refund_unposted(self, game_id: str, reason: str) -> None:
        try:
            await self._container.games.refund_unposted_game(game_id, reason=reason)
        except Exception:
            self._logger.exception("unposted_refund_failed", gameId=game_id)

    async def provision(self, game: GameRecord, creator: discord.abc.User) -> GameRecord:
        listing_channel = await self._open_games_destination(game)
        if listing_channel is None:
            raise GameError(
                "Ask an admin to set the open coinflip or open dice channel in `/admin config`."
            )
        refreshed = game
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        if game.guild_id and game.table_number is None:
            number = await self._container.guild_configs.take_next_table_number(game.guild_id)
            await self._container.games.attach_table_number(game.game_id, number)
            game.table_number = number
        private = (
            None
            if (
                game.is_blackjack()
                or game.is_target()
                or game.is_limbo()
                or game.is_mines()
                or game.is_baccarat()
                or game.is_tower()
                or game.is_rocket()
                or game.is_hilo()
                or game.is_videopoker()
            )
            else await self._create_private_channel(game, creator)
        )
        if private is not None:
            overview_panel = self._embeds.table_overview(game)
            overview = await private.send(**overview_panel.send_kwargs())
            overview_panel.stop()
            await self._container.games.attach_private(game.game_id, str(private.id), str(overview.id))
            refreshed = await self._container.games.get(game.game_id)

        listing_panel = self._embeds.open_game(refreshed)
        listing = await listing_channel.send(**listing_panel.send_kwargs())
        listing_panel.stop()
        await self._container.games.attach_listing(game.game_id, str(listing.channel.id), str(listing.id))
        return await self._container.games.get(game.game_id)

    async def send_fairness_lock(self, interaction: discord.Interaction, game: GameRecord) -> None:
        if not game.server_seed_hash:
            return
        panel = self._embeds.fairness_lock(game)
        try:
            await interaction.followup.send(**panel.send_kwargs(ephemeral=True))
        except discord.HTTPException:
            self._logger.warning("fairness_lock_failed", gameId=game.game_id)
        panel.stop()

    async def provision_here(self, game: GameRecord, channel: discord.abc.Messageable) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        panel = await self._embeds.blackjack_panel(game)
        posted = await channel.send(**panel.send_kwargs())
        panel.stop()
        await self._container.games.attach_listing(game.game_id, str(posted.channel.id), str(posted.id))
        return await self._container.games.get(game.game_id)

    async def provision_blackjack_interaction(
        self, game: GameRecord, interaction: discord.Interaction
    ) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        panel = await self._embeds.blackjack_panel(game)
        await self._edit_original_with_retry(interaction, panel)
        message = await interaction.original_response()
        channel_id = str(interaction.channel_id or message.channel.id)
        await self._container.games.attach_listing(game.game_id, channel_id, str(message.id))
        return await self._container.games.get(game.game_id)

    async def provision_limbo_interaction(
        self, game: GameRecord, interaction: discord.Interaction
    ) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        panel = await self._embeds.limbo_panel(game, crash_value=LIMBO_START, reveal=False)
        await self._edit_original_with_retry(interaction, panel)
        message = await interaction.original_response()
        channel_id = str(interaction.channel_id or message.channel.id)
        await self._container.games.attach_listing(game.game_id, channel_id, str(message.id))
        return await self._container.games.get(game.game_id)

    async def provision_house_baccarat_interaction(
        self, game: GameRecord, interaction: discord.Interaction
    ) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        panel = await self._embeds.house_baccarat_panel(game)
        await interaction.edit_original_response(**panel.edit_kwargs())
        panel.stop()
        message = await interaction.original_response()
        channel_id = str(interaction.channel_id or message.channel.id)
        await self._container.games.attach_listing(game.game_id, channel_id, str(message.id))
        return await self._container.games.get(game.game_id)

    async def provision_tower_interaction(
        self, game: GameRecord, interaction: discord.Interaction
    ) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            raise GameError("This command must be used in a channel.")
        panel = await self._embeds.tower_panel(game)
        posted = await channel.send(**panel.send_kwargs())
        panel.stop()
        await self._container.games.attach_listing(game.game_id, str(posted.channel.id), str(posted.id))
        notice = self._embeds.success(
            "Tower",
            "The tower is in this channel. Anyone can watch; only you can climb it.",
        )
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(**notice.edit_kwargs())
            else:
                await interaction.response.send_message(**notice.send_kwargs(ephemeral=True))
        except discord.HTTPException:
            pass
        notice.stop()
        return await self._container.games.get(game.game_id)

    async def provision_rocket_interaction(
        self, game: GameRecord, interaction: discord.Interaction
    ) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            raise GameError("This command must be used in a channel.")
        panel = await self._embeds.rocket_panel(game)
        posted = await channel.send(**panel.send_kwargs())
        panel.stop()
        await self._container.games.attach_listing(game.game_id, str(posted.channel.id), str(posted.id))
        notice = self._embeds.success(
            "Rocket",
            "The rocket is in this channel. Anyone can watch; only you can fly it.",
        )
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(**notice.edit_kwargs())
            else:
                await interaction.response.send_message(**notice.send_kwargs(ephemeral=True))
        except discord.HTTPException:
            pass
        notice.stop()
        return await self._container.games.get(game.game_id)

    async def provision_hilo_interaction(
        self, game: GameRecord, interaction: discord.Interaction
    ) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            raise GameError("This command must be used in a channel.")
        panel = await self._embeds.hilo_panel(game)
        posted = await channel.send(**panel.send_kwargs())
        panel.stop()
        await self._container.games.attach_listing(game.game_id, str(posted.channel.id), str(posted.id))
        notice = self._embeds.success(
            "Hi-lo",
            "The cards are in this channel. Anyone can watch; only you can guess.",
        )
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(**notice.edit_kwargs())
            else:
                await interaction.response.send_message(**notice.send_kwargs(ephemeral=True))
        except discord.HTTPException:
            pass
        notice.stop()
        return await self._container.games.get(game.game_id)

    async def provision_videopoker_interaction(
        self, game: GameRecord, interaction: discord.Interaction
    ) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            raise GameError("This command must be used in a channel.")
        panel = await self._embeds.videopoker_panel(game)
        posted = await channel.send(**panel.send_kwargs())
        panel.stop()
        await self._container.games.attach_listing(game.game_id, str(posted.channel.id), str(posted.id))
        notice = self._embeds.success(
            "Video poker",
            "The cards are in this channel. Anyone can watch; only you can hold and draw.",
        )
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(**notice.edit_kwargs())
            else:
                await interaction.response.send_message(**notice.send_kwargs(ephemeral=True))
        except discord.HTTPException:
            pass
        notice.stop()
        return await self._container.games.get(game.game_id)

    async def provision_mines_interaction(
        self, game: GameRecord, interaction: discord.Interaction
    ) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            raise GameError("This command must be used in a channel.")
        panel = await self._embeds.mines_panel(game)
        posted = await channel.send(**panel.send_kwargs())
        panel.stop()
        await self._container.games.attach_listing(game.game_id, str(posted.channel.id), str(posted.id))
        notice = self._embeds.success(
            "Mines table",
            "The board is in this channel. Anyone can watch; only you can play it.",
        )
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(**notice.edit_kwargs())
            else:
                await interaction.response.send_message(**notice.send_kwargs(ephemeral=True))
        except discord.HTTPException:
            pass
        notice.stop()
        return await self._container.games.get(game.game_id)

    async def provision_public(self, game: GameRecord, channel: discord.abc.Messageable) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        panel = self._embeds.table_overview(game, include_join=True)
        posted = await channel.send(**panel.send_kwargs())
        panel.stop()
        await self._container.games.attach_listing(game.game_id, str(posted.channel.id), str(posted.id))
        return await self._container.games.get(game.game_id)

    async def provision_inline(self, game: GameRecord, interaction: discord.Interaction) -> GameRecord:
        if game.guild_id:
            await self._container.games.attach_guild(game.game_id, game.guild_id)
        panel = self._embeds.table_overview(game, include_join=True)
        await interaction.edit_original_response(**panel.send_kwargs())
        panel.stop()
        message = await interaction.original_response()
        channel_id = str(interaction.channel_id or message.channel.id)
        await self._container.games.attach_listing(game.game_id, channel_id, str(message.id))
        return await self._container.games.get(game.game_id)

    def _is_inline(self, game: GameRecord) -> bool:
        return is_inline_game(self._container.settings, game)

    async def on_seat_taken(
        self,
        game: GameRecord,
        member: discord.abc.User,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        try:
            await self._grant_private_access(game, member)
            if game.status is GameStatus.PENDING:
                await self._refresh_lobby(game, interaction=interaction)
        except Exception:
            self._logger.exception("seat_taken_discord_failed", gameId=game.game_id)
        if self._notifications is None:
            return
        try:
            await self._notifications.player_joined(game, member)
        except Exception:
            self._logger.exception("join_notify_failed", gameId=game.game_id)

    async def on_lobby_changed(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        try:
            if game.status is GameStatus.PENDING:
                await self._refresh_lobby(game, interaction=interaction)
        except Exception:
            self._logger.exception("lobby_refresh_failed", gameId=game.game_id)

    async def handle_blackjack_action(
        self,
        game_id: str,
        player_id: str,
        action,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.blackjack_action(game_id, player_id, action)
            try:
                if game.status is GameStatus.COMPLETED:
                    try:
                        await self._animate_blackjack_dealer(game, interaction=interaction)
                    except Exception:
                        self._logger.exception("blackjack_animation_failed", gameId=game.game_id)
                    await self.on_resolved(game, interaction=interaction)
                else:
                    await self._edit_listing(
                        game, await self._embeds.blackjack_panel(game), interaction=interaction
                    )
            except Exception:
                self._logger.exception("blackjack_present_failed", gameId=game.game_id)
            return game

    async def handle_mines_reveal(
        self,
        game_id: str,
        player_id: str,
        tile: int,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.mines_reveal(game_id, player_id, tile)
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            else:
                await self._edit_listing(
                    game, await self._embeds.mines_panel(game), interaction=interaction
                )
            return game

    async def handle_mines_cashout(
        self,
        game_id: str,
        player_id: str,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.mines_cashout(game_id, player_id)
            await self.on_resolved(game, interaction=interaction)
            return game

    async def handle_house_baccarat_side(
        self,
        game_id: str,
        player_id: str,
        side,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.play_baccarat(game_id, player_id, side)
            await self._animate_baccarat_deal(game, interaction=interaction)
            await self.on_resolved(game, interaction=interaction)
            return game

    async def handle_tower_pick(
        self,
        game_id: str,
        player_id: str,
        tile: int,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.tower_pick(game_id, player_id, tile)
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            else:
                await self._edit_listing(
                    game, await self._embeds.tower_panel(game), interaction=interaction
                )
            return game

    async def handle_tower_cashout(
        self,
        game_id: str,
        player_id: str,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.tower_cashout(game_id, player_id)
            await self.on_resolved(game, interaction=interaction)
            return game

    async def handle_rocket_advance(
        self,
        game_id: str,
        player_id: str,
        stage: int,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.rocket_advance(game_id, player_id, stage)
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            else:
                await self._edit_listing(
                    game, await self._embeds.rocket_panel(game), interaction=interaction
                )
            return game

    async def handle_rocket_cashout(
        self,
        game_id: str,
        player_id: str,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.rocket_cashout(game_id, player_id)
            await self.on_resolved(game, interaction=interaction)
            return game

    async def handle_hilo_guess(
        self,
        game_id: str,
        player_id: str,
        guess: str,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.hilo_guess(game_id, player_id, guess)
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            else:
                await self._edit_listing(
                    game, await self._embeds.hilo_panel(game), interaction=interaction
                )
            return game

    async def handle_hilo_cashout(
        self,
        game_id: str,
        player_id: str,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.hilo_cashout(game_id, player_id)
            await self.on_resolved(game, interaction=interaction)
            return game

    async def handle_videopoker_hold(
        self,
        game_id: str,
        player_id: str,
        index: int,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.videopoker_hold(game_id, player_id, index)
            await self._edit_listing(
                game, await self._embeds.videopoker_panel(game), interaction=interaction
            )
            return game

    async def handle_videopoker_draw(
        self,
        game_id: str,
        player_id: str,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        async with self._dice_lock(game_id):
            game = await self._container.games.videopoker_draw(game_id, player_id)
            await self.on_resolved(game, interaction=interaction)
            return game

    async def handle_blackjack_redeal(
        self,
        source_game_id: str,
        player_id: str,
        *,
        fiat_amount: Decimal | None = None,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        from casino.domain.enums import CoinSide, GameType

        async with self.blackjack_user_lock(player_id):
            source = await self._container.games.get(source_game_id)
            if not source.is_blackjack() or source.status is not GameStatus.COMPLETED:
                raise GameError("Start a new hand from a finished blackjack table.")
            if player_id != source.creator_id:
                raise GameError("Only the player can deal a new hand.")
            if source_game_id in self._blackjack_redealt:
                raise GameError("That hand already started a new bet.")
            modal = getattr(interaction, "type", None) is discord.InteractionType.modal_submit
            table_message = getattr(interaction, "message", None) if interaction is not None else None
            if interaction is not None and not interaction.response.is_done():
                await interaction.response.defer(ephemeral=bool(modal))
            amount = source.bet_amount_fiat if fiat_amount is None else fiat_amount
            game = await self._container.games.create_game(
                player1_id=player_id,
                fiat_amount=amount,
                side=CoinSide.HEADS,
                game_type=GameType.BLACKJACK,
                guild_id=source.guild_id,
            )
            self._blackjack_redealt.add(source_game_id)
            posted = False
            try:
                if source.guild_id:
                    await self._container.games.attach_guild(game.game_id, source.guild_id)
                panel = await self._embeds.blackjack_panel(game)
                posted = await self._edit_redeal_table(
                    source, panel, interaction=interaction, table_message=table_message
                )
                if not posted:
                    self._blackjack_redealt.discard(source_game_id)
                    await self._refund_unposted(game.game_id, "Blackjack table update failed")
                    raise GameError("Could not update the blackjack table. Your bet was returned.")
                channel_id = source.channel_id
                message_id = source.message_id
                if table_message is not None:
                    channel_id = str(table_message.channel.id)
                    message_id = str(table_message.id)
                if channel_id and message_id:
                    await self._container.games.attach_listing(game.game_id, channel_id, message_id)
                    game.channel_id = channel_id
                    game.message_id = message_id
                if game.status is GameStatus.COMPLETED:
                    await self.on_resolved(game, interaction=interaction)
                if interaction is not None:
                    await self.send_fairness_lock(interaction, game)
                return game
            except GameError:
                raise
            except Exception:
                if not posted:
                    self._blackjack_redealt.discard(source_game_id)
                    await self._refund_unposted(game.game_id, "Blackjack redeal failed")
                    raise
                self._logger.exception("blackjack_redeal_present_failed", gameId=game.game_id)
                return game

    async def handle_limbo_redeal(
        self,
        source_game_id: str,
        player_id: str,
        *,
        fiat_amount: Decimal | None = None,
        limbo_target=None,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        from casino.domain.enums import CoinSide, GameType

        async with self._dice_lock(f"limbo:{player_id}"):
            source = await self._container.games.get(source_game_id)
            if not source.is_limbo() or source.status is not GameStatus.COMPLETED:
                raise GameError("Start a new round from a finished limbo game.")
            if player_id != source.creator_id:
                raise GameError("Only the player can start a new round.")
            if source_game_id in self._limbo_redealt:
                raise GameError("That round already started a new bet.")
            modal = getattr(interaction, "type", None) is discord.InteractionType.modal_submit
            table_message = getattr(interaction, "message", None) if interaction is not None else None
            if interaction is not None and not interaction.response.is_done():
                await interaction.response.defer(ephemeral=bool(modal))
            amount = source.bet_amount_fiat if fiat_amount is None else fiat_amount
            target = source.limbo_target if limbo_target is None else limbo_target
            game = await self._container.games.create_game(
                player1_id=player_id,
                fiat_amount=amount,
                side=CoinSide.HEADS,
                game_type=GameType.LIMBO,
                guild_id=source.guild_id,
                limbo_target=target,
            )
            self._limbo_redealt.add(source_game_id)
            posted = False
            try:
                if source.guild_id:
                    await self._container.games.attach_guild(game.game_id, source.guild_id)
                panel = await self._embeds.limbo_panel(game, crash_value=LIMBO_START, reveal=False)
                posted = await self._edit_redeal_table(
                    source, panel, interaction=interaction, table_message=table_message
                )
                if not posted:
                    self._limbo_redealt.discard(source_game_id)
                    await self._refund_unposted(game.game_id, "Limbo table update failed")
                    raise GameError("Could not update the limbo table. Your bet was returned.")
                channel_id = source.channel_id
                message_id = source.message_id
                if table_message is not None:
                    channel_id = str(table_message.channel.id)
                    message_id = str(table_message.id)
                if channel_id and message_id:
                    await self._container.games.attach_listing(game.game_id, channel_id, message_id)
                    game.channel_id = channel_id
                    game.message_id = message_id
                if game.status is GameStatus.COMPLETED:
                    await self.on_resolved(game, interaction=interaction)
                if interaction is not None:
                    await self.send_fairness_lock(interaction, game)
                return game
            except GameError:
                raise
            except Exception:
                if not posted:
                    self._limbo_redealt.discard(source_game_id)
                    await self._refund_unposted(game.game_id, "Limbo redeal failed")
                    raise
                self._logger.exception("limbo_redeal_present_failed", gameId=game.game_id)
                return game

    async def handle_mines_redeal(
        self,
        source_game_id: str,
        player_id: str,
        *,
        fiat_amount: Decimal | None = None,
        mines_count: int | None = None,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        from casino.domain.enums import CoinSide, GameType

        source = await self._container.games.get(source_game_id)
        if not source.is_mines() or source.status is not GameStatus.COMPLETED:
            raise GameError("Start a new round from a finished mines game.")
        if player_id != source.creator_id:
            raise GameError("Only the player can start a new round.")
        modal = getattr(interaction, "type", None) is discord.InteractionType.modal_submit
        table_message = getattr(interaction, "message", None) if interaction is not None else None
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.defer(ephemeral=bool(modal))
        amount = source.bet_amount_fiat if fiat_amount is None else fiat_amount
        mines = source.mines_count if mines_count is None else mines_count
        game = await self._container.games.create_game(
            player1_id=player_id,
            fiat_amount=amount,
            side=CoinSide.HEADS,
            game_type=GameType.MINES,
            guild_id=source.guild_id,
            mines_count=mines,
        )
        posted = False
        try:
            if source.guild_id:
                await self._container.games.attach_guild(game.game_id, source.guild_id)
            panel = await self._embeds.mines_panel(game)
            posted = await self._edit_redeal_table(
                source, panel, interaction=interaction, table_message=table_message
            )
            if not posted:
                await self._refund_unposted(game.game_id, "Mines table update failed")
                raise GameError("Could not update the mines table. Your bet was returned.")
            channel_id = source.channel_id
            message_id = source.message_id
            if table_message is not None:
                channel_id = str(table_message.channel.id)
                message_id = str(table_message.id)
            if channel_id and message_id:
                await self._container.games.attach_listing(game.game_id, channel_id, message_id)
                game.channel_id = channel_id
                game.message_id = message_id
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            if interaction is not None:
                await self.send_fairness_lock(interaction, game)
            return game
        except GameError:
            raise
        except Exception:
            if not posted:
                await self._refund_unposted(game.game_id, "Mines redeal failed")
            raise

    async def handle_house_baccarat_redeal(
        self,
        source_game_id: str,
        player_id: str,
        *,
        fiat_amount: Decimal | None = None,
        baccarat_side=None,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        from casino.domain.enums import CoinSide, GameType

        source = await self._container.games.get(source_game_id)
        if not source.is_baccarat() or source.status is not GameStatus.COMPLETED:
            raise GameError("Start a new round from a finished baccarat game.")
        if player_id != source.creator_id:
            raise GameError("Only the player can start a new round.")
        modal = getattr(interaction, "type", None) is discord.InteractionType.modal_submit
        table_message = getattr(interaction, "message", None) if interaction is not None else None
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.defer(ephemeral=bool(modal))
        amount = source.bet_amount_fiat if fiat_amount is None else fiat_amount
        game = await self._container.games.create_game(
            player1_id=player_id,
            fiat_amount=amount,
            side=CoinSide.HEADS,
            game_type=GameType.BACCARAT,
            guild_id=source.guild_id,
        )
        posted = False
        try:
            if source.guild_id:
                await self._container.games.attach_guild(game.game_id, source.guild_id)
            panel = await self._embeds.house_baccarat_panel(game)
            posted = await self._edit_redeal_table(
                source, panel, interaction=interaction, table_message=table_message
            )
            if not posted:
                await self._refund_unposted(game.game_id, "Baccarat table update failed")
                raise GameError("Could not update the baccarat table. Your bet was returned.")
            channel_id = source.channel_id
            message_id = source.message_id
            if table_message is not None:
                channel_id = str(table_message.channel.id)
                message_id = str(table_message.id)
            if channel_id and message_id:
                await self._container.games.attach_listing(game.game_id, channel_id, message_id)
                game.channel_id = channel_id
                game.message_id = message_id
            if interaction is not None:
                await self.send_fairness_lock(interaction, game)
            return game
        except GameError:
            raise
        except Exception:
            if not posted:
                await self._refund_unposted(game.game_id, "Baccarat redeal failed")
            raise

    async def handle_tower_redeal(
        self,
        source_game_id: str,
        player_id: str,
        *,
        fiat_amount: Decimal | None = None,
        tower_difficulty: str | None = None,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        from casino.domain.enums import CoinSide, GameType

        source = await self._container.games.get(source_game_id)
        if not source.is_tower() or source.status is not GameStatus.COMPLETED:
            raise GameError("Start a new round from a finished tower game.")
        if player_id != source.creator_id:
            raise GameError("Only the player can start a new round.")
        modal = getattr(interaction, "type", None) is discord.InteractionType.modal_submit
        table_message = getattr(interaction, "message", None) if interaction is not None else None
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.defer(ephemeral=bool(modal))
        amount = source.bet_amount_fiat if fiat_amount is None else fiat_amount
        difficulty = source.tower_difficulty if tower_difficulty is None else tower_difficulty
        game = await self._container.games.create_game(
            player1_id=player_id,
            fiat_amount=amount,
            side=CoinSide.HEADS,
            game_type=GameType.TOWER,
            guild_id=source.guild_id,
            tower_difficulty=difficulty,
        )
        posted = False
        try:
            if source.guild_id:
                await self._container.games.attach_guild(game.game_id, source.guild_id)
            panel = await self._embeds.tower_panel(game)
            posted = await self._edit_redeal_table(
                source, panel, interaction=interaction, table_message=table_message
            )
            if not posted:
                await self._refund_unposted(game.game_id, "Tower table update failed")
                raise GameError("Could not update the tower. Your bet was returned.")
            channel_id = source.channel_id
            message_id = source.message_id
            if table_message is not None:
                channel_id = str(table_message.channel.id)
                message_id = str(table_message.id)
            if channel_id and message_id:
                await self._container.games.attach_listing(game.game_id, channel_id, message_id)
                game.channel_id = channel_id
                game.message_id = message_id
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            if interaction is not None:
                await self.send_fairness_lock(interaction, game)
            return game
        except GameError:
            raise
        except Exception:
            if not posted:
                await self._refund_unposted(game.game_id, "Tower redeal failed")
            raise

    async def handle_rocket_redeal(
        self,
        source_game_id: str,
        player_id: str,
        *,
        fiat_amount: Decimal | None = None,
        rocket_difficulty: str | None = None,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        from casino.domain.enums import CoinSide, GameType

        source = await self._container.games.get(source_game_id)
        if not source.is_rocket() or source.status is not GameStatus.COMPLETED:
            raise GameError("Start a new round from a finished rocket game.")
        if player_id != source.creator_id:
            raise GameError("Only the player can start a new round.")
        modal = getattr(interaction, "type", None) is discord.InteractionType.modal_submit
        table_message = getattr(interaction, "message", None) if interaction is not None else None
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.defer(ephemeral=bool(modal))
        amount = source.bet_amount_fiat if fiat_amount is None else fiat_amount
        difficulty = source.rocket_difficulty if rocket_difficulty is None else rocket_difficulty
        game = await self._container.games.create_game(
            player1_id=player_id,
            fiat_amount=amount,
            side=CoinSide.HEADS,
            game_type=GameType.ROCKET,
            guild_id=source.guild_id,
            rocket_difficulty=difficulty,
        )
        posted = False
        try:
            if source.guild_id:
                await self._container.games.attach_guild(game.game_id, source.guild_id)
            panel = await self._embeds.rocket_panel(game)
            posted = await self._edit_redeal_table(
                source, panel, interaction=interaction, table_message=table_message
            )
            if not posted:
                await self._refund_unposted(game.game_id, "Rocket table update failed")
                raise GameError("Could not update the rocket. Your bet was returned.")
            channel_id = source.channel_id
            message_id = source.message_id
            if table_message is not None:
                channel_id = str(table_message.channel.id)
                message_id = str(table_message.id)
            if channel_id and message_id:
                await self._container.games.attach_listing(game.game_id, channel_id, message_id)
                game.channel_id = channel_id
                game.message_id = message_id
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            if interaction is not None:
                await self.send_fairness_lock(interaction, game)
            return game
        except GameError:
            raise
        except Exception:
            if not posted:
                await self._refund_unposted(game.game_id, "Rocket redeal failed")
            raise

    async def handle_hilo_redeal(
        self,
        source_game_id: str,
        player_id: str,
        *,
        fiat_amount: Decimal | None = None,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        from casino.domain.enums import CoinSide, GameType

        source = await self._container.games.get(source_game_id)
        if not source.is_hilo() or source.status is not GameStatus.COMPLETED:
            raise GameError("Start a new round from a finished hi-lo game.")
        if player_id != source.creator_id:
            raise GameError("Only the player can start a new round.")
        modal = getattr(interaction, "type", None) is discord.InteractionType.modal_submit
        table_message = getattr(interaction, "message", None) if interaction is not None else None
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.defer(ephemeral=bool(modal))
        amount = source.bet_amount_fiat if fiat_amount is None else fiat_amount
        game = await self._container.games.create_game(
            player1_id=player_id,
            fiat_amount=amount,
            side=CoinSide.HEADS,
            game_type=GameType.HILO,
            guild_id=source.guild_id,
        )
        posted = False
        try:
            if source.guild_id:
                await self._container.games.attach_guild(game.game_id, source.guild_id)
            panel = await self._embeds.hilo_panel(game)
            posted = await self._edit_redeal_table(
                source, panel, interaction=interaction, table_message=table_message
            )
            if not posted:
                await self._refund_unposted(game.game_id, "Hi-lo table update failed")
                raise GameError("Could not update hi-lo. Your bet was returned.")
            channel_id = source.channel_id
            message_id = source.message_id
            if table_message is not None:
                channel_id = str(table_message.channel.id)
                message_id = str(table_message.id)
            if channel_id and message_id:
                await self._container.games.attach_listing(game.game_id, channel_id, message_id)
                game.channel_id = channel_id
                game.message_id = message_id
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            if interaction is not None:
                await self.send_fairness_lock(interaction, game)
            return game
        except GameError:
            raise
        except Exception:
            if not posted:
                await self._refund_unposted(game.game_id, "Hi-lo redeal failed")
            raise

    async def handle_videopoker_redeal(
        self,
        source_game_id: str,
        player_id: str,
        *,
        fiat_amount: Decimal | None = None,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        from casino.domain.enums import CoinSide, GameType

        source = await self._container.games.get(source_game_id)
        if not source.is_videopoker() or source.status is not GameStatus.COMPLETED:
            raise GameError("Start a new hand from a finished video poker game.")
        if player_id != source.creator_id:
            raise GameError("Only the player can start a new hand.")
        modal = getattr(interaction, "type", None) is discord.InteractionType.modal_submit
        table_message = getattr(interaction, "message", None) if interaction is not None else None
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.defer(ephemeral=bool(modal))
        amount = source.bet_amount_fiat if fiat_amount is None else fiat_amount
        game = await self._container.games.create_game(
            player1_id=player_id,
            fiat_amount=amount,
            side=CoinSide.HEADS,
            game_type=GameType.VIDEOPOKER,
            guild_id=source.guild_id,
        )
        posted = False
        try:
            if source.guild_id:
                await self._container.games.attach_guild(game.game_id, source.guild_id)
            panel = await self._embeds.videopoker_panel(game)
            posted = await self._edit_redeal_table(
                source, panel, interaction=interaction, table_message=table_message
            )
            if not posted:
                await self._refund_unposted(game.game_id, "Video poker table update failed")
                raise GameError("Could not update video poker. Your bet was returned.")
            channel_id = source.channel_id
            message_id = source.message_id
            if table_message is not None:
                channel_id = str(table_message.channel.id)
                message_id = str(table_message.id)
            if channel_id and message_id:
                await self._container.games.attach_listing(game.game_id, channel_id, message_id)
                game.channel_id = channel_id
                game.message_id = message_id
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game, interaction=interaction)
            if interaction is not None:
                await self.send_fairness_lock(interaction, game)
            return game
        except GameError:
            raise
        except Exception:
            if not posted:
                await self._refund_unposted(game.game_id, "Video poker redeal failed")
            raise

    async def _animate_baccarat_deal(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        from casino.domain.baccarat import BaccaratDeal, baccarat_deal_frames

        deal = BaccaratDeal(
            player_cards=tuple(game.baccarat_player_cards),
            banker_cards=tuple(game.baccarat_banker_cards),
        )
        frames = baccarat_deal_frames(deal)
        if not frames:
            return
        for player_cards, banker_cards in frames:
            panel = await self._embeds.house_baccarat_panel(
                game,
                player_cards=list(player_cards),
                banker_cards=list(banker_cards),
                show_result=False,
            )
            await self._edit_listing(game, panel, interaction=interaction)
            await asyncio.sleep(1)

    async def _animate_blackjack_dealer(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        cards = list(game.blackjack_dealer_cards)
        if not cards:
            return
        start = min(2, len(cards))
        for count in range(start, len(cards) + 1):
            panel = await self._embeds.blackjack_panel(
                game,
                dealer_cards=cards[:count],
                show_result=False,
            )
            await self._edit_listing(game, panel, interaction=interaction, retry=True)
            await asyncio.sleep(1)

    async def _animate_limbo_crash(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        crash = game.limbo_result or LIMBO_START
        climbing = await self._embeds.user_balance_line(game, conceal_payout=True)
        started = time.monotonic()
        last: Decimal | None = None
        while True:
            elapsed = time.monotonic() - started
            if elapsed >= LIMBO_CRASH_SECONDS:
                break
            value = limbo_crash_at(elapsed / LIMBO_CRASH_SECONDS, crash)
            if value != last:
                panel = self._embeds.limbo_table(
                    game, crash_value=value, reveal=False, balance_text=climbing
                )
                await self._edit_limbo_frame(game, panel, interaction=interaction)
                last = value
            remaining = LIMBO_CRASH_SECONDS - (time.monotonic() - started)
            if remaining <= 0:
                break
            await asyncio.sleep(min(LIMBO_CRASH_STEP, remaining))
        leftover = LIMBO_CRASH_SECONDS - (time.monotonic() - started)
        if leftover > 0:
            await asyncio.sleep(leftover)
        settled = await self._embeds.user_balance_line(game)
        panel = self._embeds.limbo_table(
            game, crash_value=crash, reveal=True, balance_text=settled
        )
        if not await self._edit_limbo_frame(game, panel, interaction=interaction, retry=True):
            await self._edit_listing(game, panel, interaction=interaction)

    async def _reveal_limbo_result(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        try:
            settled = await self._embeds.user_balance_line(game)
            panel = self._embeds.limbo_table(
                game,
                crash_value=game.limbo_result or LIMBO_START,
                reveal=True,
                balance_text=settled,
            )
            if not await self._edit_limbo_frame(game, panel, interaction=interaction, retry=True):
                await self._edit_listing(game, panel, interaction=interaction)
        except Exception:
            self._logger.exception("limbo_reveal_failed", gameId=game.game_id)

    async def _animate_target_draw(self, game: GameRecord) -> None:
        target = game.target_number
        if target is None:
            await self._edit_ref(game.channel_id, game.message_id, self._embeds.target_table(game))
            return
        frames = target_draw_frames(target)
        delay = target_draw_interval(len(frames))
        for index, value in enumerate(frames):
            reveal = index == len(frames) - 1
            panel = self._embeds.target_table(game, draw_number=value, reveal=reveal)
            await self._edit_ref(game.channel_id, game.message_id, panel, retry=True)
            if not reveal and delay:
                await asyncio.sleep(delay)

    async def on_resolved(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        if game.is_blackjack():
            try:
                await self._edit_listing(
                    game,
                    await self._embeds.blackjack_panel(game),
                    interaction=interaction,
                    retry=True,
                )
            except Exception:
                self._logger.exception("blackjack_result_failed", gameId=game.game_id)
            try:
                await self._post_outcomes(game)
            except Exception:
                self._logger.exception("blackjack_outcomes_failed", gameId=game.game_id)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                try:
                    await self._admin_alerts.on_game_resolved(game)
                except Exception:
                    self._logger.exception("blackjack_admin_alert_failed", gameId=game.game_id)
            return
        if game.is_limbo():
            async with self._dice_lock(game.game_id):
                try:
                    await self._animate_limbo_crash(game, interaction=interaction)
                except Exception:
                    self._logger.exception("limbo_animation_failed", gameId=game.game_id)
                    await self._reveal_limbo_result(game, interaction=interaction)
            try:
                await self._post_outcomes(game)
            except Exception:
                self._logger.exception("limbo_outcomes_failed", gameId=game.game_id)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            return
        if game.is_mines():
            await self._edit_listing(
                game, await self._embeds.mines_panel(game), interaction=interaction
            )
            await self._post_outcomes(game)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            return
        if game.is_baccarat():
            await self._edit_listing(
                game, await self._embeds.house_baccarat_panel(game), interaction=interaction
            )
            await self._post_outcomes(game)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            return
        if game.is_tower():
            await self._edit_listing(
                game, await self._embeds.tower_panel(game), interaction=interaction
            )
            await self._post_outcomes(game)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            return
        if game.is_rocket():
            await self._edit_listing(
                game, await self._embeds.rocket_panel(game), interaction=interaction
            )
            await self._post_outcomes(game)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            return
        if game.is_hilo():
            await self._edit_listing(
                game, await self._embeds.hilo_panel(game), interaction=interaction
            )
            await self._post_outcomes(game)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            return
        if game.is_videopoker():
            await self._edit_listing(
                game, await self._embeds.videopoker_panel(game), interaction=interaction
            )
            await self._post_outcomes(game)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            return
        if game.is_target():
            async with self._dice_lock(game.game_id):
                await self._animate_target_draw(game)
            await self._post_outcomes(game)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            asyncio.create_task(self._delete_listing_later(game, delay=4))
            return
        if self._is_inline(game):
            if game.is_dice():
                await self._edit_listing(
                    game,
                    self._embeds.resolved_game(game, rerun=False),
                    interaction=interaction,
                )
            else:
                game = await self._run_flip_countdown(game, interaction=interaction)
            if self._admin_alerts is not None:
                await self._admin_alerts.on_game_resolved(game)
            return
        await self._delete_listing(game)
        if game.is_dice():
            await self._edit_ref(
                game.private_channel_id,
                game.private_message_id,
                self._embeds.table_overview(game),
            )
            await self._post_private(game, self._embeds.resolved_game(game, rerun=True))
        else:
            await self._edit_ref(
                game.private_channel_id,
                game.private_message_id,
                self._embeds.table_overview(game, conceal_result=True),
            )
            game = await self._run_flip_countdown(game)
            await self._edit_ref(
                game.private_channel_id,
                game.private_message_id,
                self._embeds.table_overview(game),
            )
        await self._post_outcomes(game)
        await self._refresh_provably_fair(game)
        if self._admin_alerts is not None:
            await self._admin_alerts.on_game_resolved(game)

    def limbo_user_lock(self, player_id: str) -> asyncio.Lock:
        return self._dice_lock(f"limbo:{player_id}")

    def blackjack_user_lock(self, player_id: str) -> asyncio.Lock:
        return self._dice_lock(f"blackjack:{player_id}")

    def _dice_lock(self, key: str) -> asyncio.Lock:
        lock = self._dice_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._dice_locks[key] = lock
        return lock

    async def handle_player_roll(self, channel_id: str, player_id: str) -> DicePlayResult:
        async with self._dice_lock(channel_id):
            result = await self._container.games.roll_dice(channel_id, player_id)
            await self._post_dice_play(result)
            if result.game.status is GameStatus.ACTIVE:
                drained = await self._advance_house_turns(result.game)
                if drained is not None:
                    return drained
            elif result.game.status is GameStatus.COMPLETED:
                await self.on_resolved(result.game)
            return result

    async def on_dice_started(self, game: GameRecord) -> None:
        lock_key = game.private_channel_id or game.game_id
        async with self._dice_lock(lock_key):
            await self._delete_listing(game)
            await self._refresh_lobby(game)
            await self._post_dice_history(game)
            if game.status is GameStatus.COMPLETED:
                await self.on_resolved(game)
                return
            await self._advance_house_turns(game)

    async def on_dice_play(self, result: DicePlayResult) -> None:
        await self._post_dice_play(result)

    async def _advance_house_turns(self, game: GameRecord) -> DicePlayResult | None:
        channel_id = game.private_channel_id
        if not channel_id:
            return None
        last: DicePlayResult | None = None
        try:
            while game.status is GameStatus.ACTIVE:
                current = game.current_turn_id()
                if current is None or not is_house_seat(current):
                    break
                await self._wait_before_house_roll()
                last = await self._container.games.play_next_house_turn(channel_id)
                await self._post_dice_play(last)
                game = last.game
        except Exception:
            self._logger.exception("dice_house_turn_failed", gameId=game.game_id)
            return last
        if game.status is GameStatus.COMPLETED:
            await self.on_resolved(game)
        return last

    async def _post_dice_play(self, result: DicePlayResult) -> None:
        try:
            channel = await self._private_channel(result.game)
            if channel is None:
                return
            for event in result.events:
                panel = self._embeds.dice_roll(result.game, event.roll, event=event)
                await channel.send(**panel.send_kwargs())
                panel.stop()
            await self._refresh_lobby(result.game)
        except Exception:
            self._logger.exception("dice_play_discord_failed", gameId=result.game.game_id)

    async def _post_dice_history(self, game: GameRecord) -> None:
        channel = await self._private_channel(game)
        if channel is None:
            return
        for roll in game.dice_rolls:
            if is_house_seat(roll.player_id):
                await self._wait_before_house_roll()
            panel = self._embeds.dice_roll(game, roll)
            try:
                await channel.send(**panel.send_kwargs())
                panel.stop()
            except discord.HTTPException:
                self._logger.exception("dice_roll_post_failed", gameId=game.game_id)
                return

    async def _wait_before_house_roll(self) -> None:
        delay = self._container.settings.house_dice_roll_delay_seconds
        if delay > 0:
            await asyncio.sleep(delay)

    async def _post_private(self, game: GameRecord, panel: CasinoPanel) -> None:
        channel = await self._private_channel(game)
        if channel is None:
            return
        try:
            await channel.send(**panel.send_kwargs())
            panel.stop()
        except discord.HTTPException:
            self._logger.exception("private_result_post_failed", gameId=game.game_id)

    async def on_player_left(
        self,
        game: GameRecord,
        member: discord.abc.User,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        try:
            await self._revoke_private_access(game, member)
            if game.status is GameStatus.PENDING:
                await self._refresh_lobby(game, interaction=interaction)
        except Exception:
            self._logger.exception("player_left_discord_failed", gameId=game.game_id)

    async def on_table_cleared(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        if self._is_inline(game):
            deleted = await self._delete_from_interaction(interaction)
            if not deleted:
                await self._delete_listing(game)
            return
        await self._delete_listing(game)
        await self._delete_private_channel(game)

    async def on_cancelled(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        if not game.human_player_ids():
            await self.on_table_cleared(game, interaction=interaction)
            return
        if self._is_inline(game):
            await self._edit_listing(game, self._embeds.cancelled_game(game), interaction=interaction)
            return
        await self._delete_listing(game)
        await self._edit_ref(
            game.private_channel_id,
            game.private_message_id,
            self._embeds.cancelled_game(game),
        )

    async def ensure_provably_fair_panel(
        self,
        guild_id: str,
        latest: GameRecord | None = None,
    ) -> discord.Message | None:
        async with self._dice_lock(f"pf:{guild_id}"):
            config = await self._container.guild_configs.get(guild_id)
            if not config.provably_fair_channel_id:
                return None
            if latest is None:
                completed = await self._container.games.list_completed(guild_id, limit=1)
                latest = completed[0] if completed else None
            panel = self._embeds.provably_fair_hub(latest)
            existing = await self._fetch_message(config.provably_fair_channel_id, config.provably_fair_message_id)
            if existing is not None:
                try:
                    await existing.edit(**panel.edit_kwargs())
                    panel.stop()
                    return existing
                except discord.HTTPException:
                    self._logger.exception("provably_fair_edit_failed", guildId=guild_id)
            posted = await self._send_to(config.provably_fair_channel_id, panel)
            if posted is not None:
                await self._container.guild_configs.set_pf_message(guild_id, str(posted.id))
            return posted

    async def _create_private_channel(
        self,
        game: GameRecord,
        creator: discord.abc.User,
    ) -> discord.TextChannel | None:
        if not game.guild_id:
            return None
        guild = self._bot.get_guild(int(game.guild_id))
        if guild is None:
            return None
        config = await self._container.guild_configs.get(game.guild_id)
        category_id = config.category_id(game.game_type)
        if not category_id:
            self._logger.info("private_channel_skipped", gameId=game.game_id, reason="category_not_configured")
            return None
        category = guild.get_channel(int(category_id))
        if not isinstance(category, discord.CategoryChannel):
            self._logger.warning("private_channel_category_missing", gameId=game.game_id, categoryId=category_id)
            return None
        me = guild.me
        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                read_message_history=True,
            ),
        }
        creator_member = await self._member_for(guild, creator)
        if creator_member is not None:
            overwrites[creator_member] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
            )
        if me is not None:
            overwrites[me] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                embed_links=True,
                manage_channels=True,
                read_message_history=True,
            )
        name = self._namer.for_game(game)
        try:
            return await guild.create_text_channel(
                name=name,
                category=category,
                overwrites=overwrites,
                reason=f"{game.game_type.value} {game.game_id}",
            )
        except discord.HTTPException:
            try:
                return await guild.create_text_channel(
                    name=f"{name}-{game.game_id[-4:]}",
                    category=category,
                    overwrites=overwrites,
                    reason=f"{game.game_type.value} {game.game_id}",
                )
            except discord.HTTPException:
                self._logger.exception("private_channel_create_failed", gameId=game.game_id)
                return None

    async def _grant_private_access(self, game: GameRecord, member: discord.abc.User) -> None:
        channel = await self._private_channel(game)
        if channel is None:
            return
        target = await self._member_for(channel.guild, member)
        if target is None:
            self._logger.warning("private_access_member_missing", gameId=game.game_id, userId=str(member.id))
            return
        try:
            await channel.set_permissions(
                target,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
            )
        except discord.HTTPException:
            self._logger.exception("private_access_failed", gameId=game.game_id, userId=str(member.id))

    async def _revoke_private_access(self, game: GameRecord, member: discord.abc.User) -> None:
        channel = await self._private_channel(game)
        if channel is None:
            return
        target = await self._member_for(channel.guild, member)
        if target is None:
            return
        try:
            await channel.set_permissions(target, overwrite=None)
        except discord.HTTPException:
            self._logger.exception("private_access_revoke_failed", gameId=game.game_id, userId=str(member.id))

    async def _delete_private_channel(self, game: GameRecord) -> None:
        channel = await self._private_channel(game)
        if channel is None:
            return
        try:
            await channel.delete(reason=f"{game.game_type.value} {game.game_id} emptied")
        except discord.HTTPException:
            self._logger.exception("private_channel_delete_failed", gameId=game.game_id)

    async def _member_for(self, guild: discord.Guild, user: discord.abc.User) -> discord.Member | None:
        if isinstance(user, discord.Member) and user.guild.id == guild.id:
            return user
        cached = guild.get_member(user.id)
        if cached is not None:
            return cached
        try:
            return await guild.fetch_member(user.id)
        except discord.HTTPException:
            self._logger.exception("member_fetch_failed", guildId=str(guild.id), userId=str(user.id))
            return None

    async def on_rematch_opened(self, game: GameRecord) -> None:
        channel = await self._private_channel(game)
        if channel is None:
            return
        panel = await self._lobby_panel(game)
        try:
            message = await channel.send(**panel.send_kwargs())
            panel.stop()
        except discord.HTTPException:
            self._logger.exception("rematch_post_failed", gameId=game.game_id)
            return
        await self._container.games.attach_private(game.game_id, str(channel.id), str(message.id))

    async def _refresh_live_game(self, game: GameRecord) -> None:
        if game.is_dice() and game.status is GameStatus.ACTIVE:
            await self._delete_listing(game)
            await self._refresh_lobby(game)
            return
        if game.status is GameStatus.PENDING or game.is_awaiting_settlement():
            await self._refresh_lobby(game)
            return
        await self._present_recovered_game(game, post_outcomes=False)

    async def _present_recovered_game(self, game: GameRecord, *, post_outcomes: bool) -> None:
        panel = await self._recovered_panel(game)
        edited = False
        if game.is_dice() or (not game.is_target() and not self._is_inline(game) and game.private_channel_id):
            if game.private_channel_id:
                edited = await self._edit_ref(
                    game.private_channel_id,
                    game.private_message_id,
                    panel,
                    retry=True,
                )
            if game.status is GameStatus.COMPLETED:
                await self._delete_listing(game)
        else:
            edited = await self._edit_listing(game, panel, retry=True)
        if not edited:
            panel.stop()
        if post_outcomes and game.status is GameStatus.COMPLETED:
            try:
                await self._post_outcomes(game)
            except Exception:
                self._logger.exception("resume_outcomes_failed", gameId=game.game_id)
            await self._refresh_provably_fair(game)
            if self._admin_alerts is not None:
                try:
                    await self._admin_alerts.on_game_resolved(game)
                except Exception:
                    self._logger.exception("resume_admin_alert_failed", gameId=game.game_id)

    async def _recovered_panel(self, game: GameRecord) -> CasinoPanel:
        if game.is_blackjack():
            return await self._embeds.blackjack_panel(game)
        if game.is_limbo():
            return await self._embeds.limbo_panel(game)
        if game.is_mines():
            return await self._embeds.mines_panel(game)
        if game.is_baccarat():
            return await self._embeds.house_baccarat_panel(game)
        if game.is_tower():
            return await self._embeds.tower_panel(game)
        if game.is_rocket():
            return await self._embeds.rocket_panel(game)
        if game.is_hilo():
            return await self._embeds.hilo_panel(game)
        if game.is_videopoker():
            return await self._embeds.videopoker_panel(game)
        if game.is_target():
            return self._embeds.target_table(game)
        if game.is_dice() and game.status is GameStatus.COMPLETED:
            return self._embeds.table_overview(game)
        if game.status is GameStatus.COMPLETED and not self._is_inline(game) and game.private_channel_id:
            return self._embeds.table_overview(game)
        if game.status is GameStatus.COMPLETED:
            return self._embeds.resolved_game(game, rerun=False)
        return await self._lobby_panel(game)

    async def _refresh_lobby(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> None:
        if game.is_target():
            await self._edit_ref(game.channel_id, game.message_id, self._embeds.target_table(game))
            return
        if self._is_inline(game):
            await self._edit_listing(game, await self._lobby_panel(game), interaction=interaction)
            return
        await self._edit_ref(game.channel_id, game.message_id, self._embeds.open_game(game))
        await self._edit_ref(game.private_channel_id, game.private_message_id, await self._lobby_panel(game))

    async def _lobby_panel(self, game: GameRecord):
        if game.is_awaiting_rematch_accepts() and game.rematch_of_game_id:
            source = await self._container.games.get(game.rematch_of_game_id)
            return self._embeds.rematch_invite(game, source)
        return self._embeds.table_overview(game, include_join=self._is_inline(game))

    async def _run_flip_countdown(
        self,
        game: GameRecord,
        *,
        interaction: discord.Interaction | None = None,
    ) -> GameRecord:
        flips = game.flip_series() or [None]
        if self._is_inline(game):
            return await self._run_inline_flip_countdown(game, interaction, flips)
        channel = await self._private_channel(game)
        if channel is None:
            return await self._settle_coinflip(game)
        settled = game
        posted_result = False
        try:
            for index, _side in enumerate(flips):
                last = index == len(flips) - 1
                message = await self._play_flip_countdown(channel.send, game, index)
                if message is None:
                    settled = await self._settle_coinflip(game)
                    await self._post_private(settled, self._embeds.resolved_game(settled, rerun=True))
                    return settled
                reveal = self._embeds.flip_reveal(game, index)
                await message.edit(**reveal.edit_kwargs())
                reveal.stop()
                if last:
                    await asyncio.sleep(2)
                    settled = await self._settle_coinflip(game)
                    await self._post_private(settled, self._embeds.resolved_game(settled, rerun=True))
                    posted_result = True
        except discord.HTTPException:
            self._logger.exception("flip_countdown_failed", gameId=game.game_id)
            settled = await self._settle_coinflip(game)
            if not posted_result:
                await self._post_private(settled, self._embeds.resolved_game(settled, rerun=True))
        return settled

    async def _settle_coinflip(self, game: GameRecord) -> GameRecord:
        if game.status is GameStatus.COMPLETED:
            return game
        try:
            return await self._container.games.finalize_coinflip(game.game_id)
        except Exception:
            self._logger.exception("coinflip_settle_failed", gameId=game.game_id)
            return game

    async def _play_flip_countdown(self, send, game: GameRecord, flip_index: int):
        panel = self._embeds.flip_countdown(game, 3, flip_index=flip_index)
        message = await send(**panel.send_kwargs())
        panel.stop()
        for seconds in (2, 1):
            await asyncio.sleep(1)
            next_panel = self._embeds.flip_countdown(game, seconds, flip_index=flip_index)
            await message.edit(**next_panel.edit_kwargs())
            next_panel.stop()
        await asyncio.sleep(1)
        return message

    async def _run_inline_flip_countdown(
        self,
        game: GameRecord,
        interaction: discord.Interaction | None,
        flips: list,
    ) -> GameRecord:
        settled = game
        for index, _side in enumerate(flips):
            for seconds in (3, 2, 1):
                panel = self._embeds.flip_countdown(game, seconds, flip_index=index)
                if not await self._edit_listing(game, panel, interaction=interaction):
                    self._logger.warning("inline_countdown_skipped", gameId=game.game_id)
                    return await self._settle_coinflip(game)
                await asyncio.sleep(1)
            last = index == len(flips) - 1
            reveal = self._embeds.flip_reveal(game, index)
            if not await self._edit_listing(game, reveal, interaction=interaction):
                self._logger.warning("inline_result_skipped", gameId=game.game_id)
                return await self._settle_coinflip(game) if last else settled
            if last:
                await asyncio.sleep(2)
                settled = await self._settle_coinflip(game)
                result = self._embeds.resolved_game(settled, rerun=False)
                if not await self._edit_listing(game, result, interaction=interaction):
                    self._logger.warning("inline_result_skipped", gameId=game.game_id)
                    return settled
        return settled

    async def _edit_limbo_frame(
        self,
        game: GameRecord,
        panel: CasinoPanel,
        *,
        interaction: discord.Interaction | None = None,
        retry: bool = False,
    ) -> bool:
        if game.channel_id and game.message_id:
            if await self._edit_ref(
                game.channel_id,
                game.message_id,
                panel,
                retry=retry,
                quiet=not retry,
            ):
                return True
        if await self._edit_from_interaction(interaction, panel):
            return True
        panel.stop()
        return False

    async def _edit_redeal_table(
        self,
        source: GameRecord,
        panel: CasinoPanel,
        *,
        interaction: discord.Interaction | None,
        table_message: discord.Message | None,
    ) -> bool:
        if table_message is not None:
            for attempt in range(3):
                try:
                    await table_message.edit(**panel.edit_kwargs())
                    panel.stop()
                    return True
                except discord.HTTPException as exc:
                    retry_after = getattr(exc, "retry_after", None)
                    if attempt + 1 < 3 and (exc.status == 429 or retry_after):
                        await asyncio.sleep(float(retry_after or 0.4))
                        continue
                    self._logger.info(
                        "redeal_message_edit_failed",
                        code=exc.code,
                        status=exc.status,
                    )
                    break
        return await self._edit_listing(source, panel, interaction=interaction, retry=True)

    async def _edit_listing(
        self,
        game: GameRecord,
        panel: CasinoPanel,
        *,
        interaction: discord.Interaction | None = None,
        retry: bool = False,
    ) -> bool:
        if await self._edit_from_interaction(interaction, panel):
            return True
        edited = await self._edit_ref(game.channel_id, game.message_id, panel, retry=retry)
        if not edited:
            panel.stop()
        return edited

    async def _edit_from_interaction(
        self,
        interaction: discord.Interaction | None,
        panel: CasinoPanel,
    ) -> bool:
        if interaction is None:
            return False
        kwargs = panel.edit_kwargs()
        last_error: discord.HTTPException | None = None
        for attempt in range(3):
            try:
                if interaction.response.is_done():
                    await interaction.edit_original_response(**kwargs)
                else:
                    await interaction.response.edit_message(**kwargs)
                panel.stop()
                return True
            except discord.HTTPException as exc:
                last_error = exc
                retry_after = getattr(exc, "retry_after", None)
                if attempt + 1 < 3 and (exc.status == 429 or retry_after):
                    await asyncio.sleep(float(retry_after or 0.4))
                    continue
                self._logger.info(
                    "interaction_webhook_edit_failed",
                    code=exc.code,
                    status=exc.status,
                )
                return False
        if last_error is not None:
            self._logger.info(
                "interaction_webhook_edit_failed",
                code=last_error.code,
                status=last_error.status,
            )
        return False

    async def _delete_from_interaction(self, interaction: discord.Interaction | None) -> bool:
        if interaction is None:
            return False
        try:
            if not interaction.response.is_done():
                await interaction.response.defer()
            await interaction.delete_original_response()
            return True
        except discord.HTTPException:
            return False

    async def _delete_listing(self, game: GameRecord) -> None:
        latest = game
        try:
            latest = await self._container.games.get(game.game_id)
        except Exception:
            self._logger.exception("listing_reload_failed", gameId=game.game_id)
        message_id = latest.message_id or game.message_id
        channel_ids: list[str] = []
        for channel_id in (latest.channel_id, game.channel_id):
            if channel_id and channel_id not in channel_ids:
                channel_ids.append(channel_id)
        if latest.guild_id:
            config = await self._container.guild_configs.get(latest.guild_id)
            listing_id = config.listing_channel_id(latest.game_type)
            if listing_id and listing_id not in channel_ids:
                channel_ids.append(listing_id)
        if not message_id or not channel_ids:
            self._logger.warning(
                "listing_delete_skipped",
                gameId=game.game_id,
                channelId=latest.channel_id,
                messageId=message_id,
            )
            return
        for channel_id in channel_ids:
            if await self._delete_message(channel_id, message_id):
                return
        self._logger.warning("listing_delete_missed", gameId=game.game_id, messageId=message_id)

    async def _delete_listing_later(self, game: GameRecord, *, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            await self._delete_listing(game)
        except Exception:
            self._logger.exception("listing_delayed_delete_failed", gameId=game.game_id)

    async def _delete_message(self, channel_id: str, message_id: str) -> bool:
        channel = await self._messageable(channel_id)
        if channel is None or not hasattr(channel, "get_partial_message"):
            return False
        try:
            await channel.get_partial_message(int(message_id)).delete()
            return True
        except discord.NotFound:
            return False
        except discord.HTTPException:
            self._logger.exception("listing_delete_failed", channelId=channel_id, messageId=message_id)
            return False

    async def _post_outcomes(self, game: GameRecord) -> None:
        if not game.guild_id:
            return
        config = await self._container.guild_configs.get(game.guild_id)
        channel_id = config.outcomes_channel_id(game.game_type)
        await self._send_to(channel_id, self._embeds.resolved_game(game))

    async def _refresh_provably_fair(self, game: GameRecord) -> None:
        if game.status is not GameStatus.COMPLETED or not game.guild_id:
            return
        try:
            await self.ensure_provably_fair_panel(game.guild_id, latest=game)
        except Exception:
            self._logger.exception("provably_fair_refresh_failed", gameId=game.game_id)

    async def _open_games_destination(self, game: GameRecord) -> discord.abc.Messageable | None:
        if not game.guild_id:
            return None
        config = await self._container.guild_configs.get(game.guild_id)
        return await self._messageable(config.listing_channel_id(game.game_type))

    async def _edit_ref(
        self,
        channel_id: str | None,
        message_id: str | None,
        panel: CasinoPanel,
        *,
        retry: bool = False,
        quiet: bool = False,
    ) -> bool:
        message = await self._partial_message(channel_id, message_id)
        if message is None:
            return False
        attempts = 3 if retry else 1
        for attempt in range(attempts):
            try:
                await message.edit(**panel.edit_kwargs())
                panel.stop()
                return True
            except discord.HTTPException as exc:
                retry_after = getattr(exc, "retry_after", None)
                if retry and attempt + 1 < attempts and (exc.status == 429 or retry_after):
                    await asyncio.sleep(float(retry_after or 0.4))
                    continue
                if quiet and (exc.status == 429 or retry_after):
                    panel.stop()
                    return False
                self._logger.exception("game_message_edit_failed", channelId=channel_id, messageId=message_id)
                return False
        return False

    async def _send_to(self, channel_id: str | None, panel: CasinoPanel) -> discord.Message | None:
        channel = await self._messageable(channel_id)
        if channel is None:
            return None
        try:
            message = await channel.send(**panel.send_kwargs())
            panel.stop()
            return message
        except discord.HTTPException:
            self._logger.exception("config_channel_post_failed", channelId=channel_id)
            return None

    async def _messageable(self, channel_id: str | None) -> discord.abc.Messageable | None:
        if not channel_id:
            return None
        channel = self._bot.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await self._bot.fetch_channel(int(channel_id))
            except discord.HTTPException:
                return None
        return channel if isinstance(channel, discord.abc.Messageable) else None

    async def _private_channel(self, game: GameRecord) -> discord.TextChannel | None:
        if not game.private_channel_id:
            return None
        channel = self._bot.get_channel(int(game.private_channel_id))
        if channel is None:
            try:
                channel = await self._bot.fetch_channel(int(game.private_channel_id))
            except discord.HTTPException:
                return None
        return channel if isinstance(channel, discord.TextChannel) else None

    async def _edit_original_with_retry(self, interaction: discord.Interaction, panel: CasinoPanel) -> None:
        last_error: discord.HTTPException | None = None
        for attempt in range(3):
            try:
                await interaction.edit_original_response(**panel.edit_kwargs())
                panel.stop()
                return
            except discord.HTTPException as exc:
                last_error = exc
                retry_after = getattr(exc, "retry_after", None)
                if attempt == 2 or not (exc.status == 429 or retry_after):
                    panel.stop()
                    raise
                await asyncio.sleep(float(retry_after or 0.4))
        panel.stop()
        if last_error is not None:
            raise last_error

    async def _partial_message(
        self, channel_id: str | None, message_id: str | None
    ) -> discord.PartialMessage | None:
        if not channel_id or not message_id:
            return None
        channel = await self._messageable(channel_id)
        if channel is None or not hasattr(channel, "get_partial_message"):
            return None
        return channel.get_partial_message(int(message_id))

    async def _fetch_message(self, channel_id: str | None, message_id: str | None) -> discord.Message | None:
        if not channel_id or not message_id:
            return None
        channel = self._bot.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await self._bot.fetch_channel(int(channel_id))
            except discord.HTTPException:
                return None
        if not isinstance(channel, discord.abc.Messageable):
            return None
        try:
            return await channel.fetch_message(int(message_id))
        except discord.HTTPException:
            return None
