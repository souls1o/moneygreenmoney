from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from casino.domain.enums import (
    CoinSide,
    GameStatus,
    GameType,
    JackpotStatus,
    TransactionStatus,
    TransactionType,
    WagerRaceStatus,
)
from casino.domain.invite import InviteJoinRecord, InviteJoinStatus
from casino.domain.records import (
    HOUSE_USER_ID,
    GameRecord,
    HouseTreasuryRecord,
    JackpotRecord,
    TransactionRecord,
    WagerRaceRecord,
)
from casino.services.house_stats_service import HouseStatsCalculator, HouseStatsService
from casino.utils.money import SolAmount
from tests.conftest import FrozenClock, StubPriceService
from tests.fakes import MemoryGameRepository, MemoryHouseRepository


def _game(
    *,
    game_id: str,
    resolved_at: datetime,
    bet_lamports: int = 1_000_000_000,
    bet_fiat: str = "10",
    heads: list[str],
    tails: list[str],
    winners: list[str],
    fee_lamports: int = 120_000_000,
    fee_usd: str = "1.20",
    payout_lamports: int = 1_880_000_000,
    status: GameStatus = GameStatus.COMPLETED,
) -> GameRecord:
    return GameRecord(
        game_id=game_id,
        status=status,
        creator_id=heads[0] if heads else tails[0],
        bet_amount_lamports=bet_lamports,
        currency="USD",
        bet_amount_fiat=Decimal(bet_fiat),
        game_type=GameType.COINFLIP,
        heads_ids=list(heads),
        tails_ids=list(tails),
        winner_id=winners[0] if winners else None,
        winner_ids=list(winners),
        winner_side=CoinSide.HEADS if winners and winners[0] in heads else CoinSide.TAILS,
        house_fee_lamports=fee_lamports,
        house_fee_usd=Decimal(fee_usd),
        winner_payout_lamports=payout_lamports,
        per_winner_payout_lamports=payout_lamports,
        coin_result=CoinSide.HEADS if winners and winners[0] in heads else CoinSide.TAILS,
        resolved_at=resolved_at,
        created_at=resolved_at,
    )


