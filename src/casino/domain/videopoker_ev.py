from __future__ import annotations

from functools import lru_cache
from itertools import combinations

import numpy as np

from casino.domain.blackjack import BlackjackCard

# Wizard of Odds 8/5 Jacks or Better optimal return is 97.298434%.
VIDEOPOKER_RULES_EDGE_BPS = 270

_TABLE: np.ndarray | None = None
_BINOM: np.ndarray | None = None
_COMBOS: dict[int, np.ndarray] | None = None


def _card_index(card: BlackjackCard) -> int:
    return int(card.suit) * 13 + int(card.rank)


def _eval_batch(cards: np.ndarray) -> np.ndarray:
    n = cards.shape[0]
    ranks = (cards % 13).astype(np.int32)
    suits = (cards // 13).astype(np.int32)
    rows = np.arange(n, dtype=np.int32)[:, None]
    counts = np.bincount((ranks + 13 * rows).ravel(), minlength=n * 13).reshape(n, 13)
    suit_counts = np.bincount((suits + 4 * rows).ravel(), minlength=n * 4).reshape(n, 4)
    flush = (suit_counts == 5).any(axis=1)
    present = counts > 0
    uniq = present.sum(axis=1)
    straight = np.zeros(n, dtype=bool)
    for start in range(9):
        straight |= present[:, start : start + 5].all(axis=1)
    wheel = present[:, 0] & present[:, 1] & present[:, 2] & present[:, 3] & present[:, 4]
    broadway = present[:, 0] & present[:, 9] & present[:, 10] & present[:, 11] & present[:, 12]
    straight = (uniq == 5) & (straight | wheel | broadway)
    royal = flush & broadway
    maxc = counts.max(axis=1)
    pairs = (counts == 2).sum(axis=1)
    trips = (counts == 3).sum(axis=1)
    high_pair = (counts[:, 0] == 2) | (counts[:, 10] == 2) | (counts[:, 11] == 2) | (counts[:, 12] == 2)
    pay = np.zeros(n, dtype=np.int16)
    pay = np.where((pairs == 1) & (trips == 0) & (maxc == 2) & high_pair, 1, pay)
    pay = np.where(pairs == 2, 2, pay)
    pay = np.where((trips == 1) & (pairs == 0), 3, pay)
    pay = np.where(straight & ~flush, 4, pay)
    pay = np.where(flush & ~straight, 5, pay)
    pay = np.where((trips == 1) & (pairs == 1), 8, pay)
    pay = np.where(maxc == 4, 25, pay)
    pay = np.where(straight & flush & ~royal, 50, pay)
    pay = np.where(royal, 800, pay)
    return pay


def _binom() -> np.ndarray:
    global _BINOM
    if _BINOM is None:
        table = np.zeros((53, 6), dtype=np.int32)
        for n in range(53):
            table[n, 0] = 1
            for k in range(1, 6):
                if k <= n:
                    table[n, k] = table[n - 1, k - 1] + table[n - 1, k]
        _BINOM = table
    return _BINOM


def _colex(cards: np.ndarray) -> np.ndarray:
    ordered = np.sort(cards, axis=1)
    binom = _binom()
    return (
        binom[ordered[:, 0], 1]
        + binom[ordered[:, 1], 2]
        + binom[ordered[:, 2], 3]
        + binom[ordered[:, 3], 4]
        + binom[ordered[:, 4], 5]
    )


def _ensure_tables() -> tuple[np.ndarray, dict[int, np.ndarray]]:
    global _TABLE, _COMBOS
    if _TABLE is None:
        hands = np.array(list(combinations(range(52), 5)), dtype=np.uint8)
        table = np.zeros(2_598_960, dtype=np.int16)
        table[_colex(hands)] = _eval_batch(hands)
        _TABLE = table
    if _COMBOS is None:
        combos: dict[int, np.ndarray] = {0: np.zeros((1, 0), dtype=np.int16)}
        for draw in range(1, 6):
            combos[draw] = np.array(list(combinations(range(47), draw)), dtype=np.int16)
        _COMBOS = combos
    return _TABLE, _COMBOS


def videopoker_dealt_ids(cards: list[BlackjackCard] | tuple[BlackjackCard, ...]) -> tuple[int, int, int, int, int]:
    ids = tuple(_card_index(card) for card in cards)
    if len(ids) != 5:
        raise ValueError("A video poker hand needs five cards.")
    return ids  # type: ignore[return-value]


def videopoker_hold_mask(held: list[bool] | tuple[bool, ...]) -> int:
    mask = 0
    for index, keep in enumerate(held):
        if keep:
            mask |= 1 << index
    return mask


@lru_cache(maxsize=256)
def videopoker_hold_returns(dealt: tuple[int, int, int, int, int]) -> tuple[float, ...]:
    table, combos = _ensure_tables()
    dealt_arr = np.array(dealt, dtype=np.uint8)
    remaining = np.array([card for card in range(52) if card not in dealt], dtype=np.uint8)
    returns: list[float] = []
    for mask in range(32):
        draw = 5 - mask.bit_count()
        if draw == 0:
            returns.append(float(table[_colex(dealt_arr.reshape(1, 5))[0]]))
            continue
        extra = remaining[combos[draw]]
        hands = np.tile(dealt_arr, (extra.shape[0], 1))
        draw_index = 0
        for index in range(5):
            if mask & (1 << index):
                continue
            hands[:, index] = extra[:, draw_index]
            draw_index += 1
        returns.append(float(table[_colex(hands)].mean()))
    return tuple(returns)


def videopoker_mistake_return(
    dealt: list[BlackjackCard] | tuple[BlackjackCard, ...],
    held: list[bool] | tuple[bool, ...],
) -> float:
    ids = videopoker_dealt_ids(dealt)
    returns = videopoker_hold_returns(ids)
    actual = returns[videopoker_hold_mask(held if len(held) == 5 else [False] * 5)]
    return max(0.0, max(returns) - actual)


def videopoker_mistake_lamports(
    dealt: list[BlackjackCard] | tuple[BlackjackCard, ...],
    held: list[bool] | tuple[bool, ...],
    wager_lamports: int,
) -> int:
    if wager_lamports <= 0:
        return 0
    return int(videopoker_mistake_return(dealt, held) * int(wager_lamports))
