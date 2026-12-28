from __future__ import annotations

from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.help_view import build_help_panel, help_categories
from casino.discord_bot.presentation.ids import ComponentIdCodec
from casino.utils.money import MathService
from tests.conftest import StubSettings
from tests.test_profile_history import _panel_text


class _Container:
    math = MathService(300)
    settings = StubSettings()


def test_help_overview_lists_categories_and_dropdown() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    panel = build_help_panel(factory, owner_id="1")
    text = _panel_text(panel)
    assert "Help" in text
    assert "Wallet" in text
    assert "House games" in text
    assert "/balance" in text
    labels = _select_labels(panel)
    assert labels == [category.label for category in help_categories(admin=False)]
    assert _select_custom_ids(panel) == [ComponentIdCodec().help_category("1")]
    panel.stop()


def test_help_social_category_lists_invites() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    panel = build_help_panel(factory, owner_id="1", category="social")
    text = _panel_text(panel)
    assert "/invites" in text
    assert "/weekly" in text
    assert "/rank" in text
    panel.stop()


def test_help_house_category_lists_house_commands() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    panel = build_help_panel(factory, owner_id="1", category="house")
    text = _panel_text(panel)
    assert "/videopoker" in text
    assert "/blackjack" in text
    assert "/hilo" in text
    panel.stop()


def test_help_admin_category_hidden_for_players() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    player = build_help_panel(factory, owner_id="1", category="admin", admin=False)
    staff = build_help_panel(factory, owner_id="1", category="admin", admin=True)
    assert "Admin" not in _select_labels(player)
    assert "/admin credit" not in _panel_text(player)
    assert "Admin" in _select_labels(staff)
    assert "/housestats" in _panel_text(staff)
    player.stop()
    staff.stop()


def test_help_category_id_round_trip() -> None:
    ids = ComponentIdCodec()
    custom_id = ids.help_category("99")
    assert custom_id.startswith("help:")
    assert ids.parse_help_category(custom_id) == "99"
    assert ids.parse_help_category("help:cat:") is None
    assert ids.parse_help_category("ticket:topic") is None


def _select_labels(panel) -> list[str]:
    labels: list[str] = []
    for item in panel.view.walk_children():
        options = getattr(item, "options", None)
        if options:
            labels.extend(option.label for option in options)
    return labels


def _select_custom_ids(panel) -> list[str]:
    custom_ids: list[str] = []
    for item in panel.view.walk_children():
        custom_id = getattr(item, "custom_id", None)
        if custom_id and getattr(item, "options", None):
            custom_ids.append(str(custom_id))
    return custom_ids
