from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest

from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.domain.enums import CoinSide, GameStatus, GameType
from casino.domain.records import HOUSE_USER_ID, GameRecord
from casino.domain.rocket import (
    format_rocket_multiplier,
    parse_rocket_difficulty,
    rocket_multiplier,
    rocket_payout_lamports,
    rocket_survival_chance,
    rocket_visible_stages,
)
from casino.errors import GameError
from casino.utils.money import MathService
from tests.conftest import FixedRandomService
from tests.test_game_service import GameHarness
from tests.test_profile_history import _Container, _panel_text


def test_parse_rocket_difficulty() -> None:
    assert parse_rocket_difficulty("expert") == "expert"
    with pytest.raises(GameError):
        parse_rocket_difficulty("insane")


def test_rocket_pages_five_stages_top_first() -> None:
    assert rocket_visible_stages(0) == (4, 3, 2, 1, 0)
    assert rocket_visible_stages(4) == (4, 3, 2, 1, 0)
    assert rocket_visible_stages(5) == (9, 8, 7, 6, 5)


def test_rocket_panel_shows_multiplier_and_cashout_amount() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    bet_lamports = 50_000_000
    game = GameRecord(
        game_id="rk_1",
        status=GameStatus.ACTIVE,
        creator_id="1",
        bet_amount_lamports=bet_lamports,
        currency="USD",
        bet_amount_fiat=Decimal("5"),
        bet_amount_usd=Decimal("5"),
        game_type=GameType.ROCKET,
        rocket_difficulty="easy",
        rocket_steps=1,
        rocket_danger=4,
    )
    multiplier = format_rocket_multiplier(rocket_multiplier("easy", 1))
    payout = rocket_payout_lamports(bet_lamports, "easy", 1)
    cashout = MathService(300).format_fiat_symbol(Decimal("5") * Decimal(payout) / Decimal(bet_lamports), "USD")
    panel = factory.rocket_table(game)
    text = _panel_text(panel)
    assert f"**{multiplier}x ({cashout})**" in text
    panel.stop()


def test_rocket_survival_and_edge() -> None:
    assert rocket_survival_chance("easy", 1) == Fraction(19, 20)
    assert rocket_multiplier("easy", 0) == Decimal("1.00")
    assert rocket_multiplier("easy", 1) == Decimal("1.02")
    assert rocket_payout_lamports(1_000_000_000, "easy", 1) == 1_021_052_631


@pytest.mark.asyncio
async def test_rocket_safe_advance_then_cashout_pays_multiplier() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, rocket=4)
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.ROCKET,
        rocket_difficulty="easy",
    )
    assert game.status is GameStatus.ACTIVE
    assert game.rocket_danger == 4
    hopped = await harness.service.rocket_advance(game.game_id, "1", 0)
    assert hopped.status is GameStatus.ACTIVE
    assert hopped.rocket_steps == 1
    hopped = await harness.service.rocket_advance(game.game_id, "1", 1)
    assert hopped.rocket_steps == 2
    cashed = await harness.service.rocket_cashout(game.game_id, "1")
    assert cashed.status is GameStatus.COMPLETED
    assert cashed.winner_ids == ["1"]
    payout = rocket_payout_lamports(50_000_000, "easy", 2)
    profit = payout - 50_000_000
    assert cashed.winner_payout_lamports == payout
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000 + payout
    assert harness.house_repo.record.sol_balance_lamports == 5_000_000_000 - profit


@pytest.mark.asyncio
async def test_rocket_fail_credits_house() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, rocket=0)
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    start_house = harness.house_repo.record.sol_balance_lamports
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.ROCKET,
        rocket_difficulty="easy",
    )
    lost = await harness.service.rocket_advance(game.game_id, "1", 0)
    assert lost.status is GameStatus.COMPLETED
    assert lost.winner_ids == [HOUSE_USER_ID]
    assert lost.rocket_hit == 0
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000
    assert harness.house_repo.record.sol_balance_lamports == start_house + 50_000_000


@pytest.mark.asyncio
async def test_rocket_rejects_skipping_stages() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, rocket=4)
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.ROCKET,
        rocket_difficulty="easy",
    )
    with pytest.raises(GameError, match="current rocket stage"):
        await harness.service.rocket_advance(game.game_id, "1", 4)
