from __future__ import annotations

from decimal import Decimal

import pytest

from casino.domain.affiliate import (
    affiliate_cut_lamports,
    affiliate_house_cut_lamports,
    affiliate_rate_bps,
    expected_house_profit_lamports,
    house_game_edge_bps,
    next_affiliate_tier,
)
from casino.domain.baccarat import BaccaratSide
from casino.domain.blackjack import BlackjackAction, BlackjackCard, BlackjackHand
from casino.domain.blackjack_ev import blackjack_mistake_lamports
from casino.domain.enums import CoinSide, GameStatus, GameType, LedgerEntryType
from casino.domain.videopoker_ev import videopoker_mistake_lamports
from casino.errors import AffiliateError
from tests.conftest import FixedRandomService
from tests.test_baccarat import BaccaratHarness, KING, NINE, SEVEN
from tests.test_blackjack import FIVE, NINE, SIX, T
from tests.test_game_service import GameHarness


def test_affiliate_rate_tiers() -> None:
    assert affiliate_rate_bps(Decimal("-1")) == 500
    assert affiliate_rate_bps(Decimal("0")) == 500
    assert affiliate_rate_bps(Decimal("499.99")) == 500
    assert affiliate_rate_bps(Decimal("500")) == 600
    assert affiliate_rate_bps(Decimal("1000")) == 700
    assert affiliate_rate_bps(Decimal("2500")) == 800
    assert affiliate_rate_bps(Decimal("5000")) == 900
    assert affiliate_rate_bps(Decimal("10000")) == 1000
    assert affiliate_rate_bps(Decimal("25000")) == 1000
    assert next_affiliate_tier(Decimal("0")) == (Decimal("500"), 600)
    assert next_affiliate_tier(Decimal("10000")) is None
    assert affiliate_cut_lamports(3_000_000, 500, 1) == 150_000
    assert affiliate_cut_lamports(3_000_000, 500, 2) == 75_000
    assert affiliate_cut_lamports(0, 1000, 2) == 0
    assert house_game_edge_bps(GameType.LIMBO) == 300
    assert house_game_edge_bps(GameType.VIDEOPOKER) == 270
    assert house_game_edge_bps(GameType.BLACKJACK) == 90
    assert house_game_edge_bps(GameType.BACCARAT, baccarat_side=BaccaratSide.PLAYER) == 124
    assert house_game_edge_bps(GameType.BACCARAT, baccarat_side=BaccaratSide.BANKER) == 106
    assert house_game_edge_bps(GameType.BACCARAT, baccarat_side=BaccaratSide.TIE) == 1436
    assert affiliate_house_cut_lamports(50_000_000, 300, 500) == 75_000
    assert affiliate_house_cut_lamports(50_000_000, 270, 500) == 67_500
    assert affiliate_house_cut_lamports(50_000_000, 90, 500) == 22_500
    assert affiliate_house_cut_lamports(50_000_000, 90, 500, 1_000_000) == 72_500


@pytest.mark.asyncio
async def test_bind_rejects_self_and_cannot_be_changed() -> None:
    harness = GameHarness()
    harness.seed_user("1")
    harness.seed_user("2")
    harness.seed_user("3")

    with pytest.raises(AffiliateError, match="cannot refer yourself"):
        await harness.service._affiliates.bind("1", "1")

    bound = await harness.service._affiliates.bind("1", "2")
    assert bound.referred_by == "2"
    assert bound.referred_wagered_usd == Decimal("0")

    with pytest.raises(AffiliateError, match="cannot be changed"):
        await harness.service._affiliates.bind("1", "3")

    user = await harness.users_repo.find_by_discord_id("1")
    assert user is not None
    assert user.referred_by == "2"


