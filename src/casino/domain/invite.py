from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


INVITE_REWARD_USD = Decimal("0.20")
_DISCORD_ID_RE = re.compile(r"<@!?(\d{15,22})>|\b(\d{15,22})\b")


def parse_discord_ids(raw: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _DISCORD_ID_RE.finditer(raw or ""):
        value = match.group(1) or match.group(2)
        if value in seen:
            continue
        seen.add(value)
        found.append(value)
    return found


class InviteJoinStatus(StrEnum):
    JOINED = "joined"
    PAID = "paid"


@dataclass(slots=True)
class InviteLinkRecord:
    guild_id: str
    user_id: str
    code: str
    url: str
    created_at: datetime | None = None


@dataclass(slots=True)
class InviteJoinRecord:
    guild_id: str
    invitee_id: str
    inviter_id: str
    invite_code: str
    status: InviteJoinStatus = InviteJoinStatus.JOINED
    joined_at: datetime | None = None
    verified_at: datetime | None = None
    paid_at: datetime | None = None
    payout_lamports: int = 0
    payout_usd: Decimal = Decimal("0")
    version: int = 0

    def is_paid(self) -> bool:
        return self.status is InviteJoinStatus.PAID


@dataclass(frozen=True, slots=True)
class InviteStats:
    reward_usd: Decimal
    valid_invites: int
    pending_invites: int
    paid_lamports: int
    paid_usd: Decimal
    unverified_ids: tuple[str, ...] = ()
    invite_url: str | None = None


def invite_use_deltas(before_uses: dict[str, int], after_uses: dict[str, int]) -> list[str]:
    """Invite codes whose uses rose, plus one-use codes that disappeared after a join."""
    increased = [
        code
        for code, uses in after_uses.items()
        if int(uses) > int(before_uses.get(code, 0))
    ]
    for code in before_uses:
        if code not in after_uses and code not in increased:
            increased.append(code)
    return increased


def match_offline_invite_joins(
    *,
    before_uses: dict[str, int],
    after_uses: dict[str, int],
    inviters: dict[str, str | None],
    member_ids: list[str],
    vanity_delta: int = 0,
) -> list[tuple[str, str, str | None]]:
    """Match members who joined while offline when the inviter is unambiguous."""
    if vanity_delta > 0 or not member_ids:
        return []
    deltas: dict[str, int] = {}
    for code, uses in after_uses.items():
        delta = int(uses) - int(before_uses.get(code, 0))
        if delta > 0:
            deltas[code] = delta
    missing = [code for code in before_uses if code not in after_uses]
    if missing:
        if len(missing) == 1 and not deltas and len(member_ids) == 1:
            code = missing[0]
            return [(member_ids[0], code, inviters.get(code))]
        return []
    total = sum(deltas.values())
    if total <= 0 or total != len(member_ids):
        return []
    owners = {inviters.get(code) for code in deltas}
    if len(deltas) == 1 or len(owners) == 1:
        code = next(iter(deltas))
        inviter_id = inviters.get(code)
        return [(member_id, code, inviter_id) for member_id in member_ids]
    return []
