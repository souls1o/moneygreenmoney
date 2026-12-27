from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest

from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.domain.enums import CoinSide, GameStatus, GameType
from casino.domain.hilo import (
    format_hilo_multiplier,
    hilo_chance,
    hilo_guess_wins,
    hilo_includes_tie,
    hilo_next_multiplier,
    hilo_payout_lamports,
    hilo_settled_multiplier,
    hilo_step_multiplier,
)
from casino.domain.records import HOUSE_USER_ID, GameRecord
from casino.errors import GameError
from casino.utils.money import MathService
from tests.conftest import FixedRandomService
from tests.test_game_service import GameHarness
from tests.test_profile_history import _Container, _panel_text


def test_hilo_tie_on_one_side_and_ace_king() -> None:
    assert hilo_includes_tie(1, "low")
    assert not hilo_includes_tie(1, "high")
    assert hilo_includes_tie(13, "high")
    assert not hilo_includes_tie(13, "low")
    assert hilo_chance(1, "low") == Fraction(1, 13)
    assert hilo_chance(1, "high") == Fraction(12, 13)
    assert hilo_chance(13, "high") == Fraction(1, 13)
    assert hilo_chance(13, "low") == Fraction(12, 13)
    assert hilo_chance(7, "high") == Fraction(6, 13)
    assert hilo_chance(7, "low") == Fraction(7, 13)
    assert hilo_chance(8, "high") == Fraction(6, 13)
    assert hilo_chance(8, "low") == Fraction(7, 13)
    assert hilo_step_multiplier(7, "high") == Decimal("2.10")
    assert hilo_next_multiplier([7], [], "high") == Decimal("2.10")
    assert hilo_settled_multiplier([7, 2], ["high"], hit=0) == Decimal("1.00")
    assert hilo_settled_multiplier([7, 12], ["high"]) == Decimal("2.10")
    assert hilo_guess_wins(7, 8, "high")
    assert not hilo_guess_wins(7, 7, "high")
    assert hilo_guess_wins(7, 7, "low")
    assert not hilo_guess_wins(7, 6, "high")
    assert hilo_guess_wins(13, 13, "high")
    assert hilo_guess_wins(1, 1, "low")


@pytest.mark.asyncio
async def test_hilo_win_then_cashout_pays_stacked() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, hilo=[(7, 0), (12, 1), (2, 2)])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.HILO,
    )
    assert game.status is GameStatus.ACTIVE
    assert game.hilo_ranks == [7]
    hopped = await harness.service.hilo_guess(game.game_id, "1", "high")
    assert hopped.status is GameStatus.ACTIVE
    assert hopped.hilo_ranks == [7, 12]
    cashed = await harness.service.hilo_cashout(game.game_id, "1")
    assert cashed.status is GameStatus.COMPLETED
    assert cashed.winner_ids == ["1"]
    payout = hilo_payout_lamports(50_000_000, [7, 12], ["high"])
    profit = payout - 50_000_000
    assert cashed.winner_payout_lamports == payout
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000 + payout
    assert harness.house_repo.record.sol_balance_lamports == 5_000_000_000 - profit


@pytest.mark.asyncio
async def test_hilo_wrong_guess_credits_house() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, hilo=[(7, 0), (2, 1)])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    start_house = harness.house_repo.record.sol_balance_lamports
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.HILO,
    )
    lost = await harness.service.hilo_guess(game.game_id, "1", "high")
    assert lost.status is GameStatus.COMPLETED
    assert lost.winner_ids == [HOUSE_USER_ID]
    assert lost.hilo_hit == 0
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000
    assert harness.house_repo.record.sol_balance_lamports == start_house + 50_000_000


@pytest.mark.asyncio
async def test_hilo_rejects_impossible_and_early_cashout() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, hilo=[(13, 0), (1, 1)])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.HILO,
    )
    assert game.hilo_ranks == [13]
    with pytest.raises(GameError, match="at least one guess"):
        await harness.service.hilo_cashout(game.game_id, "1")
    lost = await harness.service.hilo_guess(game.game_id, "1", "high")
    assert lost.status is GameStatus.COMPLETED
    assert lost.hilo_ranks == [13, 1]


@pytest.mark.asyncio
async def test_hilo_king_tie_on_higher_continues() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, hilo=[(13, 0), (13, 1)])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.HILO,
    )
    hopped = await harness.service.hilo_guess(game.game_id, "1", "high")
    assert hopped.status is GameStatus.ACTIVE
    assert hopped.hilo_ranks == [13, 13]


def test_hilo_panel_shows_multiplier_and_cashout_amount() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    bet_lamports = 50_000_000
    ranks = [7, 12]
    guesses = ["high"]
    game = GameRecord(
        game_id="hl_1",
        status=GameStatus.ACTIVE,
        creator_id="1",
        bet_amount_lamports=bet_lamports,
        currency="USD",
        bet_amount_fiat=Decimal("5"),
        bet_amount_usd=Decimal("5"),
        game_type=GameType.HILO,
        hilo_ranks=ranks,
        hilo_suits=[0, 1],
        hilo_guesses=guesses,
    )
    multiplier = format_hilo_multiplier(hilo_settled_multiplier(ranks, guesses))
    payout = hilo_payout_lamports(bet_lamports, ranks, guesses)
    cashout = MathService(300).format_fiat_symbol(Decimal("5") * Decimal(payout) / Decimal(bet_lamports), "USD")
    panel = factory.hilo_table(game)
    text = _panel_text(panel)
    assert f"**{multiplier}x ({cashout})**" in text
    panel.stop()
