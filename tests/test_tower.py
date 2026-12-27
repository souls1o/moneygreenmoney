from __future__ import annotations

from decimal import Decimal

import discord
import pytest

from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.ids import ComponentIdCodec
from casino.domain.enums import CoinSide, GameStatus, GameType
from casino.domain.records import HOUSE_USER_ID, GameRecord
from casino.domain.tower import (
    format_tower_multiplier,
    parse_tower_difficulty,
    tower_multiplier,
    tower_payout_lamports,
    tower_visible_floors,
)
from casino.errors import GameError
from casino.utils.money import MathService
from tests.conftest import FixedRandomService
from tests.test_game_service import GameHarness
from tests.test_profile_history import _Container, _panel_text


def test_parse_tower_difficulty() -> None:
    assert parse_tower_difficulty("easy") == "easy"
    with pytest.raises(GameError):
        parse_tower_difficulty("insane")


def test_tower_visible_floors_pages_after_four() -> None:
    assert tower_visible_floors(0) == (3, 2, 1, 0)
    assert tower_visible_floors(3) == (3, 2, 1, 0)
    assert tower_visible_floors(4) == (7, 6, 5, 4)
    assert tower_visible_floors(8) == (7, 6, 5, 4)


def test_tower_tile_ids_include_floor() -> None:
    ids = ComponentIdCodec()
    custom_id = ids.tower_tile("tw_abc", 2, floor=5)
    parsed = ids.parse_tower_tile(custom_id)
    assert parsed is not None
    assert parsed.game_id == "tw_abc"
    assert parsed.tile == 2
    legacy = ids.parse_tower_tile("tw:t:tw_abc:3")
    assert legacy is not None
    assert legacy.tile == 3


def _tower_factory() -> EmbedFactory:
    factory = EmbedFactory.__new__(EmbedFactory)
    factory._ids = ComponentIdCodec()
    factory._container = type(
        "Container",
        (),
        {"math": type("Math", (), {"format_fiat_symbol": staticmethod(lambda amount, currency: f"{amount} {currency}")})()},
    )()
    return factory


def _tower_game(**overrides) -> GameRecord:
    values = dict(
        game_id="tw_play",
        status=GameStatus.ACTIVE,
        creator_id="1",
        bet_amount_lamports=50_000_000,
        currency="USD",
        bet_amount_fiat=Decimal("5"),
        game_type=GameType.TOWER,
        tower_difficulty="easy",
        tower_tiles=4,
        tower_layout=[3, 3, 3, 3, 3, 3, 3, 3],
        tower_picks=[],
    )
    values.update(overrides)
    return GameRecord(**values)


def _tower_action_rows(panel) -> list[list[discord.ui.Button]]:
    rows: list[list[discord.ui.Button]] = []

    def walk(item) -> None:
        children = getattr(item, "children", None)
        if isinstance(item, discord.ui.ActionRow):
            rows.append([child for child in children or [] if isinstance(child, discord.ui.Button)])
            return
        if children:
            for child in children:
                walk(child)

    for child in panel.view.children:
        walk(child)
    return rows


def test_tower_panel_shows_multiplier_and_cashout_amount() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    bet_lamports = 50_000_000
    game = _tower_game(tower_picks=[0], bet_amount_usd=Decimal("5"))
    multiplier = format_tower_multiplier(tower_multiplier(4, 1))
    payout = tower_payout_lamports(bet_lamports, 4, 1)
    cashout = MathService(300).format_fiat_symbol(Decimal("5") * Decimal(payout) / Decimal(bet_lamports), "USD")
    panel = factory.tower_table(game)
    text = _panel_text(panel)
    assert f"**{multiplier}x ({cashout})**" in text
    panel.stop()


def test_tower_table_shows_four_disabled_rows_until_current_floor() -> None:
    factory = _tower_factory()
    panel = factory.tower_table(_tower_game())
    rows = _tower_action_rows(panel)[:4]
    assert len(rows) == 4
    assert all(len(row) == 4 for row in rows)
    assert all(button.disabled for button in rows[0])
    assert all(not button.disabled for button in rows[3])
    assert all(button.label in {None, "\u200b"} or button.label == "\u200b" for button in rows[3])


def test_tower_table_marks_safe_and_bomb_picks() -> None:
    factory = _tower_factory()
    game = _tower_game(tower_picks=[0, 1], tower_layout=[3, 1, 3, 3, 3, 3, 3, 3], tower_hit=1, status=GameStatus.COMPLETED)
    gem = factory._tower_tile_button(game, 0, 0, playing=False)
    bomb = factory._tower_tile_button(game, 1, 1, playing=False)
    blank = factory._tower_tile_button(game, 0, 2, playing=False)
    assert gem["label"] == "💎"
    assert gem["style"] is discord.ButtonStyle.success
    assert gem["disabled"] is True
    assert bomb["label"] == "💣"
    assert bomb["style"] is discord.ButtonStyle.danger
    assert blank["label"] == "\u200b"
    assert blank["disabled"] is True


def test_tower_multiplier_applies_three_percent_edge() -> None:
    assert tower_multiplier(4, 0) == Decimal("1.00")
    assert tower_multiplier(4, 1) == Decimal("1.29")
    assert tower_payout_lamports(1_000_000_000, 4, 1) == 1_293_333_333


@pytest.mark.asyncio
async def test_tower_safe_pick_then_cashout_pays_multiplier() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, tower=[1] * 8)
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.TOWER,
        tower_difficulty="easy",
    )
    assert game.status is GameStatus.ACTIVE
    climbed = await harness.service.tower_pick(game.game_id, "1", 0)
    assert climbed.status is GameStatus.ACTIVE
    cashed = await harness.service.tower_cashout(game.game_id, "1")
    assert cashed.status is GameStatus.COMPLETED
    assert cashed.winner_ids == ["1"]
    payout = tower_payout_lamports(50_000_000, 4, 1)
    profit = payout - 50_000_000
    assert cashed.winner_payout_lamports == payout
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000 + payout
    assert harness.house_repo.record.sol_balance_lamports == 5_000_000_000 - profit


@pytest.mark.asyncio
async def test_tower_bomb_credits_house() -> None:
    harness = GameHarness()
    harness.service._rng = FixedRandomService(CoinSide.HEADS, tower=[0] * 8)
    harness.house_repo.record.sol_balance_lamports = 5_000_000_000
    start_house = harness.house_repo.record.sol_balance_lamports
    harness.seed_user("1", "10")
    game = await harness.service.create_game(
        player1_id="1",
        fiat_amount=Decimal("5"),
        side=CoinSide.HEADS,
        game_type=GameType.TOWER,
        tower_difficulty="easy",
    )
    lost = await harness.service.tower_pick(game.game_id, "1", 0)
    assert lost.status is GameStatus.COMPLETED
    assert lost.winner_ids == [HOUSE_USER_ID]
    assert lost.tower_hit == 0
    assert harness.users_repo.users["1"].sol_balance_lamports == 10_000_000_000 - 50_000_000
    assert harness.house_repo.record.sol_balance_lamports == start_house + 50_000_000
