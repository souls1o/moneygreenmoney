from __future__ import annotations

from decimal import ROUND_DOWN, Decimal

import discord

from casino.container import AppContainer
from casino.discord_bot.presentation.builder import CasinoPanel, EmbedBuilder
from casino.discord_bot.presentation.ids import ComponentIdCodec
from casino.domain.affiliate import (
    AFFILIATE_TIERS,
    AffiliateStats,
    format_affiliate_rate,
    next_affiliate_tier,
)
from casino.domain.baccarat import BaccaratSide, baccarat_total
from casino.domain.blackjack import BlackjackAction, BlackjackOutcome, hand_total
from casino.domain.limbo import LIMBO_START, format_limbo_multiplier
from casino.domain.mines import MINES_TILES, format_mines_multiplier, mines_multiplier, mines_payout_lamports
from casino.domain.hilo import (
    format_hilo_multiplier,
    hilo_card_label,
    hilo_chance,
    hilo_includes_tie,
    hilo_next_multiplier,
    hilo_payout_lamports,
    hilo_settled_multiplier,
)
from casino.domain.videopoker import (
    videopoker_card_label,
    videopoker_hand_label,
    videopoker_multiplier,
    videopoker_paytable_lines,
)
from casino.domain.rocket import (
    ROCKET_STAGES,
    format_rocket_multiplier,
    rocket_multiplier,
    rocket_payout_lamports,
    rocket_visible_stages,
)
from casino.domain.tower import (
    TOWER_FLOORS,
    format_tower_multiplier,
    tower_multiplier,
    tower_payout_lamports,
    tower_visible_floors,
)
from casino.domain.rain import RAIN_JOIN_STATUS, RainJoinEligibility
from casino.domain.wager_race import race_neighborhood
from casino.domain.invite import InviteStats
from casino.domain.investor import InvestorPosition
from casino.domain.enums import (
    BaccaratStatus,
    CoinSide,
    GameMode,
    GameStatus,
    GameType,
    JackpotStatus,
    RainStatus,
    TicketCategory,
    TicketStatus,
    WagerRaceStatus,
)
from casino.domain.records import (
    DiceRollRecord,
    DiceTurnEvent,
    GameRecord,
    BaccaratRecord,
    GuildConfigRecord,
    HouseStatsReport,
    JackpotRecord,
    PlayerProfileStats,
    RainRecord,
    TicketRecord,
    TimeframeStats,
    WagerRaceRecord,
    UserRecord,
    is_house_seat,
)
from casino.services.price_service import PriceQuote
from casino.utils.money import SolAmount

_FIAT_CENTS = Decimal("0.01")


