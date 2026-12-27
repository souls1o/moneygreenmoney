from __future__ import annotations

from collections import Counter
from decimal import ROUND_DOWN, Decimal

from casino.domain.blackjack import RANK_LABELS, SUIT_LABELS, BlackjackCard
from casino.errors import GameError

VIDEOPOKER_HAND_SIZE = 5
VIDEOPOKER_DECK_SIZE = 52
VIDEOPOKER_MAX_PAYOUT = 800

# Jacks or Better 8/5. Multipliers include the returned stake.
VIDEOPOKER_PAYTABLE: dict[str, int] = {
    "royal_flush": 800,
    "straight_flush": 50,
    "four_kind": 25,
    "full_house": 8,
    "flush": 5,
    "straight": 4,
    "three_kind": 3,
    "two_pair": 2,
    "jacks_or_better": 1,
    "nothing": 0,
}

VIDEOPOKER_HAND_LABELS: dict[str, str] = {
    "royal_flush": "Royal flush",
    "straight_flush": "Straight flush",
    "four_kind": "Four of a kind",
    "full_house": "Full house",
    "flush": "Flush",
    "straight": "Straight",
    "three_kind": "Three of a kind",
    "two_pair": "Two pair",
    "jacks_or_better": "Jacks or better",
    "nothing": "No win",
}

_HIGH_PAIR_RANKS = frozenset({0, 10, 11, 12})  # A, J, Q, K


def parse_videopoker_hold(value: object) -> int:
    try:
        index = int(value)
    except (TypeError, ValueError) as exc:
        raise GameError("That hold is invalid.") from exc
    if index < 0 or index >= VIDEOPOKER_HAND_SIZE:
        raise GameError("That hold is invalid.")
    return index


def videopoker_card_label(card: BlackjackCard) -> str:
    return f"{RANK_LABELS[card.rank]}{SUIT_LABELS[card.suit]}"


def videopoker_hand_label(hand: str | None) -> str:
    if not hand:
        return "Video poker"
    return VIDEOPOKER_HAND_LABELS.get(hand, hand.replace("_", " ").title())


def videopoker_multiplier(hand: str | None) -> int:
    if not hand:
        return 0
    return int(VIDEOPOKER_PAYTABLE.get(hand, 0))


def videopoker_payout_lamports(bet_lamports: int, hand: str | None) -> int:
    multiplier = videopoker_multiplier(hand)
    if multiplier <= 0 or bet_lamports <= 0:
        return 0
    return int((Decimal(bet_lamports) * Decimal(multiplier)).to_integral_value(rounding=ROUND_DOWN))


def videopoker_profit_lamports(bet_lamports: int, hand: str | None) -> int:
    payout = videopoker_payout_lamports(bet_lamports, hand)
    return max(payout - int(bet_lamports), 0)


def videopoker_paytable_lines() -> list[str]:
    lines = []
    for key, multiplier in VIDEOPOKER_PAYTABLE.items():
        if key == "nothing":
            continue
        lines.append(f"**{VIDEOPOKER_HAND_LABELS[key]}** — {multiplier}x")
    return lines


def _is_straight(ranks: list[int]) -> bool:
    unique = sorted(set(ranks))
    if len(unique) != 5:
        return False
    if unique == [0, 1, 2, 3, 4]:
        return True
    if unique == [0, 9, 10, 11, 12]:
        return True
    return unique[-1] - unique[0] == 4


def evaluate_videopoker_hand(cards: list[BlackjackCard] | tuple[BlackjackCard, ...]) -> str:
    if len(cards) != VIDEOPOKER_HAND_SIZE:
        raise GameError("A video poker hand needs five cards.")
    ranks = [int(card.rank) for card in cards]
    suits = [int(card.suit) for card in cards]
    flush = len(set(suits)) == 1
    straight = _is_straight(ranks)
    counts = Counter(ranks)
    frequencies = sorted(counts.values(), reverse=True)
    royal = flush and sorted(set(ranks)) == [0, 9, 10, 11, 12]
    if royal:
        return "royal_flush"
    if flush and straight:
        return "straight_flush"
    if frequencies == [4, 1]:
        return "four_kind"
    if frequencies == [3, 2]:
        return "full_house"
    if flush:
        return "flush"
    if straight:
        return "straight"
    if frequencies == [3, 1, 1]:
        return "three_kind"
    if frequencies == [2, 2, 1]:
        return "two_pair"
    if frequencies == [2, 1, 1, 1]:
        pair_rank = next(rank for rank, count in counts.items() if count == 2)
        if pair_rank in _HIGH_PAIR_RANKS:
            return "jacks_or_better"
    return "nothing"


def apply_videopoker_draw(
    cards: list[BlackjackCard],
    held: list[bool],
    deck: list[BlackjackCard] | tuple[BlackjackCard, ...],
    next_index: int,
) -> tuple[list[BlackjackCard], int]:
    if len(cards) != VIDEOPOKER_HAND_SIZE or len(held) != VIDEOPOKER_HAND_SIZE:
        raise GameError("This video poker hand is incomplete.")
    drawn = list(cards)
    cursor = int(next_index)
    for index, keep in enumerate(held):
        if keep:
            continue
        if cursor >= len(deck):
            raise GameError("This video poker deck is missing cards.")
        drawn[index] = deck[cursor]
        cursor += 1
    return drawn, cursor
