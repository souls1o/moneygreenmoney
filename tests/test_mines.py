from __future__ import annotations

from decimal import Decimal

import pytest

from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.domain.enums import CoinSide, GameStatus, GameType
from casino.domain.mines import (
    format_mines_multiplier,
    mines_multiplier,
    mines_payout_lamports,
    parse_mines_count,
)
from casino.domain.records import HOUSE_USER_ID, GameRecord
from casino.errors import GameError
from casino.utils.money import MathService
from tests.conftest import FixedRandomService
from tests.test_game_service import GameHarness
from tests.test_profile_history import _Container, _panel_text, _walk_items


def test_parse_mines_count() -> None:
    assert parse_mines_count("3") == 3
    with pytest.raises(GameError):
        parse_mines_count("0")
    with pytest.raises(GameError):
        parse_mines_count("25")


def test_mines_multiplier_applies_three_percent_edge() -> None:
    assert mines_multiplier(1, 0) == Decimal("1.00")
    assert mines_multiplier(1, 1) == Decimal("1.01")
    assert mines_payout_lamports(1_000_000_000, 1, 1) == 1_010_416_666


@pytest.mark.asyncio
async def test_mines_gem_then_cashout_pays_multiplier() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, mines=[0])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.MINES,
        mines_count=1,
    )
    assert game.status is GameStatus.ACTIVE
    assert game.mines_tiles == [0]
    revealed = await harness.service.mines_reveal(game.game_id, "1", 1)
    assert revealed.status is GameStatus.ACTIVE
    assert revealed.mines_revealed == [1]
    cashed = await harness.service.mines_cashout(game.game_id, "1")
    assert cashed.status is GameStatus.COMPLETED
    assert cashed.winner_ids == ["1"]
    payout = mines_payout_lamports(50_000_000, 1, 1)
    profit = payout - 50_000_000
    assert cashed.winner_payout_lamports == payout
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000 + payout
    assert harness.house_repo.record.sol_balance_lamports == 5_000_000_000 - profit
    payout_usd = Decimal("5") * Decimal(payout) / Decimal(50_000_000)
    assert cashed.player_profit_fiat("1") == payout_usd - Decimal("5")
    assert cashed.house_game_pnl_fiat() == Decimal("5") - payout_usd


@pytest.mark.asyncio
async def test_mines_hit_credits_house() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, mines=[0])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    start_house = harness.house_repo.record.sol_balance_lamports
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.MINES,
        mines_count=1,
    )
    assert harness.house_repo.record.sol_balance_lamports == start_house
    lost = await harness.service.mines_reveal(game.game_id, "1", 0)
    assert lost.status is GameStatus.COMPLETED
    assert lost.winner_ids == [HOUSE_USER_ID]
    assert lost.mines_hit == 0
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000
    assert harness.house_repo.record.sol_balance_lamports == start_house + 50_000_000
    assert lost.house_game_pnl_fiat() == Decimal("5")


@pytest.mark.asyncio
async def test_mines_rejects_over_ten_percent_house() -> None:
    harness = GameHarness()
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "20")
    with pytest.raises(GameError, match="10% of the house book"):
        await harness.service.create_game(
            player1_id="1",
            fiat_amount=Decimal("51"),
            side=CoinSide.HEADS,
            game_type=GameType.MINES,
            mines_count=3,
        )


@pytest.mark.asyncio
async def test_mines_starts_without_locking_full_board_payout() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, mines=[0, 1, 2])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.MINES,
        mines_count=3,
    )
    assert game.status is GameStatus.ACTIVE
    assert harness.house_repo.record.sol_balance_lamports == 5_000_000_000


@pytest.mark.asyncio
async def test_mines_cashout_requires_a_gem() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, mines=[0])
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.MINES,
        mines_count=1,
    )
    with pytest.raises(GameError, match="at least one gem"):
        await harness.service.mines_cashout(game.game_id, "1")


def test_mines_panel_shows_multiplier_and_cashout_amount() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    bet_lamports = 50_000_000
    game = GameRecord(
        game_id="mn_1",
        status=GameStatus.ACTIVE,
        creator_id="1",
        bet_amount_lamports=bet_lamports,
        currency="USD",
        bet_amount_fiat=Decimal("5"),
        bet_amount_usd=Decimal("5"),
        game_type=GameType.MINES,
        mines_count=3,
        mines_revealed=[4, 8],
        mines_tiles=[0, 1, 2],
    )
    gems = 2
    multiplier = format_mines_multiplier(mines_multiplier(3, gems))
    payout = mines_payout_lamports(bet_lamports, 3, gems)
    cashout = MathService(300).format_fiat_symbol(Decimal("5") * Decimal(payout) / Decimal(bet_lamports), "USD")
    panel = factory.mines_table(game)
    text = _panel_text(panel)
    labels = [getattr(item, "label", "") for item in _walk_items(panel.view)]
    assert f"**{multiplier}x**" in text
    assert f"Cash out **{cashout}**" in text
    assert "Cash out" in labels
    assert f"Cash out {cashout}" not in labels
    panel.stop()