class EmbedFactory:
    """All player-facing panels go through EmbedBuilder so style stays uniform."""

    def __init__(self, container: AppContainer) -> None:
        self._container = container
        self._ids = ComponentIdCodec()

    def builder(self, title: str, *, accent: int | None = None, description: str = "") -> EmbedBuilder:
        return EmbedBuilder().title(title).accent(accent).description(description)

    def error(self, message: str) -> CasinoPanel:
        return self.builder("Action failed", description=message).build()

    def success(self, title: str, message: str) -> CasinoPanel:
        return self.builder(title, description=message).build()

    def tip_received(
        self,
        sender_id: str,
        amount: SolAmount,
        *,
        fiat: Decimal,
        currency: str,
    ) -> CasinoPanel:
        math = self._container.math
        return self.builder(
            "Tip received",
            description=(
                f"{self._mention(sender_id)} sent you "
                f"**{math.format_fiat_symbol(fiat, currency)}** "
                f"(`{math.format_sol(amount)} SOL`)."
            ),
        ).build()

    def house_balance(self, reserves_lamports: int, quote: PriceQuote) -> CasinoPanel:
        math = self._container.math
        house = SolAmount.from_lamports(reserves_lamports)
        usd = math.sol_to_fiat(house, quote.sol_price("USD"))
        address = self._container.deposits.house_address()
        builder = (
            self.builder("House Balance")
            .field("", f"**{math.format_fiat_symbol(usd, 'USD')}** (`{math.format_sol(house)} SOL`)")
        )
        if address:
            builder.button("View on blockchain", url=f"https://solscan.io/account/{address}")
        return builder.build()

    def balance(self, user: UserRecord, quote: PriceQuote) -> CasinoPanel:
        math = self._container.math
        currency = user.display_currency
        sol = user.sol_balance
        fiat = math.sol_to_fiat(sol, quote.sol_price(currency))
        usd = math.sol_to_fiat(sol, quote.sol_price("USD"))
        stale = " (price cache)" if quote.stale else ""
        builder = (
            self.builder("Your balance")
            .field("SOL", f"`{math.format_sol(sol)} SOL`")
            .field(currency, f"`{math.format_fiat_symbol(fiat, currency)}`{stale}")
            .footer("Deposits credit after confirmation on your personal address.")
            .button("Deposit", style=discord.ButtonStyle.success, custom_id=self._ids.DEPOSIT)
            .button("Withdraw", style=discord.ButtonStyle.secondary, custom_id=self._ids.WITHDRAW)
        )
        if currency != "USD":
            builder.field("USD", f"`{math.format_fiat_symbol(usd, 'USD')}`")
        return builder.build()

    def admin_player_balance(
        self,
        user: UserRecord,
        quote: PriceQuote,
        *,
        member: str,
        registered: bool = True,
    ) -> CasinoPanel:
        math = self._container.math
        currency = user.display_currency
        sol = user.sol_balance
        fiat = math.sol_to_fiat(sol, quote.sol_price(currency))
        usd = math.sol_to_fiat(sol, quote.sol_price("USD"))
        stale = " (price cache)" if quote.stale else ""
        note = "" if registered else " This member has no casino account yet."
        builder = (
            self.builder("Player balance", description=f"{member}.{note}")
            .field("SOL", f"`{math.format_sol(sol)} SOL`")
            .field(currency, f"`{math.format_fiat_symbol(fiat, currency)}`{stale}")
        )
        if currency != "USD":
            builder.field("USD", f"`{math.format_fiat_symbol(usd, 'USD')}`")
        return builder.build()

    def deposits_unavailable(self) -> CasinoPanel:
        return self.builder(
            "Deposits unavailable",
            description=(
                "On-chain deposits need a deposit master secret and a super wallet. "
                "Coinflip still works with developer-credited balances. "
                "Generate them with `python -m casino.tools.generate_deposit_master` and "
                "`python -m casino.tools.generate_super_wallet`."
            ),
        ).build()

    def deposit(self, user: UserRecord) -> CasinoPanel:
        address = user.deposit_address or "not ready"
        return (
            self.builder(
                "Deposit",
                description=(
                    "Send **native SOL** to your personal deposit address. It stays the same for you. The full amount is credited — no deposit fee."
                ),
            )
            .field("Deposit Address", f"`{address}`")
            .build()
        )

    def open_game(self, game: GameRecord) -> CasinoPanel:
        if game.is_blackjack():
            return self.blackjack_table(game)
        if game.is_limbo():
            return self.limbo_table(game)
        if game.is_mines():
            return self.mines_table(game)
        if game.is_baccarat():
            return self.house_baccarat_table(game)
        if game.is_tower():
            return self.tower_table(game)
        if game.is_rocket():
            return self.rocket_table(game)
        if game.is_hilo():
            return self.hilo_table(game)
        if game.is_videopoker():
            return self.videopoker_table(game)
        if game.is_target():
            return self.target_table(game)
        mode_label = self._mode_label(game)
        started = "dice table" if game.is_dice() else "coinflip"
        builder = (
            self.builder(
                f"{game.game_type.value.capitalize()} · {mode_label}",
                description=f"{self._mention(game.creator_id)} started a new {started}.",
            )
            .persistent()
        )
        if game.is_dice_team():
            self._add_dice_teams(builder, game)
            builder.divider()
            builder.field("Wager", self._wager_usd(game))
        elif game.is_dice():
            builder.field("Players", self._players_with_sides(game))
            builder.divider()
            builder.field("Wager", self._wager_usd(game))
        else:
            self._add_coinflip_sides(builder, game)
            builder.divider()
            builder.field("Wager", self._wager_usd(game))
        self._add_listing_actions(builder, game)
        return builder.build()

    def blackjack_table(
        self,
        game: GameRecord,
        *,
        dealer_cards: list | None = None,
        show_result: bool | None = None,
        balance_text: str = "",
        actions: bool = True,
        history: bool = False,
    ) -> CasinoPanel:
        allowed = game.blackjack_legal_actions()
        playing = game.status is GameStatus.ACTIVE
        if show_result is None:
            show_result = game.status is GameStatus.COMPLETED
        title = "Blackjack"
        if history and show_result:
            title = self._vs_house_title(game, "Blackjack")
        builder = (
            self.builder(title, description=balance_text)
            .persistent()
            .footer("Blackjack pays 3:2 · Dealer hits on soft 17")
            .field("Dealer", self._blackjack_dealer_line(game, cards=dealer_cards))
            .divider()
            .field(self._mention(game.creator_id), self._blackjack_player_lines(game, show_outcome=show_result))
            .divider()
            .field("Wager", self._wager_usd(game))
            .divider()
        )
        if not actions:
            if show_result:
                builder.button(
                    "Verify",
                    style=discord.ButtonStyle.secondary,
                    custom_id=self._ids.verify_game(game.game_id),
                )
            return builder.build()
        if playing:
            builder = (
                builder.button(
                    "Hit",
                    style=discord.ButtonStyle.success,
                    custom_id=self._ids.blackjack_hit(game.game_id),
                    disabled=BlackjackAction.HIT not in allowed,
                )
                .button(
                    "Stand",
                    style=discord.ButtonStyle.danger,
                    custom_id=self._ids.blackjack_stand(game.game_id),
                    disabled=BlackjackAction.STAND not in allowed,
                )
                .button(
                    "Split",
                    style=discord.ButtonStyle.secondary,
                    custom_id=self._ids.blackjack_split(game.game_id),
                    disabled=BlackjackAction.SPLIT not in allowed,
                )
                .button(
                    "Double",
                    style=discord.ButtonStyle.primary,
                    custom_id=self._ids.blackjack_double(game.game_id),
                    disabled=BlackjackAction.DOUBLE not in allowed,
                )
            )
        elif show_result:
            builder.button(
                "Repeat",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.blackjack_new(game.game_id),
            ).button(
                "Change Bet",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.blackjack_bet(game.game_id),
            )
        return builder.build()

    async def blackjack_panel(
        self,
        game: GameRecord,
        *,
        dealer_cards: list | None = None,
        show_result: bool | None = None,
    ) -> CasinoPanel:
        conceal = show_result is False and game.status is GameStatus.COMPLETED
        return self.blackjack_table(
            game,
            dealer_cards=dealer_cards,
            show_result=show_result,
            balance_text=await self._blackjack_balance_line(game, conceal_payout=conceal),
        )

    def limbo_table(
        self,
        game: GameRecord,
        *,
        actions: bool = True,
        crash_value: Decimal | None = None,
        reveal: bool = True,
        balance_text: str = "",
        history: bool = False,
    ) -> CasinoPanel:
        shown = crash_value if crash_value is not None else game.limbo_result
        if shown is None:
            shown = LIMBO_START
        crash_text = format_limbo_multiplier(shown)
        target = format_limbo_multiplier(game.limbo_target) if game.limbo_target is not None else "—"
        lines = [f"**{crash_text}x**"]
        finished = reveal and game.status is GameStatus.COMPLETED
        if finished:
            change = self._player_balance_change(game, game.creator_id)
            if game.winner_ids == [game.creator_id]:
                outcome = f"{self._mention(game.creator_id)} hit **{target}x**."
            else:
                outcome = f"{self._mention(game.creator_id)} missed **{target}x**."
            lines.append(f"{outcome}  {change}")
        if balance_text:
            lines.append(balance_text)
        title = self._vs_house_title(game, "Limbo") if history and finished else "Limbo"
        builder = (
            self.builder(title, description="\n".join(lines))
            .persistent()
            .field("Wager", self._wager_usd(game))
            .divider()
        )
        if actions and finished:
            builder.button(
                "Repeat",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.limbo_new(game.game_id),
            ).button(
                "Change Bet",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.limbo_bet(game.game_id),
            )
        elif actions is False and finished:
            builder.button(
                "Verify",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.verify_game(game.game_id),
            )
        return builder.build()

    async def mines_panel(self, game: GameRecord) -> CasinoPanel:
        return self.mines_table(game, balance_text=await self._blackjack_balance_line(game))

    def mines_table(
        self,
        game: GameRecord,
        *,
        actions: bool = True,
        balance_text: str = "",
        history: bool = False,
    ) -> CasinoPanel:
        gems = len(game.mines_revealed)
        playing = game.status is GameStatus.ACTIVE
        finished = game.status is GameStatus.COMPLETED
        current = format_mines_multiplier(mines_multiplier(game.mines_count, gems))
        cashout = self._mines_cashout_text(game, gems) if gems else ""
        header = (
            f"{self._mention(game.creator_id)} · **{game.mines_count}** mines · "
            f"{self._multiplier_cashout_label(current, cashout)}"
        )
        lines = [header]
        if finished:
            change = self._player_balance_change(game, game.creator_id)
            if game.mines_hit is not None:
                lines.append(f"Hit a mine on tile **{game.mines_hit + 1}**.  {change}")
            else:
                lines.append(f"Cashed out **{gems}** gem{'s' if gems != 1 else ''} for **{cashout}**.  {change}")
        if balance_text:
            lines.append(balance_text)
        title = self._vs_house_title(game, "Mines") if history and finished else "Mines"
        builder = self.builder(title, description="\n".join(lines)).persistent()
        mine_set = set(game.mines_tiles)
        revealed = set(game.mines_revealed)
        for index in range(MINES_TILES):
            builder.button(
                **self._mines_tile_button(game, index, mine_set=mine_set, revealed=revealed, playing=playing)
            )
        builder.field("Wager", self._wager_usd(game)).divider()
        if actions and playing:
            builder.button(
                "Cash out",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.mines_cashout(game.game_id),
                disabled=not game.mines_revealed,
            )
        elif actions and finished:
            builder.button(
                "Repeat",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.mines_new(game.game_id),
            ).button(
                "Change Bet",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.mines_bet(game.game_id),
            )
        elif actions is False and finished:
            builder.button(
                "Verify",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.verify_game(game.game_id),
            )
        return builder.build()

    def _mines_tile_button(
        self,
        game: GameRecord,
        index: int,
        *,
        mine_set: set[int],
        revealed: set[int],
        playing: bool,
    ) -> dict[str, object]:
        opened = index in revealed
        is_mine = index in mine_set
        show_mines = game.status is GameStatus.COMPLETED
        if opened and is_mine:
            label, style = "💣", discord.ButtonStyle.danger
        elif opened:
            label, style = "💎", discord.ButtonStyle.success
        elif show_mines and is_mine:
            label, style = "💣", discord.ButtonStyle.danger
        else:
            label, style = "\u200b", discord.ButtonStyle.secondary
        return {
            "label": label,
            "style": style,
            "custom_id": self._ids.mines_tile(game.game_id, index),
            "disabled": (not playing) or opened,
        }

    def _tower_tile_button(
        self,
        game: GameRecord,
        floor: int,
        index: int,
        *,
        playing: bool,
    ) -> dict[str, object]:
        climbed = len(game.tower_picks)
        mine = game.tower_layout[floor] if floor < len(game.tower_layout) else None
        pick = game.tower_picks[floor] if floor < climbed else None
        current = playing and floor == climbed
        if pick is not None and pick == index and mine == index:
            label, style = "💣", discord.ButtonStyle.danger
        elif pick is not None and pick == index:
            label, style = "💎", discord.ButtonStyle.success
        else:
            label, style = "\u200b", discord.ButtonStyle.secondary
        return {
            "label": label,
            "style": style,
            "custom_id": self._ids.tower_tile(game.game_id, index, floor=floor),
            "disabled": not current,
        }

    async def house_baccarat_panel(
        self,
        game: GameRecord,
        *,
        player_cards: list | None = None,
        banker_cards: list | None = None,
        show_result: bool | None = None,
    ) -> CasinoPanel:
        conceal = show_result is False
        return self.house_baccarat_table(
            game,
            player_cards=player_cards,
            banker_cards=banker_cards,
            show_result=show_result,
            balance_text=await self._blackjack_balance_line(game, conceal_payout=conceal),
        )

    def house_baccarat_table(
        self,
        game: GameRecord,
        *,
        actions: bool = True,
        balance_text: str = "",
        history: bool = False,
        player_cards: list | None = None,
        banker_cards: list | None = None,
        show_result: bool | None = None,
    ) -> CasinoPanel:
        waiting = game.status is GameStatus.ACTIVE and game.baccarat_side is None
        finished = game.status is GameStatus.COMPLETED
        reveal = finished if show_result is None else show_result
        shown_player = list(player_cards) if player_cards is not None else list(game.baccarat_player_cards)
        shown_banker = list(banker_cards) if banker_cards is not None else list(game.baccarat_banker_cards)
        if waiting:
            shown_player = []
            shown_banker = []
        side = game.baccarat_side.label() if game.baccarat_side is not None else "—"
        player = " ".join(card.label for card in shown_player) or "—"
        banker = " ".join(card.label for card in shown_banker) or "—"
        player_total = baccarat_total(shown_player) if shown_player else 0
        banker_total = baccarat_total(shown_banker) if shown_banker else 0
        if waiting:
            lines = [
                f"{self._mention(game.creator_id)} · pick **Player**, **Banker**, or **Tie**.",
                "Player **1:1**. Banker **0.95:1**. Tie **8:1**. The wager is taken when you pick.",
            ]
        else:
            lines = [f"{self._mention(game.creator_id)} bet **{side}**."]
        if reveal and finished:
            change = self._player_balance_change(game, game.creator_id)
            if game.winner_ids == [game.creator_id]:
                outcome = "Win"
            elif not game.winner_ids:
                outcome = "Push"
            else:
                outcome = "Loss"
            lines.append(f"**{outcome}.**  {change}")
        if balance_text:
            lines.append(balance_text)
        title = self._vs_house_title(game, "Baccarat") if history and finished else "Baccarat"
        builder = (
            self.builder(title, description="\n".join(lines))
            .persistent()
            .field("Player", f"{player}  ·  **{player_total}**")
            .field("Banker", f"{banker}  ·  **{banker_total}**")
            .field("Wager", self._wager_usd(game))
            .divider()
        )
        if actions and waiting:
            builder.button(
                "Player",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.house_baccarat_player(game.game_id),
            ).button(
                "Banker",
                style=discord.ButtonStyle.primary,
                custom_id=self._ids.house_baccarat_banker(game.game_id),
            ).button(
                "Tie",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.house_baccarat_tie(game.game_id),
            )
        elif actions and reveal and finished:
            builder.button(
                "Repeat",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.house_baccarat_new(game.game_id),
            ).button(
                "Change Bet",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.house_baccarat_bet(game.game_id),
            )
        elif actions is False and finished:
            builder.button(
                "Verify",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.verify_game(game.game_id),
            )
        return builder.build()

    async def tower_panel(self, game: GameRecord) -> CasinoPanel:
        return self.tower_table(game, balance_text=await self._blackjack_balance_line(game))

    def tower_table(
        self,
        game: GameRecord,
        *,
        actions: bool = True,
        balance_text: str = "",
        history: bool = False,
    ) -> CasinoPanel:
        floors = len(game.tower_picks)
        playing = game.status is GameStatus.ACTIVE
        finished = game.status is GameStatus.COMPLETED
        cleared = int(game.tower_hit) if finished and game.tower_hit is not None else floors
        tiles = max(int(game.tower_tiles), 2)
        current = format_tower_multiplier(tower_multiplier(tiles, cleared))
        cashout = (
            self._cashout_fiat_text(game, tower_payout_lamports(game.bet_amount_lamports, tiles, cleared))
            if cleared
            else ""
        )
        difficulty = game.tower_difficulty.title() if game.tower_difficulty else "Tower"
        current_floor = min(floors + 1, TOWER_FLOORS) if playing else floors
        lines = [
            f"{self._mention(game.creator_id)} · **{difficulty}** · floor **{current_floor}/{TOWER_FLOORS}** · "
            f"{self._multiplier_cashout_label(current, cashout)}"
        ]
        if finished:
            change = self._player_balance_change(game, game.creator_id)
            if game.tower_hit is not None:
                lines.append(f"Hit a bomb on floor **{game.tower_hit + 1}**.  {change}")
            else:
                lines.append(f"Cashed out after **{floors}** floor{'s' if floors != 1 else ''}.  {change}")
        if balance_text:
            lines.append(balance_text)
        title = self._vs_house_title(game, "Tower") if history and finished else "Tower"
        builder = self.builder(title, description="\n".join(lines)).persistent()
        tiles = max(int(game.tower_tiles), 2)
        for floor in tower_visible_floors(floors):
            for index in range(tiles):
                builder.button(**self._tower_tile_button(game, floor, index, playing=playing))
            builder.row()
        builder.field("Wager", self._wager_usd(game)).divider()
        if actions and playing:
            builder.button(
                "Cash out",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.tower_cashout(game.game_id),
                disabled=not game.tower_picks,
            )
        elif actions and finished:
            builder.button(
                "Repeat",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.tower_new(game.game_id),
            ).button(
                "Change Bet",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.tower_bet(game.game_id),
            )
        elif actions is False and finished:
            builder.button(
                "Verify",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.verify_game(game.game_id),
            )
        return builder.build()

    async def rocket_panel(self, game: GameRecord) -> CasinoPanel:
        return self.rocket_table(game, balance_text=await self._blackjack_balance_line(game))

    def rocket_table(
        self,
        game: GameRecord,
        *,
        actions: bool = True,
        balance_text: str = "",
        history: bool = False,
    ) -> CasinoPanel:
        steps = int(game.rocket_steps)
        playing = game.status is GameStatus.ACTIVE
        finished = game.status is GameStatus.COMPLETED
        difficulty_key = game.rocket_difficulty or "easy"
        current = format_rocket_multiplier(rocket_multiplier(difficulty_key, steps))
        cashout = (
            self._cashout_fiat_text(
                game, rocket_payout_lamports(game.bet_amount_lamports, difficulty_key, steps)
            )
            if steps
            else ""
        )
        difficulty = game.rocket_difficulty.title() if game.rocket_difficulty else "Rocket"
        lines = [
            f"{self._mention(game.creator_id)} · **{difficulty}** · stage **{steps}/{ROCKET_STAGES}** · "
            f"{self._multiplier_cashout_label(current, cashout)}"
        ]
        if finished:
            change = self._player_balance_change(game, game.creator_id)
            if game.rocket_hit is not None:
                lines.append(f"The rocket exploded on stage **{game.rocket_hit + 1}**.  {change}")
            else:
                lines.append(
                    f"Cashed out after **{steps}** stage{'s' if steps != 1 else ''}.  {change}"
                )
        if balance_text:
            lines.append(balance_text)
        title = self._vs_house_title(game, "Rocket") if history and finished else "Rocket"
        builder = self.builder(title, description="\n".join(lines)).persistent()
        for stage in rocket_visible_stages(steps):
            builder.button(**self._rocket_stage_button(game, stage, playing=playing))
            builder.row()
        builder.field("Wager", self._wager_usd(game)).divider()
        if actions and playing:
            builder.button(
                "Cash out",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.rocket_cashout(game.game_id),
                disabled=steps <= 0,
            )
        elif actions and finished:
            builder.button(
                "Repeat",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.rocket_new(game.game_id),
            ).button(
                "Change Bet",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.rocket_bet(game.game_id),
            )
        elif actions is False and finished:
            builder.button(
                "Verify",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.verify_game(game.game_id),
            )
        return builder.build()

    def _rocket_stage_button(self, game: GameRecord, stage: int, *, playing: bool) -> dict[str, object]:
        steps = int(game.rocket_steps)
        multiplier = format_rocket_multiplier(
            rocket_multiplier(game.rocket_difficulty or "easy", stage + 1)
        )
        exploded = game.rocket_hit is not None and stage == game.rocket_hit
        last_safe = steps > 0 and stage == steps - 1 and not exploded
        if exploded:
            label = f"💥 {multiplier}x"
            style = discord.ButtonStyle.danger
        elif last_safe:
            label = f"🚀 {multiplier}x"
            style = discord.ButtonStyle.success
        elif stage < steps:
            label = f"{multiplier}x"
            style = discord.ButtonStyle.success
        else:
            label = f"{multiplier}x"
            style = discord.ButtonStyle.secondary
        return {
            "label": label,
            "style": style,
            "custom_id": self._ids.rocket_stage(game.game_id, stage),
            "disabled": not (playing and stage == steps),
        }

    async def hilo_panel(self, game: GameRecord) -> CasinoPanel:
        return self.hilo_table(game, balance_text=await self._blackjack_balance_line(game))

    def hilo_table(
        self,
        game: GameRecord,
        *,
        actions: bool = True,
        balance_text: str = "",
        history: bool = False,
    ) -> CasinoPanel:
        playing = game.status is GameStatus.ACTIVE
        finished = game.status is GameStatus.COMPLETED
        ranks = [int(rank) for rank in game.hilo_ranks]
        suits = [int(suit) for suit in game.hilo_suits]
        guesses = [str(guess) for guess in game.hilo_guesses]
        current_rank = ranks[-1] if ranks else 7
        current_suit = suits[-1] if suits else 0
        current = hilo_card_label(current_rank, current_suit)
        settled_guesses = guesses[: int(game.hilo_hit)] if finished and game.hilo_hit is not None else guesses
        multiplier = format_hilo_multiplier(
            hilo_settled_multiplier(ranks, guesses, game.hilo_hit if finished else None)
        )
        cashout = (
            self._cashout_fiat_text(
                game, hilo_payout_lamports(game.bet_amount_lamports, ranks, settled_guesses)
            )
            if settled_guesses
            else ""
        )
        steps = len(guesses)
        path: list[str] = []
        for index, rank in enumerate(ranks):
            suit = suits[index] if index < len(suits) else 0
            label = hilo_card_label(rank, suit)
            if index < len(guesses):
                mark = "↑" if guesses[index] == "high" else "↓"
                path.append(f"{label}{mark}")
            else:
                path.append(f"**{label}**")
        lines = [
            f"{self._mention(game.creator_id)} · **{current}** · {self._multiplier_cashout_label(multiplier, cashout)} · {steps} guess{'es' if steps != 1 else ''}"
        ]
        if path:
            lines.append(" ".join(path))
        if finished:
            change = self._player_balance_change(game, game.creator_id)
            if game.hilo_hit is not None:
                lines.append(f"Wrong guess.  {change}")
            else:
                lines.append(f"Cashed out.  {change}")
        if balance_text:
            lines.append(balance_text)
        title = self._vs_house_title(game, "Hi-lo") if history and finished else "Hi-lo"
        builder = self.builder(title, description="\n".join(lines)).persistent()
        builder.field("Wager", self._wager_usd(game)).divider()
        if actions and playing:
            high_ok = hilo_chance(current_rank, "high") > 0
            low_ok = hilo_chance(current_rank, "low") > 0
            high_label = "↑"
            low_label = "↓"
            if high_ok:
                high_multi = format_hilo_multiplier(hilo_next_multiplier(ranks, guesses, "high"))
                high_label = (
                    f"↑ or tie {high_multi}x" if hilo_includes_tie(current_rank, "high") else f"↑ {high_multi}x"
                )
            if low_ok:
                low_multi = format_hilo_multiplier(hilo_next_multiplier(ranks, guesses, "low"))
                low_label = (
                    f"↓ or tie {low_multi}x" if hilo_includes_tie(current_rank, "low") else f"↓ {low_multi}x"
                )
            builder.button(
                high_label,
                style=discord.ButtonStyle.success,
                custom_id=self._ids.hilo_high(game.game_id),
                disabled=not high_ok,
            ).button(
                low_label,
                style=discord.ButtonStyle.danger,
                custom_id=self._ids.hilo_low(game.game_id),
                disabled=not low_ok,
            ).button(
                "Cash out",
                style=discord.ButtonStyle.primary,
                custom_id=self._ids.hilo_cashout(game.game_id),
                disabled=steps <= 0,
            )
        elif actions and finished:
            builder.button(
                "Repeat",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.hilo_new(game.game_id),
            ).button(
                "Change Bet",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.hilo_bet(game.game_id),
            )
        elif actions is False and finished:
            builder.button(
                "Verify",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.verify_game(game.game_id),
            )
        return builder.build()

    async def videopoker_panel(self, game: GameRecord) -> CasinoPanel:
        return self.videopoker_table(game, balance_text=await self._blackjack_balance_line(game))

    def videopoker_table(
        self,
        game: GameRecord,
        *,
        actions: bool = True,
        balance_text: str = "",
        history: bool = False,
    ) -> CasinoPanel:
        playing = game.status is GameStatus.ACTIVE
        finished = game.status is GameStatus.COMPLETED
        cards = list(game.poker_cards)
        held = list(game.poker_held) if len(game.poker_held) == 5 else [False] * 5
        labels = [videopoker_card_label(card) for card in cards]
        shown = []
        for index, label in enumerate(labels):
            if playing and held[index]:
                shown.append(f"**{label}**")
            else:
                shown.append(label)
        hand = videopoker_hand_label(game.poker_hand) if finished else "Jacks or Better"
        multiplier = videopoker_multiplier(game.poker_hand) if finished else 0
        lines = [
            f"{self._mention(game.creator_id)} · **{hand}**"
            + (f" · **{multiplier}x**" if finished else "")
        ]
        if shown:
            lines.append("  ".join(shown))
        if playing:
            lines.append("Hold cards, then **Draw**.")
        if finished:
            change = self._player_balance_change(game, game.creator_id)
            if multiplier > 0:
                lines.append(f"{hand}.  {change}")
            else:
                lines.append(f"No win.  {change}")
        if balance_text:
            lines.append(balance_text)
        title = self._vs_house_title(game, "Video poker") if history and finished else "Video poker"
        builder = self.builder(title, description="\n".join(lines)).persistent()
        builder.field("Wager", self._wager_usd(game)).divider()
        if actions and playing:
            for index, label in enumerate(labels):
                builder.button(
                    f"{'Held' if held[index] else 'Hold'} {label}",
                    style=discord.ButtonStyle.success if held[index] else discord.ButtonStyle.secondary,
                    custom_id=self._ids.videopoker_hold(game.game_id, index),
                )
            builder.row()
            builder.button(
                "Draw",
                style=discord.ButtonStyle.primary,
                custom_id=self._ids.videopoker_draw(game.game_id),
            ).button(
                "Paytable",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.videopoker_paytable(game.game_id),
            )
        elif actions and finished:
            builder.button(
                "Repeat",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.videopoker_new(game.game_id),
            ).button(
                "Change Bet",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.videopoker_bet(game.game_id),
            ).button(
                "Paytable",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.videopoker_paytable(game.game_id),
            )
        elif actions is False and finished:
            builder.button(
                "Verify",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.verify_game(game.game_id),
            ).button(
                "Paytable",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.videopoker_paytable(game.game_id),
            )
        return builder.build()

    def videopoker_paytable(self) -> CasinoPanel:
        return (
            self.builder(
                "Video poker paytable",
                description=(
                    "Jacks or Better, 8/5. Multipliers include your stake. "
                    "Jacks or better returns the bet."
                ),
            )
            .field("Pays", "\n".join(videopoker_paytable_lines()))
            .build()
        )

    def jackpot_table(self, jackpot: JackpotRecord, *, history: bool = False) -> CasinoPanel:
        from casino.domain.jackpot import max_join_lamports, win_chance

        pot = jackpot.pot_lamports()
        showing = jackpot.status is JackpotStatus.SHOWING or history
        if showing and jackpot.winner_id:
            description = (
                f"{self._mention(jackpot.winner_id)} won the jackpot and took "
                f"**{self._lamports_usd(jackpot.winner_payout_lamports)}**."
            )
        elif showing:
            description = "Not enough players. Bets were returned."
        elif jackpot.opener_id:
            description = (
                "Join with any amount up to **10×** the first player's bet. "
                "Chance is **your bet / the pot**. Winner takes the pot after 60 seconds."
            )
        else:
            description = (
                "Be the first to join with any amount of your balance. "
                "Later joins can be any amount up to **10×** that first bet. "
                "The draw is 60 seconds after the first join. Chance is **your bet / the pot**."
            )
        builder = self.builder("Jackpot" if not history else "Jackpot result", description=description).persistent()
        builder.field("Pot", self._lamports_usd(pot) if pot else "—")
        if jackpot.status is JackpotStatus.OPEN and jackpot.expires_at is not None:
            builder.field(
                "Draws",
                f"{discord.utils.format_dt(jackpot.expires_at, style='F')} "
                f"({discord.utils.format_dt(jackpot.expires_at, style='R')})",
            )
        opener = jackpot.opener_lamports()
        if jackpot.status is JackpotStatus.OPEN and opener is not None:
            builder.field("Max join", self._lamports_usd(max_join_lamports(opener)))
        players = jackpot.player_ids()
        if players:
            lines: list[str] = []
            extra = 0
            for player_id in players:
                if len(lines) >= 15:
                    extra += 1
                    continue
                bet = int(jackpot.entries_lamports[player_id])
                chance = win_chance(bet, pot) * 100
                marker = " ←" if showing and player_id == jackpot.winner_id else ""
                lines.append(
                    f"{self._mention(player_id)} · {self._lamports_usd(bet)} · {chance:.2f}%{marker}"
                )
            if extra:
                lines.append(f"+{extra} more")
            builder.field("Players", "\n".join(lines))
        else:
            builder.field("Players", "Waiting for the first join.")
        if jackpot.status is JackpotStatus.OPEN and not history:
            builder.button(
                "Join",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.jackpot_join(jackpot.jackpot_id),
            )
        if showing:
            builder.field("Server seed", f"`{jackpot.server_seed or '—'}`")
            builder.field("Client seed", f"`{jackpot.client_seed}`")
            builder.field("Nonce", str(jackpot.nonce))
            if jackpot.ticket is not None:
                builder.field("Ticket", str(jackpot.ticket))
        else:
            builder.field("Server seed hash", f"`{jackpot.server_seed_hash}`")
        return builder.build()

    def baccarat_table(self, table: BaccaratRecord, *, history: bool = False) -> CasinoPanel:
        showing = table.status is BaccaratStatus.SHOWING or history
        if showing and table.outcome is not None:
            description = (
                f"**{table.outcome.label()}** wins. "
                "Player pays **1:1**. Banker pays **0.95:1**. Tie pays **8:1**. "
                "Player and banker bets push on a tie."
            )
        else:
            description = (
                "Bet **Player**, **Banker**, or **Tie** on this table. "
                "First bet starts a **30 second** deal. Anyone can join that round. "
                "Player **1:1**, Banker **0.95:1**, Tie **8:1**. No extra 3% game fee."
            )
        builder = self.builder("Baccarat" if not history else "Baccarat result", description=description).persistent()
        if showing and table.player_cards:
            builder.field(
                "Player",
                f"{' '.join(card.label for card in table.player_cards)}  ·  **{baccarat_total(table.player_cards)}**",
            )
            builder.field(
                "Banker",
                f"{' '.join(card.label for card in table.banker_cards)}  ·  **{baccarat_total(table.banker_cards)}**",
            )
        elif table.status is BaccaratStatus.OPEN and table.expires_at is not None:
            builder.field(
                "Deals",
                f"{discord.utils.format_dt(table.expires_at, style='F')} "
                f"({discord.utils.format_dt(table.expires_at, style='R')})",
            )
        players = table.player_ids()
        if players:
            lines: list[str] = []
            extra = 0
            for player_id in players:
                if len(lines) >= 15:
                    extra += 1
                    continue
                side = table.side_of(player_id)
                bet = int(table.bets_lamports[player_id])
                payout = int(table.payouts_lamports.get(player_id, 0)) if showing else 0
                marker = ""
                if showing:
                    if payout > bet:
                        marker = " · win"
                    elif payout == bet and bet:
                        marker = " · push"
                    else:
                        marker = " · lose"
                lines.append(
                    f"{self._mention(player_id)} · {side.label() if side else '—'} · "
                    f"{self._lamports_usd(bet)}{marker}"
                )
            if extra:
                lines.append(f"+{extra} more")
            builder.field("Bets", "\n".join(lines))
        else:
            builder.field("Bets", "Waiting for the first bet.")
        if table.status is BaccaratStatus.OPEN and not history:
            builder.button(
                "Player 1:1",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.baccarat_player(table.baccarat_id),
            )
            builder.button(
                "Banker 0.95:1",
                style=discord.ButtonStyle.primary,
                custom_id=self._ids.baccarat_banker(table.baccarat_id),
            )
            builder.button(
                "Tie 8:1",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.baccarat_tie(table.baccarat_id),
            )
        if showing:
            builder.field("Server seed", f"`{table.server_seed or '—'}`")
            builder.field("Client seed", f"`{table.client_seed}`")
            builder.field("Nonce", str(table.nonce))
        else:
            builder.field("Server seed hash", f"`{table.server_seed_hash}`")
        return builder.build()

    def baccarat_fairness_lock(self, table: BaccaratRecord) -> CasinoPanel:
        return (
            self.builder(
                "Fairness lock",
                description=(
                    "These values were locked for this baccarat round. "
                    "The server seed stays hidden until the deal. "
                    "Change your client seed in `/settings` before the next round."
                ),
            )
            .field("Server seed hash", f"`{table.server_seed_hash}`")
            .field("Client seed", f"`{table.client_seed}`")
            .field("Nonce", str(table.nonce))
            .build()
        )

    async def limbo_panel(
        self,
        game: GameRecord,
        *,
        crash_value: Decimal | None = None,
        reveal: bool = True,
    ) -> CasinoPanel:
        return self.limbo_table(
            game,
            crash_value=crash_value,
            reveal=reveal,
            balance_text=await self._blackjack_balance_line(game),
        )

    def target_table(
        self,
        game: GameRecord,
        *,
        draw_number: int | None = None,
        reveal: bool = True,
    ) -> CasinoPanel:
        pending = game.status is GameStatus.PENDING
        counting = game.status is GameStatus.COMPLETED and not reveal
        description = ""
        if game.status is GameStatus.COMPLETED:
            shown = draw_number if draw_number is not None else game.target_number
            description = f"**{shown if shown is not None else '—'}**"
            if not counting:
                description = f"{description}\n{self._target_result_line(game)}"
        builder = (
            self.builder(f"Target · {game.matchup_label()}", description=description)
            .persistent()
            .field("Players", self._target_player_lines(game, reveal=reveal))
            .divider()
            .field("Wager", self._wager_usd(game))
        )
        if pending:
            builder.button(
                "Join",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.join(game.game_id),
                disabled=game.is_full(),
            )
            builder.button(
                "Lock number",
                style=discord.ButtonStyle.primary,
                custom_id=self._ids.target_lock(game.game_id),
            )
            if self._can_show_call_bot(game):
                builder.button(
                    "Call house",
                    style=discord.ButtonStyle.secondary,
                    custom_id=self._ids.call_bot(game.game_id),
                )
            builder.button(
                "Leave",
                style=discord.ButtonStyle.danger,
                custom_id=self._ids.leave(game.game_id),
            )
            builder.button(
                "Cancel",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.cancel(game.game_id),
            )
        else:
            builder.button(
                "Verify",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.verify_game(game.game_id),
            )
        return builder.build()

    def table_overview(
        self,
        game: GameRecord,
        *,
        include_join: bool = False,
        conceal_result: bool = False,
    ) -> CasinoPanel:
        mode_label = self._mode_label(game)
        if conceal_result and not game.is_dice():
            description = "The coin is flipping..."
            if (game.first_to or 1) > 1:
                description = f"First to **{game.first_to}**. {description}"
            builder = (
                self.builder(
                    f"{game.game_type.value.title()} · {mode_label}",
                    description=description,
                )
                .persistent()
            )
            self._add_coinflip_sides(builder, game, conceal_score=True)
            builder.divider()
            builder.field("Wager", self._wager_usd(game))
            self._add_provably_fair_button(builder, game)
            return builder.build()
        if game.is_dice() and game.status is GameStatus.ACTIVE:
            turn = game.current_turn_id()
            description = f"First to **{game.first_to or 1}**. Use `/roll` on your turn."
            if game.is_dice_team():
                description = (
                    f"First to **{game.first_to or 1}**. Highest roll scores a point for that team. "
                    "Use `/roll` on your turn."
                )
            if game.is_dice_roll_off():
                names = ", ".join(self._mention(player_id) for player_id in game.rolling_player_ids())
                description = (
                    f"First to **{game.first_to or 1}**. Tied players roll again for the point: {names}."
                )
            if turn:
                description = f"{description}\nCurrent turn: {self._mention(turn)}"
        elif game.is_dice() and game.status is GameStatus.COMPLETED:
            description = f"{self._winner_line(game)}\nFirst to **{game.first_to or 1}**."
        elif game.is_dice_team():
            description = (
                f"First to **{game.first_to or 1}**. Highest roll scores a point for Team 1 or Team 2. "
                "The game starts when all players are *Ready*, then use `/roll` on your turn."
            )
        elif game.is_dice():
            description = (
                f"First to **{game.first_to or 1}**. The game starts when all players are *Ready*, "
                "then use `/roll` on your turn."
            )
        elif game.status is GameStatus.COMPLETED:
            description = f"{self._winner_line(game)}\nFirst to **{game.first_to or 1}**."
        else:
            description = "The game will begin when all players are *Ready*."
            if (game.first_to or 1) > 1:
                description = f"First to **{game.first_to}**. {description}"
            if include_join:
                description = (
                    "Join here if you have enough balance. "
                    "The game begins when all seated players press *Ready*."
                )
                if (game.first_to or 1) > 1:
                    description = f"First to **{game.first_to}**. {description}"
        builder = (
            self.builder(
                f"{game.game_type.value.title()} · {mode_label}",
                description=description,
            )
            .persistent()
        )
        if game.is_dice_team():
            self._add_dice_teams(builder, game, ready_status=game.status is GameStatus.PENDING)
            builder.divider()
            builder.field("Wager", self._wager_usd(game))
        elif game.is_dice():
            builder.field("Players", self._players_with_sides(game, ready_status=game.status is GameStatus.PENDING))
            builder.divider()
            builder.field("Wager", self._wager_usd(game))
        else:
            self._add_coinflip_sides(
                builder,
                game,
                ready_status=game.status is GameStatus.PENDING,
                result=game.status is GameStatus.COMPLETED,
            )
            builder.divider()
            builder.field("Wager", self._wager_usd(game))
        if include_join:
            self._add_listing_actions(builder, game)
        self._add_table_actions(builder, game)
        self._add_provably_fair_button(builder, game)
        return builder.build()

    def flip_countdown(self, game: GameRecord, seconds: int, *, flip_index: int = 0) -> CasinoPanel:
        # Keep this as Components V2 (no inline fields). Inline app games edit this
        # same message, and a V2 message cannot be turned into a classic embed.
        target = game.first_to or 1
        if target > 1:
            description = (
                f"Flip **{flip_index + 1}**\n"
                f"{self._coinflip_score_line(game, through=flip_index)}\n"
                f"Flipping in **{seconds}**..."
            )
        else:
            description = f"Flipping in **{seconds}**..."
        return (
            self.builder("Coinflip", description=description)
            .build()
        )

    def flip_reveal(self, game: GameRecord, flip_index: int) -> CasinoPanel:
        flips = game.flip_series()
        side = flips[flip_index] if flip_index < len(flips) else game.coin_result
        landed = (side.value if side else "—").title()
        target = game.first_to or 1
        if target > 1:
            title = f"Flip {flip_index + 1}"
            description = (
                f"The coin landed on **{landed}**.\n"
                f"{self._coinflip_score_line(game, through=flip_index + 1)}\n"
            )
        else:
            title = "Coinflip"
            description = f"The coin landed on **{landed}**."
        return self.builder(title, description=description).build()

    def resolved_game(self, game: GameRecord, *, rerun: bool = False) -> CasinoPanel:
        if game.is_blackjack():
            return self.blackjack_table(game, actions=False, history=True)
        if game.is_limbo():
            return self.limbo_table(game, actions=False, history=True)
        if game.is_mines():
            return self.mines_table(game, actions=False, history=True)
        if game.is_baccarat():
            return self.house_baccarat_table(game, actions=False, history=True)
        if game.is_tower():
            return self.tower_table(game, actions=False, history=True)
        if game.is_rocket():
            return self.rocket_table(game, actions=False, history=True)
        if game.is_hilo():
            return self.hilo_table(game, actions=False, history=True)
        if game.is_videopoker():
            return self.videopoker_table(game, actions=False, history=True)
        if game.is_target():
            return self.target_table(game)
        title = self._game_title(game)
        if game.is_dice():
            description = f"{self._winner_line(game)}\nFirst to **{game.first_to or 1}**."
            if game.is_dice_team():
                builder = self.builder(title, description=description)
                self._add_dice_teams(builder, game, result=True, pad_open=False)
                builder.divider()
                builder.field("Wager", self._wager_usd(game))
                builder.button(
                    "Verify",
                    style=discord.ButtonStyle.secondary,
                    custom_id=self._ids.verify_game(game.game_id),
                )
            else:
                builder = (
                    self.builder(title, description=description)
                    .field("Players", self._players_with_sides(game, result=True))
                    .divider()
                    .field("Wager", self._wager_usd(game))
                    .button("Verify", style=discord.ButtonStyle.secondary, custom_id=self._ids.verify_game(game.game_id))
                )
        else:
            description = f"{self._winner_line(game)}\nFirst to **{game.first_to or 1}**."
            builder = self.builder(title, description=description)
            self._add_coinflip_sides(builder, game, result=True, pad_open=False)
            builder.divider()
            builder.field("Wager", self._wager_usd(game))
            builder.button("Verify", style=discord.ButtonStyle.secondary, custom_id=self._ids.verify_game(game.game_id))
        if rerun:
            builder.button("Rerun", style=discord.ButtonStyle.primary, custom_id=self._ids.rerun(game.game_id))
        return builder.persistent().build()

    def dice_roll(
        self,
        game: GameRecord,
        roll: DiceRollRecord,
        *,
        event: DiceTurnEvent | None = None,
    ) -> CasinoPanel:
        extra = ""
        if event is not None and event.round_winner_id:
            if game.is_dice_team():
                side = game.side_of(event.round_winner_id)
                team = game.team_label(side) if side is not None else "A team"
                extra = f"\n**{team}** wins the round."
            else:
                extra = f"\n{self._mention(event.round_winner_id)} wins the round."
        elif event is not None and event.roll_off_ids:
            names = ", ".join(self._mention(player_id) for player_id in event.roll_off_ids)
            extra = f"\nTied high — only {names} roll again for the point."
        elif event is not None and event.round_tied:
            extra = "\nRound tied — nobody gets a point."
        return (
            self.builder(
                f"Round {roll.round_index}",
                description=(
                    f"{self._mention(roll.player_id)} rolled **{roll.die_a}** and **{roll.die_b}** "
                    f"— total **{roll.total}**.{extra}"
                ),
            )
            .field("Score", self._dice_scoreboard(game, roll.scores))
            .build()
        )

    def rematch_invite(self, game: GameRecord, source: GameRecord) -> CasinoPanel:
        return (
            self.builder(
                "Rematch",
                description=(
                    f"{self._mention(game.creator_id)} wants to run it back with the same rules. "
                    "Other players from the last match can **Accept** or **Decline**."
                ),
            )
            .field("Wager", self._wager_usd(game))
            .field("Players", self._rematch_players(game, source))
            .button("Accept", style=discord.ButtonStyle.success, custom_id=self._ids.accept_rematch(game.game_id))
            .button("Decline", style=discord.ButtonStyle.danger, custom_id=self._ids.decline_rematch(game.game_id))
            .persistent()
            .build()
        )

    def cancelled_game(self, game: GameRecord) -> CasinoPanel:
        status = "expired" if game.status is GameStatus.EXPIRED else "cancelled"
        players = ", ".join(self._mention(player_id) for player_id in game.human_player_ids()) or self._mention(
            game.creator_id
        )
        return self.builder(
            f"{game.game_type.value.title()} {status}",
            description=f"Wagers were refunded to {players}.",
        ).build()

    def provably_fair_hub(self, latest: GameRecord | None = None) -> CasinoPanel:
        builder = self.builder(
            "Provably Fair",
            description=(
                "Blackjack, limbo, mines, baccarat, tower, rocket, and hi-lo lock `SHA256(server_seed)` on your account **before** "
                "the next bet. Your client seed is yours — randomize it in `/settings` any time "
                "before you play. After the round, Verify reveals the server seed so SHA-256 must "
                "match the hash you already had.\n\n"
                "PvP tables commit a fresh server seed when the table is created. "
                "The server seed stays hidden until the game completes.\n\n"
                "Press **Verify** on a result, then paste the values into the verifier.\n"
                "• **Coinflip** — paste the nonce as-is. The site's 0–100 number is the result "
                "(0–50 Heads, 50–100 Tails).\n"
                "• **Dice** — paste nonce as `gameNonce:rollIndex` (first roll is `N:0`). "
                "Ignore the site's 0–100 number; the HMAC hash becomes the two dice.\n"
                "• **Blackjack** — paste nonce as `gameNonce:cardIndex` (first card is `N:0`). "
                "The first 8 hex characters of the HMAC pick a card 0–51.\n"
                "• **Limbo** — HMAC of `clientSeed:nonce:limbo`. First 13 hex characters become the crash.\n"
                "• **Mines** — HMAC of `clientSeed:nonce:mines:drawIndex` plants each mine on the 5×5 board.\n"
                "• **Baccarat** — HMAC of `clientSeed:nonce:shoe:drawIndex` deals Player then Banker cards.\n"
                "• **Tower** — HMAC of `clientSeed:nonce:tower:floorIndex` plants the bomb on each floor.\n"
                "• **Rocket** — HMAC of `clientSeed:nonce:rocket:drawIndex` places the fail stage.\n"
                "• **Hi-lo** — HMAC of `clientSeed:nonce:hilo:cardIndex` picks rank and suit.\n"
                "• **Video poker** — HMAC of `clientSeed:nonce:videopoker:drawIndex` deals the 52-card shoe.\n"
                "• **Target** — paste nonce as `gameNonce:target:0` for the draw (1–999). "
                "House picks use `gameNonce:target:1`."
            ),
        )
        return builder.persistent().build()

    def provably_fair(self, game: GameRecord) -> CasinoPanel:
        revealed = game.status is GameStatus.COMPLETED and bool(game.server_seed)
        if game.is_dice():
            return self._dice_fair(game, revealed)
        if game.is_blackjack():
            return self._blackjack_fair(game, revealed)
        if game.is_limbo():
            return self._limbo_fair(game, revealed)
        if game.is_mines():
            return self._mines_fair(game, revealed)
        if game.is_baccarat():
            return self._house_baccarat_fair(game, revealed)
        if game.is_tower():
            return self._tower_fair(game, revealed)
        if game.is_rocket():
            return self._rocket_fair(game, revealed)
        if game.is_hilo():
            return self._hilo_fair(game, revealed)
        if game.is_videopoker():
            return self._videopoker_fair(game, revealed)
        if game.is_target():
            return self._target_fair(game, revealed)
        return self._coinflip_fair(game, revealed)

    def fairness_lock(self, game: GameRecord) -> CasinoPanel:
        if game.is_vs_house():
            description = (
                "These values were locked when this round started. "
                "The server seed stays hidden until the round ends. "
                "Change your client seed in `/settings` before the next bet."
            )
        else:
            description = (
                "The house committed the **server seed hash** before this table filled. "
                "The **client seed** is each seated player's `/settings` seed joined in seat order with `:`. "
                "It updates when someone joins. The server seed is revealed after the match."
            )
        return (
            self.builder("Fairness lock", description=description)
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .field("Client seed", self._client_seed_display(game))
            .field("Nonce", str(game.nonce))
            .build()
        )

    def _client_seed_display(self, game: GameRecord) -> str:
        combined = f"`{game.client_seed}`"
        extras = [
            f"<@{player_id}> `{seed}`"
            for player_id, seed in game.client_seeds.items()
            if seed and not is_house_seat(player_id)
        ]
        if len(extras) > 1:
            return f"{combined}\n" + "\n".join(extras)
        return combined

    def joined_table(self, game: GameRecord) -> CasinoPanel:
        title = self._game_title(game)
        mode = self._mode_label(game)
        if game.private_channel_id:
            description = (
                f"You joined **{title}** ({mode}).\n"
                f"Open the table: <#{game.private_channel_id}>"
            )
        elif game.is_target():
            description = (
                f"You joined **{title}** ({mode}).\n"
                "Press **Lock number** on the listing and pick 1–999."
            )
        else:
            description = (
                f"You joined **{title}** ({mode}).\n"
                "Press **Ready** on the table embed when you're set."
            )
        return self.builder("Joined table", description=description).build()

    def profile(
        self,
        member: discord.abc.User,
        user: UserRecord,
        stats: PlayerProfileStats,
    ) -> CasinoPanel:
        math = self._container.math
        sign = "+" if stats.profit_usd >= 0 else "-"
        return (
            self.builder(member.display_name)
            .thumbnail(member.display_avatar.url)
            .field("Games", str(stats.games_played))
            .divider()
            .field("Wins", str(stats.games_won))
            .divider()
            .field(
                "Wagered",
                f"{math.format_fiat_symbol(stats.wagered_usd, 'USD')}",
            )
            .divider()
            .field(
                "Profit",
                (
                    f"{sign}{math.format_fiat_symbol(abs(stats.profit_usd), 'USD')} "
                ),
            )
            .divider()
            .button("History", style=discord.ButtonStyle.primary, custom_id=self._ids.history(user.discord_id, 0))
            .build()
        )

    def wager_rank(
        self,
        member: discord.abc.User,
        *,
        wagered_usd: Decimal,
        ranks: list,
        guild: discord.Guild | None = None,
    ) -> CasinoPanel:
        from casino.domain.wager_ranks import (
            next_wager_rank,
            sorted_wager_ranks,
            wager_rank_for,
            wager_rank_reward_rate,
            wager_rank_reward_usd,
        )

        math = self._container.math
        ordered = list(sorted_wager_ranks(ranks))
        current = wager_rank_for(ordered, wagered_usd)
        upcoming = next_wager_rank(ordered, wagered_usd)
        current_text = self._wager_rank_name(current.role_id, guild) if current is not None else "Unranked"
        wagered = math.format_fiat_symbol(wagered_usd, "USD")
        if upcoming is None:
            progress = "Highest rank reached." if ordered else "No ranks are configured yet."
        else:
            remaining = upcoming.wager_usd - wagered_usd
            progress = (
                f"{math.format_fiat_symbol(remaining, 'USD')} more to "
                f"{self._wager_rank_name(upcoming.role_id, guild)}."
            )
        lines = []
        for rank in ordered:
            reached = wagered_usd >= rank.wager_usd
            mark = "Reached" if reached else "Locked"
            rate = (wager_rank_reward_rate(rank.wager_usd) * Decimal("100")).quantize(Decimal("0.01"))
            lines.append(
                f"{self._wager_rank_name(rank.role_id, guild)} · "
                f"`{math.format_fiat_symbol(rank.wager_usd, 'USD')}` · "
                f"reward `{math.format_fiat_symbol(wager_rank_reward_usd(rank), 'USD')}` "
                f"({rate}%) · {mark}"
            )
        ladder = "\n".join(lines) if lines else "No ranks are configured yet."
        panel = (
            self.builder(f"Rank · {member.display_name}")
            .thumbnail(member.display_avatar.url)
            .field("Current rank", current_text)
            .divider()
            .field("Wagered", wagered)
            .divider()
            .field("Next rank", progress)
            .divider()
            .field("Ranks", ladder)
            .build()
        )
        panel.allowed_mentions = discord.AllowedMentions(users=False, roles=False, everyone=False)
        return panel

    def _wager_rank_name(self, role_id: str, guild: discord.Guild | None) -> str:
        role = guild.get_role(int(role_id)) if guild is not None else None
        if role is not None:
            return role.mention
        return self._role(role_id)

    def affiliate(
        self,
        member: discord.abc.User,
        stats: AffiliateStats,
        *,
        just_bound: bool = False,
    ) -> CasinoPanel:
        math = self._container.math
        if stats.referred_by:
            referrer = f"<@{stats.referred_by}> (locked)"
        else:
            referrer = "Not set. Use `/affiliate @user` to lock one in. This cannot be changed."
        description = (
            "You earn 5–10% of expected house profit on referred house-game bets, "
            "and 5–10% of the PvP fee when a referred player wins. "
            "Blackjack and video poker pay the rules edge plus the EV lost on that hand's mistakes."
        )
        if just_bound:
            description = f"Referrer locked to <@{stats.referred_by}>.\n\n{description}"
        builder = (
            self.builder("Affiliate", description=description)
            .thumbnail(member.display_avatar.url)
            .field("Your referrer", referrer)
            .divider()
        )
        if stats.referred_by:
            own_rate = format_affiliate_rate(stats.own_rate_bps)
            own_wagered = math.format_fiat_symbol(stats.own_referred_wagered_usd, "USD")
            own_line = f"{own_rate} commission · {own_wagered} wagered since bind"
            nxt = next_affiliate_tier(stats.own_referred_wagered_usd)
            if nxt is not None:
                threshold, bps = nxt
                own_line += (
                    f"\nNext: {format_affiliate_rate(bps)} at "
                    f"{math.format_fiat_symbol(threshold, 'USD')}"
                )
            builder.field("Your commission", own_line).divider()
        tiers = " · ".join(
            f"{format_affiliate_rate(bps)} at {math.format_fiat_symbol(threshold, 'USD')}"
            if threshold > 0
            else f"{format_affiliate_rate(bps)} start"
            for threshold, bps in AFFILIATE_TIERS
        )
        earned = (
            f"{math.format_fiat_symbol(stats.earned_usd, 'USD')} "
            f"({math.format_sol(SolAmount.from_lamports(stats.earned_lamports))} SOL)"
        )
        builder.field("Tiers", tiers).divider()
        builder.field("Referrals", str(stats.referral_count)).divider()
        builder.field("Earned", earned).divider()
        if stats.referrals:
            lines = [
                (
                    f"<@{referral.discord_id}> · "
                    f"{math.format_fiat_symbol(referral.referred_wagered_usd, 'USD')} · "
                    f"{format_affiliate_rate(referral.rate_bps)}"
                )
                for referral in stats.referrals[:10]
            ]
            if stats.referral_count > 10:
                lines.append(f"+{stats.referral_count - 10} more")
            builder.field("Referred players", "\n".join(lines))
        else:
            builder.field(
                "Referred players",
                "None yet. Players lock you in with `/affiliate`.",
            )
        return builder.build()

    def invites(
        self,
        member: discord.abc.User,
        stats: InviteStats,
        *,
        member_role_configured: bool,
        event_active: bool = True,
    ) -> CasinoPanel:
        math = self._container.math
        reward = math.format_fiat_symbol(stats.reward_usd, "USD")
        paid = (
            f"{math.format_fiat_symbol(stats.paid_usd, 'USD')} "
            f"({math.format_sol(SolAmount.from_lamports(stats.paid_lamports))} SOL)"
        )
        if event_active:
            description = (
                f"Share your own Discord invite. A join pays **{reward}** after the invitee verifies "
                "and receives the Member role. Rewards come from the house book."
            )
            if not member_role_configured:
                description += " An admin must set the Member role in `/admin config` before invites can pay."
        else:
            description = "The invite event has ended. Past invite payouts stay on this panel. New joins are not tracked or paid."
        builder = (
            self.builder("Invites", description=description)
            .thumbnail(member.display_avatar.url)
            .field("Reward per invite", reward)
            .divider()
            .field("Valid invites", str(stats.valid_invites))
            .divider()
            .field("Paid out", paid)
            .divider()
            .field("Waiting on verification", str(stats.pending_invites))
            .divider()
            .field("Unverified", self._invite_unverified_text(stats))
        )
        return builder.build()

    def _invite_unverified_text(self, stats: InviteStats) -> str:
        if not stats.unverified_ids:
            return "None"
        shown = stats.unverified_ids[:15]
        lines = [self._mention(invitee_id) for invitee_id in shown]
        extra = len(stats.unverified_ids) - len(shown)
        if extra > 0:
            lines.append(f"+{extra} more")
        return "\n".join(lines)

    def history(
        self,
        user_id: str,
        games: list[GameRecord],
        page: int,
        *,
        total: int,
        page_size: int = 10,
    ) -> CasinoPanel:
        builder = self.builder("Game history")
        pages = max((total + page_size - 1) // page_size, 1)
        builder.footer(f"Page {page + 1} of {pages}")
        if not games:
            return builder.description("No completed games yet.").build()
        start = total - page * page_size
        lines = [
            self._history_line(game, user_id, start - index)
            for index, game in enumerate(games)
        ]
        builder.description("\n".join(lines))
        if page > 0:
            builder.button(
                "Newer",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.history(user_id, page - 1),
            )
        if start - len(games) > 0:
            builder.button(
                "Older",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.history(user_id, page + 1),
            )
        return builder.build()

    def _history_line(self, game: GameRecord, user_id: str, number: int) -> str:
        if game.player_won(user_id):
            mark = "✅"
        elif game.winner_ids or game.winner_id:
            mark = "❌"
        else:
            mark = "➖"
        return (
            f"{number}. {mark} {self._history_kind(game)} "
            f"{self._signed_usd(game.player_profit_fiat(user_id))}"
        )

    def _history_kind(self, game: GameRecord) -> str:
        if game.is_limbo():
            target = (
                f" {format_limbo_multiplier(game.limbo_target)}x"
                if game.limbo_target is not None
                else ""
            )
            return f"Limbo{target} vs House"
        if game.is_mines():
            count = f" {game.mines_count}" if game.mines_count else ""
            return f"Mines{count} vs House"
        if game.is_baccarat():
            if game.baccarat_side is not None:
                return f"Baccarat {game.baccarat_side.label()} vs House"
            return "Baccarat vs House"
        if game.is_tower():
            difficulty = game.tower_difficulty.title() if game.tower_difficulty else "Tower"
            return f"Tower {difficulty} vs House"
        if game.is_rocket():
            difficulty = game.rocket_difficulty.title() if game.rocket_difficulty else "Rocket"
            return f"Rocket {difficulty} vs House"
        if game.is_hilo():
            multi = format_hilo_multiplier(
                hilo_settled_multiplier(game.hilo_ranks, game.hilo_guesses, game.hilo_hit)
            )
            return f"Hi-lo {multi}x vs House"
        if game.is_videopoker():
            hand = videopoker_hand_label(game.poker_hand)
            multi = videopoker_multiplier(game.poker_hand)
            return f"Video poker {hand} {multi}x vs House"
        if game.is_blackjack():
            return "Blackjack vs House"
        if game.is_jackpot():
            return f"Jackpot {game.matchup_label()}"
        if game.is_target():
            return f"Target {game.matchup_label()}"
        return f"{game.game_type.value.title()} {game.matchup_label()}"

    def settings(self, user: UserRecord, currencies: tuple[str, ...]) -> EmbedBuilder:
        return (
            self.builder(
                "Player settings",
                description=(
                    "Choose how bet amounts are interpreted. "
                    "House games use your client seed plus the next server-seed hash below. "
                    "That hash is locked before you bet; randomizing the client seed does not change it. "
                    "PvP tables combine seated players' client seeds in seat order."
                ),
            )
            .field("Currency", user.display_currency)
            .field("Deposit address", f"`{user.deposit_address or 'not ready'}`")
            .field("Client seed", f"`{user.fair_client_seed or 'not ready'}`")
            .field("Next server seed hash", f"`{user.next_server_seed_hash or 'not ready'}`")
            .field("Next nonce", str(user.fair_nonce))
            .timeout(180)
        )

    def invest(
        self,
        member: discord.abc.User,
        position: InvestorPosition,
        quote: PriceQuote,
        currency: str,
    ) -> EmbedBuilder:
        math = self._container.math
        price = quote.sol_price("USD")
        edge = self._container.settings.house_fee_rate_display
        founder = SolAmount.from_lamports(position.founder_equity_lamports)
        pool = SolAmount.from_lamports(position.investor_pool_lamports)
        house_ev = SolAmount.from_lamports(position.forecast_ev_lamports)
        user_ev = SolAmount.from_lamports(position.user_forecast_ev_lamports)
        cash = SolAmount.from_lamports(min(position.user_equity_lamports, position.book_lamports))
        return (
            self.builder(
                "Invest",
                description=(
                    "Your stake is a share of the live house book in SOL. "
                    "House fees and house-game results move the book. "
                    "There is no transfer fee on invest or divest. "
                    f"The {edge} house edge is a forecast only — it is not credited."
                ),
            )
            .thumbnail(member.display_avatar.url)
            .field(
                "Your stake",
                (
                    f"{self._usd_then_sol(position.user_equity_lamports, price)}\n"
                    f"`{position.ownership_bps / 100:.2f}%` of the house book"
                ),
            )
            .field("House book", self._usd_then_sol(position.book_lamports, price))
            .field(
                "Split",
                (
                    f"Founder `{math.format_sol(founder)} SOL`\n"
                    f"Investors `{math.format_sol(pool)} SOL`"
                ),
            )
            .field(
                "Forecast EV",
                (
                    f"Human handle {self._usd_then_sol(position.human_handle_lamports, price)}\n"
                    f"{edge} of that is `{math.format_sol(house_ev)} SOL`\n"
                    f"Your slice `{math.format_sol(user_ev)} SOL`"
                ),
            )
            .field(
                "Range",
                (
                    f"{math.format_fiat_symbol(position.min_invest_usd, 'USD')} – "
                    f"{math.format_fiat_symbol(position.max_invest_usd, 'USD')} per deposit\n"
                    f"Balance `{math.format_sol(SolAmount.from_lamports(position.player_balance_lamports))} SOL` "
                    f"({math.format_fiat_symbol(math.sol_to_fiat(SolAmount.from_lamports(position.player_balance_lamports), quote.sol_price(currency)), currency)})\n"
                    f"Withdrawable `{math.format_sol(cash)} SOL`"
                ),
            )
            .timeout(300)
        )

    def house(self, reserves_lamports: int, fees_lamports: int) -> CasinoPanel:
        math = self._container.math
        return (
            self.builder("House treasury")
            .field("Reserves", f"`{math.format_sol(SolAmount.from_lamports(reserves_lamports))} SOL`")
            .field("Collected fees", f"`{math.format_sol(SolAmount.from_lamports(fees_lamports))} SOL`")
            .build()
        )

    def house_stats(self, report: HouseStatsReport, *, actions: bool = True) -> CasinoPanel:
        price = report.sol_price_usd
        builder = (
            self.builder("House stats")
            .field(
                "House balance",
                self._usd_then_sol(report.house_balance_lamports, price),
            )
            .field(
                "Super wallet",
                self._usd_then_sol(report.super_wallet_lamports, price),
            )
            .field(
                "Founder book",
                self._usd_then_sol(report.founder_pool_lamports, price),
            )
            .field(
                "Investor book",
                self._usd_then_sol(report.investor_pool_lamports, price),
            )
        )
        builder.divider()
        for window in report.timeframes:
            builder.field(window.label, self._timeframe_body(window, price)).divider()
        if actions:
            builder.button(
                "Deposit",
                style=discord.ButtonStyle.success,
                callback=self._on_house_deposit,
            )
            builder.button(
                "Withdraw",
                style=discord.ButtonStyle.secondary,
                callback=self._on_house_withdraw,
            )
        return builder.build()

    async def _on_house_deposit(self, interaction: discord.Interaction) -> None:
        try:
            await self._require_house_stats_admin(interaction)
            await interaction.response.send_message(
                **self.house_deposit().send_kwargs(ephemeral=True)
            )
        except Exception as exc:
            await self._send_house_stats_error(interaction, exc)

    async def _on_house_withdraw(self, interaction: discord.Interaction) -> None:
        try:
            await self._require_house_stats_admin(interaction)
            founder = await self._container.admin.founder_withdrawable()
            quote = await self._container.price.get_quote(allow_stale=True)
            balance_text = self._container.math.format_fiat_symbol(
                self._container.math.sol_to_fiat(founder, quote.sol_price("USD")),
                "USD",
            )
            from casino.discord_bot.presentation.errors import DiscordErrorPresenter
            from casino.discord_bot.presentation.modals import HouseWithdrawModal

            await interaction.response.send_modal(
                HouseWithdrawModal(
                    self._container,
                    DiscordErrorPresenter(),
                    balance_text=balance_text,
                )
            )
        except Exception as exc:
            await self._send_house_stats_error(interaction, exc)

    async def _send_house_stats_error(self, interaction: discord.Interaction, exc: BaseException) -> None:
        from casino.discord_bot.presentation.errors import DiscordErrorPresenter

        kwargs = DiscordErrorPresenter().panel_for(exc).send_kwargs(ephemeral=True)
        if interaction.response.is_done():
            await interaction.followup.send(**kwargs)
        else:
            await interaction.response.send_message(**kwargs)

    async def _require_house_stats_admin(self, interaction: discord.Interaction) -> None:
        from casino.discord_bot.staff import require_staff_command

        await require_staff_command(interaction, self._container, "admin:fund-house")

    def house_deposit(self) -> CasinoPanel:
        address = self._container.deposits.house_address() or "not ready"
        return (
            self.builder(
                "House deposit",
                description=(
                    "Send **native SOL** to the house wallet. "
                    "The full amount is credited to house reserves and stays on this address — no deposit fee."
                ),
            )
            .field("Deposit Address", f"`{address}`")
            .build()
        )

    def howto(self) -> CasinoPanel:
        fee = self._container.settings.house_fee_rate_display
        min_bet = self._container.math.format_fiat_symbol(
            Decimal(str(self._container.settings.min_bet_usd)),
            "USD",
        )
        return (
            self.builder(
                "How to play",
                description="PvP casino on Solana. Bets use your in-bot SOL balance.",
            )
            .field(
                "Wallet",
                (
                    "Use `/balance` to deposit native SOL to your personal address, then withdraw from there. "
                    "Deposits and withdrawals credit in full. "
                    "`/settings` sets your currency."
                ),
            )
            .divider()
            .field(
                "Games",
                (
                    "**Coinflip** — `/coinflip <amount>` opens a private rules panel. Set **1v1 or 2v2**, Heads/Tails, "
                    "and first-to, then **Create table**. Join from the listing, then every seated player presses **Ready**.\n"
                    "**Dice** — `/dice <amount>` opens a private rules panel. Set matchup and first-to, then **Create table**. "
                    "Highest two-dice total scores the point (in **2v2** that point goes to the team). "
                    "Take turns with `/roll` in the private table.\n"
                    "**Blackjack** — `/blackjack <amount>` deals vs the house in the channel you used. "
                    "8-deck shoe, blackjack pays 3:2, dealer hits soft 17, no peek, no surrender, "
                    "no double after split, split once to two hands, one card on split aces. No extra 3% game fee.\n"
                    "**Limbo** — `/limbo <amount> <multiplier>` vs the house. You win if the crash is at least your target. "
                    "A win pays **target × bet**. Odds include a **3%** house edge (win chance is `97% / target`).\n"
                    "**Mines** — `/mines <amount>` opens a private setup. Pick **1–24** mines, then **Create table**. "
                    "The **5×5** board posts in the channel so others can watch; only you can click. "
                    "Open gems, then **Cash out**. Hit a mine and you lose. "
                    "Odds include a **3%** house edge. No extra 3% game fee.\n"
                    "**Hi-lo** — `/hilo <amount>` vs the house. Guess **higher** or **lower** than the card. "
                    "One option also wins on a **tie**: **or tie** is on lower for A–7 and on higher for 8–K. "
                    "Stacked **3%** edge. No extra 3% game fee.\n"
                    "**Video poker** — `/videopoker <amount>` vs the house. Jacks or Better, 8/5 paytable. "
                    "Deal five, hold any cards, then **Draw**. Royal flush pays **800x**. No extra 3% game fee.\n"
                    "**Target** — `/target <amount>` opens a table in the channel you used. Set **1v1 / 1v1v1 / 1v1v1v1**, "
                    "then **Create table**. Players **Lock number** (1–999). Closest to the HMAC draw wins. "
                    "If everyone is equally close, it's a push; if a subset ties closest, they split.\n"
                    "**Baccarat** — no command. Use the persistent table in the configured channel. "
                    "Bet Player, Banker, or Tie; first bet starts a 30 second deal. "
                    "Player 1:1, Banker 0.95:1, Tie 8:1. No extra 3% game fee.\n"
                ),
            )
            .divider()
            .field(
                "Fees",
                (
                    f"PvP games take **{fee} of the total pot** when they resolve. "
                    "Blackjack and baccarat have no extra game fee. Limbo, mines, tower, rocket, and hi-lo put a 3% edge in the odds. "
                    "Video poker uses the 8/5 Jacks or Better paytable. "
                    f"Minimum bet is **{min_bet}**. There is no player vs player max. "
                    "House games max bet is **10% of the house book**. "
                    "House-bot exposure on coinflip and dice is also **10% of the house book** per table."
                ),
            )
            .divider()
            .field(
                "Provably fair",
                (
                    "House games send you a hidden **Fairness lock** (hash, client seed, nonce) when the round starts. "
                    "PvP uses a public server-seed hash plus each player's `/settings` client seed, joined with `:`. "
                    "After a game, press **Verify** on the table to replay the result. "
                    "Dice website nonce is `gameNonce:rollIndex`."
                ),
            )
            .divider()
            .field(
                "Affiliate",
                (
                    "`/affiliate @user` locks a referrer. It cannot be changed. "
                    "They earn 5–10% of expected house profit on your house-game bets, "
                    "and 5–10% of the PvP fee when you win. "
                    "Blackjack and video poker add the EV lost when you misplay that hand. "
                    "The rate follows what you wager after the bind."
                ),
            )
            .divider()
            .field(
                "Other",
                "`/profile` · `/rank` · `/tip` · `/rain` · `/weekly` · `/affiliate`. "
            )
            .build()
        )

    def channel_coinflip(self) -> CasinoPanel:
        fee = self._container.settings.house_fee_rate_display
        return self.builder(
            "Coinflip",
            description=(
                "Use `/coinflip <amount> <mode> <side> <first_to>` to open a table. Amount is in your `/settings` currency.\n\n"
                "• Open tables are listed in the **open coinflips** channel.\n"
                "• **1v1** — one player per side. The creator can **Call bot** from the private table.\n"
                "• **2v2** — two players per side; winners split the payout. The creator can call the bot for each empty seat.\n"
                "• Choose **Heads** or **Tails** when you create the table.\n"
                "• **First to** is the number of coin wins needed. Each flip starts 3 seconds after the last.\n"
                "• Every seated player must press **Ready** before the flip starts, or the table auto-flips 1 hour after it fills.\n"
                f"• House fee is **{fee} of the total pot**, taken when the game resolves.\n"
                "• Every flip is provably fair — open the verifier from the provably fair channel."
            ),
        ).build()

    def channel_outcomes(self, game_type: str = "coinflip") -> CasinoPanel:
        return self.builder(
            f"{game_type.title()} outcomes",
            description=f"Resolved **{game_type}** games are posted here: sides, winner, payout, and house fee.",
        ).build()

    def channel_dice(self) -> CasinoPanel:
        fee = self._container.settings.house_fee_rate_display
        return self.builder(
            "Dice",
            description=(
                "Use `/dice <amount> <players> <first_to>` to open a table. Amount is in your `/settings` currency.\n\n"
                "• **1v1, 1v1v1, 1v1v1v1** — free-for-all. Highest two-dice total wins the round.\n"
                "• **2v2** — Team 1 vs Team 2. Highest roll scores a point for that team; teammates split the pot.\n"
                "• Points are scored only after every player in the round has rolled.\n"
                "• In **3+ player** free-for-alls and **2v2** cross-team ties, a high-tie is a roll-off among only those players. "
                "In 1v1, a tie awards **no point**. First to the target score wins the pot.\n"
                "• Take turns with `/roll` in the private table. Rolling out of turn is rejected.\n"
                "• The creator can **Call bot** to fill empty seats.\n"
                f"• House fee is **{fee} of the total pot**, taken when someone wins.\n"
                "• Every roll is provably fair. After the match, press **Verify** and follow the dice steps — "
                "the website nonce is `gameNonce:rollIndex`, not the 0–100 number."
            ),
        ).build()

    def verify_hub(self) -> CasinoPanel:
        return (
            self.builder(
                "Verify",
                description=(
                    "Press **Verify**, enter the 6-digit code from the private follow-up, "
                    "and you'll receive the **Member** role."
                ),
            )
            .persistent()
            .button("Verify", style=discord.ButtonStyle.success, custom_id=self._ids.VERIFY_START)
            .build()
        )

    def verify_challenge(self, code: str) -> CasinoPanel:
        return (
            self.builder(
                "Your verification code",
                description=(
                    f"Enter this code to finish verification. It expires in **5 minutes**.\n\n"
                    f"**`{code}`**"
                ),
            )
            .button("Enter code", style=discord.ButtonStyle.primary, custom_id=self._ids.VERIFY_ENTER)
            .build()
        )

    def channel_open_games(self) -> CasinoPanel:
        return self.builder(
            "Open games",
            description="Open tables are listed here. Join from this channel, then press **Ready** in the table to start.",
        ).build()

    def channel_open_coinflips(self) -> CasinoPanel:
        return self.builder(
            "Open coinflips",
            description="Open **coinflip** tables are listed here. Join from this channel, then press **Ready** in the table to start.",
        ).build()

    def channel_open_dice(self) -> CasinoPanel:
        return self.builder(
            "Open dice",
            description="Open **dice** tables are listed here. Join from this channel, then press **Ready** in the table to start.",
        ).build()

    def channel_open_blackjack(self) -> CasinoPanel:
        return self.builder(
            "Open blackjack",
            description="Blackjack vs the house is dealt here. Use **Hit**, **Stand**, **Split**, and **Double** on the table message.",
        ).build()

    def channel_open_target(self) -> CasinoPanel:
        return self.builder(
            "Open target",
            description=(
                "Open **target** tables are listed here. Join, lock a number from 1 to 999, "
                "or **Call house**. Closest to the draw wins."
            ),
        ).build()

    def channel_deposit_alerts(self) -> CasinoPanel:
        return self.builder(
            "Deposit alerts",
            description="Player and house SOL deposits are posted here when they credit.",
        ).build()

    def channel_withdrawal_alerts(self) -> CasinoPanel:
        return self.builder(
            "Withdrawal alerts",
            description="Completed SOL withdrawals are posted here.",
        ).build()

    def channel_house_ledger(self) -> CasinoPanel:
        return self.builder(
            "House ledger",
            description=(
                "House fees and call-bot win/loss post here after each game. "
                "Amounts are USD, shown as **+$** or **-$**."
            ),
        ).build()

    def channel_wager_race_history(self) -> CasinoPanel:
        return self.builder(
            "Wager race logs",
            description="Settled weekly wager races are posted here: standings, wagers, and prizes paid.",
        ).build()

    def channel_tips(self) -> CasinoPanel:
        return self.builder(
            "Tips",
            description="Player-to-player tips are posted here: sender, recipient, and amount.",
        ).build()

    def tip_log(
        self,
        sender_id: str,
        recipient_id: str,
        amount: SolAmount,
        *,
        amount_usd: Decimal,
    ) -> CasinoPanel:
        math = self._container.math
        panel = (
            self.builder(
                "Tip",
                description=(
                    f"{self._mention(sender_id)} tipped {self._mention(recipient_id)} "
                    f"**{math.format_fiat_symbol(amount_usd, 'USD')}** "
                    f"(`{math.format_sol(amount)} SOL`)."
                ),
            )
            .build()
        )
        panel.allowed_mentions = discord.AllowedMentions(users=True, roles=False, everyone=False)
        return panel

    def deposit_alert(
        self,
        *,
        user_id: str | None,
        amount: SolAmount,
        amount_usd: Decimal,
        signature: str,
        is_house: bool,
    ) -> CasinoPanel:
        who = "House reserves" if is_house or user_id is None else self._mention(user_id)
        return (
            self.builder("Deposit", description=f"{who} deposited **{self._signed_usd(amount_usd)}** (`{self._container.math.format_sol(amount)}`).")
            .build()
        )

    def withdrawal_alert(
        self,
        *,
        user_id: str,
        amount: SolAmount,
        amount_usd: Decimal,
        destination: str,
        signature: str,
    ) -> CasinoPanel:
        return (
            self.builder(
                "Withdrawal",
                description=f"{self._mention(user_id)} withdrew **{self._signed_usd(-amount_usd)}**.",
            )
            .build()
        )

    def house_ledger_alert(self, game: GameRecord) -> CasinoPanel:
        fees = game.house_fee_usd
        games = game.house_game_pnl_fiat()
        net = game.house_net_fiat()
        return (
            self.builder(
                "House ledger",
                description=f"**{self._game_title(game)}** settled.",
            )
            .field("Fees", self._signed_usd(fees))
            .field("Games", self._signed_usd(games))
            .field("Net", self._signed_usd(net))
            .build()
        )

    def guild_config(
        self,
        config: GuildConfigRecord,
        *,
        section: str = "overview",
        guild: discord.Guild | None = None,
    ) -> EmbedBuilder:
        titles = {
            "overview": "Admin config",
            "coinflip": "Admin config · Coinflip",
            "dice": "Admin config · Dice",
            "house": "Admin config · House games",
            "tables": "Admin config · Live tables",
            "race": "Admin config · Wager race",
            "rain": "Admin config · Rain",
            "access": "Admin config · Access",
            "roles": "Admin config · Roles",
            "wager_ranks": "Admin config · Wager ranks",
            "support": "Admin config · Support",
            "alerts": "Admin config · Alerts",
        }
        selected = section if section in titles else "overview"
        builder = self.builder(titles[selected], description=self._guild_config_description(selected)).timeout(300)
        if selected == "overview":
            return self._guild_config_overview(builder, config)
        return self._guild_config_section(builder, config, selected, guild=guild)

    def _guild_config_description(self, section: str) -> str:
        return {
            "overview": "Choose a section from the dropdown. Each section only shows the channels and roles that belong to it.",
            "coinflip": "Open tables list in the lobby. Finished games post to outcomes. Private tables are created in the category.",
            "dice": "Open tables list in the lobby. Finished games post to outcomes. Private tables are created in the category.",
            "house": (
                "Blackjack and target open in the channel where the command is used. "
                "Limbo, mines, tower, rocket, hi-lo, video poker, and baccarat post results to **Blackjack outcomes**."
            ),
            "tables": "Jackpot and baccarat keep a live panel in their channel. Settled tables post to history.",
            "race": "The live weekly race stays in the race channel. Settled races post to logs. Player tips post to the tips channel.",
            "rain": "Rains post in the rain channel. The ping role is optional.",
            "access": "Members verify in the verify channel. The investor role is required for `/invest`.",
            "roles": "Assign the Discord roles for Admin and Support, then choose which staff commands each role can use.",
            "wager_ranks": (
                "Pick a Discord role, then enter the lifetime wager amount that unlocks it. "
                "Players keep only the highest rank they have reached. "
                "Press **Sync ranks** after you finish adding roles so current players get theirs and any unpaid rank rewards. "
                "Rewards are 1% at $50 or less, 0.75% at $500 or less, 0.50% at $3,000 or less, and 0.25% above that. "
                "The bot role must sit above these ranks and have Manage Roles."
            ),
            "support": "The support panel opens tickets in the ticket category. Staff use the support role. Closed tickets post to logs.",
            "alerts": "Provably fair posts the public seed panel. Deposit, withdrawal, and house ledger alerts stay in staff channels.",
        }[section]

    def _guild_config_overview(self, builder: EmbedBuilder, config: GuildConfigRecord) -> EmbedBuilder:
        return (
            builder.field(
                "Coinflip",
                (
                    f"Lobby {self._channel(config.listing_channel_id(GameType.COINFLIP))}\n"
                    f"Outcomes {self._channel(config.coinflip_outcomes_channel_id)}\n"
                    f"Category {self._channel(config.coinflip_category_id)}"
                ),
            )
            .divider()
            .field(
                "Dice",
                (
                    f"Lobby {self._channel(config.listing_channel_id(GameType.DICE))}\n"
                    f"Outcomes {self._channel(config.dice_outcomes_channel_id)}\n"
                    f"Category {self._channel(config.dice_category_id)}"
                ),
            )
            .divider()
            .field(
                "House games",
                (
                    f"Blackjack outcomes {self._channel(config.blackjack_outcomes_channel_id)}\n"
                    f"Target outcomes {self._channel(config.target_outcomes_channel_id)}"
                ),
            )
            .divider()
            .field(
                "Live tables",
                (
                    f"Jackpot {self._channel(config.jackpot_channel_id)} · History {self._channel(config.jackpot_history_channel_id)}\n"
                    f"Baccarat {self._channel(config.baccarat_channel_id)} · History {self._channel(config.baccarat_history_channel_id)}"
                ),
            )
            .divider()
            .field(
                "Wager race",
                (
                    f"Live {self._channel(config.wager_race_channel_id)} · Logs {self._channel(config.wager_race_history_channel_id)}\n"
                    f"Tips {self._channel(config.tips_channel_id)}\n"
                    f"{self._race_prizes(config)}"
                ),
            )
            .divider()
            .field(
                "Rain",
                f"Channel {self._channel(config.rain_channel_id)}\nPing {self._role(config.rain_ping_role_id)}",
            )
            .divider()
            .field(
                "Access",
                (
                    f"Verify {self._channel(config.verify_channel_id)}\n"
                    f"Member {self._role(config.member_role_id)}\n"
                    f"Investor {self._role(config.investor_role_id)}"
                ),
            )
            .divider()
            .field(
                "Roles",
                (
                    f"Admin {self._role(config.admin_role_id)}\n"
                    f"Support {self._role(config.support_role_id)}\n"
                    f"{self._staff_command_summary(config)}"
                ),
            )
            .divider()
            .field("Wager ranks", self._wager_rank_summary(config))
            .divider()
            .field(
                "Support",
                (
                    f"Panel {self._channel(config.support_channel_id)} · Category {self._channel(config.support_category_id)}\n"
                    f"Staff {self._role(config.support_role_id)} · Logs {self._channel(config.support_logs_channel_id)}"
                ),
            )
            .divider()
            .field(
                "Alerts",
                (
                    f"Provably fair {self._channel(config.provably_fair_channel_id)}\n"
                    f"Deposits {self._channel(config.deposit_alerts_channel_id)}\n"
                    f"Withdrawals {self._channel(config.withdrawal_alerts_channel_id)}\n"
                    f"House ledger {self._channel(config.house_ledger_channel_id)}"
                ),
            )
            .footer("Channel menus show text channels. Type to search if a channel is not in the first 25.")
        )

    def _guild_config_section(
        self,
        builder: EmbedBuilder,
        config: GuildConfigRecord,
        section: str,
        *,
        guild: discord.Guild | None = None,
    ) -> EmbedBuilder:
        if section == "coinflip":
            builder.field("Lobby", self._channel(config.listing_channel_id(GameType.COINFLIP)))
            builder.field("Outcomes", self._channel(config.coinflip_outcomes_channel_id))
            builder.field("Category", self._channel(config.coinflip_category_id))
        elif section == "dice":
            builder.field("Lobby", self._channel(config.listing_channel_id(GameType.DICE)))
            builder.field("Outcomes", self._channel(config.dice_outcomes_channel_id))
            builder.field("Category", self._channel(config.dice_category_id))
        elif section == "house":
            builder.field("Blackjack outcomes", self._channel(config.blackjack_outcomes_channel_id))
            builder.field("Target outcomes", self._channel(config.target_outcomes_channel_id))
        elif section == "tables":
            builder.field("Jackpot", self._channel(config.jackpot_channel_id))
            builder.field("Jackpot history", self._channel(config.jackpot_history_channel_id))
            builder.divider()
            builder.field("Baccarat", self._channel(config.baccarat_channel_id))
            builder.field("Baccarat history", self._channel(config.baccarat_history_channel_id))
        elif section == "race":
            builder.field("Live race", self._channel(config.wager_race_channel_id))
            builder.field("Race logs", self._channel(config.wager_race_history_channel_id))
            builder.field("Tips", self._channel(config.tips_channel_id))
            builder.divider()
            builder.field("Prizes", self._race_prizes(config))
        elif section == "rain":
            builder.field("Channel", self._channel(config.rain_channel_id))
            builder.field("Ping role", self._role(config.rain_ping_role_id))
        elif section == "access":
            builder.field("Verify", self._channel(config.verify_channel_id))
            builder.field("Member role", self._role(config.member_role_id))
            builder.field("Investor role", self._role(config.investor_role_id))
        elif section == "roles":
            builder.field("Admin role", self._role(config.admin_role_id))
            builder.field("Support role", self._role(config.support_role_id))
            builder.divider()
            builder.field("Admin commands", self._staff_command_list(config.admin_commands, default_all=True))
            builder.field("Support commands", self._staff_command_list(config.support_commands, default_all=False))
        elif section == "wager_ranks":
            builder.field("Ranks", self._wager_rank_lines(config, guild))
        elif section == "support":
            builder.field("Panel", self._channel(config.support_channel_id))
            builder.field("Category", self._channel(config.support_category_id))
            builder.field("Staff role", self._role(config.support_role_id))
            builder.field("Logs", self._channel(config.support_logs_channel_id))
        elif section == "alerts":
            builder.field("Provably fair", self._channel(config.provably_fair_channel_id))
            builder.divider()
            builder.field("Deposit alerts", self._channel(config.deposit_alerts_channel_id))
            builder.field("Withdrawal alerts", self._channel(config.withdrawal_alerts_channel_id))
            builder.field("House ledger", self._channel(config.house_ledger_channel_id))
        return builder.footer("Pick a new value below. The panel updates in place.")

    def _wager_rank_summary(self, config: GuildConfigRecord) -> str:
        count = len(config.wager_ranks)
        if count == 0:
            return "None set"
        return f"{count} rank{'s' if count != 1 else ''}"

    def _wager_rank_lines(self, config: GuildConfigRecord, guild: discord.Guild | None) -> str:
        if not config.wager_ranks:
            return "None set. Add a role below, then enter the lifetime wager amount."
        lines = []
        for rank in config.wager_ranks:
            role = guild.get_role(int(rank.role_id)) if guild is not None else None
            name = role.mention if role is not None else self._role(rank.role_id)
            amount = self._container.math.format_fiat_symbol(rank.wager_usd, "USD")
            lines.append(f"{name} · `{amount}`")
        return "\n".join(lines)

    def _staff_command_summary(self, config: GuildConfigRecord) -> str:
        admin = "all staff commands" if config.admin_commands is None else f"{len(config.admin_commands)} commands"
        support = f"{len(config.support_commands or [])} commands"
        return f"Admin {admin} · Support {support}"

    def _staff_command_list(self, commands: list[str] | None, *, default_all: bool) -> str:
        from casino.domain.staff import ALL_STAFF_COMMAND_KEYS, STAFF_COMMAND_LABELS

        keys = list(ALL_STAFF_COMMAND_KEYS) if commands is None and default_all else list(commands or [])
        if not keys:
            return "None"
        return " · ".join(f"`{STAFF_COMMAND_LABELS.get(key, key)}`" for key in keys)

    def _race_prizes(self, config: GuildConfigRecord) -> str:
        return (
            f"1st `{self._container.math.format_fiat_symbol(config.wager_race_first_usd, 'USD')}` · "
            f"2nd `{self._container.math.format_fiat_symbol(config.wager_race_second_usd, 'USD')}` · "
            f"3rd `{self._container.math.format_fiat_symbol(config.wager_race_third_usd, 'USD')}` · "
            f"4th/5th `{self._container.math.format_fiat_symbol(config.wager_race_fourth_fifth_usd, 'USD')}` each"
        )

    def support_hub(self) -> CasinoPanel:
        builder = (
            self.builder(
                "Support",
                description=(
                    "Choose a topic, then describe what you need. "
                    "A private ticket channel opens for you and staff. "
                    "One open ticket at a time."
                ),
            )
            .persistent()
        )
        builder.add_item(
            discord.ui.Select(
                custom_id=self._ids.TICKET_TOPIC,
                placeholder="Choose a topic",
                min_values=1,
                max_values=1,
                options=[
                    discord.SelectOption(label=category.label(), value=category.value)
                    for category in TicketCategory
                ],
            )
        )
        return builder.build()

    def ticket_room(self, ticket: TicketRecord, *, support_role_id: str | None = None) -> CasinoPanel:
        builder = (
            self.builder(
                f"Ticket #{ticket.number}",
                description=ticket.body,
            )
            .persistent()
            .field("Topic", ticket.category.label())
            .field("Subject", ticket.subject)
            .field("Opened by", f"<@{ticket.opener_id}>")
        )
        if ticket.status is not TicketStatus.CLOSED:
            builder.button(
                "Close",
                style=discord.ButtonStyle.danger,
                custom_id=self._ids.ticket_close(ticket.ticket_id),
            )
        panel = builder.build()
        panel.allowed_mentions = discord.AllowedMentions(users=True, roles=True, everyone=False)
        return panel

    def ticket_closed(self, ticket: TicketRecord, actor_id: str, reason: str) -> CasinoPanel:
        detail = reason.strip() or "No reason given."
        return (
            self.builder(
                f"Ticket #{ticket.number} closed",
                description=detail,
            )
            .field("Topic", ticket.category.label())
            .field("Subject", ticket.subject)
            .field("Opened by", f"<@{ticket.opener_id}>")
            .field("Closed by", f"<@{actor_id}>")
            .build()
        )

    def wager_race_table(
        self,
        race: WagerRaceRecord,
        *,
        prize_usd: list[str] | None = None,
        history: bool = False,
    ) -> CasinoPanel:
        math = self._container.math
        prizes = list(prize_usd if prize_usd is not None else race.prize_usd) + ["0"] * 5
        ranked = race.ranked()
        standings: list[str] = []
        for place in range(1, 6):
            prize = math.format_fiat_symbol(Decimal(str(prizes[place - 1] or "0")), "USD")
            if place <= len(ranked):
                user_id, _amount = ranked[place - 1]
                wagered = math.format_fiat_symbol(race.wagered_usd(user_id), "USD")
                if user_id in race.payouts_lamports:
                    standings.append(
                        f"**{place}.** {self._mention(user_id)} — `{wagered}` · paid `{prize}`"
                    )
                else:
                    standings.append(
                        f"**{place}.** {self._mention(user_id)} — `{wagered}` · `{prize}`"
                    )
            else:
                standings.append(f"**{place}.** — · `{prize}`")
        status = "Live" if race.status is WagerRaceStatus.OPEN else "Settled"
        ends = ""
        if race.ends_at is not None:
            ends = (
                f"{discord.utils.format_dt(race.ends_at, style='F')} "
                f"({discord.utils.format_dt(race.ends_at, style='R')})"
            )
        week = ""
        if race.starts_at is not None:
            week = discord.utils.format_dt(race.starts_at, style="D")
            if race.ends_at is not None:
                week = f"{week} – {discord.utils.format_dt(race.ends_at, style='D')}"
        builder = self.builder(
            "Wager race settled" if history else "Weekly Wager Race",
            description=(
                "Final standings for this weekly race."
                if history
                else "Starts every Sunday at 10:00 GMT."
            ),
        )
        if not history:
            builder.persistent()
        builder.field("Standings", "\n".join(standings))
        if week:
            builder.field("Week", week)
        if not history:
            builder.field("Ends", ends or "—")
        elif race.settled_at is not None:
            builder.field("Settled", discord.utils.format_dt(race.settled_at, style="F"))
        panel = builder.build()
        panel.allowed_mentions = discord.AllowedMentions(users=True, roles=False, everyone=False)
        return panel

    def weekly_race(
        self,
        race: WagerRaceRecord | None,
        user_id: str,
        *,
        viewer_id: str | None = None,
    ) -> CasinoPanel:
        if race is None:
            return self.builder(
                "Weekly Wager Race",
                description="There is no live weekly race in this server.",
            ).build()
        math = self._container.math
        ranked = race.ranked(limit=None)
        place, window = race_neighborhood(ranked, user_id)
        you = viewer_id is None or viewer_id == user_id
        if place is None:
            wagered = math.format_fiat_symbol(race.wagered_usd(user_id), "USD")
            standing = (
                f"{self._mention(user_id)} is not ranked this week. "
                f"Wagered `{wagered}`."
            )
            nearby = "Place a qualifying wager to enter the board."
        else:
            standing = f"{self._mention(user_id)} is in **{place}** of **{len(ranked)}**."
            lines: list[str] = []
            for slot, player_id in window:
                wagered = math.format_fiat_symbol(race.wagered_usd(player_id), "USD")
                marker = " · you" if you and player_id == user_id else ""
                lines.append(f"**{slot}.** {self._mention(player_id)} — `{wagered}`{marker}")
            nearby = "\n".join(lines)
        ends = ""
        if race.ends_at is not None:
            ends = (
                f"{discord.utils.format_dt(race.ends_at, style='F')} "
                f"({discord.utils.format_dt(race.ends_at, style='R')})"
            )
        builder = (
            self.builder("Weekly Wager Race", description=standing)
            .field("Nearby", nearby)
        )
        if ends:
            builder.field("Ends", ends)
        panel = builder.build()
        panel.allowed_mentions = discord.AllowedMentions(users=True, roles=False, everyone=False)
        return panel

    def rain_payout(self, rain: RainRecord, share: SolAmount) -> CasinoPanel:
        math = self._container.math
        pot = math.format_fiat_symbol(rain.amount_fiat, rain.currency)
        return (
            self.builder(
                "Rain ended",
                description=(
                    f"A rain of **{pot}** just settled. "
                    f"Your share `{math.format_sol(share)} SOL` is in your balance."
                ),
            )
            .field("Joiners", f"`{rain.joiner_count()}`")
            .build()
        )

    def rain_listing(self, rain: RainRecord, *, ping_role_id: str | None = None) -> CasinoPanel:
        builder = self.builder("Rain", description=self._rain_description(rain)).persistent()
        if ping_role_id:
            builder.outside(f"<@&{ping_role_id}>")
        if rain.expires_at is not None:
            builder.field(
                "Ends",
                f"{discord.utils.format_dt(rain.expires_at, style='F')} "
                f"({discord.utils.format_dt(rain.expires_at, style='R')})",
            )
        if rain.status is RainStatus.PENDING:
            builder.button(
                "Join",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.rain_join(rain.rain_id),
            )
        panel = builder.build()
        if ping_role_id:
            panel.allowed_mentions = discord.AllowedMentions(
                roles=True, users=False, everyone=False
            )
        return panel

    def rain_join_gate(
        self,
        eligibility: RainJoinEligibility,
        *,
        joined: bool = False,
    ) -> CasinoPanel:
        math = self._container.math
        wager_needed = math.format_fiat_symbol(eligibility.wager_required_fiat, eligibility.currency)
        deposit_needed = math.format_fiat_symbol(eligibility.deposit_required_fiat, eligibility.currency)
        wagered = math.format_fiat_symbol(eligibility.wagered_fiat, eligibility.currency)
        deposited = math.format_fiat_symbol(eligibility.deposited_fiat, eligibility.currency)
        status = RAIN_JOIN_STATUS.replace("#", "\u2060#")
        if joined:
            title = "Joined the rain"
            extra = "You will be notified with your share when the timer ends."
        elif eligibility.already_joined:
            title = "Already joined"
            extra = "You're already in this rain."
        else:
            title = "Rain requirements"
            extra = "Meet every requirement after this rain started, then click Join again."
        return (
            self.builder(title, description=extra)
            .field(
                "Wager",
                f"{'✅' if eligibility.wager_ok else '❌'} {wagered} / {wager_needed} since this rain started",
            )
            .field(
                "Deposit",
                f"{'✅' if eligibility.deposit_ok else '❌'} {deposited} / {deposit_needed} since this rain started",
            )
            .field(
                "Status",
                f"{'✅' if eligibility.status_ok else '❌'} `{status}`",
            )
            .build()
        )

    def _timeframe_body(self, window: TimeframeStats, sol_price: Decimal) -> str:
        call_pnl = window.house_payout_lamports - window.house_wagered_lamports
        return (
            f"Games: `{window.games_completed}`\n"
            f"Players: `{window.unique_players}`\n"
            f"Volume: {self._usd_then_sol(window.volume_lamports, sol_price)}\n"
            f"Deposits: {self._container.math.format_fiat_symbol(window.deposits_usd, 'USD')}\n"
            f"Withdrawals: {self._container.math.format_fiat_symbol(window.withdrawals_usd, 'USD')}\n"
            f"House games: {self._signed_usd(window.house_games_pnl_usd)}\n"
            f"Fees: {self._usd_then_sol(window.fees_lamports, sol_price)}\n"
            f"Call bot: {self._usd_then_sol(call_pnl, sol_price, signed=True)}\n"
            f"Wager race: {self._usd_then_sol(-window.wager_race_lamports, sol_price, signed=True)}\n"
            f"Invites: {self._usd_then_sol(-window.invite_lamports, sol_price, signed=True)}\n"
            f"Affiliates: {self._usd_then_sol(-window.affiliate_lamports, sol_price, signed=True)}\n"
            f"Rank rewards: {self._usd_then_sol(-window.rank_reward_lamports, sol_price, signed=True)}\n"
            f"House net: {self._usd_then_sol(window.house_net_lamports, sol_price, signed=True)}"
        )

    def _usd_then_sol(self, lamports: int, sol_price: Decimal, *, signed: bool = False) -> str:
        math = self._container.math
        amount = SolAmount.from_lamports(abs(lamports))
        usd = math.format_fiat_symbol(math.sol_to_fiat(amount, sol_price), "USD")
        sol = f"{math.format_sol(amount)} SOL"
        if not signed:
            return f"{usd} (`{sol}`)"
        sign = "+" if lamports >= 0 else "-"
        return f"{sign}{usd} (`{sign}{sol}`)"

    def _signed_sol(self, lamports: int) -> str:
        sign = "+" if lamports >= 0 else "-"
        return f"{sign}{self._container.math.format_sol(SolAmount.from_lamports(abs(lamports)))} SOL"

    def _signed_usd(self, amount: Decimal) -> str:
        sign = "+" if amount >= 0 else "-"
        return f"{sign}{self._container.math.format_fiat_symbol(abs(amount), 'USD')}"

    def _add_provably_fair_button(self, builder: EmbedBuilder, game: GameRecord) -> None:
        if game.status in {GameStatus.CANCELLED, GameStatus.EXPIRED}:
            return
        builder.button(
            "Verify",
            style=discord.ButtonStyle.secondary,
            custom_id=self._ids.verify_game(game.game_id),
        )

    def _add_listing_actions(self, builder: EmbedBuilder, game: GameRecord) -> None:
        if game.status is not GameStatus.PENDING:
            return
        if game.is_open_ffa() or (not game.is_dice() and game.mode is not GameMode.TEAM):
            builder.button(
                "Join",
                style=discord.ButtonStyle.success,
                custom_id=self._ids.join(game.game_id),
                disabled=game.is_full(),
            )
            return
        if game.is_dice_team():
            builder.button(
                "Join Team 1",
                style=discord.ButtonStyle.primary,
                custom_id=self._ids.join_heads(game.game_id),
                disabled=game.is_full() or not game.vacant_on(CoinSide.HEADS),
            )
            builder.button(
                "Join Team 2",
                style=discord.ButtonStyle.secondary,
                custom_id=self._ids.join_tails(game.game_id),
                disabled=game.is_full() or not game.vacant_on(CoinSide.TAILS),
            )
            return
        builder.button(
            "Join Heads",
            style=discord.ButtonStyle.primary,
            custom_id=self._ids.join_heads(game.game_id),
            disabled=game.is_full() or not game.vacant_on(CoinSide.HEADS),
        )
        builder.button(
            "Join Tails",
            style=discord.ButtonStyle.secondary,
            custom_id=self._ids.join_tails(game.game_id),
            disabled=game.is_full() or not game.vacant_on(CoinSide.TAILS),
        )

    def _add_table_actions(self, builder: EmbedBuilder, game: GameRecord) -> None:
        if game.status is not GameStatus.PENDING:
            return
        builder.button("Ready", style=discord.ButtonStyle.success, custom_id=self._ids.ready(game.game_id))
        if self._can_show_call_bot(game):
            builder.button(
                "Call bot",
                style=discord.ButtonStyle.primary,
                custom_id=self._ids.call_bot(game.game_id),
            )
        builder.button("Leave", style=discord.ButtonStyle.danger, custom_id=self._ids.leave(game.game_id))

    def _players_with_sides(
        self,
        game: GameRecord,
        *,
        ready_status: bool = False,
        result: bool = False,
    ) -> str:
        lines: list[str] = []
        for player_id in game.player_ids():
            if game.is_dice_team():
                side = game.side_of(player_id)
                team = game.team_label(side) if side is not None else "Team"
                line = f"{self._mention(player_id)} ({team}) · {game.score_for(player_id)}"
            elif game.is_dice():
                line = f"{self._mention(player_id)} · {game.score_for(player_id)}"
            else:
                side = "Heads" if player_id in game.heads_ids else "Tails"
                line = f"{self._mention(player_id)} ({side})"
            if result and game.status is GameStatus.COMPLETED:
                line = f"{line} {self._player_pnl(game, player_id)}"
            elif ready_status:
                waiting = "Ready" if is_house_seat(player_id) or game.is_ready(player_id) else "Waiting..."
                line = f"{line} • {waiting}"
            lines.append(line)
        return "\n".join(lines) or "—"

    def _dice_scoreboard(self, game: GameRecord, scores: dict[str, int] | None = None) -> str:
        if game.is_dice_team():
            return self._dice_team_scoreboard(game, scores)
        source = scores if scores is not None else game.scores
        lines = [
            f"{self._mention(player_id)} · {int(source.get(player_id, 0))}"
            for player_id in game.player_ids()
        ]
        return "\n".join(lines) or "—"

    def _mode_label(self, game: GameRecord) -> str:
        if game.is_dice() or (game.first_to or 1) > 1:
            return f"{game.matchup_label()} · First to {game.first_to or 1}"
        return game.matchup_label()

    def _player_pnl(self, game: GameRecord, player_id: str) -> str:
        return self._signed_usd(game.player_profit_fiat(player_id))

    def _rematch_players(self, game: GameRecord, source: GameRecord) -> str:
        lines: list[str] = []
        for player_id in source.human_player_ids():
            status = "Accepted" if game.has_player(player_id) else "Waiting..."
            if source.is_dice_team():
                side = source.side_of(player_id)
                team = source.team_label(side) if side is not None else "Team"
                lines.append(f"{self._mention(player_id)} ({team}) • {status}")
            elif source.is_dice():
                lines.append(f"{self._mention(player_id)} • {status}")
            else:
                side = "Heads" if player_id in source.heads_ids else "Tails"
                lines.append(f"{self._mention(player_id)} ({side}) • {status}")
        return "\n".join(lines) or "—"

    def _game_title(self, game: GameRecord) -> str:
        return game.display_title()

    def player_joined(self, game: GameRecord, joiner_id: str) -> CasinoPanel:
        mode_label = self._mode_label(game)
        builder = self.builder(
            "Player joined",
            description=(
                f"{self._mention(joiner_id)} sat at **{self._game_title(game)}** ({mode_label}). "
                "The combined client seed updated; the server seed hash and nonce did not."
            ),
        )
        builder.divider()
        builder.field("Wager", self._wager_usd(game))
        if game.server_seed_hash:
            builder.divider()
            builder.field("Server seed hash", f"`{game.server_seed_hash}`")
            builder.field("Client seed", self._client_seed_display(game))
            builder.field("Nonce", str(game.nonce))
        return builder.build()

    def _fair_result_label(self, game: GameRecord) -> str:
        if game.is_dice() and game.winner_ids:
            return f"{self._mention(game.winner_ids[0])} won"
        if game.coin_result is not None:
            return game.coin_result.value.title()
        return "—"

    def _fair_mapping_line(self, game: GameRecord, roll: Decimal | None = None) -> str:
        roll_line = f" This game's number is **{roll:.2f}**." if roll is not None else ""
        if game.game_type is GameType.COINFLIP:
            return f"For coinflip, **0–50 = Heads** and **50–100 = Tails**.{roll_line}"
        return (
            "For dice, ignore the website's 0–100 number. Paste nonce as `gameNonce:rollIndex`, "
            "then turn the HMAC hash into two dice (first 8 hex chars = die A, next 8 = die B, each `mod 6 + 1`)."
        )

    def _fair_mapping_field(self, game: GameRecord) -> str:
        if game.game_type is GameType.COINFLIP:
            return "0–50 = Heads · 50–100 = Tails"
        return "Ignore the 0–100 number · two d6 from HMAC hex"

    def _coinflip_score_line(self, game: GameRecord, *, through: int | None = None) -> str:
        if through is None:
            heads = game.side_score(CoinSide.HEADS)
            tails = game.side_score(CoinSide.TAILS)
        else:
            heads = 0
            tails = 0
            for side in game.flip_series()[:through]:
                if side is CoinSide.HEADS:
                    heads += 1
                else:
                    tails += 1
        return f"**Heads {heads}** – **{tails} Tails**"

    def _coinflip_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the game completes"
        target = game.first_to or 1
        description = (
            f"**{self._game_title(game)}** — first to **{target}**.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown before the first flip. Fingerprint of the hidden server seed.\n"
            "• **Server seed** — revealed when the match ends. SHA-256 of this must equal the hash.\n"
            "• **Client seed** — seated players' `/settings` seeds joined with `:` in seat order.\n"
            "• **Game nonce** — this table's starting counter. Flip 1 uses this nonce, "
            "flip 2 uses nonce + 1, and so on.\n\n"
            "**How to use the verifier website**\n"
            "The site has one **Nonce** box and then shows a number from **0 to 100**.\n"
            "1. Paste **Server seed**, **Server seed hash**, and **Client seed**.\n"
            f"2. In **Nonce**, paste `{game.nonce}` for flip 1"
            + (f", `{game.nonce + 1}` for flip 2, and so on." if target > 1 else ".")
            + "\n"
            "3. **0–50 = Heads** and **50–100 = Tails**.\n"
            f"{self._fair_mapping_line(game)}"
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Flips", self._coinflip_fair_flips(game, revealed))
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _coinflip_fair_flips(self, game: GameRecord, revealed: bool) -> str:
        flips = game.flip_series()
        if not flips:
            return f"No flips yet. Flip 1 uses nonce `{game.nonce}`."
        lines = []
        for index, side in enumerate(flips):
            nonce = game.nonce + index
            extra = ""
            if revealed and game.server_seed:
                roll = self._container.fair.resolve_roll(
                    game.server_seed, game.client_seed, game.nonce, index
                )
                extra = f" · verifier **{roll.roll:.2f}**"
            lines.append(f"Flip {index + 1} · nonce `{nonce}` · **{side.value.title()}**{extra}")
        return "\n".join(lines)

    def _dice_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the match ends"
        description = (
            f"**{self._game_title(game)}** — first to **{game.first_to or 1}**.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown before anyone rolls. Fingerprint of the hidden server seed.\n"
            "• **Server seed** — revealed when the match ends. SHA-256 of this must equal the hash.\n"
            "• **Client seed** — seated players' `/settings` seeds joined with `:` in seat order.\n"
            "• **Game nonce** — this table's counter. It never changes.\n"
            "• **Roll index** — which `/roll` in the match, starting at **0**.\n\n"
            "**How to use the verifier website**\n"
            "The site has one **Nonce** box and then shows a 0–100 number. That 0–100 number is for coinflip, not dice.\n"
            f"1. Paste **Server seed**, **Server seed hash**, and **Client seed**.\n"
            f"2. In **Nonce**, paste `gameNonce:rollIndex`. First roll is `{game.nonce}:0`, "
            f"second is `{game.nonce}:1`, and so on.\n"
            "3. Confirm the HMAC hash. Die **A** is the first 8 hex characters, die **B** is the next 8.\n"
            "4. For each group of 8: convert hex to a number, take remainder after dividing by 6, then add 1. "
            "That gives a die from 1 to 6."
        )
        example = self._dice_fair_example(game, revealed)
        if example:
            description = f"{description}\n\n{example}"
        builder = (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Rolls", self._dice_fair_rolls(game))
            .button("Open verifier", url=self._container.settings.verify_page_url())
        )
        return builder.build()

    def _blackjack_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the hand completes"
        description = (
            f"**{self._game_title(game)}** — player vs house.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when the hand is dealt.\n"
            "• **Server seed** — revealed when the hand ends.\n"
            "• **Client seed** — your `/settings` client seed for this hand.\n"
            "• **Game nonce** — this table's counter.\n"
            "• **Card index** — which card was drawn, starting at **0**.\n\n"
            "**How to replay a card**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:shoe:drawIndex`). First 8 hex characters pick "
            "from the remaining 8-deck shoe (416 cards). Rank is card mod 13 (A,2–10,J,Q,K). Suit is card / 13 (♠♥♦♣)."
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Cards drawn", str(game.blackjack_card_index))
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _limbo_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the round completes"
        target = format_limbo_multiplier(game.limbo_target) if game.limbo_target is not None else "—"
        crash = format_limbo_multiplier(game.limbo_result) if revealed and game.limbo_result is not None else "Hidden"
        description = (
            f"**{self._game_title(game)}** — player vs house.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when you play.\n"
            "• **Server seed** — revealed when the round ends.\n"
            "• **Client seed** — your `/settings` client seed for this round.\n"
            "• **Game nonce** — this round's counter.\n\n"
            "**How to replay the crash**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:limbo`). "
            "Take the first 13 hex characters as an integer `n`. "
            "Crash is `floor(((1 − 0.03) / ((n + 1) / 2^52)) × 100) / 100`, "
            "capped between 1.00 and 1,000,000. You win if crash ≥ target."
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Target", f"{target}x")
            .divider()
            .field("Crash", f"{crash}x")
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _mines_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the round completes"
        mines = ", ".join(str(tile + 1) for tile in game.mines_tiles) if revealed and game.mines_tiles else "Hidden"
        description = (
            f"**{self._game_title(game)}** — {game.mines_count} mines on a 5×5 board.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when the board is dealt.\n"
            "• **Server seed** — revealed when the round ends.\n"
            "• **Client seed** — your `/settings` client seed for this round.\n"
            "• **Game nonce** — this round's counter.\n\n"
            "**How to replay the mines**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:mines:drawIndex`). "
            "For each mine, the first 8 hex characters pick an unused tile from the remaining 25. "
            "Tiles are numbered 1–25, left to right, top to bottom."
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Mines", mines)
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _house_baccarat_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the round completes"
        player = " ".join(card.label for card in game.baccarat_player_cards) if revealed else "Hidden"
        banker = " ".join(card.label for card in game.baccarat_banker_cards) if revealed else "Hidden"
        side = game.baccarat_side.label() if game.baccarat_side is not None else "—"
        description = (
            f"**{self._game_title(game)}** — {side} vs house.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when the round starts.\n"
            "• **Server seed** — revealed when the cards are dealt.\n"
            "• **Client seed** — your `/settings` client seed for this round.\n"
            "• **Game nonce** — this round's counter.\n\n"
            "**How to replay the deal**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:shoe:drawIndex`). "
            "Cards are drawn Player, Banker, Player, Banker, then third cards if punto banco rules require them."
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Player", player)
            .divider()
            .field("Banker", banker)
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _tower_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the round completes"
        bombs = (
            ", ".join(str(tile + 1) for tile in game.tower_layout)
            if revealed and game.tower_layout
            else "Hidden"
        )
        description = (
            f"**{self._game_title(game)}** — {game.tower_tiles} tiles per floor, 8 floors.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when the tower starts.\n"
            "• **Server seed** — revealed when the round ends.\n"
            "• **Client seed** — your `/settings` client seed for this round.\n"
            "• **Game nonce** — this round's counter.\n\n"
            "**How to replay the bombs**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:tower:floorIndex`). "
            f"The first 8 hex characters pick the bomb tile `mod {game.tower_tiles or 4}` on that floor."
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Bombs", bombs)
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _rocket_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the round completes"
        danger = (
            str(game.rocket_danger + 1)
            if revealed and game.rocket_danger >= 0
            else "Hidden"
        )
        description = (
            f"**{self._game_title(game)}** — 20 stages, {game.rocket_difficulty or 'easy'} difficulty.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when the round starts.\n"
            "• **Server seed** — revealed when the round ends.\n"
            "• **Client seed** — your `/settings` client seed for this round.\n"
            "• **Game nonce** — this round's counter.\n\n"
            "**How to replay the fail stage**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:rocket:drawIndex`). "
            "Each draw is `mod (20 - drawIndex)`. The smallest result is the fail stage."
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Fail stage", danger)
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _hilo_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the round completes"
        cards = (
            " ".join(
                hilo_card_label(rank, game.hilo_suits[index] if index < len(game.hilo_suits) else 0)
                for index, rank in enumerate(game.hilo_ranks)
            )
            if revealed and game.hilo_ranks
            else "Hidden"
        )
        description = (
            f"**{self._game_title(game)}** — higher or lower, ranks A–K. One side also wins on a tie.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when the round starts.\n"
            "• **Server seed** — revealed when the round ends.\n"
            "• **Client seed** — your `/settings` client seed for this round.\n"
            "• **Game nonce** — this round's counter.\n\n"
            "**How to replay the cards**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:hilo:cardIndex`). "
            "First 8 hex characters `mod 13 + 1` is rank. Next 8 hex `mod 4` is suit."
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Cards", cards)
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _videopoker_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the round completes"
        cards = (
            " ".join(videopoker_card_label(card) for card in game.poker_cards)
            if revealed and game.poker_cards
            else "Hidden"
        )
        description = (
            f"**{self._game_title(game)}** — Jacks or Better, five cards, one draw.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when the round starts.\n"
            "• **Server seed** — revealed when the round ends.\n"
            "• **Client seed** — your `/settings` client seed for this round.\n"
            "• **Game nonce** — this round's counter.\n\n"
            "**How to replay the shoe**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:videopoker:drawIndex`). "
            "First 8 hex characters pick the next remaining card from a 52-card deck. "
            "The first five cards are dealt; unheld cards are replaced from the next cards in that shoe."
        )
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Hand", cards)
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _target_fair(self, game: GameRecord, revealed: bool) -> CasinoPanel:
        seed = f"`{game.server_seed}`" if revealed and game.server_seed else "Hidden until the draw"
        description = (
            f"**{self._game_title(game)}** — closest to 1–999.\n\n"
            "**What each number means**\n"
            "• **Server seed hash** — shown when the table is listed.\n"
            "• **Server seed** — revealed when the draw completes.\n"
            "• **Client seed** — seated players' `/settings` seeds joined with `:` in seat order.\n"
            "• **Game nonce** — this table's counter.\n\n"
            "**How to replay the draw**\n"
            f"HMAC-SHA256(server_seed, `{game.client_seed}:{game.nonce}:target:0`). "
            "First 8 hex characters, convert to an integer, remainder after dividing by 999, then add 1. "
            "House picks use index **1** instead of **0**."
        )
        draw = str(game.target_number) if revealed and game.target_number is not None else "Hidden"
        return (
            self.builder("Provably fair check", description=description)
            .divider()
            .field("Server seed hash", f"`{game.server_seed_hash}`")
            .divider()
            .field("Server seed", seed)
            .divider()
            .field("Client seed", self._client_seed_display(game))
            .divider()
            .field("Game nonce", str(game.nonce))
            .divider()
            .field("Draw", draw)
            .button("Open verifier", url=self._container.settings.verify_page_url())
            .build()
        )

    def _target_player_lines(self, game: GameRecord, *, reveal: bool = True) -> str:
        lines: list[str] = []
        for player_id in game.player_ids():
            name = self._mention(player_id)
            if game.status is GameStatus.COMPLETED and reveal:
                pick = game.target_picks.get(player_id)
                shown = pick if pick is not None else "—"
                lines.append(f"{name} · **{shown}** · {self._player_balance_change(game, player_id)}")
            elif game.has_target_pick(player_id) or game.status is GameStatus.COMPLETED:
                lines.append(f"{name} · Locked")
            else:
                lines.append(f"{name} · Waiting...")
        if game.status is GameStatus.PENDING:
            open_seats = game.seat_capacity() - len(game.player_ids())
            for _ in range(max(open_seats, 0)):
                lines.append("Open seat")
        return "\n".join(lines) or "—"

    def _target_result_line(self, game: GameRecord) -> str:
        if not game.winner_ids:
            return "Push. Wagers were returned."
        if all(is_house_seat(player_id) for player_id in game.winner_ids):
            return "House was closest."
        return f"{self._mention(game.winner_ids[0])} was closest."

    def _blackjack_dealer_line(self, game: GameRecord, *, cards: list | None = None) -> str:
        shown = game.blackjack_dealer_cards if cards is None else cards
        if not shown:
            return "—"
        hole_hidden = cards is None and game.blackjack_hole_hidden and len(shown) >= 2
        if hole_hidden:
            visible = " ".join(card.label for card in shown[:-1])
            return f"{visible} ??  ·  {shown[0].pip_value if shown[0].rank != 0 else 11}+"
        labels = " ".join(card.label for card in shown)
        return f"{labels}  ·  **{hand_total(shown)}**"

    def _blackjack_player_lines(self, game: GameRecord, *, show_outcome: bool = True) -> str:
        if not game.blackjack_player_hands:
            return "—"
        lines: list[str] = []
        for index, hand in enumerate(game.blackjack_player_hands):
            labels = " ".join(card.label for card in hand.cards) or "—"
            marker = " ←" if game.status is GameStatus.ACTIVE and index == game.blackjack_hand_index else ""
            change = (
                f" · {self._blackjack_hand_change(game, hand)}"
                if show_outcome and hand.outcome
                else ""
            )
            prefix = f"Hand {index + 1} · " if len(game.blackjack_player_hands) > 1 else ""
            lines.append(f"{prefix}{labels}  ·  **{hand_total(hand.cards)}**{change}{marker}")
        return "\n".join(lines)

    def _lamports_usd(self, lamports: int) -> str:
        sol = SolAmount.from_lamports(max(int(lamports), 0))
        quote = self._container.price.peek_cache()
        if quote is None:
            return f"{self._container.math.format_sol(sol)} SOL"
        usd = self._container.math.sol_to_fiat(sol, quote.sol_price("USD"))
        return self._container.math.format_fiat_symbol(usd, "USD")

    async def user_balance_line(self, game: GameRecord, *, conceal_payout: bool = False) -> str:
        return await self._blackjack_balance_line(game, conceal_payout=conceal_payout)

    async def _blackjack_balance_line(self, game: GameRecord, *, conceal_payout: bool = False) -> str:
        try:
            user = await self._container.users.get(game.creator_id)
        except Exception:
            return ""
        if user is None:
            return ""
        lamports = user.sol_balance.lamports
        if conceal_payout:
            lamports -= max(int(game.winner_payout_lamports or 0), 0)
        sol = SolAmount.from_lamports(max(lamports, 0))
        try:
            quote = await self._container.price.get_quote(allow_stale=True)
        except Exception:
            quote = self._container.price.peek_cache()
        if quote is None:
            return f"Balance **{self._container.math.format_sol(sol)} SOL**"
        usd = self._container.math.sol_to_fiat(sol, quote.sol_price("USD"))
        return f"Balance **{self._container.math.format_fiat_symbol(usd, 'USD')}**"

    def _player_balance_change(self, game: GameRecord, player_id: str) -> str:
        quote = self._container.price.peek_cache()
        lamports = game.player_profit_lamports(player_id)
        if quote is None:
            sign = "+" if lamports >= 0 else "-"
            return f"{sign}{self._container.math.format_sol(SolAmount.from_lamports(abs(lamports)))} SOL"
        usd = self._container.math.sol_to_fiat(SolAmount.from_lamports(abs(lamports)), quote.sol_price("USD"))
        return self._signed_usd(usd if lamports >= 0 else -usd)

    def _blackjack_hand_change(self, game: GameRecord, hand) -> str:
        if len(game.blackjack_player_hands) == 1:
            return self._player_balance_change(game, game.creator_id)
        quote = self._container.price.peek_cache()
        lamports = self._blackjack_hand_net_lamports(hand)
        if quote is None:
            sign = "+" if lamports >= 0 else "-"
            return f"{sign}{self._container.math.format_sol(SolAmount.from_lamports(abs(lamports)))} SOL"
        usd = self._container.math.sol_to_fiat(SolAmount.from_lamports(abs(lamports)), quote.sol_price("USD"))
        return self._signed_usd(usd if lamports >= 0 else -usd)

    def _blackjack_hand_net_lamports(self, hand) -> int:
        wager = int(hand.bet_lamports)
        if hand.outcome is BlackjackOutcome.PUSH:
            return 0
        if hand.outcome is BlackjackOutcome.LOSE:
            return -wager
        if hand.outcome is BlackjackOutcome.BLACKJACK:
            return wager + wager // 2
        return wager

    def _vs_house_title(self, game: GameRecord, name: str) -> str:
        if not game.winner_ids:
            return name
        if game.winner_ids == [game.creator_id]:
            return f"✅ {name}"
        return f"❌ {name}"

    def _blackjack_result_line(self, game: GameRecord) -> str:
        if not game.winner_ids:
            return "Push. Wagers were returned."
        if game.winner_ids == [game.creator_id]:
            if any(hand.outcome is BlackjackOutcome.BLACKJACK for hand in game.blackjack_player_hands):
                return f"{self._mention(game.creator_id)} blackjack pays 3:2."
            return f"{self._mention(game.creator_id)} beat the house."
        return "House wins."

    def _dice_fair_rolls(self, game: GameRecord) -> str:
        if not game.dice_rolls:
            return f"No rolls yet. After the first `/roll`, check nonce `{game.nonce}:0`."
        lines = []
        for roll in game.dice_rolls:
            lines.append(
                f"`{roll.roll_index}` {self._mention(roll.player_id)} · "
                f"**{roll.die_a}** + **{roll.die_b}** = **{roll.total}** · "
                f"website nonce `{game.nonce}:{roll.roll_index}`"
            )
        return "\n".join(lines)

    def _dice_fair_example(self, game: GameRecord, revealed: bool) -> str:
        if not revealed or not game.server_seed or not game.dice_rolls:
            return ""
        roll = game.dice_rolls[0]
        fair = self._container.fair.resolve_dice(
            game.server_seed, game.client_seed, game.nonce, roll.roll_index
        )
        hex_a = fair.digest[0:8]
        hex_b = fair.digest[8:16]
        raw_a = int(hex_a, 16)
        raw_b = int(hex_b, 16)
        return (
            f"**Worked example — roll {roll.roll_index}**\n"
            f"Website nonce `{game.nonce}:{roll.roll_index}`.\n"
            f"HMAC `{fair.digest}`\n"
            f"Die A `{hex_a}` → {raw_a} % 6 + 1 = **{fair.die_a}**\n"
            f"Die B `{hex_b}` → {raw_b} % 6 + 1 = **{fair.die_b}**\n"
            f"Total **{fair.total}**, matching **{roll.die_a}** + **{roll.die_b}** on the table."
        )

    def _can_show_call_bot(self, game: GameRecord) -> bool:
        return game.can_call_house_seat(max_house=1, seat=0)

    def _mines_cashout_text(self, game: GameRecord, gems: int) -> str:
        return self._cashout_fiat_text(
            game, mines_payout_lamports(game.bet_amount_lamports, game.mines_count, gems)
        )

    def _cashout_fiat_text(self, game: GameRecord, payout_lamports: int) -> str:
        math = self._container.math
        if game.bet_amount_lamports:
            payout_fiat = (
                game.bet_amount_fiat * Decimal(payout_lamports) / Decimal(game.bet_amount_lamports)
            )
        else:
            payout_fiat = Decimal("0")
        native = math.format_fiat_symbol(payout_fiat, game.currency)
        if game.currency.upper() == "USD" or not game.bet_amount_lamports:
            return native
        payout_usd = game.stake_usd() * Decimal(payout_lamports) / Decimal(game.bet_amount_lamports)
        return f"{native} ({math.format_fiat_symbol(payout_usd, 'USD')})"

    def _multiplier_cashout_label(self, multiplier: str, cashout: str) -> str:
        if cashout:
            return f"**{multiplier}x ({cashout})**"
        return f"**{multiplier}x**"

    def _wager_usd(self, game: GameRecord) -> str:
        math = self._container.math
        native = math.format_fiat_symbol(game.bet_amount_fiat, game.currency)
        if game.currency.upper() == "USD":
            return native
        return f"{native} ({math.format_fiat_symbol(game.stake_usd(), 'USD')})"

    def _winner_line(self, game: GameRecord) -> str:
        mentions = [self._mention(player_id) for player_id in game.winner_ids]
        if not mentions:
            return "Nobody won."
        pot = self._container.math.format_fiat_symbol(self._pot_after_fee_fiat(game), "USD")
        if len(mentions) == 1:
            return f"{mentions[0]} has won the match."
        return f"{' & '.join(mentions)} have won the match."

    def _pot_after_fee_fiat(self, game: GameRecord) -> Decimal:
        cents = int((game.bet_amount_fiat / _FIAT_CENTS).to_integral_value(rounding=ROUND_DOWN))
        total_cents = cents * max(len(game.player_ids()), 1)
        fee_cents = total_cents * self._container.settings.house_fee_bps // 10_000
        return Decimal(total_cents - fee_cents) / Decimal(100)

    def _add_dice_teams(
        self,
        builder: EmbedBuilder,
        game: GameRecord,
        *,
        ready_status: bool = False,
        result: bool = False,
        pad_open: bool = True,
        scores: dict[str, int] | None = None,
    ) -> EmbedBuilder:
        source = scores if scores is not None else game.scores
        show_score = game.status is not GameStatus.PENDING or scores is not None
        for side in (CoinSide.HEADS, CoinSide.TAILS):
            members = game.ids_for(side)
            score = int(source.get(members[0], 0)) if members else 0
            title = f"{game.team_label(side)} · {score}" if show_score else game.team_label(side)
            builder.field(
                title,
                self._side_list(
                    game,
                    side,
                    ready_status=ready_status,
                    result=result,
                    pad_open=pad_open,
                ),
            )
        return builder

    def _dice_team_scoreboard(self, game: GameRecord, scores: dict[str, int] | None = None) -> str:
        source = scores if scores is not None else game.scores
        lines: list[str] = []
        for side in (CoinSide.HEADS, CoinSide.TAILS):
            members = game.ids_for(side)
            score = int(source.get(members[0], 0)) if members else 0
            names = ", ".join(self._mention(player_id) for player_id in members) or "—"
            lines.append(f"**{game.team_label(side)} · {score}** — {names}")
        return "\n".join(lines) or "—"

    def _add_coinflip_sides(
        self,
        builder: EmbedBuilder,
        game: GameRecord,
        *,
        ready_status: bool = False,
        result: bool = False,
        pad_open: bool = True,
        conceal_score: bool = False,
    ) -> EmbedBuilder:
        show_score = not conceal_score and (result or game.status is not GameStatus.PENDING)
        for side in (CoinSide.HEADS, CoinSide.TAILS):
            title = side.value.title()
            if show_score:
                title = f"{title} · {game.side_score(side)}"
            builder.field(
                title,
                self._side_list(
                    game,
                    side,
                    ready_status=ready_status,
                    result=result,
                    pad_open=pad_open,
                ),
            )
        return builder

    def _side_list(
        self,
        game: GameRecord,
        side: CoinSide,
        *,
        ready_status: bool = False,
        result: bool = False,
        pad_open: bool = True,
    ) -> str:
        lines: list[str] = []
        for player_id in game.ids_for(side):
            line = self._mention(player_id)
            if result and game.status is GameStatus.COMPLETED:
                line = f"{line} {self._player_pnl(game, player_id)}"
            elif ready_status:
                waiting = "Ready" if is_house_seat(player_id) or game.is_ready(player_id) else "Waiting..."
                line = f"{line} • {waiting}"
            lines.append(line)
        if pad_open:
            open_seats = game.seats_per_side() - len(lines)
            lines.extend(["—"] * max(open_seats, 0))
        return "\n".join(lines) or "—"

    def _rain_description(self, rain: RainRecord) -> str:
        math = self._container.math
        pot = math.format_fiat_symbol(rain.amount_fiat, rain.currency)
        who = self._mention(rain.creator_id)
        joiners = rain.joiner_count()
        if rain.status is RainStatus.COMPLETED:
            share = self._rain_share_fiat(rain)
            share_text = math.format_fiat_symbol(share, rain.currency) if share is not None else pot
            if joiners == 1:
                return f"{who} started a rain of **{pot}**. **1** joined and received **{share_text}**."
            return (
                f"{who} started a rain of **{pot}**. **{joiners}** joined "
                f"and each received **{share_text}**."
            )
        if rain.status is RainStatus.REFUNDED:
            return f"{who} started a rain of **{pot}**. **0** joined, so the pot was returned."
        if rain.status is RainStatus.SETTLING:
            return f"{who} started a rain of **{pot}**. **{joiners}** joined. Settling."
        return (
            f"{who} started a rain of **{pot}**. **{joiners}** joined so far. "
            "Click Join for an equal share when the timer ends."
        )

    def _rain_share_fiat(self, rain: RainRecord) -> Decimal | None:
        if not rain.joiner_ids or not rain.amount_lamports:
            return None
        if rain.payouts_lamports:
            lamports = rain.payouts_lamports.get(rain.joiner_ids[0], 0)
            return rain.amount_fiat * Decimal(lamports) / Decimal(rain.amount_lamports)
        return rain.amount_fiat / Decimal(len(rain.joiner_ids))

    def _mention(self, player_id: str) -> str:
        if is_house_seat(player_id):
            return "**House**"
        return f"<@{player_id}>"

    def _channel(self, channel_id: str | None) -> str:
        return f"<#{channel_id}>" if channel_id else "Not set"

    def _role(self, role_id: str | None) -> str:
        return f"<@&{role_id}>" if role_id else "Not set"