class TestHouseStatsCalculator:
    def test_splits_games_by_timeframe_and_includes_call_bot_net(self) -> None:
        now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)
        recent = _game(
            game_id="recent",
            resolved_at=now - timedelta(hours=2),
            heads=["p1"],
            tails=["p2"],
            winners=["p1"],
        )
        week = _game(
            game_id="week",
            resolved_at=now - timedelta(days=3),
            heads=["p3"],
            tails=[HOUSE_USER_ID],
            winners=[HOUSE_USER_ID],
            fee_lamports=0,
            fee_usd="0",
        )
        old = _game(
            game_id="old",
            resolved_at=now - timedelta(days=40),
            heads=["p4"],
            tails=["p5"],
            winners=["p5"],
        )
        pending = _game(
            game_id="open",
            resolved_at=now,
            heads=["p6"],
            tails=[],
            winners=[],
            status=GameStatus.PENDING,
        )
        report = HouseStatsCalculator().report(
            games=[recent, week, old, pending],
            open_tables=2,
            treasury=HouseTreasuryRecord(sol_balance_lamports=5_000_000_000, total_fees_collected_lamports=360_000_000),
            sol_price_usd=Decimal("100"),
            now=now,
        )
        assert report.house_balance_lamports == 5_000_000_000
        assert report.super_wallet_lamports == 0
        assert report.open_tables == 2
        by_label = {window.label: window for window in report.timeframes}

        day = by_label["Last 24 hours"]
        assert day.games_completed == 1
        assert day.unique_players == 2
        assert day.volume_lamports == 2_000_000_000
        assert day.volume_usd == Decimal("20")
        assert day.fees_lamports == 120_000_000
        assert day.call_bot_games == 0
        assert day.house_net_lamports == 120_000_000

        seven = by_label["Last 7 days"]
        assert seven.games_completed == 2
        assert seven.call_bot_games == 1
        assert seven.fees_lamports == 120_000_000
        assert seven.house_wagered_lamports == 1_000_000_000
        assert seven.house_payout_lamports == 2_000_000_000
        assert seven.house_net_lamports == 120_000_000 + 2_000_000_000 - 1_000_000_000

        month = by_label["Last 30 days"]
        assert month.games_completed == 2

        all_time = by_label["All time"]
        assert all_time.games_completed == 3
        assert all_time.unique_players == 5
        assert all_time.fees_lamports == 240_000_000

    def test_vs_house_uses_cashout_not_even_money(self) -> None:
        now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)
        mines_win = GameRecord(
            game_id="mines-win",
            status=GameStatus.COMPLETED,
            creator_id="p1",
            bet_amount_lamports=50_000_000,
            currency="USD",
            bet_amount_fiat=Decimal("5"),
            bet_amount_usd=Decimal("5"),
            player_wager_lamports={"p1": 50_000_000},
            game_type=GameType.MINES,
            heads_ids=["p1"],
            tails_ids=[HOUSE_USER_ID],
            house_seat_ids=[HOUSE_USER_ID],
            winner_ids=["p1"],
            winner_id="p1",
            winner_payout_lamports=200_000_000,
            per_winner_payout_lamports=200_000_000,
            resolved_at=now,
        )
        mines_loss = GameRecord(
            game_id="mines-loss",
            status=GameStatus.COMPLETED,
            creator_id="p2",
            bet_amount_lamports=50_000_000,
            currency="USD",
            bet_amount_fiat=Decimal("5"),
            bet_amount_usd=Decimal("5"),
            player_wager_lamports={"p2": 50_000_000},
            game_type=GameType.MINES,
            heads_ids=["p2"],
            tails_ids=[HOUSE_USER_ID],
            house_seat_ids=[HOUSE_USER_ID],
            winner_ids=[HOUSE_USER_ID],
            winner_id=HOUSE_USER_ID,
            winner_payout_lamports=0,
            resolved_at=now,
        )
        jackpot = JackpotRecord(
            jackpot_id="jp1",
            status=JackpotStatus.COMPLETED,
            guild_id="1",
            opener_id="p1",
            entries_lamports={"p1": 100_000_000, "p3": 100_000_000},
            winner_id="p1",
            winner_payout_lamports=194_000_000,
            house_fee_lamports=6_000_000,
            resolved_at=now,
        )
        report = HouseStatsCalculator().report(
            games=[mines_win, mines_loss],
            open_tables=0,
            treasury=HouseTreasuryRecord(sol_balance_lamports=0),
            sol_price_usd=Decimal("100"),
            now=now,
            jackpots=[jackpot],
            transactions=[
                TransactionRecord(
                    transaction_id="d1",
                    type=TransactionType.DEPOSIT,
                    status=TransactionStatus.CONFIRMED,
                    amount_lamports=100_000_000,
                    amount_usd=Decimal("12.50"),
                    user_id="p1",
                    created_at=now,
                ),
                TransactionRecord(
                    transaction_id="w1",
                    type=TransactionType.WITHDRAWAL,
                    status=TransactionStatus.CONFIRMED,
                    amount_lamports=40_000_000,
                    amount_usd=Decimal("4.00"),
                    user_id="p2",
                    created_at=now,
                ),
                TransactionRecord(
                    transaction_id="house-d",
                    type=TransactionType.DEPOSIT,
                    status=TransactionStatus.CONFIRMED,
                    amount_lamports=1_000_000_000,
                    amount_usd=Decimal("100"),
                    user_id=HOUSE_USER_ID,
                    created_at=now,
                ),
            ],
        )
        day = report.timeframes[0]
        assert mines_win.house_game_pnl_lamports() == 50_000_000 - 200_000_000
        assert mines_loss.house_game_pnl_lamports() == 50_000_000
        assert day.call_bot_games == 0
        assert day.volume_lamports == 50_000_000 + 50_000_000 + 200_000_000
        assert day.fees_lamports == 6_000_000
        assert day.house_net_lamports == (50_000_000 - 200_000_000) + 50_000_000 + 6_000_000
        assert day.games_completed == 3
        assert day.unique_players == 3
        assert day.house_games_pnl_usd == Decimal("-10")
        assert day.deposits_usd == Decimal("12.50")
        assert day.withdrawals_usd == Decimal("4.00")
        assert day.wager_race_lamports == 0

    def test_house_net_subtracts_settled_wager_race_payouts(self) -> None:
        now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)
        game = _game(
            game_id="fee-game",
            resolved_at=now - timedelta(hours=2),
            heads=["p1"],
            tails=["p2"],
            winners=["p1"],
        )
        settled = WagerRaceRecord(
            race_id="wr-week",
            guild_id="1",
            status=WagerRaceStatus.COMPLETED,
            payouts_lamports={"p1": 50_000_000, "p2": 25_000_000},
            settled_at=now - timedelta(hours=1),
        )
        old_race = WagerRaceRecord(
            race_id="wr-old",
            guild_id="1",
            status=WagerRaceStatus.COMPLETED,
            payouts_lamports={"p3": 90_000_000},
            settled_at=now - timedelta(days=10),
        )
        open_race = WagerRaceRecord(
            race_id="wr-open",
            guild_id="1",
            status=WagerRaceStatus.OPEN,
            payouts_lamports={"p4": 10_000_000},
            settled_at=now,
        )
        report = HouseStatsCalculator().report(
            games=[game],
            open_tables=0,
            treasury=HouseTreasuryRecord(sol_balance_lamports=0),
            sol_price_usd=Decimal("100"),
            now=now,
            wager_races=[settled, old_race, open_race],
        )
        day = report.timeframes[0]
        assert day.house_net_lamports == 120_000_000 - 75_000_000
        assert day.wager_race_lamports == 75_000_000
        week = report.timeframes[1]
        assert week.wager_race_lamports == 75_000_000
        month = report.timeframes[2]
        assert month.wager_race_lamports == 165_000_000
        assert month.house_net_lamports == 120_000_000 - 165_000_000

    def test_invite_payouts_reduce_house_net(self) -> None:
        now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)
        paid = InviteJoinRecord(
            guild_id="1",
            invitee_id="invitee",
            inviter_id="inviter",
            invite_code="abc",
            status=InviteJoinStatus.PAID,
            payout_lamports=2_500_000,
            paid_at=now - timedelta(hours=2),
        )
        pending = InviteJoinRecord(
            guild_id="1",
            invitee_id="pending",
            inviter_id="inviter",
            invite_code="abc",
            status=InviteJoinStatus.JOINED,
            payout_lamports=2_500_000,
        )
        report = HouseStatsCalculator().report(
            games=[],
            open_tables=0,
            treasury=HouseTreasuryRecord(sol_balance_lamports=0),
            sol_price_usd=Decimal("100"),
            now=now,
            invites=[paid, pending],
        )
        day = report.timeframes[0]
        assert day.invite_lamports == 2_500_000
        assert day.house_net_lamports == -2_500_000

    def test_invite_transactions_reduce_house_net(self) -> None:
        now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)
        paid = TransactionRecord(
            transaction_id="inv-1",
            type=TransactionType.INVITE,
            status=TransactionStatus.CONFIRMED,
            amount_lamports=2_000_000,
            amount_usd=Decimal("0.20"),
            user_id="inviter",
            created_at=now - timedelta(hours=1),
        )
        house_debit = TransactionRecord(
            transaction_id="inv-house",
            type=TransactionType.INVITE,
            status=TransactionStatus.CONFIRMED,
            amount_lamports=2_000_000,
            amount_usd=Decimal("0.20"),
            user_id=HOUSE_USER_ID,
            created_at=now - timedelta(hours=1),
        )
        join = InviteJoinRecord(
            guild_id="1",
            invitee_id="invitee",
            inviter_id="inviter",
            invite_code="abc",
            status=InviteJoinStatus.PAID,
            payout_lamports=2_000_000,
            paid_at=now - timedelta(hours=1),
        )
        report = HouseStatsCalculator().report(
            games=[],
            open_tables=0,
            treasury=HouseTreasuryRecord(sol_balance_lamports=0),
            sol_price_usd=Decimal("100"),
            now=now,
            invites=[join],
            invite_payouts=[paid, house_debit],
        )
        day = report.timeframes[0]
        assert day.invite_lamports == 2_000_000
        assert day.house_net_lamports == -2_000_000

    def test_affiliate_payouts_reduce_house_net(self) -> None:
        now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)
        paid = TransactionRecord(
            transaction_id="aff-1",
            type=TransactionType.AFFILIATE,
            status=TransactionStatus.CONFIRMED,
            amount_lamports=75_000,
            amount_usd=Decimal("0.0075"),
            user_id="ref",
            created_at=now - timedelta(hours=1),
        )
        house_debit = TransactionRecord(
            transaction_id="aff-house",
            type=TransactionType.AFFILIATE,
            status=TransactionStatus.CONFIRMED,
            amount_lamports=75_000,
            amount_usd=Decimal("0.0075"),
            user_id=HOUSE_USER_ID,
            created_at=now - timedelta(hours=1),
        )
        report = HouseStatsCalculator().report(
            games=[],
            open_tables=0,
            treasury=HouseTreasuryRecord(sol_balance_lamports=0),
            sol_price_usd=Decimal("100"),
            now=now,
            affiliates=[paid, house_debit],
        )
        day = report.timeframes[0]
        assert day.affiliate_lamports == 75_000
        assert day.house_net_lamports == -75_000


