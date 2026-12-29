from decimal import Decimal

import pytest

from casino.db.unit_of_work import discard_after_commit, enqueue_after_commit, flush_after_commit
from casino.discord_bot.presentation.config_view import CONFIG_SECTIONS, build_admin_config
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.domain.records import GuildConfigRecord, UserRecord
from casino.domain.wager_ranks import (
    WagerRank,
    parse_wager_rank_usd,
    remove_wager_rank,
    upsert_wager_rank,
    wager_rank_for,
    wager_rank_reward_rate,
    wager_rank_reward_usd,
)
from casino.services.wager_rank_reward_service import WagerRankRewardService
from casino.errors import ValidationError
from casino.repositories.mappers import DocumentMapper
from casino.utils.money import MathService
from tests.conftest import StubSettings
from tests.test_profile_history import _panel_text


RANKS = (
    WagerRank("bronze1", Decimal("50")),
    WagerRank("bronze2", Decimal("150")),
    WagerRank("silver1", Decimal("500")),
)


class _Container:
    math = MathService(300)
    settings = StubSettings()
    permissions = None
    guild_configs = None


def test_wager_rank_for_picks_highest_reached_threshold() -> None:
    assert wager_rank_for(RANKS, Decimal("0")) is None
    assert wager_rank_for(RANKS, Decimal("49.99")) is None
    assert wager_rank_for(RANKS, Decimal("50")).role_id == "bronze1"
    assert wager_rank_for(RANKS, Decimal("150")).role_id == "bronze2"
    assert wager_rank_for(RANKS, Decimal("499")).role_id == "bronze2"
    assert wager_rank_for(RANKS, Decimal("500")).role_id == "silver1"
    assert wager_rank_for(RANKS, Decimal("9000")).role_id == "silver1"


def test_upsert_and_remove_wager_rank() -> None:
    ranks = upsert_wager_rank([], "bronze1", Decimal("50"))
    ranks = upsert_wager_rank(ranks, "silver1", Decimal("500"))
    ranks = upsert_wager_rank(ranks, "bronze1", Decimal("75"))
    assert [rank.role_id for rank in ranks] == ["bronze1", "silver1"]
    assert ranks[0].wager_usd == Decimal("75.00")
    ranks = remove_wager_rank(ranks, "bronze1")
    assert [rank.role_id for rank in ranks] == ["silver1"]


def test_parse_wager_rank_usd() -> None:
    assert parse_wager_rank_usd("$1,250.5") == Decimal("1250.50")
    try:
        parse_wager_rank_usd("nope")
    except ValidationError:
        pass
    else:
        raise AssertionError("invalid amount should fail")


def test_mapper_round_trips_wager_ranks() -> None:
    mapper = DocumentMapper()
    config = mapper.guild_config_from_document(
        {
            "guildId": "1",
            "wagerRanks": [
                {"roleId": "silver1", "wagerUsd": "500"},
                {"roleId": "bronze1", "wagerUsd": "50.00"},
            ],
        }
    )
    assert [rank.role_id for rank in config.wager_ranks] == ["bronze1", "silver1"]
    document = mapper.guild_config_to_document(config)
    assert document["wagerRanks"] == [
        {"roleId": "bronze1", "wagerUsd": "50.00"},
        {"roleId": "silver1", "wagerUsd": "500"},
    ]


def test_admin_config_wager_ranks_section() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]
    config = GuildConfigRecord(
        guild_id="1",
        wager_ranks=[WagerRank("11", Decimal("50")), WagerRank("12", Decimal("150"))],
    )
    panel = build_admin_config(_Container(), factory, config, section="wager_ranks")  # type: ignore[arg-type]
    text = _panel_text(panel)
    labels = []
    buttons = []
    for item in panel.view.walk_children():
        options = getattr(item, "options", None)
        if options:
            labels.extend(option.label for option in options)
        label = getattr(item, "label", None)
        if label:
            buttons.append(str(label))
        placeholder = getattr(item, "placeholder", None)
        if placeholder:
            labels.append(str(placeholder))
    assert "Admin config · Wager ranks" in text
    assert "<@&11>" in text
    assert "$50.00" in text
    assert "Wager ranks" in [section.label for section in CONFIG_SECTIONS]
    assert "Add a wager rank role" in labels
    assert "Remove a wager rank" in labels
    assert "Sync ranks" in buttons
    panel.stop()


