from __future__ import annotations

from decimal import Decimal

import pytest

from casino.domain.blackjack import BlackjackCard
from casino.domain.enums import CoinSide, GameStatus, GameType
from casino.domain.records import HOUSE_USER_ID
from casino.domain.videopoker import (
    evaluate_videopoker_hand,
    videopoker_payout_lamports,
    videopoker_profit_lamports,
)
from casino.errors import GameError
from casino.utils.rng import ProvablyFairService
from tests.conftest import FixedRandomService
from tests.test_game_service import GameHarness


def _cards(*pairs: tuple[int, int]) -> list[BlackjackCard]:
    return [BlackjackCard(rank=rank, suit=suit) for rank, suit in pairs]


def test_videopoker_paytable_hands() -> None:
    assert evaluate_videopoker_hand(_cards((9, 0), (10, 0), (11, 0), (12, 0), (0, 0))) == "royal_flush"
    assert evaluate_videopoker_hand(_cards((4, 1), (5, 1), (6, 1), (7, 1), (8, 1))) == "straight_flush"
    assert evaluate_videopoker_hand(_cards((0, 0), (1, 0), (2, 0), (3, 0), (4, 0))) == "straight_flush"
    assert evaluate_videopoker_hand(_cards((7, 0), (7, 1), (7, 2), (7, 3), (2, 0))) == "four_kind"
    assert evaluate_videopoker_hand(_cards((8, 0), (8, 1), (8, 2), (3, 0), (3, 1))) == "full_house"
    assert evaluate_videopoker_hand(_cards((1, 2), (4, 2), (6, 2), (8, 2), (11, 2))) == "flush"
    assert evaluate_videopoker_hand(_cards((0, 0), (1, 1), (2, 2), (3, 3), (4, 0))) == "straight"
    assert evaluate_videopoker_hand(_cards((9, 0), (10, 1), (11, 2), (12, 3), (0, 0))) == "straight"
    assert evaluate_videopoker_hand(_cards((5, 0), (5, 1), (5, 2), (1, 0), (9, 1))) == "three_kind"
    assert evaluate_videopoker_hand(_cards((2, 0), (2, 1), (9, 0), (9, 1), (4, 2))) == "two_pair"
    assert evaluate_videopoker_hand(_cards((10, 0), (10, 1), (2, 0), (5, 1), (8, 2))) == "jacks_or_better"
    assert evaluate_videopoker_hand(_cards((0, 0), (0, 1), (3, 0), (6, 1), (9, 2))) == "jacks_or_better"
    assert evaluate_videopoker_hand(_cards((9, 0), (9, 1), (2, 0), (5, 1), (8, 2))) == "nothing"
    assert evaluate_videopoker_hand(_cards((1, 0), (3, 1), (5, 2), (7, 3), (9, 0))) == "nothing"
    assert videopoker_payout_lamports(50_000_000, "royal_flush") == 40_000_000_000
    assert videopoker_payout_lamports(50_000_000, "jacks_or_better") == 50_000_000
    assert videopoker_payout_lamports(50_000_000, "nothing") == 0
    assert videopoker_profit_lamports(50_000_000, "royal_flush") == 39_950_000_000
    assert videopoker_profit_lamports(50_000_000, "jacks_or_better") == 0


def test_videopoker_shuffle_is_a_full_deck() -> None:
    fair = ProvablyFairService().resolve_videopoker("server", "client", 7)
    keys = [(card.rank, card.suit) for card in fair.deck]
    assert len(keys) == 52
    assert len(set(keys)) == 52
    again = ProvablyFairService().resolve_videopoker("server", "client", 7)
    assert again.deck == fair.deck
    other = ProvablyFairService().resolve_videopoker("server", "client", 8)
    assert other.deck != fair.deck