@pytest.mark.asyncio
async def test_prebind_wager_starts_at_five_percent() -> None:
    harness = GameHarness(CoinSide.HEADS)
    player = harness.seed_user("1", "10")
    player.total_wagered_usd = Decimal("600")
    harness.seed_user("2", "10")
    affiliate = harness.seed_user("3", "1")
    start_affiliate = affiliate.sol_balance_lamports

    await harness.service._affiliates.bind("1", "3")
    bound = await harness.users_repo.find_by_discord_id("1")
    assert bound is not None
    assert bound.referred_wagered_usd == Decimal("0")
    assert bound.total_wagered_usd == Decimal("600")

    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
    )
    await harness.service.join_game(game.game_id, "2")
    resolved = await harness.ready_all(game.game_id)
    assert resolved.status is GameStatus.COMPLETED
    assert resolved.house_fee_lamports == 3_000_000

    player = await harness.users_repo.find_by_discord_id("1")
    paid = await harness.users_repo.find_by_discord_id("3")
    assert player is not None and paid is not None
    assert player.referred_wagered_usd == Decimal("5")
    assert player.total_wagered_usd == Decimal("605")
    assert paid.sol_balance_lamports == start_affiliate + 150_000
    assert paid.affiliate_earned_lamports == 150_000
    assert harness.house_repo.record.sol_balance_lamports == 2_850_000
    assert any(entry.type is LedgerEntryType.AFFILIATE for entry in harness.ledger_repo.entries)


@pytest.mark.asyncio
async def test_five_hundred_wagered_after_bind_pays_six_percent() -> None:
    harness = GameHarness(CoinSide.HEADS)
    harness.seed_user("1", "10")
    harness.seed_user("2", "10")
    affiliate = harness.seed_user("3", "1")
    start_affiliate = affiliate.sol_balance_lamports

    await harness.service._affiliates.bind("1", "3")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("500"),
        side=CoinSide.HEADS,
    )
    await harness.service.join_game(game.game_id, "2")
    resolved = await harness.ready_all(game.game_id)
    assert resolved.house_fee_lamports == 300_000_000

    player = await harness.users_repo.find_by_discord_id("1")
    paid = await harness.users_repo.find_by_discord_id("3")
    assert player is not None and paid is not None
    assert player.referred_wagered_usd == Decimal("500")
    assert paid.sol_balance_lamports == start_affiliate + 18_000_000
    assert harness.house_repo.record.sol_balance_lamports == 282_000_000


@pytest.mark.asyncio
async def test_house_only_win_pays_no_affiliate() -> None:
    harness = GameHarness(CoinSide.TAILS)
    harness.seed_user("1", "10")
    affiliate = harness.seed_user("3", "1")
    start_affiliate = affiliate.sol_balance_lamports
    harness.house_repo.record.sol_balance_lamports = 1_000_000_000

    await harness.service._affiliates.bind("1", "3")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
    )
    await harness.service.call_bot(game.game_id, "1")
    resolved = await harness.ready_all(game.game_id)
    assert resolved.house_fee_lamports == 0

    player = await harness.users_repo.find_by_discord_id("1")
    paid = await harness.users_repo.find_by_discord_id("3")
    assert player is not None and paid is not None
    assert player.referred_wagered_usd == Decimal("5")
    assert paid.sol_balance_lamports == start_affiliate
    assert paid.affiliate_earned_lamports == 0
    assert harness.house_repo.record.sol_balance_lamports == 1_050_000_000


@pytest.mark.asyncio
async def test_referred_loser_pays_no_affiliate() -> None:
    harness = GameHarness(CoinSide.HEADS)
    harness.seed_user("1", "10")
    harness.seed_user("2", "10")
    affiliate = harness.seed_user("3", "1")
    start_affiliate = affiliate.sol_balance_lamports

    await harness.service._affiliates.bind("2", "3")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
    )
    await harness.service.join_game(game.game_id, "2")
    resolved = await harness.ready_all(game.game_id)
    assert resolved.winner_id == "1"
    assert resolved.house_fee_lamports == 3_000_000

    loser = await harness.users_repo.find_by_discord_id("2")
    paid = await harness.users_repo.find_by_discord_id("3")
    assert loser is not None and paid is not None
    assert loser.referred_wagered_usd == Decimal("5")
    assert paid.sol_balance_lamports == start_affiliate
    assert paid.affiliate_earned_lamports == 0
    assert harness.house_repo.record.sol_balance_lamports == 3_000_000


