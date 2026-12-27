from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from decimal import Decimal

import pytest

from casino.errors import InviteError
from casino.domain.invite import (
    InviteJoinRecord,
    InviteJoinStatus,
    InviteLinkRecord,
    InviteStats,
    invite_use_deltas,
    match_offline_invite_joins,
    parse_discord_ids,
)
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.services.balance_service import BalanceService
from casino.services.invite_service import InviteService
from casino.services.ledger_service import LedgerService
from casino.services.user_service import UserService
from casino.utils.identifiers import IdentifierFactory
from casino.utils.money import MathService, SolAmount
from tests.conftest import FrozenClock, StubPriceService, StubSettings
from tests.fakes import (
    MemoryHouseRepository,
    MemoryLedgerRepository,
    MemoryTransactionRepository,
    MemoryUserRepository,
    NullUnitOfWorkFactory,
)
from tests.test_profile_history import _panel_text


class MemoryInviteRepository:
    def __init__(self) -> None:
        self.links: dict[tuple[str, str], InviteLinkRecord] = {}
        self.links_by_code: dict[str, InviteLinkRecord] = {}
        self.joins: dict[tuple[str, str], InviteJoinRecord] = {}

    async def upsert_link(self, link: InviteLinkRecord, session=None) -> InviteLinkRecord:
        stored = deepcopy(link)
        self.links[(link.guild_id, link.user_id)] = stored
        self.links_by_code[link.code] = stored
        return deepcopy(stored)

    async def find_link(self, guild_id: str, user_id: str, session=None) -> InviteLinkRecord | None:
        link = self.links.get((guild_id, user_id))
        return deepcopy(link) if link else None

    async def find_link_by_code(self, code: str, session=None) -> InviteLinkRecord | None:
        link = self.links_by_code.get(code)
        return deepcopy(link) if link else None

    async def insert_join(self, join: InviteJoinRecord, session=None) -> bool:
        key = (join.guild_id, join.invitee_id)
        if key in self.joins:
            return False
        self.joins[key] = deepcopy(join)
        return True

    async def find_join(self, guild_id: str, invitee_id: str, session=None) -> InviteJoinRecord | None:
        join = self.joins.get((guild_id, invitee_id))
        return deepcopy(join) if join else None


    async def replace_join(self, join: InviteJoinRecord, session=None) -> bool:
        key = (join.guild_id, join.invitee_id)
        current = self.joins.get(key)
        if current is None or current.version != join.version:
            return False
        stored = deepcopy(join)
        stored.version += 1
        self.joins[key] = stored
        join.version += 1
        return True

    async def claim_payout(
        self,
        guild_id: str,
        invitee_id: str,
        *,
        paid_at: datetime,
        payout_lamports: int,
        payout_usd,
        session=None,
    ) -> InviteJoinRecord | None:
        join = self.joins.get((guild_id, invitee_id))
        if join is None or join.status is not InviteJoinStatus.JOINED or join.verified_at is None:
            return None
        join.status = InviteJoinStatus.PAID
        join.paid_at = paid_at
        join.payout_lamports = int(payout_lamports)
        join.payout_usd = Decimal(str(payout_usd))
        join.version += 1
        return deepcopy(join)

    async def release_payout(self, guild_id: str, invitee_id: str, session=None) -> None:
        join = self.joins.get((guild_id, invitee_id))
        if join is None or join.status is not InviteJoinStatus.PAID:
            return
        join.status = InviteJoinStatus.JOINED
        join.paid_at = None
        join.payout_lamports = 0
        join.payout_usd = Decimal("0")
        join.version += 1

    async def mark_verified(self, guild_id: str, invitee_id: str, verified_at: datetime, session=None):
        join = self.joins.get((guild_id, invitee_id))
        if join is None or join.status is not InviteJoinStatus.JOINED:
            return None
        join.verified_at = verified_at
        join.version += 1
        return deepcopy(join)

    async def list_for_inviter(self, guild_id: str, inviter_id: str, session=None) -> list[InviteJoinRecord]:
        return [
            deepcopy(join)
            for join in self.joins.values()
            if join.guild_id == guild_id and join.inviter_id == inviter_id
        ]

    async def list_pending(self, guild_id: str, session=None) -> list[InviteJoinRecord]:
        return [
            deepcopy(join)
            for join in self.joins.values()
            if join.guild_id == guild_id and join.status is InviteJoinStatus.JOINED
        ]

    async def list_paid_since(self, since: datetime | None = None, session=None) -> list[InviteJoinRecord]:
        found: list[InviteJoinRecord] = []
        for join in self.joins.values():
            if join.status is not InviteJoinStatus.PAID:
                continue
            if since is not None and (join.paid_at is None or join.paid_at < since):
                continue
            found.append(deepcopy(join))
        return found


