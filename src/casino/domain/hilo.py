from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from fractions import Fraction

from casino.errors import GameError

HILO_EDGE = Decimal("0.03")
HILO_RANKS = 13
HILO_TICK = Decimal("0.01")
HILO_MAX_STEPS = 24
HILO_RANK_LABELS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
HILO_SUIT_LABELS = ("♠", "♥", "♦", "♣")


def parse_hilo_guess(value: object) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"high", "higher", "h"}:
        return "high"
    if raw in {"low", "lower", "l"}:
        return "low"
    raise GameError("Guess higher or lower.")


def parse_hilo_rank(value: object) -> int:
    try:
        rank = int(value)
    except (TypeError, ValueError) as exc:
        raise GameError("That card rank is invalid.") from exc
    if rank < 1 or rank > HILO_RANKS:
        raise GameError("That card rank is invalid.")
    return rank


def hilo_tie_side(rank: object) -> str:
    """The one guess that also wins on a same-rank card. A–7 take lower; 8–K take higher."""
    current = parse_hilo_rank(rank)
    return "low" if current <= 7 else "high"


def hilo_includes_tie(rank: object, guess: object) -> bool:
    return parse_hilo_guess(guess) == hilo_tie_side(rank)


def hilo_chance(rank: object, guess: object) -> Fraction:
    current = parse_hilo_rank(rank)
    side = parse_hilo_guess(guess)
    winning = HILO_RANKS - current if side == "high" else current - 1
    if hilo_includes_tie(current, side):
        winning += 1
    return Fraction(winning, HILO_RANKS)


def hilo_step_multiplier(rank: object, guess: object) -> Decimal:
    chance = hilo_chance(rank, guess)
    if chance <= 0:
        return Decimal("0")
    raw = (Decimal("1") - HILO_EDGE) * Decimal(chance.denominator) / Decimal(chance.numerator)
    return raw.quantize(HILO_TICK, rounding=ROUND_DOWN)


def hilo_multiplier(ranks: list[int] | tuple[int, ...], guesses: list[str] | tuple[str, ...]) -> Decimal:
    if len(guesses) == 0:
        return Decimal("1.00")
    if len(ranks) < len(guesses):
        raise GameError("This hi-lo round is missing cards.")
    total = Decimal("1")
    for index, guess in enumerate(guesses):
        step = hilo_step_multiplier(ranks[index], guess)
        if step <= 0:
            return Decimal("0")
        total *= step
    return total.quantize(HILO_TICK, rounding=ROUND_DOWN)


def hilo_settled_multiplier(
    ranks: list[int] | tuple[int, ...],
    guesses: list[str] | tuple[str, ...],
    hit: int | None = None,
) -> Decimal:
    if hit is None:
        return hilo_multiplier(ranks, guesses)
    return hilo_multiplier(ranks, list(guesses)[: int(hit)])


def hilo_next_multiplier(
    ranks: list[int] | tuple[int, ...],
    guesses: list[str] | tuple[str, ...],
    guess: object,
) -> Decimal:
    if not ranks:
        return Decimal("0")
    return hilo_multiplier(ranks, [*guesses, parse_hilo_guess(guess)])


def hilo_payout_lamports(
    bet_lamports: int, ranks: list[int] | tuple[int, ...], guesses: list[str] | tuple[str, ...]
) -> int:
    if not guesses:
        return 0
    multiplier = hilo_multiplier(ranks, guesses)
    if multiplier <= 0:
        return 0
    return int((Decimal(int(bet_lamports)) * multiplier).to_integral_value(rounding=ROUND_DOWN))


def hilo_guess_wins(current: int, nxt: int, guess: object) -> bool:
    side = parse_hilo_guess(guess)
    drawn = int(nxt)
    rank = int(current)
    if drawn == rank:
        return hilo_includes_tie(rank, side)
    if side == "high":
        return drawn > rank
    return drawn < rank


def hilo_card_label(rank: int, suit: int) -> str:
    name = HILO_RANK_LABELS[parse_hilo_rank(rank) - 1]
    mark = HILO_SUIT_LABELS[int(suit) % 4]
    return f"{name}{mark}"


def format_hilo_multiplier(value: Decimal) -> str:
    quantized = Decimal(value).quantize(HILO_TICK, rounding=ROUND_DOWN)
    return format(quantized, "f")