@pytest.mark.asyncio
async def test_two_referred_seats_only_winner_pays() -> None:
    harness = GameHarness(CoinSide.HEADS)
    harness.seed_user("1", "10")
    harness.seed_user("2", "10")
    affiliate = harness.seed_user("3", "1")
    start_affiliate = affiliate.sol_balance_lamports

    await harness.service._affiliates.bind("1", "3")
    await harness.service._affiliates.bind("2", "3")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
    )
    await harness.service.join_game(game.game_id, "2")
    await harness.ready_all(game.game_id)

    paid = await harness.users_repo.find_by_discord_id("3")
    assert paid is not None
    assert paid.sol_balance_lamports == start_affiliate + 150_000
    assert harness.house_repo.record.sol_balance_lamports == 2_850_000


@pytest.mark.asyncio
async def test_affiliate_stats_list_referrals() -> None:
    harness = GameHarness()
    harness.seed_user("1")
    harness.seed_user("2")
    await harness.service._affiliates.bind("2", "1")
    stats = await harness.service._affiliates.stats("1")
    assert stats.referral_count == 1
    assert stats.referrals[0].discord_id == "2"
    assert stats.referrals[0].rate_bps == 500
    own = await harness.service._affiliates.stats("2")
    assert own.referred_by == "1"
    assert own.own_rate_bps == 500


async def _bind_referred_limbo(harness: GameHarness, crash: Decimal) -> None:
    harness.service._rng = FixedRandomService(CoinSide.HEADS, limbos=[crash])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    harness.seed_user("3", "1")
    await harness.service._affiliates.bind("1", "3")


@pytest.mark.asyncio
async def test_referred_limbo_win_pays_expected_edge() -> None:
    harness = GameHarness()
    await _bind_referred_limbo(harness, Decimal("2.50"))
    start_affiliate = harness.users_repo.users["3"].sol_balance_lamports
    start_house = harness.house_repo.record.sol_balance_lamports

    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.LIMBO,
        limbo_target=Decimal("2"),
    )
    assert game.status is GameStatus.COMPLETED
    assert game.winner_ids == ["1"]

    paid = await harness.users_repo.find_by_discord_id("3")
    player = await harness.users_repo.find_by_discord_id("1")
    assert paid is not None and player is not None
    assert player.referred_wagered_usd == Decimal("5")
    assert paid.sol_balance_lamports == start_affiliate + 75_000
    assert paid.affiliate_earned_lamports == 75_000
    assert harness.house_repo.record.sol_balance_lamports == start_house - 50_000_000 - 75_000
    assert any(entry.type is LedgerEntryType.AFFILIATE for entry in harness.ledger_repo.entries)


@pytest.mark.asyncio
async def test_referred_limbo_loss_still_pays_affiliate() -> None:
    harness = GameHarness()
    await _bind_referred_limbo(harness, Decimal("1.50"))
    start_affiliate = harness.users_repo.users["3"].sol_balance_lamports
    start_house = harness.house_repo.record.sol_balance_lamports

    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.LIMBO,
        limbo_target=Decimal("2"),
    )
    assert game.winner_ids != ["1"]

    paid = await harness.users_repo.find_by_discord_id("3")
    assert paid is not None
    assert paid.sol_balance_lamports == start_affiliate + 75_000
    assert harness.house_repo.record.sol_balance_lamports == start_house + 50_000_000 - 75_000


@pytest.mark.asyncio
async def test_unreferred_limbo_pays_no_affiliate() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, limbos=[Decimal("1.50")])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    start_house = harness.house_repo.record.sol_balance_lamports

    await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.LIMBO,
        limbo_target=Decimal("2"),
    )
    assert harness.house_repo.record.sol_balance_lamports == start_house + 50_000_000
    assert not any(entry.type is LedgerEntryType.AFFILIATE for entry in harness.ledger_repo.entries)


