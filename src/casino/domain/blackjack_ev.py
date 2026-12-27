from __future__ import annotations

from functools import lru_cache

from casino.domain.blackjack import BlackjackCard, BlackjackHand, is_natural_blackjack

# Infinite-deck model of this table: 8-deck shoe, dealer hits soft 17, 3:2,
# no peek, no surrender, no double after split, split once, one card on split aces.
_RANK_P = 1.0 / 13.0
_TEN_RANKS = frozenset({9, 10, 11, 12})


def _card_value(rank: int) -> int:
    if rank == 0:
        return 11
    if rank >= 9:
        return 10
    return rank + 1


def _add(total: int, soft: bool, rank: int) -> tuple[int, bool]:
    value = _card_value(rank)
    total += value
    if rank == 0:
        soft = True
    while total > 21 and soft:
        total -= 10
        soft = False
    return total, soft


def _start(cards: tuple[int, ...]) -> tuple[int, bool]:
    total = 0
    soft = False
    for rank in cards:
        total, soft = _add(total, soft, rank)
    return total, soft


@lru_cache(maxsize=None)
def _dealer_finish(total: int, soft: bool) -> tuple[float, float, float, float, float, float]:
    if total > 21:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    if total > 17 or (total == 17 and not soft):
        probs = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        probs[total - 17] = 1.0
        return (probs[0], probs[1], probs[2], probs[3], probs[4], probs[5])
    acc = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    for rank in range(13):
        nxt = _dealer_finish(*_add(total, soft, rank))
        for index in range(6):
            acc[index] += _RANK_P * nxt[index]
    return (acc[0], acc[1], acc[2], acc[3], acc[4], acc[5])


@lru_cache(maxsize=None)
def _dealer_outcomes(up_rank: int) -> tuple[float, float, float, float, float, float, float]:
    """P(17), P(18), P(19), P(20), P(21 non-BJ), P(bust), P(blackjack)."""
    up_total, up_soft = _add(0, False, up_rank)
    bj = 0.0
    rest = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    for hole in range(13):
        total, soft = _add(up_total, up_soft, hole)
        if (up_rank == 0 and hole in _TEN_RANKS) or (up_rank in _TEN_RANKS and hole == 0):
            bj += _RANK_P
            continue
        finished = _dealer_finish(total, soft)
        for index in range(6):
            rest[index] += _RANK_P * finished[index]
    return (rest[0], rest[1], rest[2], rest[3], rest[4], rest[5], bj)


def _stand_ev(total: int, soft: bool, up_rank: int, stake: float) -> float:
    if total > 21:
        return -stake
    p17, p18, p19, p20, p21, pbust, pbj = _dealer_outcomes(up_rank)
    ev = pbj * (-stake) + pbust * stake
    dealer_totals = ((17, p17), (18, p18), (19, p19), (20, p20), (21, p21))
    player = total if not (soft and total == 21) else 21
    for dealer_total, prob in dealer_totals:
        if player > dealer_total:
            ev += prob * stake
        elif player < dealer_total:
            ev -= prob * stake
    return ev


@lru_cache(maxsize=None)
def _best_play_ev(total: int, soft: bool, up_rank: int) -> float:
    if total > 21:
        return -1.0
    stand = _stand_ev(total, soft, up_rank, 1.0)
    hit = 0.0
    for rank in range(13):
        nxt_total, nxt_soft = _add(total, soft, rank)
        hit += _RANK_P * _best_play_ev(nxt_total, nxt_soft, up_rank)
    return max(stand, hit)


def _hit_ev(total: int, soft: bool, up_rank: int) -> float:
    ev = 0.0
    for rank in range(13):
        nxt_total, nxt_soft = _add(total, soft, rank)
        ev += _RANK_P * _best_play_ev(nxt_total, nxt_soft, up_rank)
    return ev


def _double_ev(total: int, soft: bool, up_rank: int) -> float:
    ev = 0.0
    for rank in range(13):
        nxt_total, nxt_soft = _add(total, soft, rank)
        ev += _RANK_P * _stand_ev(nxt_total, nxt_soft, up_rank, 2.0)
    return ev


def _split_hand_ev(rank: int, up_rank: int) -> float:
    ev = 0.0
    for draw in range(13):
        total, soft = _start((rank, draw))
        if rank == 0:
            ev += _RANK_P * _stand_ev(total, soft, up_rank, 1.0)
        else:
            ev += _RANK_P * _best_play_ev(total, soft, up_rank)
    return ev


