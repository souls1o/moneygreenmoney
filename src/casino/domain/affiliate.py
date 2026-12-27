from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from casino.domain.baccarat import BaccaratSide
from casino.domain.enums import GameType

AFFILIATE_BASE_BPS = 500
AFFILIATE_TIERS: tuple[tuple[Decimal, int], ...] = (
    (Decimal("0"), 500),
    (Decimal("500"), 600),
    (Decimal("1000"), 700),
    (Decimal("2500"), 800),
    (Decimal("5000"), 900),
    (Decimal("10000"), 1000),
)

# Expected house edge in basis points of the wager.
# Fixed-odds games use the built-in 3% edge. Blackjack and video poker use
# perfect-play rules edge; mistake EV is added on top of that base.
HOUSE_GAME_EDGE_BPS: dict[GameType, int] = {
    GameType.LIMBO: 300,
    GameType.MINES: 300,
    GameType.TOWER: 300,
    GameType.ROCKET: 300,
    GameType.HILO: 300,
    GameType.VIDEOPOKER: 270,
    GameType.BLACKJACK: 90,
}
BACCARAT_EDGE_BPS: dict[BaccaratSide, int] = {
    BaccaratSide.PLAYER: 124,
    BaccaratSide.BANKER: 106,
    BaccaratSide.TIE: 1436,
}


def affiliate_rate_bps(wagered_usd: Decimal) -> int:
    """Commission rate from post-bind referred wager volume."""
    rate = AFFILIATE_BASE_BPS
    amount = wagered_usd if wagered_usd > 0 else Decimal("0")
    for threshold, bps in AFFILIATE_TIERS:
        if amount >= threshold:
            rate = bps
    return rate


def next_affiliate_tier(wagered_usd: Decimal) -> tuple[Decimal, int] | None:
    amount = wagered_usd if wagered_usd > 0 else Decimal("0")
    for threshold, bps in AFFILIATE_TIERS:
        if amount < threshold:
            return threshold, bps
    return None


def affiliate_cut_lamports(collected_fee_lamports: int, rate_bps: int, human_count: int) -> int:
    if collected_fee_lamports <= 0 or rate_bps < 1 or human_count < 1:
        return 0
    return (collected_fee_lamports * rate_bps) // (10_000 * human_count)


def house_game_edge_bps(
    game_type: GameType,
    *,
    baccarat_side: BaccaratSide | None = None,
) -> int:
    if game_type is GameType.BACCARAT:
        if baccarat_side is None:
            return 0
        return BACCARAT_EDGE_BPS.get(baccarat_side, 0)
    return HOUSE_GAME_EDGE_BPS.get(game_type, 0)


def expected_house_profit_lamports(wager_lamports: int, edge_bps: int) -> int:
    if wager_lamports <= 0 or edge_bps <= 0:
        return 0
    return (int(wager_lamports) * int(edge_bps)) // 10_000


def affiliate_house_cut_lamports(
    wager_lamports: int,
    edge_bps: int,
    rate_bps: int,
    mistake_lamports: int = 0,
) -> int:
    expected = expected_house_profit_lamports(wager_lamports, edge_bps) + max(int(mistake_lamports), 0)
    if expected <= 0 or rate_bps < 1:
        return 0
    return (expected * int(rate_bps)) // 10_000


def format_affiliate_rate(rate_bps: int) -> str:
    whole, frac = divmod(rate_bps, 100)
    if frac == 0:
        return f"{whole}%"
    return f"{rate_bps / 100:.2f}%"


@dataclass(frozen=True, slots=True)
class AffiliateReferral:
    discord_id: str
    referred_wagered_usd: Decimal
    rate_bps: int
    referred_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AffiliateStats:
    referred_by: str | None
    referred_at: datetime | None
    own_referred_wagered_usd: Decimal
    own_rate_bps: int
    referral_count: int
    earned_lamports: int
    earned_usd: Decimal
    referrals: list[AffiliateReferral]
