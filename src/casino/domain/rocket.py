from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from fractions import Fraction

from casino.errors import GameError

ROCKET_EDGE = Decimal("0.03")
ROCKET_STAGES = 20
ROCKET_PAGE_STAGES = 5
ROCKET_TICK = Decimal("0.01")
ROCKET_DIFFICULTIES = {
    "easy": 19,
    "medium": 17,
    "hard": 15,
    "expert": 10,
}


def parse_rocket_difficulty(value: object) -> str:
    raw = str(value or "").strip().lower()
    if raw not in ROCKET_DIFFICULTIES:
        raise GameError("Choose Easy, Medium, Hard, or Expert.")
    return raw


def rocket_safe_stages(difficulty: object) -> int:
    return ROCKET_DIFFICULTIES[parse_rocket_difficulty(difficulty)]


def rocket_danger_samples(difficulty: object) -> int:
    return ROCKET_STAGES - rocket_safe_stages(difficulty)


def rocket_visible_stages(steps: int) -> tuple[int, ...]:
    current = max(int(steps), 0)
    page = (current // ROCKET_PAGE_STAGES) * ROCKET_PAGE_STAGES
    end = min(page + ROCKET_PAGE_STAGES, ROCKET_STAGES)
    return tuple(range(end - 1, page - 1, -1))


def rocket_survival_chance(difficulty: object, steps: int) -> Fraction:
    hopped = int(steps)
    if hopped < 0 or hopped > ROCKET_STAGES:
        raise GameError("That many stages cannot be cleared.")
    if hopped == 0:
        return Fraction(1)
    samples = rocket_danger_samples(difficulty)
    chance = Fraction(1)
    for index in range(samples):
        span = ROCKET_STAGES - index
        remain = span - hopped
        if remain <= 0:
            return Fraction(0)
        chance *= Fraction(remain, span)
    return chance


def rocket_multiplier(difficulty: object, steps: int) -> Decimal:
    if steps <= 0:
        return Decimal("1.00")
    chance = rocket_survival_chance(difficulty, steps)
    if chance == 0:
        return Decimal("0")
    raw = (Decimal("1") - ROCKET_EDGE) * Decimal(chance.denominator) / Decimal(chance.numerator)
    return raw.quantize(ROCKET_TICK, rounding=ROUND_DOWN)


def rocket_payout_lamports(bet_lamports: int, difficulty: object, steps: int) -> int:
    if steps <= 0:
        return 0
    chance = rocket_survival_chance(difficulty, steps)
    if chance == 0:
        return 0
    raw = (
        Decimal(int(bet_lamports))
        * (Decimal("1") - ROCKET_EDGE)
        * Decimal(chance.denominator)
        / Decimal(chance.numerator)
    )
    return int(raw.to_integral_value(rounding=ROUND_DOWN))


def format_rocket_multiplier(value: Decimal) -> str:
    quantized = Decimal(value).quantize(ROCKET_TICK, rounding=ROUND_DOWN)
    return format(quantized, "f")