@pytest.mark.asyncio
async def test_videopoker_jacks_hold_and_draw_pays() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(
        CoinSide.HEADS,
        videopoker=[
            (10, 0),
            (10, 1),
            (1, 2),
            (2, 3),
            (3, 0),
            (4, 1),
            (5, 2),
            (6, 3),
        ],
    )
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.VIDEOPOKER,
    )
    assert game.status is GameStatus.ACTIVE
    assert [(card.rank, card.suit) for card in game.poker_cards] == [
        (10, 0),
        (10, 1),
        (1, 2),
        (2, 3),
        (3, 0),
    ]
    assert game.wager_for(HOUSE_USER_ID).lamports == 0
    await harness.service.videopoker_hold(game.game_id, "1", 0)
    held = await harness.service.videopoker_hold(game.game_id, "1", 1)
    assert held.poker_held == [True, True, False, False, False]
    drawn = await harness.service.videopoker_draw(game.game_id, "1")
    assert drawn.status is GameStatus.COMPLETED
    assert drawn.poker_hand == "jacks_or_better"
    assert [(card.rank, card.suit) for card in drawn.poker_cards] == [
        (10, 0),
        (10, 1),
        (4, 1),
        (5, 2),
        (6, 3),
    ]
    payout = videopoker_payout_lamports(50_000_000, "jacks_or_better")
    assert drawn.winner_ids == ["1"]
    assert drawn.winner_payout_lamports == payout
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000 + payout
    assert harness.house_repo.record.sol_balance_lamports == 5_000_000_000


@pytest.mark.asyncio
async def test_videopoker_nothing_credits_house() -> None:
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
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.VIDEOPOKER,
    )
    drawn = await harness.service.videopoker_draw(game.game_id, "1")
    assert drawn.status is GameStatus.COMPLETED
    assert drawn.poker_hand == "nothing"
    assert drawn.winner_ids == [HOUSE_USER_ID]
    assert drawn.winner_payout_lamports == 0
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000
    assert harness.house_repo.record.sol_balance_lamports == 5_000_000_000 + 50_000_000


@pytest.mark.asyncio
async def test_videopoker_hold_all_keeps_dealt_hand() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(
        CoinSide.HEADS,
        videopoker=[(9, 0), (10, 0), (11, 0), (12, 0), (0, 0)],
    )
    harness.house_repo.record.sol_balance_lamports = 100_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.VIDEOPOKER,
    )
    for index in range(5):
        await harness.service.videopoker_hold(game.game_id, "1", index)
    drawn = await harness.service.videopoker_draw(game.game_id, "1")
    assert drawn.poker_hand == "royal_flush"
    assert drawn.poker_next == 5
    payout = videopoker_payout_lamports(50_000_000, "royal_flush")
    profit = videopoker_profit_lamports(50_000_000, "royal_flush")
    assert drawn.winner_payout_lamports == payout
    assert harness.house_repo.record.sol_balance_lamports == 100_000_000_000 - profit


@pytest.mark.asyncio
async def test_videopoker_deal_does_not_lock_royal_reserve() -> None:
    harness = GameHarness()
    harness.house_repo.record.sol_balance_lamports = 1_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.VIDEOPOKER,
    )
    assert game.status is GameStatus.ACTIVE
    assert game.wager_for(HOUSE_USER_ID).lamports == 0
    assert harness.house_repo.record.sol_balance_lamports == 1_000_000_000


@pytest.mark.asyncio
async def test_videopoker_royal_needs_payout_from_book() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(
        CoinSide.HEADS,
        videopoker=[(9, 0), (10, 0), (11, 0), (12, 0), (0, 0)],
    )
    harness.house_repo.record.sol_balance_lamports = 1_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.VIDEOPOKER,
    )
    for index in range(5):
        await harness.service.videopoker_hold(game.game_id, "1", index)
    with pytest.raises(GameError, match="enough SOL"):
        await harness.service.videopoker_draw(game.game_id, "1")
    current = await harness.service.get(game.game_id)
    assert current.status is GameStatus.ACTIVE