@pytest.mark.asyncio
async def test_referred_videopoker_uses_four_percent_edge() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(
        CoinSide.HEADS,
        videopoker=[
            (1, 0),
            (3, 1),
            (5, 2),
            (7, 3),
            (9, 0),
            (2, 1),
            (4, 2),
            (6, 3),
            (8, 0),
            (10, 1),
        ],
    )
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    affiliate = harness.seed_user("3", "1")
    start_affiliate = affiliate.sol_balance_lamports
    await harness.service._affiliates.bind("1", "3")

    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.VIDEOPOKER,
    )
    drawn = await harness.service.videopoker_draw(game.game_id, "1")
    assert drawn.status is GameStatus.COMPLETED

    paid = await harness.users_repo.find_by_discord_id("3")
    mistake = videopoker_mistake_lamports(
        drawn.poker_deck[:5],
        drawn.poker_held,
        50_000_000,
    )
    expected = affiliate_house_cut_lamports(50_000_000, 270, 500, mistake)
    assert paid is not None
    assert paid.sol_balance_lamports == start_affiliate + expected


@pytest.mark.asyncio
async def test_referred_videopoker_dumping_jacks_pays_more_than_holding() -> None:
    dealt = [
        (10, 0),
        (10, 1),
        (1, 2),
        (2, 3),
        (3, 0),
        (4, 1),
        (5, 2),
        (6, 3),
    ]

    async def play(hold_jacks: bool) -> int:
        harness = GameHarness()
        harness.service._rng = FixedRandomService(CoinSide.HEADS, videopoker=dealt)
        harness.house_repo.record.sol_balance_lamports = 5_000_000_000
        harness.seed_user("1", "10")
        affiliate = harness.seed_user("3", "1")
        start = affiliate.sol_balance_lamports
        await harness.service._affiliates.bind("1", "3")
        game = await harness.service.create_game(
            player1_id="1",
            fiat_amount=Decimal("5"),
            side=CoinSide.HEADS,
            game_type=GameType.VIDEOPOKER,
        )
        if hold_jacks:
            await harness.service.videopoker_hold(game.game_id, "1", 0)
            await harness.service.videopoker_hold(game.game_id, "1", 1)
        drawn = await harness.service.videopoker_draw(game.game_id, "1")
        paid = await harness.users_repo.find_by_discord_id("3")
        assert paid is not None
        assert drawn.status is GameStatus.COMPLETED
        return paid.sol_balance_lamports - start

    held_pay = await play(True)
    dumped_pay = await play(False)
    assert dumped_pay > held_pay


@pytest.mark.asyncio
async def test_referred_blackjack_double_pays_on_total_stake() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(
        CoinSide.HEADS,
        cards=[FIVE, SIX, SIX, FIVE, T, NINE],
    )
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    affiliate = harness.seed_user("3", "1")
    start_affiliate = affiliate.sol_balance_lamports
    await harness.service._affiliates.bind("1", "3")

    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.BLACKJACK,
    )
    resolved = await harness.service.blackjack_action(game.game_id, "1", BlackjackAction.DOUBLE)
    assert resolved.status is GameStatus.COMPLETED
    assert resolved.wager_for("1").lamports == 100_000_000

    paid = await harness.users_repo.find_by_discord_id("3")
    mistake = blackjack_mistake_lamports(resolved.blackjack_player_hands, resolved.blackjack_dealer_cards)
    expected = affiliate_house_cut_lamports(100_000_000, 90, 500, mistake)
    assert paid is not None
    assert paid.sol_balance_lamports == start_affiliate + expected