def _split_ev(rank: int, up_rank: int) -> float:
    return 2.0 * _split_hand_ev(rank, up_rank)


def _action_evs(
    cards: tuple[int, ...],
    up_rank: int,
    *,
    can_double: bool,
    can_split: bool,
) -> dict[str, float]:
    total, soft = _start(cards)
    evs = {
        "stand": _stand_ev(total, soft, up_rank, 1.0),
        "hit": _hit_ev(total, soft, up_rank),
    }
    if can_double and len(cards) == 2:
        evs["double"] = _double_ev(total, soft, up_rank)
    if can_split and len(cards) == 2 and cards[0] == cards[1]:
        evs["split"] = _split_ev(cards[0], up_rank)
    return evs


def _mistake_units(evs: dict[str, float], action: str) -> float:
    chosen = evs[action]
    return max(0.0, max(evs.values()) - chosen)


def _ranks(cards: list[BlackjackCard]) -> tuple[int, ...]:
    return tuple(int(card.rank) for card in cards)


def _score_played_hand(
    hand: BlackjackHand,
    up_rank: int,
    *,
    opening_stake: int,
) -> int:
    cards = _ranks(hand.cards)
    if len(cards) < 2:
        return 0
    lost = 0.0
    if hand.doubled:
        evs = _action_evs(cards[:2], up_rank, can_double=True, can_split=not hand.from_split)
        lost += _mistake_units(evs, "double") * opening_stake
        return int(lost)
    prefix = 2
    while prefix < len(cards):
        window = cards[:prefix]
        total, _soft = _start(window)
        if total >= 21:
            break
        evs = _action_evs(
            window,
            up_rank,
            can_double=prefix == 2 and not hand.from_split,
            can_split=prefix == 2 and not hand.from_split and window[0] == window[1],
        )
        lost += _mistake_units(evs, "hit") * opening_stake
        prefix += 1
    total, _soft = _start(cards)
    if hand.stood and total <= 21:
        evs = _action_evs(
            cards,
            up_rank,
            can_double=len(cards) == 2 and not hand.from_split,
            can_split=len(cards) == 2 and not hand.from_split and cards[0] == cards[1],
        )
        lost += _mistake_units(evs, "stand") * opening_stake
    return int(lost)


def blackjack_mistake_lamports(
    player_hands: list[BlackjackHand],
    dealer_cards: list[BlackjackCard],
) -> int:
    if not player_hands or not dealer_cards:
        return 0
    if len(player_hands) == 1 and is_natural_blackjack(player_hands[0].cards):
        return 0
    up_rank = int(dealer_cards[0].rank)
    if len(player_hands) == 2 and player_hands[0].from_split:
        first, second = player_hands
        pair = (int(first.cards[0].rank), int(second.cards[0].rank))
        opening = int(first.bet_lamports)
        lost = _mistake_units(
            _action_evs(pair, up_rank, can_double=True, can_split=True),
            "split",
        ) * opening
        lost += _score_played_hand(first, up_rank, opening_stake=opening)
        lost += _score_played_hand(second, up_rank, opening_stake=int(second.bet_lamports))
        return int(lost)
    hand = player_hands[0]
    opening = int(hand.bet_lamports) // 2 if hand.doubled else int(hand.bet_lamports)
    return _score_played_hand(hand, up_rank, opening_stake=opening)


@lru_cache(maxsize=1)
def blackjack_rules_edge() -> float:
    player_ev = 0.0
    for first in range(13):
        for second in range(13):
            for up in range(13):
                weight = _RANK_P ** 3
                cards = (first, second)
                if is_natural_blackjack(
                    [BlackjackCard(rank=first, suit=0), BlackjackCard(rank=second, suit=1)]
                ):
                    _p17, _p18, _p19, _p20, _p21, _bust, pbj = _dealer_outcomes(up)
                    player_ev += weight * (0.0 * pbj + 1.5 * (1.0 - pbj))
                    continue
                evs = _action_evs(cards, up, can_double=True, can_split=first == second)
                player_ev += weight * max(evs.values())
    return -player_ev


# Computed from blackjack_rules_edge() for this table: no peek, H17, no DAS.
BLACKJACK_RULES_EDGE_BPS = 90


def blackjack_rules_edge_bps() -> int:
    return BLACKJACK_RULES_EDGE_BPS
