from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


INVITE_REWARD_USD = Decimal("0.20")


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
