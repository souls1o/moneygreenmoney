from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from casino.domain.enums import BaccaratStatus, GameStatus, JackpotStatus, TransactionType, WagerRaceStatus
from casino.domain.investor import equity_lamports
from casino.domain.invite import InviteJoinRecord
from casino.domain.records import (
    GameRecord,
    HouseStatsReport,
    HOUSE_USER_ID,
    HouseTreasuryRecord,
    BaccaratRecord,
    JackpotRecord,
    TimeframeStats,
    TransactionRecord,
    WagerRaceRecord,
    is_house_seat,
)
from casino.logging.logger import get_logger
from casino.repositories.game_repository import GameRepository
from casino.repositories.house_repository import HouseRepository
from casino.repositories.baccarat_repository import BaccaratRepository
from casino.repositories.jackpot_repository import JackpotRepository
from casino.repositories.transaction_repository import TransactionRepository
from casino.repositories.invite_repository import InviteRepository
from casino.repositories.wager_race_repository import WagerRaceRepository
from casino.services.price_service import PriceService
from casino.solana_client.rpc import SolanaRpcGateway
from casino.utils.clock import Clock, DateTimeNormalizer


@dataclass(frozen=True, slots=True)
class HouseStatWindow:
    """Named lookback used by house analytics. `delta=None` means all time."""

    label: str
    delta: timedelta | None


HOUSE_STAT_WINDOWS: tuple[HouseStatWindow, ...] = (
    HouseStatWindow("Last 24 hours", timedelta(hours=24)),
    HouseStatWindow("Last 7 days", timedelta(days=7)),
    HouseStatWindow("Last 30 days", timedelta(days=30)),
    HouseStatWindow("All time", None),
)