class InviteHarness:
    def __init__(self) -> None:
        self.clock = FrozenClock()
        self.ids = IdentifierFactory()
        self.math = MathService(300)
        self.users_repo = MemoryUserRepository()
        self.house_repo = MemoryHouseRepository()
        self.house_repo.record.sol_balance_lamports = SolAmount.parse("5").lamports
        self.invites_repo = MemoryInviteRepository()
        ledger = LedgerService(MemoryLedgerRepository(), self.ids, self.clock)
        balances = BalanceService(
            self.users_repo,
            MemoryTransactionRepository(),
            self.house_repo,
            ledger,
            self.ids,
            self.clock,
        )
        users = UserService(self.users_repo, self.ids, self.clock, StubSettings())  # type: ignore[arg-type]
        self.service = InviteService(
            self.invites_repo,  # type: ignore[arg-type]
            users,
            balances,
            StubPriceService(Decimal("100")),
            self.math,
            self.clock,
            NullUnitOfWorkFactory(),
            reward_usd=Decimal("0.20"),
        )


@pytest.mark.asyncio
async def test_join_without_verification_does_not_pay() -> None:
    harness = InviteHarness()
    await harness.service.save_link("1", "inviter", "abc", "https://discord.gg/abc")
    join = await harness.service.record_join("1", "invitee", "abc")
    assert join is not None
    assert join.status is InviteJoinStatus.JOINED
    stats = await harness.service.stats("1", "inviter")
    assert stats.valid_invites == 0
    assert stats.pending_invites == 1
    assert stats.unverified_ids == ("invitee",)
    inviter = await harness.users_repo.find_by_discord_id("inviter")
    assert inviter is not None
    assert inviter.sol_balance_lamports == 0


@pytest.mark.asyncio
async def test_verified_custom_invite_pays_reward_from_house() -> None:
    harness = InviteHarness()
    start_house = harness.house_repo.record.sol_balance_lamports
    await harness.service.save_link("1", "inviter", "abc", "https://discord.gg/abc")
    await harness.service.record_join("1", "invitee", "abc")
    paid = await harness.service.on_verified("1", "invitee")
    assert paid is not None
    assert paid.status is InviteJoinStatus.PAID
    expected = harness.math.fiat_to_sol(Decimal("0.20"), Decimal("100")).lamports
    assert paid.payout_lamports == expected
    assert paid.payout_usd == Decimal("0.20")
    inviter = await harness.users_repo.find_by_discord_id("inviter")
    assert inviter is not None
    assert inviter.sol_balance_lamports == expected
    assert harness.house_repo.record.sol_balance_lamports == start_house - expected
    stats = await harness.service.stats("1", "inviter")
    assert stats.valid_invites == 1
    assert stats.pending_invites == 0
    assert stats.unverified_ids == ()
    assert stats.paid_lamports == expected
    assert stats.paid_usd == Decimal("0.20")
    assert stats.reward_usd == Decimal("0.20")


@pytest.mark.asyncio
async def test_unknown_or_self_invite_is_ignored() -> None:
    harness = InviteHarness()
    await harness.service.save_link("1", "inviter", "abc", "https://discord.gg/abc")
    assert await harness.service.record_join("1", "invitee", "other") is None
    assert await harness.service.record_join("1", "inviter", "abc") is None
    assert await harness.service.on_verified("1", "invitee") is None


