from __future__ import annotations

from decimal import Decimal

from casino.discord_bot.presentation.config_view import CONFIG_SECTIONS, build_admin_config
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.domain.records import GuildConfigRecord
from casino.utils.money import MathService
from tests.conftest import StubSettings
from tests.test_profile_history import _panel_text


class _Container:
    math = MathService(300)
    settings = StubSettings()
    permissions = None
    guild_configs = None


def _config() -> GuildConfigRecord:
    return GuildConfigRecord(
        guild_id="1",
        open_coinflip_channel_id="11",
        open_dice_channel_id="12",
        blackjack_outcomes_channel_id="13",
        wager_race_first_usd=Decimal("10"),
        wager_race_second_usd=Decimal("5"),
        wager_race_third_usd=Decimal("3"),
        wager_race_fourth_fifth_usd=Decimal("1"),
    )


def _panel(section: str = "overview"):
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    return build_admin_config(_Container(), factory, _config(), section=section)  # type: ignore[arg-type]


def test_admin_config_overview_uses_section_dropdown() -> None:
    panel = _panel()
    text = _panel_text(panel)
    labels = _select_labels(panel)
    assert "Admin config" in text
    assert "Choose a section from the dropdown" in text
    assert "<#11>" in text
    assert "Dice channels" not in _button_labels(panel)
    assert labels == [section.label for section in CONFIG_SECTIONS]
    assert _channel_select_count(panel) == 0
    panel.stop()


def test_admin_config_section_shows_only_that_section() -> None:
    panel = _panel("coinflip")
    text = _panel_text(panel)
    assert "Admin config · Coinflip" in text
    assert "Lobby" in text
    assert "House ledger" not in text
    assert "Jackpot" not in text
    assert _channel_select_count(panel) == 3
    assert "Set prizes" not in _button_labels(panel)
    panel.stop()


def test_admin_config_overview_lists_wager_ranks() -> None:
    panel = _panel()
    text = _panel_text(panel)
    assert "Wager ranks" in text
    assert "None set" in text
    panel.stop()


def test_admin_config_roles_section_has_role_and_command_dropdowns() -> None:
    panel = _panel("roles")
    text = _panel_text(panel)
    assert "Admin config · Roles" in text
    assert "Admin role" in text
    assert "Support role" in text
    labels = _select_labels(panel)
    assert "Roles" in labels
    assert "/admin credit" in labels
    assert "/check_balance" in labels
    panel.stop()


def test_admin_config_race_section_has_prize_button() -> None:
    panel = _panel("race")
    text = _panel_text(panel)
    assert "Admin config · Wager race" in text
    assert "$10.00" in text or "10" in text
    assert "Set prizes" in _button_labels(panel)
    assert _channel_select_count(panel) == 3
    panel.stop()


def _select_labels(panel) -> list[str]:
    labels: list[str] = []
    for item in panel.view.walk_children():
        options = getattr(item, "options", None)
        if options:
            labels.extend(option.label for option in options)
    return labels


def _button_labels(panel) -> list[str]:
    labels: list[str] = []
    for item in panel.view.walk_children():
        label = getattr(item, "label", None)
        if label:
            labels.append(str(label))
    return labels


def _channel_select_count(panel) -> int:
    count = 0
    for item in panel.view.walk_children():
        if item.__class__.__name__ == "_ConfigChannelSelect":
            count += 1
    return count