def test_wager_rank_reward_rates_and_amounts() -> None:
    assert wager_rank_reward_rate(Decimal("10")) == Decimal("0.01")
    assert wager_rank_reward_rate(Decimal("50")) == Decimal("0.01")
    assert wager_rank_reward_rate(Decimal("100")) == Decimal("0.0075")
    assert wager_rank_reward_rate(Decimal("500")) == Decimal("0.0075")
    assert wager_rank_reward_rate(Decimal("1000")) == Decimal("0.005")
    assert wager_rank_reward_rate(Decimal("3000")) == Decimal("0.005")
    assert wager_rank_reward_rate(Decimal("4500")) == Decimal("0.0025")
    assert wager_rank_reward_usd(WagerRank("a", Decimal("10"))) == Decimal("0.10")
    assert wager_rank_reward_usd(WagerRank("b", Decimal("100"))) == Decimal("0.75")
    assert wager_rank_reward_usd(WagerRank("c", Decimal("1000"))) == Decimal("5.00")
    assert wager_rank_reward_usd(WagerRank("d", Decimal("10500"))) == Decimal("26.25")


def test_rank_panel_lists_requirement_and_reward() -> None:
    factory = EmbedFactory(_Container())  # type: ignore[arg-type]

    class _Member:
        display_name = "Alice"
        display_avatar = type("Avatar", (), {"url": "https://example.com/a.png"})()

    panel = factory.wager_rank(
        _Member(),  # type: ignore[arg-type]
        wagered_usd=Decimal("120"),
        ranks=[
            WagerRank("11", Decimal("50")),
            WagerRank("12", Decimal("100")),
            WagerRank("13", Decimal("300")),
        ],
    )
    text = _panel_text(panel)
    assert "Rank · Alice" in text
    assert "$120.00" in text
    assert "<@&12>" in text
    assert "$50.00" in text
    assert "$0.50" in text
    assert "$0.75" in text
    assert "$2.25" in text
    assert "Reached" in text
    assert "Locked" in text
    panel.stop()


def test_after_commit_callbacks_wait_for_commit() -> None:
    session = type("Session", (), {})()
    seen: list[str] = []
    enqueue_after_commit(session, lambda: seen.append("paid"))
    assert seen == []
    flush_after_commit(session)
    assert seen == ["paid"]
    enqueue_after_commit(session, lambda: seen.append("aborted"))
    discard_after_commit(session)
    flush_after_commit(session)
    assert seen == ["paid"]


@pytest.mark.asyncio
async def test_pay_earned_skips_ranks_already_paid() -> None:
    claims: list[str] = []

    class Users:
        async def get(self, discord_id: str) -> UserRecord:
            return UserRecord(discord_id=discord_id, paid_wager_rank_ids=["11", "12"])

        async def get_or_create(self, discord_id: str) -> UserRecord:
            raise AssertionError("already paid ranks should not start a payout")

    class Configs:
        async def get(self, guild_id: str) -> GuildConfigRecord:
            return GuildConfigRecord(
                guild_id=guild_id,
                wager_ranks=[WagerRank("11", Decimal("50")), WagerRank("12", Decimal("100"))],
            )

    class Repo:
        async def claim_wager_rank_reward(self, *args, **kwargs):
            claims.append("claim")
            return None

    service = WagerRankRewardService(
        Users(),  # type: ignore[arg-type]
        Repo(),  # type: ignore[arg-type]
        Configs(),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        MathService(300),
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
    )
    paid = await service.pay_earned("1", "99", Decimal("150"))
    assert paid == []
    assert claims == []