@pytest.mark.asyncio
async def test_member_created_invite_pays_the_inviter() -> None:
    harness = InviteHarness()
    join = await harness.service.record_join("1", "invitee", "user-code", "inviter")
    assert join is not None
    assert join.inviter_id == "inviter"
    paid = await harness.service.on_verified("1", "invitee")
    assert paid is not None
    assert paid.status is InviteJoinStatus.PAID
    inviter = await harness.users_repo.find_by_discord_id("inviter")
    assert inviter is not None
    assert inviter.sol_balance_lamports == paid.payout_lamports


@pytest.mark.asyncio
async def test_legacy_bot_invite_still_credits_original_owner() -> None:
    harness = InviteHarness()
    await harness.service.save_link("1", "inviter", "old-bot", "https://discord.gg/old-bot")
    join = await harness.service.record_join(
        "1",
        "invitee",
        "old-bot",
        "bot-user",
        bot_user_id="bot-user",
    )
    assert join is not None
    assert join.inviter_id == "inviter"


@pytest.mark.asyncio
async def test_bot_invite_without_legacy_owner_is_ignored() -> None:
    harness = InviteHarness()
    assert (
        await harness.service.record_join(
            "1",
            "invitee",
            "bot-code",
            "bot-user",
            bot_user_id="bot-user",
        )
        is None
    )


@pytest.mark.asyncio
async def test_invite_pays_only_once() -> None:
    harness = InviteHarness()
    await harness.service.save_link("1", "inviter", "abc", "https://discord.gg/abc")
    await harness.service.record_join("1", "invitee", "abc")
    first = await harness.service.on_verified("1", "invitee")
    second = await harness.service.on_verified("1", "invitee")
    assert first is not None and second is not None
    assert first.payout_lamports == second.payout_lamports
    inviter = await harness.users_repo.find_by_discord_id("inviter")
    assert inviter is not None
    assert inviter.sol_balance_lamports == first.payout_lamports


@pytest.mark.asyncio
async def test_unfunded_house_leaves_invite_unpaid() -> None:
    harness = InviteHarness()
    harness.house_repo.record.sol_balance_lamports = 0
    await harness.service.save_link("1", "inviter", "abc", "https://discord.gg/abc")
    await harness.service.record_join("1", "invitee", "abc")
    join = await harness.service.on_verified("1", "invitee")
    assert join is not None
    assert join.status is InviteJoinStatus.JOINED
    assert join.verified_at is not None
    stats = await harness.service.stats("1", "inviter")
    assert stats.valid_invites == 0
    assert stats.pending_invites == 1
    assert stats.unverified_ids == ()


def test_invites_panel_shows_reward_count_and_payout() -> None:
    factory = EmbedFactory.__new__(EmbedFactory)
    factory._container = type(  # type: ignore[attr-defined]
        "Container",
        (),
        {"math": MathService(300)},
    )()
    panel = factory.invites(
        type("User", (), {"display_avatar": type("Avatar", (), {"url": "https://example.com/a.png"})()})(),
        InviteStats(
            reward_usd=Decimal("0.20"),
            valid_invites=3,
            pending_invites=1,
            paid_lamports=6_000_000,
            paid_usd=Decimal("0.60"),
            unverified_ids=("99",),
        ),
        member_role_configured=True,
    )
    text = _panel_text(panel)
    assert "$0.20" in text
    assert "3" in text
    assert "$0.60" in text
    assert "own Discord invite" in text
    assert "Unverified" in text
    assert "<@99>" in text
    panel.stop()


def test_parse_discord_ids_reads_mentions_and_raw_ids() -> None:
    assert parse_discord_ids("<@111111111111111111> <@!222222222222222222> 333333333333333333") == [
        "111111111111111111",
        "222222222222222222",
        "333333333333333333",
    ]
    assert parse_discord_ids("<@111111111111111111> 111111111111111111") == ["111111111111111111"]


