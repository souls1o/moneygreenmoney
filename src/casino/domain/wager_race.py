from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal

from casino.domain.enums import GameType
from casino.errors import ValidationError
from casino.utils.money import SolAmount

RACE_WEEKDAY = 6
RACE_HOUR_GMT = 10
RACE_PLACES = 5
_PRIZE_TICK = Decimal("0.01")


def race_week_start(now: datetime) -> datetime:
    instant = now.astimezone(UTC)
    start = datetime(instant.year, instant.month, instant.day, RACE_HOUR_GMT, 0, tzinfo=UTC) - timedelta(
        days=(instant.weekday() - RACE_WEEKDAY) % 7
    )
    if instant < start:
        start -= timedelta(days=7)
    return start


def race_week_end(starts_at: datetime) -> datetime:
    return starts_at.astimezone(UTC) + timedelta(days=7)


def race_id_for(guild_id: str, starts_at: datetime) -> str:
    stamp = starts_at.astimezone(UTC).strftime("%Y%m%d")
    return f"wr_{guild_id}_{stamp}"


def parse_prize_usd(raw: str | Decimal | None) -> Decimal:
    if raw is None or str(raw).strip() == "":
        return Decimal("0")
    try:
        value = Decimal(str(raw).strip())
    except Exception as exc:
        raise ValidationError("Enter a valid USD prize.") from exc
    if not value.is_finite() or value < 0:
        raise ValidationError("Prize amounts cannot be negative.")
    return value.quantize(_PRIZE_TICK, rounding=ROUND_DOWN)


def prize_usd_list(first: Decimal, second: Decimal, third: Decimal, fourth_fifth: Decimal) -> list[Decimal]:
    return [first, second, third, fourth_fifth, fourth_fifth]


def qualifying_lamports(
    wager_lamports: int,
    *,
    game_type: GameType,
    limbo_target: Decimal | None = None,
) -> int:
    del game_type, limbo_target
    if wager_lamports <= 0:
        return 0
    return int(wager_lamports)


def usd_cents(value: Decimal) -> int:
    quantized = Decimal(value).quantize(_PRIZE_TICK, rounding=ROUND_DOWN)
    if quantized <= 0:
        return 0
    return int((quantized * Decimal("100")).to_integral_value(rounding=ROUND_DOWN))


def cents_to_usd(cents: int) -> Decimal:
    return (Decimal(int(cents)) / Decimal("100")).quantize(_PRIZE_TICK, rounding=ROUND_DOWN)


def qualifying_usd(wager_usd: Decimal, wager_lamports: int, counted_lamports: int) -> Decimal:
    if counted_lamports <= 0 or wager_lamports <= 0 or wager_usd <= 0:
        return Decimal("0")
    return (Decimal(wager_usd) * Decimal(counted_lamports) / Decimal(wager_lamports)).quantize(
        _PRIZE_TICK, rounding=ROUND_DOWN
    )


def ranked_entries(wagers: dict[str, int], *, limit: int | None = RACE_PLACES) -> list[tuple[str, int]]:
    ordered = sorted(
        ((user_id, int(lamports)) for user_id, lamports in wagers.items() if int(lamports) > 0),
        key=lambda item: (-item[1], item[0]),
    )
    if limit is None:
        return ordered
    return ordered[: max(int(limit), 0)]


def race_neighborhood(
    ranked: list[tuple[str, int]],
    user_id: str,
    *,
    radius: int = 2,
) -> tuple[int | None, list[tuple[int, str]]]:
    place = next((index for index, (player_id, _amount) in enumerate(ranked, start=1) if player_id == user_id), None)
    if place is None:
        return None, []
    start = max(1, place - max(int(radius), 0))
    end = min(len(ranked), place + max(int(radius), 0))
    return place, [(slot, ranked[slot - 1][0]) for slot in range(start, end + 1)]


def prizes_to_lamports(prizes_usd: list[Decimal], sol_price_usd: Decimal) -> list[int]:
    if sol_price_usd <= 0:
        return [0 for _ in prizes_usd]
    out: list[int] = []
    for usd in prizes_usd:
        if usd <= 0:
            out.append(0)
            continue
        sol = (usd / sol_price_usd).quantize(Decimal("0.000000001"), rounding=ROUND_DOWN)
        out.append(SolAmount.from_decimal(sol).lamports)
    return out