class HouseStatsCalculator:
    """Pure aggregation of completed games into timeframe house stats."""

    def __init__(self, normalizer: DateTimeNormalizer | None = None) -> None:
        self._normalizer = normalizer or DateTimeNormalizer()

    def report(
        self,
        *,
        games: Sequence[GameRecord],
        open_tables: int,
        treasury: HouseTreasuryRecord,
        sol_price_usd: Decimal,
        now: datetime,
        windows: Sequence[HouseStatWindow] = HOUSE_STAT_WINDOWS,
        super_wallet_lamports: int = 0,
        jackpots: Sequence[JackpotRecord] = (),
        baccarats: Sequence[BaccaratRecord] = (),
        transactions: Sequence[TransactionRecord] = (),
        wager_races: Sequence[WagerRaceRecord] = (),
        invites: Sequence[InviteJoinRecord] = (),
        affiliates: Sequence[TransactionRecord] = (),
        invite_payouts: Sequence[TransactionRecord] = (),
        rank_rewards: Sequence[TransactionRecord] = (),
    ) -> HouseStatsReport:
        aware_now = self._require_utc(now)
        pool = treasury.pool_shares()
        investor_pool = equity_lamports(treasury.investor_shares, treasury.sol_balance_lamports, pool)
        founder_pool = (
            equity_lamports(treasury.founder_shares, treasury.sol_balance_lamports, pool)
            if pool
            else treasury.sol_balance_lamports
        )
        return HouseStatsReport(
            house_balance_lamports=treasury.sol_balance_lamports,
            super_wallet_lamports=super_wallet_lamports,
            lifetime_fees_lamports=treasury.total_fees_collected_lamports,
            open_tables=open_tables,
            sol_price_usd=sol_price_usd,
            timeframes=tuple(
                self.for_window(
                    games,
                    jackpots,
                    transactions,
                    window=window,
                    now=aware_now,
                    baccarats=baccarats,
                    wager_races=wager_races,
                    invites=invites,
                    affiliates=affiliates,
                    invite_payouts=invite_payouts,
                    rank_rewards=rank_rewards,
                )
                for window in windows
            ),
            founder_shares=treasury.founder_shares,
            investor_shares=treasury.investor_shares,
            founder_pool_lamports=founder_pool,
            investor_pool_lamports=investor_pool,
        )

    def for_window(
        self,
        games: Sequence[GameRecord],
        jackpots: Sequence[JackpotRecord] = (),
        transactions: Sequence[TransactionRecord] = (),
        *,
        window: HouseStatWindow,
        now: datetime,
        baccarats: Sequence[BaccaratRecord] = (),
        wager_races: Sequence[WagerRaceRecord] = (),
        invites: Sequence[InviteJoinRecord] = (),
        affiliates: Sequence[TransactionRecord] = (),
        invite_payouts: Sequence[TransactionRecord] = (),
        rank_rewards: Sequence[TransactionRecord] = (),
    ) -> TimeframeStats:
        since = None if window.delta is None else now - window.delta
        selected = [game for game in games if self._in_window(game, since=since, now=now)]
        selected_jackpots = [
            jackpot for jackpot in jackpots if self._jackpot_in_window(jackpot, since=since, now=now)
        ]
        selected_baccarat = [
            table for table in baccarats if self._baccarat_in_window(table, since=since, now=now)
        ]
        selected_races = [
            race for race in wager_races if self._race_in_window(race, since=since, now=now)
        ]
        unique_players: set[str] = set()
        volume_lamports = 0
        volume_usd = Decimal("0")
        fees_lamports = 0
        fees_usd = Decimal("0")
        call_bot_games = 0
        house_wagered = 0
        house_payout = 0
        house_net = 0
        house_games_pnl_usd = Decimal("0")
        for game in selected:
            human_volume = game.human_volume_lamports()
            volume_lamports += human_volume
            if game.bet_amount_lamports:
                volume_usd += game.stake_usd() * Decimal(human_volume) / Decimal(game.bet_amount_lamports)
            unique_players.update(game.human_player_ids())
            fees_lamports += game.house_fee_lamports
            fees_usd += game.house_fee_usd
            pnl = game.house_game_pnl_lamports()
            house_net += game.house_fee_lamports + pnl
            if game.is_vs_house():
                house_games_pnl_usd += game.house_game_pnl_fiat()
            if game.is_vs_house() or not any(is_house_seat(player_id) for player_id in game.player_ids()):
                continue
            call_bot_games += 1
            house_seats = [player_id for player_id in game.player_ids() if is_house_seat(player_id)]
            house_wagered += sum(game.wager_for(player_id).lamports for player_id in house_seats)
            house_payout += game.house_gross_payout_lamports()
        for jackpot in selected_jackpots:
            volume_lamports += jackpot.pot_lamports()
            unique_players.update(jackpot.player_ids())
            fees_lamports += int(jackpot.house_fee_lamports)
            house_net += int(jackpot.house_fee_lamports)
        for table in selected_baccarat:
            volume_lamports += table.pot_lamports()
            unique_players.update(table.player_ids())
            house_net += int(table.house_pnl_lamports)
        wager_race_lamports = 0
        for race in selected_races:
            paid = race.payout_lamports()
            wager_race_lamports += paid
            house_net -= paid
        invite_lamports = 0
        if invite_payouts:
            for payout in invite_payouts:
                if payout.user_id in {None, HOUSE_USER_ID}:
                    continue
                if payout.type is not TransactionType.INVITE:
                    continue
                if not self._tx_in_window(payout, since=since, now=now):
                    continue
                invite_lamports += int(payout.amount_lamports)
                house_net -= int(payout.amount_lamports)
        else:
            for join in invites:
                if not join.is_paid() or not self._resolved_in_window(join.paid_at, since=since, now=now):
                    continue
                invite_lamports += int(join.payout_lamports)
                house_net -= int(join.payout_lamports)
        affiliate_lamports = 0
        for payout in affiliates:
            if payout.user_id in {None, HOUSE_USER_ID}:
                continue
            if payout.type is not TransactionType.AFFILIATE:
                continue
            if not self._tx_in_window(payout, since=since, now=now):
                continue
            affiliate_lamports += int(payout.amount_lamports)
            house_net -= int(payout.amount_lamports)
        rank_reward_lamports = 0
        for payout in rank_rewards:
            if payout.user_id in {None, HOUSE_USER_ID}:
                continue
            if payout.type is not TransactionType.WAGER_RANK:
                continue
            if not self._tx_in_window(payout, since=since, now=now):
                continue
            rank_reward_lamports += int(payout.amount_lamports)
            house_net -= int(payout.amount_lamports)
        deposits_usd = Decimal("0")
        withdrawals_usd = Decimal("0")
        for tx in transactions:
            if tx.user_id in {None, HOUSE_USER_ID}:
                continue
            if not self._tx_in_window(tx, since=since, now=now):
                continue
            amount = tx.amount_usd if tx.amount_usd else Decimal("0")
            if tx.type is TransactionType.DEPOSIT:
                deposits_usd += amount
            elif tx.type is TransactionType.WITHDRAWAL:
                withdrawals_usd += amount
        return TimeframeStats(
            label=window.label,
            games_completed=len(selected) + len(selected_jackpots) + len(selected_baccarat),
            unique_players=len(unique_players),
            volume_lamports=volume_lamports,
            volume_usd=volume_usd,
            fees_lamports=fees_lamports,
            fees_usd=fees_usd,
            call_bot_games=call_bot_games,
            house_wagered_lamports=house_wagered,
            house_payout_lamports=house_payout,
            house_net_lamports=house_net,
            deposits_usd=deposits_usd,
            withdrawals_usd=withdrawals_usd,
            house_games_pnl_usd=house_games_pnl_usd,
            wager_race_lamports=wager_race_lamports,
            invite_lamports=invite_lamports,
            affiliate_lamports=affiliate_lamports,
            rank_reward_lamports=rank_reward_lamports,
        )

    def _in_window(self, game: GameRecord, *, since: datetime | None, now: datetime) -> bool:
        if game.status is not GameStatus.COMPLETED:
            return False
        return self._resolved_in_window(game.resolved_at, since=since, now=now)

    def _tx_in_window(self, tx: TransactionRecord, *, since: datetime | None, now: datetime) -> bool:
        return self._resolved_in_window(tx.created_at, since=since, now=now)

    def _jackpot_in_window(
        self, jackpot: JackpotRecord, *, since: datetime | None, now: datetime
    ) -> bool:
        if jackpot.status is not JackpotStatus.COMPLETED:
            return False
        return self._resolved_in_window(jackpot.resolved_at, since=since, now=now)

    def _baccarat_in_window(
        self, table: BaccaratRecord, *, since: datetime | None, now: datetime
    ) -> bool:
        if table.status is not BaccaratStatus.COMPLETED:
            return False
        return self._resolved_in_window(table.resolved_at, since=since, now=now)

    def _race_in_window(
        self, race: WagerRaceRecord, *, since: datetime | None, now: datetime
    ) -> bool:
        if race.status is not WagerRaceStatus.COMPLETED:
            return False
        return self._resolved_in_window(race.settled_at, since=since, now=now)

    def _resolved_in_window(
        self, resolved_at: datetime | None, *, since: datetime | None, now: datetime
    ) -> bool:
        resolved = self._normalizer.to_utc(resolved_at)
        if resolved is None:
            return False
        if resolved > now:
            return False
        if since is None:
            return True
        return resolved >= since

    def _require_utc(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class HouseStatsService:
    def __init__(
        self,
        game_repository: GameRepository,
        house_repository: HouseRepository,
        price_service: PriceService,
        clock: Clock,
        rpc: SolanaRpcGateway | None = None,
        calculator: HouseStatsCalculator | None = None,
        jackpot_repository: JackpotRepository | None = None,
        baccarat_repository: BaccaratRepository | None = None,
        transaction_repository: TransactionRepository | None = None,
        wager_race_repository: WagerRaceRepository | None = None,
        invite_repository: InviteRepository | None = None,
    ) -> None:
        self._games = game_repository
        self._house = house_repository
        self._prices = price_service
        self._clock = clock
        self._rpc = rpc
        self._calculator = calculator or HouseStatsCalculator()
        self._jackpots = jackpot_repository
        self._baccarat = baccarat_repository
        self._transactions = transaction_repository
        self._wager_races = wager_race_repository
        self._invites = invite_repository
        self._logger = get_logger("casino.house_stats")
        self._snapshot_lock = asyncio.Lock()
        self._cached_report: HouseStatsReport | None = None
        self._cached_at = 0.0
        self._cache_ttl_seconds = 15.0
        self._rpc_timeout_seconds = 8.0

    async def snapshot(self) -> HouseStatsReport:
        async with self._snapshot_lock:
            now = time.monotonic()
            if self._cached_report is not None and now - self._cached_at < self._cache_ttl_seconds:
                return self._cached_report
            report = await self._load_snapshot()
            self._cached_report = report
            self._cached_at = time.monotonic()
            return report

    async def _load_snapshot(self) -> HouseStatsReport:
        treasury = await self._house.get()
        games = await self._games.list_completed_since(treasury.stats_reset_at)
        jackpots: list[JackpotRecord] = []
        if self._jackpots is not None:
            jackpots = await self._jackpots.list_completed_since(treasury.stats_reset_at)
        baccarats: list[BaccaratRecord] = []
        if self._baccarat is not None:
            baccarats = await self._baccarat.list_completed_since(treasury.stats_reset_at)
        transactions: list[TransactionRecord] = []
        if self._transactions is not None:
            transactions = await self._transactions.list_player_flows_since(treasury.stats_reset_at)
        wager_races: list[WagerRaceRecord] = []
        if self._wager_races is not None:
            wager_races = await self._wager_races.list_completed_since(treasury.stats_reset_at)
        invites: list[InviteJoinRecord] = []
        if self._invites is not None:
            invites = await self._invites.list_paid_since(treasury.stats_reset_at)
        affiliates: list[TransactionRecord] = []
        invite_payouts: list[TransactionRecord] = []
        rank_rewards: list[TransactionRecord] = []
        if self._transactions is not None:
            affiliates = await self._transactions.list_affiliate_payouts_since(treasury.stats_reset_at)
            invite_payouts = await self._transactions.list_invite_payouts_since(treasury.stats_reset_at)
            rank_rewards = await self._transactions.list_wager_rank_payouts_since(treasury.stats_reset_at)
        quote = await self._prices.get_quote(allow_stale=True)
        open_tables = await self._games.count_open()
        super_wallet_lamports = await self._super_wallet_balance()
        now = self._clock.now()
        sol_price_usd = quote.sol_price("USD")
        return await asyncio.to_thread(
            self._calculator.report,
            games=games,
            open_tables=open_tables,
            treasury=treasury,
            sol_price_usd=sol_price_usd,
            now=now,
            super_wallet_lamports=super_wallet_lamports,
            jackpots=jackpots,
            baccarats=baccarats,
            transactions=transactions,
            wager_races=wager_races,
            invites=invites,
            affiliates=affiliates,
            invite_payouts=invite_payouts,
            rank_rewards=rank_rewards,
        )

    async def _super_wallet_balance(self) -> int:
        if self._rpc is None or not self._rpc.super_address:
            return 0
        try:
            return await asyncio.wait_for(
                self._rpc.get_balance(self._rpc.super_address),
                timeout=self._rpc_timeout_seconds,
            )
        except Exception:
            self._logger.exception("super_wallet_balance_failed")
            return 0
