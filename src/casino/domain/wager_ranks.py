from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from casino.errors import ValidationError


@dataclass(frozen=True, slots=True)
class WagerRank:
    role_id: str
    wager_usd: Decimal


def parse_wager_rank_usd(raw: str) -> Decimal:
    try:
        amount = Decimal(str(raw).strip().replace("$", "").replace(",", ""))
    except (InvalidOperation, AttributeError) as exc:
        raise ValidationError("Enter a valid wager amount in USD.") from exc
    if amount < 0:
        raise ValidationError("Wager amount cannot be negative.")
    return amount.quantize(Decimal("0.01"))


def sorted_wager_ranks(ranks: list[WagerRank] | tuple[WagerRank, ...]) -> tuple[WagerRank, ...]:
    return tuple(sorted(ranks, key=lambda rank: (rank.wager_usd, rank.role_id)))


def wager_rank_for(ranks: list[WagerRank] | tuple[WagerRank, ...], total_wagered_usd: Decimal) -> WagerRank | None:
    earned = [rank for rank in ranks if total_wagered_usd >= rank.wager_usd]
    if not earned:
        return None
    return max(earned, key=lambda rank: (rank.wager_usd, rank.role_id))


def wager_rank_role_ids(ranks: list[WagerRank] | tuple[WagerRank, ...]) -> frozenset[str]:
    return frozenset(rank.role_id for rank in ranks)


def upsert_wager_rank(ranks: list[WagerRank], role_id: str, wager_usd: Decimal) -> list[WagerRank]:
    kept = [rank for rank in ranks if rank.role_id != role_id]
    kept.append(WagerRank(role_id=role_id, wager_usd=wager_usd))
    return list(sorted_wager_ranks(kept))


def remove_wager_rank(ranks: list[WagerRank], role_id: str) -> list[WagerRank]:
    return [rank for rank in ranks if rank.role_id != role_id]


def wager_rank_reward_rate(wager_usd: Decimal) -> Decimal:
    if wager_usd <= Decimal("50"):
        return Decimal("0.01")
    if wager_usd <= Decimal("500"):
        return Decimal("0.0075")
    if wager_usd <= Decimal("3000"):
        return Decimal("0.005")
    return Decimal("0.0025")


def wager_rank_reward_usd(rank: WagerRank) -> Decimal:
    return (rank.wager_usd * wager_rank_reward_rate(rank.wager_usd)).quantize(Decimal("0.01"))


def earned_wager_ranks(
    ranks: list[WagerRank] | tuple[WagerRank, ...],
    total_wagered_usd: Decimal,
) -> tuple[WagerRank, ...]:
    return tuple(rank for rank in sorted_wager_ranks(ranks) if total_wagered_usd >= rank.wager_usd)


def next_wager_rank(
    ranks: list[WagerRank] | tuple[WagerRank, ...],
    total_wagered_usd: Decimal,
) -> WagerRank | None:
    for rank in sorted_wager_ranks(ranks):
        if total_wagered_usd < rank.wager_usd:
            return rank
    return None