@pytest.mark.asyncio
async def test_house_stats_service_reads_treasury_and_games() -> None:
    clock = FrozenClock(datetime(2026, 9, 7, 12, 0, tzinfo=UTC))
    games = MemoryGameRepository()
    house = MemoryHouseRepository()
    house.record.sol_balance_lamports = SolAmount.parse("3").lamports
    house.record.total_fees_collected_lamports = SolAmount.parse("0.12").lamports
    await games.insert(
        _game(
            game_id="done",
            resolved_at=clock.now(),
            heads=["p1"],
            tails=["p2"],
            winners=["p1"],
        )
    )
    await games.insert(
        _game(
            game_id="waiting",
            resolved_at=clock.now(),
            heads=["p3"],
            tails=[],
            winners=[],
            status=GameStatus.PENDING,
        )
    )
    class StubRpc:
        super_address = "Super11111111111111111111111111111111112"

        async def get_balance(self, address: str) -> int:
            assert address == self.super_address
            return SolAmount.parse("7.5").lamports

    service = HouseStatsService(games, house, StubPriceService(Decimal("100")), clock, StubRpc())  # type: ignore[arg-type]
    report = await service.snapshot()
    assert report.house_balance_lamports == SolAmount.parse("3").lamports
    assert report.super_wallet_lamports == SolAmount.parse("7.5").lamports
    assert report.open_tables == 1
    all_time = report.timeframes[-1]
    assert all_time.label == "All time"
    assert all_time.games_completed == 1
    assert all_time.volume_usd == Decimal("20")
    cached = await service.snapshot()
    assert cached is report


