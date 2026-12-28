from __future__ import annotations

import discord
from discord.ext import commands

from casino.container import AppContainer
from casino.discord_bot.presentation.builder import CasinoPanel
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.errors import DiscordErrorPresenter
from casino.discord_bot.presentation.interactions import send_panel
from casino.discord_bot.presentation.help_view import build_help_panel, can_see_admin_help
from casino.discord_bot.presentation.ids import ComponentIdCodec
from casino.discord_bot.presentation.modals import (
    ProvablyFairCheckModal,
    BlackjackBetModal,
    BaccaratBetModal,
    HouseBaccaratBetModal,
    JackpotJoinModal,
    LimboBetModal,
    MinesBetModal,
    TowerBetModal,
    RocketBetModal,
    HiloBetModal,
    VideoPokerBetModal,
    TargetPickModal,
    TicketCloseModal,
    TicketCreateModal,
    VerifyCodeModal,
    WithdrawModal,
)
from casino.domain.enums import CoinSide, GameStatus, TicketCategory
from casino.domain.rain import rain_status_texts
from casino.errors import AppError, RainError
from casino.logging.logger import LogContext, get_logger


class ComponentRouterCog(commands.Cog):
    """Persistent component handler so buttons survive process restarts."""

    def __init__(self, bot: commands.Bot, container: AppContainer) -> None:
        self.bot = bot
        self._container = container
        self._embeds = EmbedFactory(container)
        self._ids = ComponentIdCodec()
        self._errors = DiscordErrorPresenter()
        self._logger = get_logger("casino.discord.router")

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type != discord.InteractionType.component:
            return
        custom_id = str((interaction.data or {}).get("custom_id") or "")
        if not custom_id:
            return
        handled = custom_id.startswith(
            (
                "cf:",
                "bal:",
                "profile:",
                "settings:",
                "pf:",
                "rain:",
                "verify:",
                "bj:",
                "lb:",
                "tg:",
                "ticket:",
                "jp:",
                "bc:",
                "bh:",
                "mn:",
                "tw:",
                "rk:",
                "hl:",
                "vp:",
                "help:",
            )
        )
        if not handled:
            return
        try:
            if not self._opens_modal(custom_id) and not interaction.response.is_done():
                await interaction.response.defer()
            if custom_id == self._ids.DEPOSIT:
                await self._on_deposit(interaction)
            elif custom_id == self._ids.WITHDRAW:
                await self._on_withdraw(interaction)
            elif custom_id == self._ids.CURRENCY:
                await self._on_currency(interaction)
            elif custom_id == self._ids.VERIFY_START:
                await self._on_verify_start(interaction)
            elif custom_id == self._ids.VERIFY_ENTER:
                await interaction.response.send_modal(
                    VerifyCodeModal(self._container, self._embeds, self._errors)
                )
            elif custom_id == self._ids.PF_CHECK:
                await interaction.response.send_modal(
                    ProvablyFairCheckModal(self._container, self._embeds, self._errors)
                )
            elif (game_id := self._ids.parse_verify_game(custom_id)):
                await self._on_verify_game(interaction, game_id)
            elif (game_id := self._ids.parse_join_heads(custom_id)):
                await self._on_join(interaction, game_id, CoinSide.HEADS)
            elif (game_id := self._ids.parse_join_tails(custom_id)):
                await self._on_join(interaction, game_id, CoinSide.TAILS)
            elif (game_id := self._ids.parse_ready(custom_id)):
                await self._on_ready(interaction, game_id)
            elif (game_id := self._ids.parse_call_bot(custom_id)):
                await self._on_call_bot(interaction, game_id)
            elif (game_id := self._ids.parse_join(custom_id)):
                await self._on_join(interaction, game_id, None)
            elif (game_id := self._ids.parse_leave(custom_id)):
                await self._on_leave(interaction, game_id)
            elif (game_id := self._ids.parse_rerun(custom_id)):
                await self._on_rerun(interaction, game_id)
            elif (game_id := self._ids.parse_accept(custom_id)):
                await self._on_accept_rematch(interaction, game_id)
            elif (game_id := self._ids.parse_decline(custom_id)):
                await self._on_decline_rematch(interaction, game_id)
            elif (game_id := self._ids.parse_cancel(custom_id)):
                await self._on_cancel(interaction, game_id)
            elif (game_id := self._ids.parse_target_lock(custom_id)):
                await interaction.response.send_modal(
                    TargetPickModal(self._container, self._embeds, self._errors, game_id)
                )
            elif (game_id := self._ids.parse_blackjack_new(custom_id)):
                await self._on_blackjack_new(interaction, game_id)
            elif (game_id := self._ids.parse_blackjack_bet(custom_id)):
                await interaction.response.send_modal(
                    BlackjackBetModal(self._container, self._embeds, self._errors, game_id)
                )
            elif (game_id := self._ids.parse_limbo_new(custom_id)):
                await self._on_limbo_new(interaction, game_id)
            elif (game_id := self._ids.parse_limbo_bet(custom_id)):
                await interaction.response.send_modal(
                    LimboBetModal(self._container, self._embeds, self._errors, game_id)
                )
            elif (target := self._ids.parse_mines_tile(custom_id)):
                await self._on_mines_tile(interaction, target.game_id, target.tile)
            elif (game_id := self._ids.parse_mines_cashout(custom_id)):
                await self._on_mines_cashout(interaction, game_id)
            elif (game_id := self._ids.parse_mines_new(custom_id)):
                await self._on_mines_new(interaction, game_id)
            elif (game_id := self._ids.parse_mines_bet(custom_id)):
                await interaction.response.send_modal(
                    MinesBetModal(self._container, self._embeds, self._errors, game_id)
                )
            elif (target := self._ids.parse_house_baccarat_side(custom_id)):
                await self._on_house_baccarat_side(interaction, target.baccarat_id, target.side)
            elif (game_id := self._ids.parse_house_baccarat_new(custom_id)):
                await self._on_house_baccarat_new(interaction, game_id)
            elif (game_id := self._ids.parse_house_baccarat_bet(custom_id)):
                await interaction.response.send_modal(
                    HouseBaccaratBetModal(self._container, self._embeds, self._errors, game_id)
                )
            elif (target := self._ids.parse_tower_tile(custom_id)):
                await self._on_tower_tile(interaction, target.game_id, target.tile)
            elif (game_id := self._ids.parse_tower_cashout(custom_id)):
                await self._on_tower_cashout(interaction, game_id)
            elif (game_id := self._ids.parse_tower_new(custom_id)):
                await self._on_tower_new(interaction, game_id)
            elif (game_id := self._ids.parse_tower_bet(custom_id)):
                await interaction.response.send_modal(
                    TowerBetModal(self._container, self._embeds, self._errors, game_id)
                )
            elif (target := self._ids.parse_rocket_stage(custom_id)):
                await self._on_rocket_stage(interaction, target.game_id, target.tile)
            elif (game_id := self._ids.parse_rocket_cashout(custom_id)):
                await self._on_rocket_cashout(interaction, game_id)
            elif (game_id := self._ids.parse_rocket_new(custom_id)):
                await self._on_rocket_new(interaction, game_id)
            elif (game_id := self._ids.parse_rocket_bet(custom_id)):
                await interaction.response.send_modal(
                    RocketBetModal(self._container, self._embeds, self._errors, game_id)
                )
            elif (game_id := self._ids.parse_hilo_high(custom_id)):
                await self._on_hilo_guess(interaction, game_id, "high")
            elif (game_id := self._ids.parse_hilo_low(custom_id)):
                await self._on_hilo_guess(interaction, game_id, "low")
            elif (game_id := self._ids.parse_hilo_cashout(custom_id)):
                await self._on_hilo_cashout(interaction, game_id)
            elif (game_id := self._ids.parse_hilo_new(custom_id)):
                await self._on_hilo_new(interaction, game_id)
            elif (game_id := self._ids.parse_hilo_bet(custom_id)):
                await interaction.response.send_modal(
                    HiloBetModal(self._container, self._embeds, self._errors, game_id)
                )
            elif (held := self._ids.parse_videopoker_hold(custom_id)):
                await self._on_videopoker_hold(interaction, held[0], held[1])
            elif (game_id := self._ids.parse_videopoker_draw(custom_id)):
                await self._on_videopoker_draw(interaction, game_id)
            elif (game_id := self._ids.parse_videopoker_new(custom_id)):
                await self._on_videopoker_new(interaction, game_id)
            elif (game_id := self._ids.parse_videopoker_bet(custom_id)):
                await interaction.response.send_modal(
                    VideoPokerBetModal(self._container, self._embeds, self._errors, game_id)
                )
            elif self._ids.parse_videopoker_paytable(custom_id):
                await self._send_panel(
                    interaction, self._embeds.videopoker_paytable(), ephemeral=True
                )
            elif (target := self._ids.parse_blackjack(custom_id)):
                await self._on_blackjack(interaction, target.game_id, target.action)
            elif (rain_id := self._ids.parse_rain_join(custom_id)):
                await self._on_rain_join(interaction, rain_id)
            elif (jackpot_id := self._ids.parse_jackpot_join(custom_id)):
                await self._on_jackpot_join(interaction, jackpot_id)
            elif (target := self._ids.parse_baccarat_bet(custom_id)):
                await self._on_baccarat_bet(interaction, target.baccarat_id, target.side)
            elif (target := self._ids.parse_history(custom_id)):
                await self._on_history(interaction, target.user_id, target.page)
            elif custom_id == self._ids.TICKET_TOPIC:
                await self._on_ticket_topic(interaction)
            elif (owner_id := self._ids.parse_help_category(custom_id)):
                await self._on_help_category(interaction, owner_id)
            elif (ticket_id := self._ids.parse_ticket_close(custom_id)):
                await interaction.response.send_modal(
                    TicketCloseModal(self._container, self._embeds, self._errors, ticket_id)
                )
        except AppError as exc:
            self._logger.info("component_rejected", customId=custom_id, code=exc.code)
            await self._send_panel(interaction, self._errors.panel_for(exc), ephemeral=True)
        except Exception as exc:
            self._logger.exception("component_failed", customId=custom_id)
            await self._send_panel(interaction, self._errors.panel_for(exc), ephemeral=True)

    def _opens_modal(self, custom_id: str) -> bool:
        if custom_id in {self._ids.VERIFY_ENTER, self._ids.PF_CHECK, self._ids.WITHDRAW, self._ids.TICKET_TOPIC}:
            return True
        return bool(
            self._ids.parse_target_lock(custom_id)
            or self._ids.parse_blackjack_bet(custom_id)
            or self._ids.parse_limbo_bet(custom_id)
            or self._ids.parse_mines_bet(custom_id)
            or self._ids.parse_tower_bet(custom_id)
            or self._ids.parse_rocket_bet(custom_id)
            or self._ids.parse_hilo_bet(custom_id)
            or self._ids.parse_videopoker_bet(custom_id)
            or self._ids.parse_house_baccarat_bet(custom_id)
            or self._ids.parse_baccarat_bet(custom_id)
            or self._ids.parse_jackpot_join(custom_id)
            or self._ids.parse_ticket_close(custom_id)
        )

    async def _send_panel(
        self,
        interaction: discord.Interaction,
        panel: CasinoPanel,
        *,
        ephemeral: bool,
    ) -> None:
        try:
            if interaction.response.is_done():
                await interaction.followup.send(**panel.send_kwargs(ephemeral=ephemeral))
            else:
                await interaction.response.send_message(**panel.send_kwargs(ephemeral=ephemeral))
        except discord.HTTPException as exc:
            if exc.code == 10003:
                return
            raise

    async def _on_verify_start(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await self._send_panel(interaction, self._embeds.error("Verify in the server."), ephemeral=True)
            return
        await self._container.rate_limits.enforce(f"verify:{interaction.user.id}")
        config = await self._container.guild_configs.get(str(interaction.guild.id))
        role = interaction.guild.get_role(int(config.member_role_id)) if config.member_role_id else None
        if role is None:
            await self._send_panel(
                interaction,
                self._embeds.error("Verification is not configured. Ask an admin."),
                ephemeral=True,
            )
            return
        if role in interaction.user.roles:
            await self._container.invites.on_verified(str(interaction.guild.id), str(interaction.user.id))
            await self._send_panel(
                interaction,
                self._embeds.success("Already verified", "You already have the Member role."),
                ephemeral=True,
            )
            return
        code = self._container.verification.issue(str(interaction.guild.id), str(interaction.user.id))
        await self._send_panel(interaction, self._embeds.verify_challenge(code), ephemeral=True)

    async def _on_deposit(self, interaction: discord.Interaction) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        if not self._container.deposits.is_configured():
            await send_panel(interaction, self._embeds.deposits_unavailable(), ephemeral=True)
            return
        user = await self._container.users.get_or_create(str(interaction.user.id))
        await send_panel(interaction, self._embeds.deposit(user), ephemeral=True)

    async def _on_withdraw(self, interaction: discord.Interaction) -> None:
        user = await self._container.users.get_or_create(str(interaction.user.id))
        quote = await self._container.price.get_quote(allow_stale=True)
        currency = user.display_currency
        balance = self._container.math.sol_to_fiat(user.sol_balance, quote.sol_price(currency))
        balance_text = self._container.math.format_fiat_symbol(balance, currency)
        await interaction.response.send_modal(
            WithdrawModal(
                self._container,
                self._errors,
                currency=currency,
                balance_text=balance_text,
            )
        )

    async def _on_currency(self, interaction: discord.Interaction) -> None:
        values = (interaction.data or {}).get("values") or []
        if not values:
            await self._send_panel(interaction, self._embeds.error("Select a currency."), ephemeral=True)
            return
        user = await self._container.settings_service.update_currency(
            str(interaction.user.id), str(values[0])
        )
        await self._send_panel(
            interaction,
            self._embeds.success("Currency updated", f"Bets will use **{user.display_currency}**."),
            ephemeral=True,
        )

    async def _on_join(
        self,
        interaction: discord.Interaction,
        game_id: str,
        side: CoinSide | None,
    ) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            game = await self._container.games.join_game(game_id, str(interaction.user.id), side)
            await self._tables().on_seat_taken(game, interaction.user, interaction=interaction)
            await self._send_panel(interaction, self._embeds.joined_table(game), ephemeral=True)
            await self._tables().send_fairness_lock(interaction, game)
            if game.is_awaiting_settlement() or game.status is GameStatus.COMPLETED:
                try:
                    await self._tables().on_resolved(game, interaction=interaction)
                except Exception:
                    self._logger.exception("resolved_discord_failed", gameId=game_id)
            elif game.status is GameStatus.ACTIVE:
                await self._tables().on_dice_started(game)

    async def _on_ready(self, interaction: discord.Interaction, game_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            game = await self._container.games.mark_ready(game_id, str(interaction.user.id))
            if game.is_awaiting_settlement() or game.status is GameStatus.COMPLETED:
                try:
                    await self._tables().on_resolved(game, interaction=interaction)
                except Exception:
                    self._logger.exception("resolved_discord_failed", gameId=game_id)
                return
            if game.status is GameStatus.ACTIVE:
                await self._tables().on_dice_started(game)
                return
            await self._tables().on_lobby_changed(game, interaction=interaction)

    async def _on_call_bot(self, interaction: discord.Interaction, game_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            game = await self._container.games.call_bot(game_id, str(interaction.user.id))
            if game.is_awaiting_settlement() or game.status is GameStatus.COMPLETED:
                await self._tables().on_resolved(game, interaction=interaction)
                return
            if game.status is GameStatus.ACTIVE:
                await self._tables().on_dice_started(game)
                return
            await self._tables().on_lobby_changed(game, interaction=interaction)

    async def _on_verify_game(self, interaction: discord.Interaction, game_id: str) -> None:
        game = await self._container.games.get(game_id)
        await self._send_panel(interaction, self._embeds.provably_fair(game), ephemeral=True)

    async def _on_rerun(self, interaction: discord.Interaction, game_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            rematch = await self._container.games.start_rematch(game_id, str(interaction.user.id))
            await self._tables().on_rematch_opened(rematch)
            if rematch.is_awaiting_rematch_accepts():
                await interaction.followup.send(
                    **self._embeds.success(
                        "Rematch posted",
                        "The other players can Accept or Decline in this channel.",
                    ).send_kwargs(ephemeral=True)
                )
                return
            await interaction.followup.send(
                **self._embeds.success("Rematch started", "Press **Ready** when you want to flip.").send_kwargs(
                    ephemeral=True
                )
            )

    async def _on_accept_rematch(self, interaction: discord.Interaction, game_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            game = await self._container.games.accept_rematch(game_id, str(interaction.user.id))
            await self._tables().on_seat_taken(game, interaction.user, interaction=interaction)
            await interaction.followup.send(
                **self._embeds.joined_table(game).send_kwargs(ephemeral=True)
            )
            await self._tables().send_fairness_lock(interaction, game)

    async def _on_decline_rematch(self, interaction: discord.Interaction, game_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            game = await self._container.games.decline_rematch(game_id, str(interaction.user.id))
            await self._send_panel(
                interaction,
                self._embeds.success(
                    "Rematch declined",
                    "Everyone who paid for the rematch was refunded and this table was closed.",
                ),
                ephemeral=True,
            )
            await self._tables().on_table_cleared(game, interaction=interaction)

    async def _on_leave(self, interaction: discord.Interaction, game_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        player_id = str(interaction.user.id)
        game = await self._container.games.leave_game(game_id, player_id)
        emptied = game.status is GameStatus.CANCELLED or not game.human_player_ids()
        refund = self._container.math.format_sol(game.wager_for(player_id))
        await self._send_panel(
            interaction,
            self._embeds.success("Left table", f"Your wager of `{refund} SOL` was refunded."),
            ephemeral=True,
        )
        if emptied:
            await self._tables().on_table_cleared(game, interaction=interaction)
        else:
            await self._tables().on_player_left(game, interaction.user, interaction=interaction)

    async def _on_cancel(self, interaction: discord.Interaction, game_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        game = await self._container.games.cancel_game(game_id, str(interaction.user.id))
        await self._send_panel(interaction, self._embeds.cancelled_game(game), ephemeral=True)
        await self._tables().on_cancelled(game, interaction=interaction)

    async def _on_blackjack(self, interaction: discord.Interaction, game_id: str, action) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_blackjack_action(
                game_id, str(interaction.user.id), action, interaction=interaction
            )

    async def _on_blackjack_new(self, interaction: discord.Interaction, game_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_blackjack_redeal(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_limbo_new(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_limbo_redeal(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_mines_tile(self, interaction: discord.Interaction, game_id: str, tile: int) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_mines_reveal(
                game_id, str(interaction.user.id), tile, interaction=interaction
            )

    async def _on_mines_cashout(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_mines_cashout(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_mines_new(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_mines_redeal(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_house_baccarat_side(self, interaction: discord.Interaction, game_id: str, side) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_house_baccarat_side(
                game_id, str(interaction.user.id), side, interaction=interaction
            )

    async def _on_house_baccarat_new(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_house_baccarat_redeal(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_tower_tile(self, interaction: discord.Interaction, game_id: str, tile: int) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_tower_pick(
                game_id, str(interaction.user.id), tile, interaction=interaction
            )

    async def _on_tower_cashout(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_tower_cashout(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_tower_new(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_tower_redeal(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_rocket_stage(self, interaction: discord.Interaction, game_id: str, stage: int) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_rocket_advance(
                game_id, str(interaction.user.id), stage, interaction=interaction
            )

    async def _on_rocket_cashout(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_rocket_cashout(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_rocket_new(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_rocket_redeal(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_hilo_guess(self, interaction: discord.Interaction, game_id: str, guess: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_hilo_guess(
                game_id, str(interaction.user.id), guess, interaction=interaction
            )

    async def _on_hilo_cashout(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_hilo_cashout(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_hilo_new(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_hilo_redeal(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_videopoker_hold(
        self, interaction: discord.Interaction, game_id: str, index: int
    ) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_videopoker_hold(
                game_id, str(interaction.user.id), index, interaction=interaction
            )

    async def _on_videopoker_draw(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_videopoker_draw(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_videopoker_new(self, interaction: discord.Interaction, game_id: str) -> None:
        with LogContext.bind(userId=str(interaction.user.id), gameId=game_id):
            await self._tables().handle_videopoker_redeal(
                game_id, str(interaction.user.id), interaction=interaction
            )

    async def _on_baccarat_bet(self, interaction: discord.Interaction, baccarat_id: str, side) -> None:
        table = await self._container.baccarat.get(baccarat_id)
        if not table.is_open():
            from casino.errors import BaccaratError

            raise BaccaratError("This round is not accepting bets.")
        await interaction.response.send_modal(
            BaccaratBetModal(
                self._container,
                self._embeds,
                self._errors,
                baccarat_id,
                side,
                hint="Any amount of your balance",
            )
        )

    async def _on_jackpot_join(self, interaction: discord.Interaction, jackpot_id: str) -> None:
        from casino.domain.jackpot import max_join_lamports
        from casino.utils.money import SolAmount

        jackpot = await self._container.jackpots.get(jackpot_id)
        hint = "Any amount of your balance"
        opener = jackpot.opener_lamports()
        if opener is not None:
            cap = SolAmount.from_lamports(max_join_lamports(opener))
            quote = self._container.price.peek_cache()
            if quote is None:
                hint = f"Max {self._container.math.format_sol(cap)} SOL"
            else:
                usd = self._container.math.sol_to_fiat(cap, quote.sol_price("USD"))
                hint = f"Max {self._container.math.format_fiat_symbol(usd, 'USD')}"
        await interaction.response.send_modal(
            JackpotJoinModal(self._container, self._embeds, self._errors, jackpot_id, hint=hint)
        )

    async def _on_rain_join(self, interaction: discord.Interaction, rain_id: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        with LogContext.bind(userId=str(interaction.user.id), rainId=rain_id):
            statuses = await self._rain_custom_statuses(interaction)
            user_id = str(interaction.user.id)
            eligibility = await self._container.rains.evaluate_join(
                rain_id, user_id, custom_statuses=statuses
            )
            if eligibility.is_creator:
                raise RainError("You cannot join your own rain.")
            if not eligibility.is_open:
                raise RainError("This rain is no longer open.")
            if eligibility.has_ended:
                raise RainError("This rain has already ended.")
            joined = False
            if not eligibility.already_joined and eligibility.requirements_met():
                rain = await self._container.rains.join_rain(
                    rain_id, user_id, custom_statuses=statuses
                )
                try:
                    await self._rains().on_joined(rain)
                except Exception:
                    self._logger.exception("rain_join_listing_update_failed", rainId=rain_id)
                joined = True
            await interaction.followup.send(
                **self._embeds.rain_join_gate(
                    eligibility, joined=joined
                ).send_kwargs(ephemeral=True)
            )

    async def _on_history(self, interaction: discord.Interaction, user_id: str, page: int) -> None:
        page_size = 10
        games, total = await self._container.games.history_for(user_id, page=page, limit=page_size)
        await self._send_panel(
            interaction,
            self._embeds.history(user_id, games, page, total=total, page_size=page_size),
            ephemeral=True,
        )

    async def _rain_custom_statuses(self, interaction: discord.Interaction) -> tuple[str, ...]:
        from casino.discord_bot.bot import CasinoBot

        user_id = interaction.user.id
        found: list[str] = []
        seen: set[str] = set()

        def add(source: object | None) -> None:
            if source is None:
                return
            for text in rain_status_texts(source):
                if text not in seen:
                    seen.add(text)
                    found.append(text)

        add(interaction.user)
        guild = interaction.guild
        if guild is not None:
            add(guild.get_member(user_id))
            try:
                queried = await guild.query_members(user_ids=[user_id], presences=True, cache=True)
            except Exception:
                self._logger.warning("rain_presence_query_failed", userId=str(user_id), exc_info=True)
                queried = []
            for member in queried:
                add(member)
                if isinstance(self.bot, CasinoBot):
                    self.bot.remember_presence_texts(member)
        if isinstance(self.bot, CasinoBot):
            for text in self.bot.remembered_presence_texts(user_id):
                if text not in seen:
                    seen.add(text)
                    found.append(text)
        return tuple(found)

    def _tables(self):
        from casino.discord_bot.bot import CasinoBot

        if not isinstance(self.bot, CasinoBot):
            raise RuntimeError("Casino bot is not ready.")
        return self.bot.tables

    def _rains(self):
        from casino.discord_bot.bot import CasinoBot

        if not isinstance(self.bot, CasinoBot):
            raise RuntimeError("Casino bot is not ready.")
        return self.bot.rains

    def _tickets(self):
        from casino.discord_bot.bot import CasinoBot

        if not isinstance(self.bot, CasinoBot):
            raise RuntimeError("Casino bot is not ready.")
        return self.bot.tickets

    async def _on_help_category(self, interaction: discord.Interaction, owner_id: str) -> None:
        if str(interaction.user.id) != owner_id:
            await self._send_panel(
                interaction,
                self._embeds.error("Only the player who opened help can change this."),
                ephemeral=True,
            )
            return
        values = (interaction.data or {}).get("values") or []
        category = str(values[0]) if values else "overview"
        panel = build_help_panel(
            self._embeds,
            owner_id=owner_id,
            category=category,
            admin=await can_see_admin_help(interaction, self._container),
        )
        await interaction.edit_original_response(**panel.edit_kwargs())
        panel.stop()

    async def _on_ticket_topic(self, interaction: discord.Interaction) -> None:
        values = (interaction.data or {}).get("values") or []
        if not values:
            await interaction.response.send_message(
                **self._embeds.error("Choose a topic.").send_kwargs(ephemeral=True)
            )
            return
        try:
            category = TicketCategory(str(values[0]))
        except ValueError:
            await interaction.response.send_message(
                **self._embeds.error("That topic is not available.").send_kwargs(ephemeral=True)
            )
            return
        await interaction.response.send_modal(
            TicketCreateModal(self._container, self._embeds, self._errors, category)
        )
