from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.domain.enums import WagerRaceStatus
from casino.domain.records import WagerRaceRecord
from casino.utils.money import MathService, SolAmount
from tests.conftest import StubSettings
from tests.test_profile_history import _panel_text


class _Container:
    math = MathService(300)
    settings = StubSettings()


def test_tip_log_names_both_players_and_amount() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    panel = factory.tip_log("11", "22", SolAmount.parse("1.5"), amount_usd=Decimal("12.34"))
    text = _panel_text(panel)
    assert "<@11>" in text
    assert "<@22>" in text
    assert "$12.34" in text
    assert "1.5" in text
    panel.stop()


def test_settled_wager_race_history_shows_paid_places() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    race = WagerRaceRecord(
        race_id="wr_1",
        guild_id="1",
        status=WagerRaceStatus.COMPLETED,
        starts_at=datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
        ends_at=datetime(2026, 12, 27, 10, 0, tzinfo=UTC),
        settled_at=datetime(2026, 12, 27, 10, 0, tzinfo=UTC),
        wagers_lamports={"11": 5_000_000_000, "22": 1_000_000_000},
        wagers_usd_cents={"11": 50_000, "22": 10_000},
        prize_usd=["100", "50", "25", "10", "10"],
        payouts_lamports={"11": 1_000_000_000},
        place_ids=["11", "22"],
    )
    panel = factory.wager_race_table(race, history=True)
    text = _panel_text(panel)
    assert "Wager race settled" in text
    assert "Settled" in text
    assert "<@11>" in text
    assert "paid" in text
    panel.stop()


def _weekly_race() -> WagerRaceRecord:
    players = {str(place): (8 - place) * 1_000_000_000 for place in range(1, 8)}
    cents = {user_id: (8 - int(user_id)) * 10_000 for user_id in players}
    return WagerRaceRecord(
        race_id="wr_live",
        guild_id="1",
        status=WagerRaceStatus.OPEN,
        starts_at=datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
        ends_at=datetime(2026, 12, 27, 10, 0, tzinfo=UTC),
        wagers_lamports=players,
        wagers_usd_cents=cents,
        prize_usd=["100", "50", "25", "10", "10"],
    )


def test_weekly_panel_shows_place_and_neighbors() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    panel = factory.weekly_race(_weekly_race(), "4", viewer_id="4")
    text = _panel_text(panel)
    assert "is in **4** of **7**" in text
    assert "**2.** <@2>" in text
    assert "**3.** <@3>" in text
    assert "**4.** <@4>" in text
    assert "· you" in text
    assert "**5.** <@5>" in text
    assert "**6.** <@6>" in text
    assert "<@1>" not in text
    assert "<@7>" not in text
    panel.stop()


def test_weekly_panel_unranked_player() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    panel = factory.weekly_race(_weekly_race(), "99", viewer_id="99")
    text = _panel_text(panel)
    assert "not ranked this week" in text
    assert "Place a qualifying wager" in text
    panel.stop()