@pytest.mark.asyncio
async def test_house_stats_super_wallet_timeout_returns_zero() -> None:
    clock = FrozenClock(datetime(2026, 9, 7, 12, 0, tzinfo=UTC))
    games = MemoryGameRepository()
    house = MemoryHouseRepository()

    class SlowRpc:
        super_address = "Super11111111111111111111111111111111112"

        async def get_balance(self, address: str) -> int:
            await __import__("asyncio").sleep(30)
            return 1

    service = HouseStatsService(games, house, StubPriceService(Decimal("100")), clock, SlowRpc())  # type: ignore[arg-type]
    service._cache_ttl_seconds = 0
    service._rpc_timeout_seconds = 0.05
    report = await service.snapshot()
    assert report.super_wallet_lamports == 0


def test_house_winner_share_is_the_full_pot_half() -> None:
    now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)
    game = _game(
        game_id="house-win",
        resolved_at=now,
        bet_fiat="100",
        heads=[HOUSE_USER_ID],
        tails=["p1"],
        winners=[HOUSE_USER_ID],
        fee_lamports=0,
        fee_usd="0",
        payout_lamports=1_880_000_000,
    )
    assert game.winner_gross_share_fiat() == Decimal("200")
    assert game.house_gross_payout_lamports() == 2_000_000_000
    assert game.house_game_pnl_fiat() == Decimal("100")
    assert game.house_net_fiat() == Decimal("100")


def test_house_loss_is_negative_game_pnl_plus_fees() -> None:
    now = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)
    game = _game(
        game_id="house-loss",
        resolved_at=now,
        bet_fiat="100",
        heads=["p1"],
        tails=[HOUSE_USER_ID],
        winners=["p1"],
        fee_usd="12",
    )
    assert game.house_game_pnl_fiat() == Decimal("-100")
    assert game.house_net_fiat() == Decimal("-88")