@pytest.mark.asyncio
async def test_referred_blackjack_hitting_twenty_pays_more_than_standing() -> None:
    cards = [T, SIX, T, FIVE, BlackjackCard(rank=2, suit=2)]

    async def play(action: BlackjackAction) -> int:
        harness = GameHarness()
        harness.service._rng = FixedRandomService(CoinSide.HEADS, cards=cards)
        harness.house_repo.record.sol_balance_lamports = 5_000_000_000
        harness.seed_user("1", "10")
        affiliate = harness.seed_user("3", "1")
        start = affiliate.sol_balance_lamports
        await harness.service._affiliates.bind("1", "3")
        game = await harness.service.create_game(
            player1_id="1",
            fiat_amount=Decimal("5"),
            side=CoinSide.HEADS,
            game_type=GameType.BLACKJACK,
        )
        resolved = await harness.service.blackjack_action(game.game_id, "1", action)
        if resolved.status is GameStatus.ACTIVE:
            resolved = await harness.service.blackjack_action(resolved.game_id, "1", BlackjackAction.STAND)
        paid = await harness.users_repo.find_by_discord_id("3")
        assert paid is not None
        assert resolved.status is GameStatus.COMPLETED
        return paid.sol_balance_lamports - start

    stood = await play(BlackjackAction.STAND)
    hit = await play(BlackjackAction.HIT)
    perfect = affiliate_house_cut_lamports(50_000_000, 90, 500, 0)
    assert stood == perfect
    assert hit > stood


def test_blackjack_hit_on_twenty_is_a_mistake() -> None:
    stood = BlackjackHand(
        cards=[BlackjackCard(rank=9, suit=0), BlackjackCard(rank=9, suit=1)],
        bet_lamports=50_000_000,
        stood=True,
    )
    hit = BlackjackHand(
        cards=[BlackjackCard(rank=9, suit=0), BlackjackCard(rank=9, suit=1), BlackjackCard(rank=2, suit=2)],
        bet_lamports=50_000_000,
        stood=True,
    )
    dealer = [BlackjackCard(rank=5, suit=0), BlackjackCard(rank=8, suit=1)]
    assert blackjack_mistake_lamports([stood], dealer) == 0
    assert blackjack_mistake_lamports([hit], dealer) > 0
    assert expected_house_profit_lamports(50_000_000, 90) == 450_000


@pytest.mark.asyncio
async def test_referred_house_baccarat_uses_side_edge() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(
        CoinSide.HEADS,
        cards=[NINE, SEVEN, KING, KING],
    )
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    affiliate = harness.seed_user("3", "1")
    start_affiliate = affiliate.sol_balance_lamports
    await harness.service._affiliates.bind("1", "3")

    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.BACCARAT,
    )
    played = await harness.service.play_baccarat(game.game_id, "1", BaccaratSide.PLAYER)
    assert played.status is GameStatus.COMPLETED

    paid = await harness.users_repo.find_by_discord_id("3")
    assert paid is not None
    assert paid.sol_balance_lamports == start_affiliate + 31_000


@pytest.mark.asyncio
async def test_referred_table_baccarat_pays_each_side() -> None:
    harness = BaccaratHarness([NINE, SEVEN, KING, KING])
    harness.seed_user("alice")
    harness.seed_user("bob")
    affiliate = harness.seed_user("ref", "1")
    start_affiliate = affiliate.sol_balance_lamports
    start_house = harness.house_repo.record.sol_balance_lamports
    await harness.affiliates.bind("alice", "ref")
    await harness.affiliates.bind("bob", "ref")

    live = await harness.service.ensure_open("guild")
    await harness.service.place_bet(live.baccarat_id, "alice", BaccaratSide.PLAYER, Decimal("1"))
    await harness.service.place_bet(live.baccarat_id, "bob", BaccaratSide.BANKER, Decimal("1"))
    harness.clock.advance(30)
    await harness.service.settle(live.baccarat_id)

    paid = await harness.users_repo.find_by_discord_id("ref")
    assert paid is not None
    # $1 = 10_000_000 lamports. Player 124 bps, banker 106 bps, 5% commission.
    assert paid.sol_balance_lamports == start_affiliate + 6_200 + 5_300
    assert harness.house_repo.record.sol_balance_lamports == start_house - 6_200 - 5_300