def test_invite_use_deltas_detects_increment_and_deleted_code() -> None:
    assert invite_use_deltas({"abc": 1, "xyz": 0}, {"abc": 2, "xyz": 0}) == ["abc"]
    assert invite_use_deltas({"once": 0, "keep": 4}, {"keep": 4}) == ["once"]
    assert invite_use_deltas({"abc": 1}, {"abc": 1}) == []


def test_offline_invite_match_assigns_one_inviter() -> None:
    matches = match_offline_invite_joins(
        before_uses={"abc": 1},
        after_uses={"abc": 3},
        inviters={"abc": "inviter"},
        member_ids=["a", "b"],
    )
    assert matches == [("a", "abc", "inviter"), ("b", "abc", "inviter")]


def test_offline_invite_match_skips_ambiguous_inviters() -> None:
    matches = match_offline_invite_joins(
        before_uses={"abc": 0, "xyz": 0},
        after_uses={"abc": 1, "xyz": 1},
        inviters={"abc": "one", "xyz": "two"},
        member_ids=["a", "b"],
    )
    assert matches == []


def test_offline_invite_match_skips_vanity_mix() -> None:
    matches = match_offline_invite_joins(
        before_uses={"abc": 0},
        after_uses={"abc": 1},
        inviters={"abc": "inviter"},
        member_ids=["a"],
        vanity_delta=1,
    )
    assert matches == []


@pytest.mark.asyncio
async def test_offline_verified_join_pays_after_record() -> None:
    harness = InviteHarness()
    join = await harness.service.record_join("1", "invitee", "user-code", "inviter")
    assert join is not None
    paid = await harness.service.on_verified("1", "invitee")
    assert paid is not None
    assert paid.status is InviteJoinStatus.PAID
    found = await harness.service.find_join("1", "invitee")
    assert found is not None
    assert found.is_paid()


@pytest.mark.asyncio
async def test_repair_invite_records_and_pays_verified_missing_join() -> None:
    harness = InviteHarness()
    paid = await harness.service.repair_invite("1", "inviter", "invitee", verified=True)
    assert paid.is_paid()
    assert paid.inviter_id == "inviter"
    stats = await harness.service.stats("1", "inviter")
    assert stats.valid_invites == 1
    inviter = await harness.users_repo.find_by_discord_id("inviter")
    assert inviter is not None
    assert inviter.sol_balance_lamports == paid.payout_lamports


@pytest.mark.asyncio
async def test_repair_invite_waits_when_invitee_is_unverified() -> None:
    harness = InviteHarness()
    join = await harness.service.repair_invite("1", "inviter", "invitee", verified=False)
    assert join.is_paid() is False
    stats = await harness.service.stats("1", "inviter")
    assert stats.valid_invites == 0
    assert stats.pending_invites == 1


@pytest.mark.asyncio
async def test_repair_invite_is_idempotent_when_already_paid() -> None:
    harness = InviteHarness()
    first = await harness.service.repair_invite("1", "inviter", "invitee", verified=True)
    second = await harness.service.repair_invite("1", "inviter", "invitee", verified=True)
    assert first.payout_lamports == second.payout_lamports
    inviter = await harness.users_repo.find_by_discord_id("inviter")
    assert inviter is not None
    assert inviter.sol_balance_lamports == first.payout_lamports


@pytest.mark.asyncio
async def test_repair_invite_rejects_invitee_paid_to_someone_else() -> None:
    harness = InviteHarness()
    await harness.service.repair_invite("1", "other", "invitee", verified=True)
    with pytest.raises(InviteError):
        await harness.service.repair_invite("1", "inviter", "invitee", verified=True)


@pytest.mark.asyncio
async def test_repair_invite_moves_unpaid_join_to_the_correct_inviter() -> None:
    harness = InviteHarness()
    await harness.service.record_join("1", "invitee", "wrong-code", "other")
    paid = await harness.service.repair_invite("1", "inviter", "invitee", verified=True)
    assert paid.is_paid()
    assert paid.inviter_id == "inviter"
    other = await harness.service.stats("1", "other")
    owner = await harness.service.stats("1", "inviter")
    assert other.valid_invites == 0
    assert other.pending_invites == 0
    assert owner.valid_invites == 1
