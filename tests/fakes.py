from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal

from casino.domain.blackjack import BlackjackHand
from casino.domain.enums import (
    BaccaratStatus,
    CoinSide,
    GameStatus,
    JackpotStatus,
    RainStatus,
    TicketStatus,
    TransactionStatus,
    WagerRaceStatus,
    TransactionType,
    UserRole,
)
from casino.domain.records import (
    HOUSE_USER_ID,
    GameRecord,
    is_house_seat,
    HouseTreasuryRecord,
    JackpotRecord,
    LedgerRecord,
    WagerRaceRecord,
    RainRecord,
    TicketRecord,
    TransactionRecord,
    UserRecord,
)
from casino.errors import AlreadyProcessedError, InsufficientBalanceError, InsufficientHouseReserveError, NotFoundError
from casino.utils.money import SolAmount


class MemoryUserRepository:
    def __init__(self) -> None:
        self.users: dict[str, UserRecord] = {}

    async def find_by_discord_id(self, discord_id: str, session=None) -> UserRecord | None:
        user = self.users.get(discord_id)
        return self._clone(user) if user else None

    async def find_by_deposit_memo(self, memo: str, session=None) -> UserRecord | None:
        for user in self.users.values():
            if user.deposit_memo == memo:
                return self._clone(user)
        return None

    async def find_by_deposit_address(self, address: str, session=None) -> UserRecord | None:
        for user in self.users.values():
            if user.deposit_address == address:
                return self._clone(user)
        return None

    async def list_deposit_wallets(self, session=None) -> list[tuple[str, str]]:
        return [
            (user.discord_id, user.deposit_address)
            for user in self.users.values()
            if user.deposit_address
        ]

    async def insert(self, user: UserRecord, session=None) -> None:
        self.users[user.discord_id] = user

    async def credit_balance(
        self,
        discord_id: str,
        amount: SolAmount,
        *,
        deposited: SolAmount | None = None,
        won: SolAmount | None = None,
        withdrawn_refund: SolAmount | None = None,
        fees_paid: SolAmount | None = None,
        games_played: int = 0,
        games_won: int = 0,
        now: datetime,
        session=None,
    ) -> UserRecord:
        user = self.users[discord_id]
        user.sol_balance_lamports += amount.lamports
        if deposited:
            user.total_deposited_lamports += deposited.lamports
        if won:
            user.total_won_lamports += won.lamports
        if withdrawn_refund:
            user.total_withdrawn_lamports = max(user.total_withdrawn_lamports - withdrawn_refund.lamports, 0)
        if fees_paid:
            user.total_fees_paid_lamports += fees_paid.lamports
        user.games_played += games_played
        user.games_won += games_won
        user.version += 1
        user.updated_at = now
        return self._clone(user)

    async def debit_balance(
        self,
        discord_id: str,
        amount: SolAmount,
        *,
        wagered: SolAmount | None = None,
        withdrawn: SolAmount | None = None,
        now: datetime,
        session=None,
    ) -> UserRecord:
        user = self.users.get(discord_id)
        if user is None:
            raise NotFoundError("User was not found.")
        if user.sol_balance_lamports < amount.lamports:
            raise InsufficientBalanceError()
        user.sol_balance_lamports -= amount.lamports
        if wagered:
            user.total_wagered_lamports += wagered.lamports
        if withdrawn:
            user.total_withdrawn_lamports += withdrawn.lamports
        user.version += 1
        user.updated_at = now
        return self._clone(user)

    async def set_wallet(self, discord_id: str, wallet: str, now: datetime, session=None) -> UserRecord | None:
        user = self.users.get(discord_id)
        if user is None:
            return None
        user.wallet_address = wallet
        user.updated_at = now
        user.version += 1
        return self._clone(user)

    async def set_deposit_address(self, discord_id: str, address: str, now: datetime, session=None) -> UserRecord | None:
        user = self.users.get(discord_id)
        if user is None:
            return None
        user.deposit_address = address
        user.updated_at = now
        user.version += 1
        return self._clone(user)

    async def apply_game_stats(
        self,
        discord_id: str,
        *,
        wagered: SolAmount,
        wagered_usd: Decimal,
        max_bet_usd: Decimal,
        fees_paid: SolAmount,
        won: bool,
        now: datetime,
        session=None,
        won_usd: Decimal = Decimal("0"),
    ) -> UserRecord:
        user = self.users[discord_id]
        user.games_played += 1
        if won:
            user.games_won += 1
        user.total_wagered_lamports += wagered.lamports
        user.total_fees_paid_lamports += fees_paid.lamports
        user.total_wagered_usd += wagered_usd
        user.total_won_usd += won_usd
        if max_bet_usd > user.max_bet_usd:
            user.max_bet_usd = max_bet_usd
        if user.referred_by:
            user.referred_wagered_usd += wagered_usd
            user.referred_wagered_lamports += wagered.lamports
        user.updated_at = now
        return self._clone(user)

    async def claim_wager_rank_reward(self, discord_id: str, role_id: str, now: datetime, session=None) -> UserRecord | None:
        user = self.users.get(discord_id)
        if user is None or role_id in user.paid_wager_rank_ids:
            return None
        user.paid_wager_rank_ids.append(role_id)
        user.updated_at = now
        user.version += 1
        return self._clone(user)

    async def release_wager_rank_reward(self, discord_id: str, role_id: str, now: datetime, session=None) -> None:
        user = self.users.get(discord_id)
        if user is None:
            return
        user.paid_wager_rank_ids = [item for item in user.paid_wager_rank_ids if item != role_id]
        user.updated_at = now
        user.version += 1

    async def bind_referrer(self, discord_id: str, referrer_id: str, now: datetime, session=None) -> UserRecord | None:
        user = self.users.get(discord_id)
        if user is None or user.referred_by:
            return None
        user.referred_by = referrer_id
        user.referred_at = now
        user.referred_wagered_usd = Decimal("0")
        user.referred_wagered_lamports = 0
        user.updated_at = now
        user.version += 1
        return self._clone(user)

    async def list_referred_by(self, referrer_id: str, session=None) -> list[UserRecord]:
        referred = [
            self._clone(user)
            for user in self.users.values()
            if user.referred_by == referrer_id
        ]
        referred.sort(key=lambda user: user.referred_at.isoformat() if user.referred_at else "")
        return referred

    async def add_affiliate_earnings(
        self,
        discord_id: str,
        amount: SolAmount,
        earned_usd: Decimal,
        now: datetime,
        session=None,
    ) -> UserRecord | None:
        user = self.users.get(discord_id)
        if user is None:
            return None
        user.affiliate_earned_lamports += amount.lamports
        user.affiliate_earned_usd += earned_usd
        user.updated_at = now
        user.version += 1
        return self._clone(user)

    async def set_fairness(
        self,
        discord_id: str,
        *,
        client_seed: str,
        next_server_seed: str,
        next_server_seed_hash: str,
        fair_nonce: int,
        now: datetime,
        session=None,
    ) -> UserRecord | None:
        user = self.users.get(discord_id)
        if user is None:
            return None
        user.fair_client_seed = client_seed
        user.next_server_seed = next_server_seed
        user.next_server_seed_hash = next_server_seed_hash
        user.fair_nonce = int(fair_nonce)
        user.updated_at = now
        user.version += 1
        return self._clone(user)

    async def add_investor_shares(self, discord_id: str, shares: int, now: datetime, session=None) -> UserRecord:
        user = self.users.get(discord_id)
        if user is None:
            raise NotFoundError("User was not found.")
        user.investor_shares += shares
        user.updated_at = now
        user.version += 1
        return self._clone(user)

    async def remove_investor_shares(self, discord_id: str, shares: int, now: datetime, session=None) -> UserRecord:
        user = self.users.get(discord_id)
        if user is None:
            raise NotFoundError("User was not found.")
        if user.investor_shares < shares:
            raise InsufficientBalanceError("You do not have that many house shares to withdraw.")
        user.investor_shares -= shares
        user.updated_at = now
        user.version += 1
        return self._clone(user)

    def _clone(self, user: UserRecord) -> UserRecord:
        return UserRecord(
            discord_id=user.discord_id,
            sol_balance_lamports=user.sol_balance_lamports,
            total_deposited_lamports=user.total_deposited_lamports,
            total_withdrawn_lamports=user.total_withdrawn_lamports,
            total_wagered_lamports=user.total_wagered_lamports,
            total_won_lamports=user.total_won_lamports,
            total_fees_paid_lamports=user.total_fees_paid_lamports,
            total_wagered_usd=user.total_wagered_usd,
            total_won_usd=user.total_won_usd,
            max_bet_usd=user.max_bet_usd,
            games_played=user.games_played,
            games_won=user.games_won,
            display_currency=user.display_currency,
            wallet_address=user.wallet_address,
            deposit_address=user.deposit_address,
            deposit_memo=user.deposit_memo,
            roles=list(user.roles),
            referred_by=user.referred_by,
            referred_at=user.referred_at,
            referred_wagered_usd=user.referred_wagered_usd,
            referred_wagered_lamports=user.referred_wagered_lamports,
            affiliate_earned_lamports=user.affiliate_earned_lamports,
            affiliate_earned_usd=user.affiliate_earned_usd,
            paid_wager_rank_ids=list(user.paid_wager_rank_ids),
            investor_shares=user.investor_shares,
            fair_client_seed=user.fair_client_seed,
            next_server_seed=user.next_server_seed,
            next_server_seed_hash=user.next_server_seed_hash,
            fair_nonce=user.fair_nonce,
            version=user.version,
            created_at=user.created_at,
            updated_at=user.updated_at,
        )


class MemoryGameRepository:
    def __init__(self) -> None:
        self.games: dict[str, GameRecord] = {}

    async def insert(self, game: GameRecord, session=None) -> None:
        self.games[game.game_id] = game

    async def find_by_id(self, game_id: str, session=None) -> GameRecord | None:
        game = self.games.get(game_id)
        return self._clone(game) if game else None

    async def list_by_player(self, discord_id: str, limit: int = 10, skip: int = 0) -> list[GameRecord]:
        matches = [
            self._clone(game)
            for game in self.games.values()
            if game.status is GameStatus.COMPLETED and game.has_player(discord_id)
        ]
        matches.sort(key=lambda game: game.resolved_at or game.created_at or datetime.min, reverse=True)
        return matches[skip : skip + limit]

    async def count_completed_by_player(self, discord_id: str) -> int:
        return sum(
            1
            for game in self.games.values()
            if game.status is GameStatus.COMPLETED and game.has_player(discord_id)
        )

    async def list_completed_by_player(self, discord_id: str) -> list[GameRecord]:
        return await self.list_by_player(discord_id, limit=10_000, skip=0)

    async def sum_player_wagered_since(self, discord_id: str, since: datetime) -> int:
        total = 0
        for game in self.games.values():
            if game.status is not GameStatus.COMPLETED or not game.has_player(discord_id):
                continue
            if game.resolved_at is None or game.resolved_at < since:
                continue
            total += game.wager_for(discord_id).lamports
        return total

    async def try_add_to_side(
        self,
        game_id: str,
        player_id: str,
        side: CoinSide,
        seats_per_side: int,
        *,
        house_seat: bool = False,
        session=None,
    ) -> GameRecord | None:
        game = self.games.get(game_id)
        if game is None or game.status != GameStatus.PENDING:
            return None
        if game.has_player(player_id):
            return None
        target = game.heads_ids if side is CoinSide.HEADS else game.tails_ids
        if len(target) >= seats_per_side:
            return None
        target.append(player_id)
        if house_seat or is_house_seat(player_id):
            game.house_seat_ids.append(player_id)
        game.version += 1
        return self._clone(game)

    async def try_mark_ready(self, game_id: str, player_id: str, session=None) -> GameRecord | None:
        game = self.games.get(game_id)
        if game is None or game.status != GameStatus.PENDING:
            return None
        if not game.has_player(player_id) or player_id == HOUSE_USER_ID:
            return None
        if player_id in game.ready_ids:
            return None
        game.ready_ids.append(player_id)
        game.version += 1
        return self._clone(game)

    async def list_completed(self, guild_id: str, limit: int = 10) -> list[GameRecord]:
        matches = [
            self._clone(game)
            for game in self.games.values()
            if game.guild_id == guild_id and game.status is GameStatus.COMPLETED
        ]
        matches.sort(key=lambda game: game.resolved_at or game.created_at or datetime.min, reverse=True)
        return matches[:limit]

    async def list_unposted(self, created_before: datetime, limit: int = 50) -> list[GameRecord]:
        matches = [
            self._clone(game)
            for game in self.games.values()
            if not game.has_discord_listing()
            and game.status in {GameStatus.PENDING, GameStatus.ACTIVE, GameStatus.COMPLETED}
            and game.created_at is not None
            and game.created_at <= created_before
        ]
        matches.sort(key=lambda game: game.created_at or datetime.min)
        return matches[:limit]

    async def list_open(self, limit: int | None = 20) -> list[GameRecord]:
        matches = [
            self._clone(game)
            for game in self.games.values()
            if game.status in {GameStatus.PENDING, GameStatus.ACTIVE}
        ]
        matches.sort(key=lambda game: game.created_at or datetime.min, reverse=True)
        if limit is None:
            return matches
        return matches[:limit]

    async def count_open(self) -> int:
        return sum(
            1
            for game in self.games.values()
            if game.status in {GameStatus.PENDING, GameStatus.ACTIVE}
        )

    async def list_completed_since(self, since: datetime | None = None) -> list[GameRecord]:
        matches = [
            self._clone(game)
            for game in self.games.values()
            if game.status is GameStatus.COMPLETED
            and (since is None or (game.resolved_at is not None and game.resolved_at >= since))
        ]
        matches.sort(key=lambda game: game.resolved_at or game.created_at or datetime.min, reverse=True)
        return matches

    async def replace(self, game: GameRecord, session=None) -> bool:
        current = self.games.get(game.game_id)
        if current is None or current.version != game.version:
            return False
        game.version += 1
        self.games[game.game_id] = game
        return True

    async def set_listing_ref(self, game_id: str, channel_id: str, message_id: str, session=None) -> None:
        game = self.games[game_id]
        game.channel_id = channel_id
        game.message_id = message_id

    async def set_private_ref(self, game_id: str, channel_id: str, message_id: str, session=None) -> None:
        game = self.games[game_id]
        game.private_channel_id = channel_id
        game.private_message_id = message_id

    async def set_table_number(self, game_id: str, table_number: int, session=None) -> None:
        self.games[game_id].table_number = table_number

    async def find_pending_in_channel(self, channel_id: str, session=None) -> GameRecord | None:
        for game in self.games.values():
            if game.private_channel_id == channel_id and game.status is GameStatus.PENDING:
                return self._clone(game)
        return None

    async def find_active_in_channel(self, channel_id: str, session=None) -> GameRecord | None:
        for game in self.games.values():
            if game.private_channel_id == channel_id and game.status is GameStatus.ACTIVE:
                return self._clone(game)
        return None

    async def list_due_channel_deletes(self, now: datetime, limit: int = 50) -> list[GameRecord]:
        matches = [
            self._clone(game)
            for game in self.games.values()
            if game.channel_delete_at is not None and game.channel_delete_at <= now
        ]
        return matches[:limit]

    async def clear_channel_delete_at(self, game_id: str, session=None) -> None:
        game = self.games.get(game_id)
        if game is not None:
            game.channel_delete_at = None

    async def set_guild_id(self, game_id: str, guild_id: str, session=None) -> None:
        self.games[game_id].guild_id = guild_id

    async def try_remove_player(self, game_id: str, player_id: str, session=None) -> GameRecord | None:
        game = self.games.get(game_id)
        if game is None or game.status != GameStatus.PENDING or not game.has_player(player_id):
            return None
        game.heads_ids = [seat for seat in game.heads_ids if seat != player_id]
        game.tails_ids = [seat for seat in game.tails_ids if seat != player_id]
        game.ready_ids = [seat for seat in game.ready_ids if seat != player_id]
        game.house_seat_ids = [seat for seat in game.house_seat_ids if seat != player_id]
        game.target_picks.pop(player_id, None)
        game.version += 1
        return self._clone(game)

    async def list_due_auto_flips(self, now: datetime, limit: int = 50) -> list[GameRecord]:
        matches = [
            self._clone(game)
            for game in self.games.values()
            if game.status is GameStatus.PENDING and game.auto_flip_at is not None and game.auto_flip_at <= now
        ]
        return matches[:limit]

    async def cancel_if_pending(self, game_id: str, status: GameStatus, now: datetime, session=None) -> GameRecord | None:
        game = self.games.get(game_id)
        if game is None or game.status != GameStatus.PENDING:
            return None
        game.status = status
        game.resolved_at = now
        game.version += 1
        return self._clone(game)

    def _clone(self, game: GameRecord) -> GameRecord:
        return GameRecord(
            game_id=game.game_id,
            status=game.status,
            creator_id=game.creator_id,
            bet_amount_lamports=game.bet_amount_lamports,
            currency=game.currency,
            bet_amount_fiat=game.bet_amount_fiat,
            bet_amount_usd=game.bet_amount_usd,
            player_wager_lamports=dict(game.player_wager_lamports),
            game_type=game.game_type,
            mode=game.mode,
            heads_ids=list(game.heads_ids),
            tails_ids=list(game.tails_ids),
            house_seat_ids=list(game.house_seat_ids),
            ready_ids=list(game.ready_ids),
            winner_id=game.winner_id,
            winner_ids=list(game.winner_ids),
            winner_side=game.winner_side,
            house_fee_lamports=game.house_fee_lamports,
            house_fee_usd=game.house_fee_usd,
            winner_payout_lamports=game.winner_payout_lamports,
            per_winner_payout_lamports=game.per_winner_payout_lamports,
            coin_result=game.coin_result,
            coin_flips=list(game.coin_flips),
            version=game.version,
            guild_id=game.guild_id,
            channel_id=game.channel_id,
            message_id=game.message_id,
            private_channel_id=game.private_channel_id,
            private_message_id=game.private_message_id,
            server_seed_hash=game.server_seed_hash,
            server_seed=game.server_seed,
            client_seed=game.client_seed,
            client_seeds=dict(game.client_seeds),
            nonce=game.nonce,
            ledger_ids=list(game.ledger_ids),
            created_at=game.created_at,
            resolved_at=game.resolved_at,
            expires_at=game.expires_at,
            auto_flip_at=game.auto_flip_at,
            table_number=game.table_number,
            game_number=game.game_number,
            rematch_of_game_id=game.rematch_of_game_id,
            invited_ids=list(game.invited_ids),
            channel_delete_at=game.channel_delete_at,
            max_players=game.max_players,
            first_to=game.first_to,
            scores=dict(game.scores),
            turn_index=game.turn_index,
            round_index=game.round_index,
            roll_index=game.roll_index,
            current_round_rolls=list(game.current_round_rolls),
            dice_rolls=list(game.dice_rolls),
            dice_rolling_ids=list(game.dice_rolling_ids),
            blackjack_player_hands=[
                BlackjackHand(
                    cards=list(hand.cards),
                    bet_lamports=hand.bet_lamports,
                    stood=hand.stood,
                    doubled=hand.doubled,
                    from_split=hand.from_split,
                    from_split_aces=hand.from_split_aces,
                    outcome=hand.outcome,
                )
                for hand in game.blackjack_player_hands
            ],
            blackjack_dealer_cards=list(game.blackjack_dealer_cards),
            blackjack_hole_hidden=game.blackjack_hole_hidden,
            blackjack_hand_index=game.blackjack_hand_index,
            blackjack_card_index=game.blackjack_card_index,
            target_picks=dict(game.target_picks),
            target_number=game.target_number,
            limbo_target=game.limbo_target,
            limbo_result=game.limbo_result,
            mines_count=game.mines_count,
            mines_tiles=list(game.mines_tiles),
            mines_revealed=list(game.mines_revealed),
            mines_hit=game.mines_hit,
            baccarat_side=game.baccarat_side,
            baccarat_player_cards=list(game.baccarat_player_cards),
            baccarat_banker_cards=list(game.baccarat_banker_cards),
            tower_difficulty=game.tower_difficulty,
            tower_tiles=game.tower_tiles,
            tower_layout=list(game.tower_layout),
            tower_picks=list(game.tower_picks),
            tower_hit=game.tower_hit,
            rocket_difficulty=game.rocket_difficulty,
            rocket_danger=game.rocket_danger,
            rocket_steps=game.rocket_steps,
            rocket_hit=game.rocket_hit,
            keno_picks=list(game.keno_picks),
            keno_drawn=list(game.keno_drawn),
            keno_page=game.keno_page,
            keno_hits=game.keno_hits,
            hilo_ranks=list(game.hilo_ranks),
            hilo_suits=list(game.hilo_suits),
            hilo_guesses=list(game.hilo_guesses),
            hilo_hit=game.hilo_hit,
            poker_deck=list(game.poker_deck),
            poker_cards=list(game.poker_cards),
            poker_held=list(game.poker_held),
            poker_next=game.poker_next,
            poker_hand=game.poker_hand,
        )


class MemoryLedgerRepository:
    def __init__(self) -> None:
        self.entries: list[LedgerRecord] = []

    async def append(self, entry: LedgerRecord, session=None) -> None:
        self.entries.append(entry)

    async def list_for_user(self, user_id: str, limit: int = 25) -> list[LedgerRecord]:
        return [entry for entry in self.entries if entry.user_id == user_id][-limit:]

    async def list_for_game(self, game_id: str) -> list[LedgerRecord]:
        return [entry for entry in self.entries if entry.related_game_id == game_id]

    async def sum_signed_lamports(self, user_id: str, session=None) -> int:
        return sum(entry.amount_lamports for entry in self.entries if entry.user_id == user_id)


class MemoryTransactionRepository:
    def __init__(self) -> None:
        self.items: dict[str, TransactionRecord] = {}
        self.by_signature: dict[str, TransactionRecord] = {}

    async def insert(self, transaction: TransactionRecord, session=None) -> None:
        if transaction.solana_tx_signature and transaction.solana_tx_signature in self.by_signature:
            raise AlreadyProcessedError()
        self.items[transaction.transaction_id] = transaction
        if transaction.solana_tx_signature:
            self.by_signature[transaction.solana_tx_signature] = transaction

    async def find_by_signature(self, signature: str, session=None) -> TransactionRecord | None:
        return self.by_signature.get(signature)

    async def find_by_id(self, transaction_id: str, session=None) -> TransactionRecord | None:
        return self.items.get(transaction_id)

    async def find_latest_withdrawal(self, user_id: str, session=None) -> TransactionRecord | None:
        found = [
            item
            for item in self.items.values()
            if item.user_id == user_id and item.type is TransactionType.WITHDRAWAL
        ]
        if not found:
            return None
        found.sort(key=lambda item: item.created_at or datetime.min, reverse=True)
        return found[0]

    async def sum_player_deposited_since(self, discord_id: str, since: datetime) -> int:
        total = 0
        for transaction in self.items.values():
            if transaction.user_id != discord_id:
                continue
            if transaction.type is not TransactionType.DEPOSIT:
                continue
            if transaction.status is not TransactionStatus.CONFIRMED:
                continue
            if transaction.created_at is None or transaction.created_at < since:
                continue
            total += int(transaction.amount_lamports)
        return total

    async def list_player_flows_since(self, since: datetime | None = None) -> list[TransactionRecord]:
        found: list[TransactionRecord] = []
        for transaction in self.items.values():
            if transaction.user_id in {None, HOUSE_USER_ID}:
                continue
            if transaction.type not in {TransactionType.DEPOSIT, TransactionType.WITHDRAWAL}:
                continue
            if transaction.status is not TransactionStatus.CONFIRMED:
                continue
            if since is not None and (transaction.created_at is None or transaction.created_at < since):
                continue
            found.append(transaction)
        return found

    async def list_affiliate_payouts_since(self, since: datetime | None = None) -> list[TransactionRecord]:
        return await self._list_player_payouts_since(TransactionType.AFFILIATE, since)

    async def list_invite_payouts_since(self, since: datetime | None = None) -> list[TransactionRecord]:
        return await self._list_player_payouts_since(TransactionType.INVITE, since)

    async def list_wager_rank_payouts_since(self, since: datetime | None = None) -> list[TransactionRecord]:
        return await self._list_player_payouts_since(TransactionType.WAGER_RANK, since)

    async def _list_player_payouts_since(
        self, tx_type: TransactionType, since: datetime | None = None
    ) -> list[TransactionRecord]:
        found: list[TransactionRecord] = []
        for transaction in self.items.values():
            if transaction.user_id in {None, HOUSE_USER_ID}:
                continue
            if transaction.type is not tx_type:
                continue
            if transaction.status is not TransactionStatus.CONFIRMED:
                continue
            if since is not None and (transaction.created_at is None or transaction.created_at < since):
                continue
            found.append(transaction)
        return found

    async def attach_signature(self, transaction_id: str, signature: str, session=None) -> None:
        transaction = self.items.get(transaction_id)
        if transaction is None:
            return
        transaction.solana_tx_signature = signature
        self.by_signature[signature] = transaction


class MemoryRainRepository:
    def __init__(self) -> None:
        self.items: dict[str, RainRecord] = {}

    async def insert(self, rain: RainRecord, session=None) -> None:
        self.items[rain.rain_id] = rain

    async def find_by_id(self, rain_id: str, session=None) -> RainRecord | None:
        rain = self.items.get(rain_id)
        return self._clone(rain) if rain else None

    async def replace(self, rain: RainRecord, session=None) -> bool:
        current = self.items.get(rain.rain_id)
        if current is None or current.version != rain.version:
            return False
        rain.version += 1
        self.items[rain.rain_id] = rain
        return True

    async def set_listing_ref(self, rain_id: str, channel_id: str, message_id: str, session=None) -> None:
        rain = self.items[rain_id]
        rain.channel_id = channel_id
        rain.message_id = message_id

    async def try_add_joiner(self, rain_id: str, player_id: str, now, session=None) -> RainRecord | None:
        rain = self.items.get(rain_id)
        if rain is None or rain.status is not RainStatus.PENDING:
            return None
        if rain.creator_id == player_id or player_id in rain.joiner_ids:
            return None
        if rain.expires_at is not None and rain.expires_at <= now:
            return None
        rain.joiner_ids.append(player_id)
        rain.version += 1
        return self._clone(rain)

    async def try_begin_settle(self, rain_id: str, now, session=None) -> RainRecord | None:
        rain = self.items.get(rain_id)
        if rain is None or rain.status is not RainStatus.PENDING:
            return None
        if rain.expires_at is not None and rain.expires_at > now:
            return None
        rain.status = RainStatus.SETTLING
        rain.version += 1
        return self._clone(rain)

    async def list_due(self, now, limit: int = 50, session=None) -> list[RainRecord]:
        matches = [
            self._clone(rain)
            for rain in self.items.values()
            if rain.status in {RainStatus.PENDING, RainStatus.SETTLING}
            and rain.expires_at is not None
            and rain.expires_at <= now
        ]
        return matches[:limit]

    async def list_open(self, session=None) -> list[RainRecord]:
        return [
            self._clone(rain)
            for rain in self.items.values()
            if rain.status is RainStatus.PENDING
        ]

    def _clone(self, rain: RainRecord | None) -> RainRecord | None:
        if rain is None:
            return None
        return replace(
            rain,
            joiner_ids=list(rain.joiner_ids),
            ledger_ids=list(rain.ledger_ids),
            payouts_lamports=dict(rain.payouts_lamports),
        )


class MemoryJackpotRepository:
    def __init__(self) -> None:
        self.items: dict[str, JackpotRecord] = {}

    async def insert(self, jackpot: JackpotRecord, session=None) -> None:
        self.items[jackpot.jackpot_id] = jackpot

    async def find_by_id(self, jackpot_id: str, session=None) -> JackpotRecord | None:
        return self._clone(self.items.get(jackpot_id))

    async def find_live(self, guild_id: str, session=None) -> JackpotRecord | None:
        for jackpot in self.items.values():
            if jackpot.guild_id == guild_id and jackpot.status in {
                JackpotStatus.OPEN,
                JackpotStatus.SHOWING,
                JackpotStatus.SETTLING,
            }:
                return self._clone(jackpot)
        return None

    async def replace(self, jackpot: JackpotRecord, session=None) -> bool:
        current = self.items.get(jackpot.jackpot_id)
        if current is None or current.version != jackpot.version:
            return False
        jackpot.version += 1
        self.items[jackpot.jackpot_id] = jackpot
        return True

    async def set_listing_ref(self, jackpot_id: str, channel_id: str, message_id: str, session=None) -> None:
        jackpot = self.items[jackpot_id]
        jackpot.channel_id = channel_id
        jackpot.message_id = message_id

    async def set_history_ref(self, jackpot_id: str, message_id: str, session=None) -> None:
        jackpot = self.items[jackpot_id]
        jackpot.history_message_id = message_id

    async def list_due(self, now, session=None) -> list[JackpotRecord]:
        return [
            self._clone(jackpot)
            for jackpot in self.items.values()
            if jackpot.status is JackpotStatus.OPEN
            and jackpot.opener_id is not None
            and jackpot.expires_at is not None
            and jackpot.expires_at <= now
        ]

    async def list_reveal_due(self, now, session=None) -> list[JackpotRecord]:
        return [
            self._clone(jackpot)
            for jackpot in self.items.values()
            if jackpot.status is JackpotStatus.SHOWING
            and jackpot.reveal_until is not None
            and jackpot.reveal_until <= now
        ]

    async def list_completed_since(self, since: datetime | None = None) -> list[JackpotRecord]:
        matches = [
            self._clone(jackpot)
            for jackpot in self.items.values()
            if jackpot.status is JackpotStatus.COMPLETED
            and (
                since is None
                or (jackpot.resolved_at is not None and jackpot.resolved_at >= since)
            )
        ]
        matches.sort(
            key=lambda jackpot: jackpot.resolved_at or jackpot.created_at or datetime.min,
            reverse=True,
        )
        return matches

    async def list_completed_by_player(self, discord_id: str) -> list[JackpotRecord]:
        matches = [
            self._clone(jackpot)
            for jackpot in self.items.values()
            if jackpot.status in {JackpotStatus.COMPLETED, JackpotStatus.REFUNDED}
            and discord_id in jackpot.entries_lamports
        ]
        matches.sort(
            key=lambda jackpot: jackpot.resolved_at or jackpot.created_at or datetime.min,
            reverse=True,
        )
        return matches

    async def list_live(self, session=None) -> list[JackpotRecord]:
        return [
            self._clone(jackpot)
            for jackpot in self.items.values()
            if jackpot.status in {JackpotStatus.OPEN, JackpotStatus.SHOWING, JackpotStatus.SETTLING}
        ]

    async def try_begin_settle(self, jackpot_id: str, now, session=None) -> JackpotRecord | None:
        jackpot = self.items.get(jackpot_id)
        if jackpot is None or jackpot.status is not JackpotStatus.OPEN:
            return None
        if jackpot.opener_id is None or jackpot.expires_at is None or jackpot.expires_at > now:
            return None
        jackpot.status = JackpotStatus.SETTLING
        jackpot.version += 1
        return self._clone(jackpot)

    def _clone(self, jackpot: JackpotRecord | None) -> JackpotRecord | None:
        if jackpot is None:
            return None
        return replace(
            jackpot,
            entries_lamports=dict(jackpot.entries_lamports),
            client_seeds=dict(jackpot.client_seeds),
            ledger_ids=list(jackpot.ledger_ids),
        )


class MemoryBaccaratRepository:
    def __init__(self) -> None:
        self.items: dict[str, BaccaratRecord] = {}

    async def insert(self, table: BaccaratRecord, session=None) -> None:
        self.items[table.baccarat_id] = table

    async def find_by_id(self, baccarat_id: str, session=None) -> BaccaratRecord | None:
        return self._clone(self.items.get(baccarat_id))

    async def find_live(self, guild_id: str, session=None) -> BaccaratRecord | None:
        for table in self.items.values():
            if table.guild_id == guild_id and table.status in {
                BaccaratStatus.OPEN,
                BaccaratStatus.SHOWING,
                BaccaratStatus.SETTLING,
            }:
                return self._clone(table)
        return None

    async def replace(self, table: BaccaratRecord, session=None) -> bool:
        current = self.items.get(table.baccarat_id)
        if current is None or current.version != table.version:
            return False
        table.version += 1
        self.items[table.baccarat_id] = table
        return True

    async def set_listing_ref(self, baccarat_id: str, channel_id: str, message_id: str, session=None) -> None:
        table = self.items[baccarat_id]
        table.channel_id = channel_id
        table.message_id = message_id

    async def set_history_ref(self, baccarat_id: str, message_id: str, session=None) -> None:
        table = self.items[baccarat_id]
        table.history_message_id = message_id

    async def list_due(self, now, session=None) -> list[BaccaratRecord]:
        return [
            self._clone(table)
            for table in self.items.values()
            if table.status is BaccaratStatus.OPEN
            and table.opener_id is not None
            and table.expires_at is not None
            and table.expires_at <= now
        ]

    async def list_reveal_due(self, now, session=None) -> list[BaccaratRecord]:
        return [
            self._clone(table)
            for table in self.items.values()
            if table.status is BaccaratStatus.SHOWING
            and table.reveal_until is not None
            and table.reveal_until <= now
        ]

    async def list_completed_since(self, since: datetime | None = None) -> list[BaccaratRecord]:
        matches = [
            self._clone(table)
            for table in self.items.values()
            if table.status is BaccaratStatus.COMPLETED
            and (
                since is None
                or (table.resolved_at is not None and table.resolved_at >= since)
            )
        ]
        matches.sort(
            key=lambda table: table.resolved_at or table.created_at or datetime.min,
            reverse=True,
        )
        return matches

    async def list_completed_by_player(self, discord_id: str) -> list[BaccaratRecord]:
        matches = [
            self._clone(table)
            for table in self.items.values()
            if table.status in {BaccaratStatus.COMPLETED, BaccaratStatus.REFUNDED}
            and discord_id in table.bets_lamports
        ]
        matches.sort(
            key=lambda table: table.resolved_at or table.created_at or datetime.min,
            reverse=True,
        )
        return matches

    async def list_live(self, session=None) -> list[BaccaratRecord]:
        return [
            self._clone(table)
            for table in self.items.values()
            if table.status in {BaccaratStatus.OPEN, BaccaratStatus.SHOWING, BaccaratStatus.SETTLING}
        ]

    async def try_begin_settle(self, baccarat_id: str, now, session=None) -> BaccaratRecord | None:
        table = self.items.get(baccarat_id)
        if table is None or table.status is not BaccaratStatus.OPEN:
            return None
        if table.opener_id is None or table.expires_at is None or table.expires_at > now:
            return None
        table.status = BaccaratStatus.SETTLING
        table.version += 1
        return self._clone(table)

    def _clone(self, table: BaccaratRecord | None) -> BaccaratRecord | None:
        if table is None:
            return None
        return replace(
            table,
            bets_lamports=dict(table.bets_lamports),
            bets_sides=dict(table.bets_sides),
            reserved_lamports=dict(table.reserved_lamports),
            payouts_lamports=dict(table.payouts_lamports),
            client_seeds=dict(table.client_seeds),
            ledger_ids=list(table.ledger_ids),
            player_cards=list(table.player_cards),
            banker_cards=list(table.banker_cards),
        )


class MemoryWagerRaceRepository:
    def __init__(self) -> None:
        self.items: dict[str, WagerRaceRecord] = {}

    async def insert(self, race: WagerRaceRecord, session=None) -> None:
        self.items[race.race_id] = self._clone(race)

    async def find_by_id(self, race_id: str, session=None) -> WagerRaceRecord | None:
        return self._clone(self.items.get(race_id))

    async def find_open(self, guild_id: str, session=None) -> WagerRaceRecord | None:
        for race in self.items.values():
            if race.guild_id == guild_id and race.status is WagerRaceStatus.OPEN:
                return self._clone(race)
        return None

    async def replace(self, race: WagerRaceRecord, session=None) -> bool:
        current = self.items.get(race.race_id)
        if current is None or current.version != race.version:
            return False
        race.version += 1
        self.items[race.race_id] = self._clone(race)
        return True

    async def add_wager(
        self,
        race_id: str,
        user_id: str,
        lamports: int,
        usd_cents: int = 0,
        session=None,
        *,
        set_usd_cents: dict[str, int] | None = None,
    ) -> WagerRaceRecord | None:
        race = self.items.get(race_id)
        if race is None or race.status is not WagerRaceStatus.OPEN:
            return None
        race.wagers_lamports[user_id] = int(race.wagers_lamports.get(user_id, 0)) + int(lamports)
        race.wagers_usd_cents[user_id] = int(race.wagers_usd_cents.get(user_id, 0)) + int(usd_cents)
        if set_usd_cents:
            for other_id, cents in set_usd_cents.items():
                race.wagers_usd_cents[other_id] = int(cents)
        race.version += 1
        return self._clone(race)

    async def remove_player(self, race_id: str, user_id: str, session=None) -> WagerRaceRecord | None:
        race = self.items.get(race_id)
        if race is None or race.status is not WagerRaceStatus.OPEN:
            return None
        race.wagers_lamports.pop(user_id, None)
        race.wagers_usd_cents.pop(user_id, None)
        if user_id not in race.excluded_ids:
            race.excluded_ids.append(user_id)
        race.version += 1
        return self._clone(race)

    async def set_prizes(
        self, race_id: str, prize_usd: list[str], prize_lamports: list[int], session=None
    ) -> WagerRaceRecord | None:
        race = self.items.get(race_id)
        if race is None or race.status is not WagerRaceStatus.OPEN:
            return None
        race.prize_usd = list(prize_usd)
        race.prize_lamports = [int(value) for value in prize_lamports]
        return self._clone(race)

    async def set_listing_ref(self, race_id: str, channel_id: str, message_id: str, session=None) -> None:
        race = self.items[race_id]
        race.channel_id = channel_id
        race.message_id = message_id

    async def set_history_ref(self, race_id: str, message_id: str, session=None) -> None:
        self.items[race_id].history_message_id = message_id

    async def list_open(self, session=None) -> list[WagerRaceRecord]:
        return [self._clone(race) for race in self.items.values() if race.status is WagerRaceStatus.OPEN]

    async def list_completed_since(self, since=None, session=None) -> list[WagerRaceRecord]:
        races = [
            self._clone(race)
            for race in self.items.values()
            if race.status is WagerRaceStatus.COMPLETED
            and (since is None or (race.settled_at is not None and race.settled_at >= since))
        ]
        return [race for race in races if race is not None]

    async def list_completed_for_guild(self, guild_id: str, session=None) -> list[WagerRaceRecord]:
        races = [
            self._clone(race)
            for race in self.items.values()
            if race.guild_id == guild_id and race.status is WagerRaceStatus.COMPLETED
        ]
        completed = [race for race in races if race is not None]
        completed.sort(key=lambda race: race.settled_at.timestamp() if race.settled_at else 0)
        return completed

    async def list_due(self, now, session=None) -> list[WagerRaceRecord]:
        return [
            self._clone(race)
            for race in self.items.values()
            if race.status is WagerRaceStatus.OPEN and race.ends_at is not None and race.ends_at <= now
        ]

    def _clone(self, race: WagerRaceRecord | None) -> WagerRaceRecord | None:
        if race is None:
            return None
        return replace(
            race,
            wagers_lamports=dict(race.wagers_lamports),
            wagers_usd_cents=dict(race.wagers_usd_cents),
            excluded_ids=list(race.excluded_ids),
            prize_usd=list(race.prize_usd),
            prize_lamports=list(race.prize_lamports),
            payouts_lamports=dict(race.payouts_lamports),
            place_ids=list(race.place_ids),
            ledger_ids=list(race.ledger_ids),
        )


class MemoryHouseRepository:
    def __init__(self) -> None:
        self.record = HouseTreasuryRecord()
        self.next_fair_nonce = 0
        self.next_game_numbers: dict[str, int] = {}

    async def get(self, session=None) -> HouseTreasuryRecord:
        return self.record

    async def credit_fee(self, amount: SolAmount, now: datetime, session=None) -> HouseTreasuryRecord:
        self.record.sol_balance_lamports += amount.lamports
        self.record.total_fees_collected_lamports += amount.lamports
        self.record.version += 1
        self.record.updated_at = now
        return self.record

    async def credit_reserve(self, amount: SolAmount, now: datetime, session=None) -> HouseTreasuryRecord:
        self.record.sol_balance_lamports += amount.lamports
        self.record.version += 1
        self.record.updated_at = now
        return self.record

    async def debit_reserve(self, amount: SolAmount, now: datetime, session=None) -> HouseTreasuryRecord:
        if self.record.sol_balance_lamports < amount.lamports:
            raise InsufficientHouseReserveError()
        self.record.sol_balance_lamports -= amount.lamports
        self.record.version += 1
        self.record.updated_at = now
        return self.record

    async def take_next_fair_nonce(self, session=None) -> int:
        self.next_fair_nonce += 1
        return self.next_fair_nonce

    async def take_next_game_number(self, game_type, session=None) -> int:
        key = game_type.value
        self.next_game_numbers[key] = self.next_game_numbers.get(key, 0) + 1
        return self.next_game_numbers[key]

    async def reset_stats(self, now: datetime, session=None) -> HouseTreasuryRecord:
        self.record.total_fees_collected_lamports = 0
        self.record.stats_reset_at = now
        self.record.version += 1
        self.record.updated_at = now
        return self.record

    async def seed_founder_shares(self, shares: int, now: datetime, session=None) -> HouseTreasuryRecord:
        if self.record.founder_shares == 0 and shares > 0:
            self.record.founder_shares = shares
            self.record.updated_at = now
            self.record.version += 1
        return self.record

    async def adjust_shares(
        self, *, founder_delta: int = 0, investor_delta: int = 0, now: datetime, session=None
    ) -> HouseTreasuryRecord:
        if founder_delta < 0 and self.record.founder_shares < -founder_delta:
            raise InsufficientHouseReserveError("House capital shares could not be updated.")
        if investor_delta < 0 and self.record.investor_shares < -investor_delta:
            raise InsufficientHouseReserveError("House capital shares could not be updated.")
        self.record.founder_shares += founder_delta
        self.record.investor_shares += investor_delta
        self.record.updated_at = now
        self.record.version += 1
        return self.record


class MemoryTicketRepository:
    def __init__(self) -> None:
        self.items: dict[str, TicketRecord] = {}

    def _clone(self, ticket: TicketRecord | None) -> TicketRecord | None:
        if ticket is None:
            return None
        return replace(ticket, participant_ids=list(ticket.participant_ids), chat_log=list(ticket.chat_log))

    async def insert(self, ticket: TicketRecord, session=None) -> None:
        self.items[ticket.ticket_id] = ticket

    async def find_by_id(self, ticket_id: str, session=None) -> TicketRecord | None:
        return self._clone(self.items.get(ticket_id))

    async def find_by_channel(self, channel_id: str, session=None) -> TicketRecord | None:
        for ticket in self.items.values():
            if ticket.channel_id == channel_id:
                return self._clone(ticket)
        return None

    async def find_open_by_opener(self, guild_id: str, opener_id: str, session=None) -> TicketRecord | None:
        for ticket in self.items.values():
            if (
                ticket.guild_id == guild_id
                and ticket.opener_id == opener_id
                and ticket.status in {TicketStatus.OPEN, TicketStatus.CLAIMED}
            ):
                return self._clone(ticket)
        return None

    async def replace(self, ticket: TicketRecord, session=None) -> bool:
        current = self.items.get(ticket.ticket_id)
        if current is None or current.version != ticket.version:
            return False
        ticket.version += 1
        self.items[ticket.ticket_id] = ticket
        return True

    async def set_channel(self, ticket_id: str, channel_id: str, now, session=None) -> TicketRecord | None:
        ticket = self.items.get(ticket_id)
        if ticket is None:
            return None
        ticket.channel_id = channel_id
        ticket.version += 1
        return self._clone(ticket)

    async def append_chat(self, ticket_id: str, event: dict, session=None) -> None:
        ticket = self.items.get(ticket_id)
        if ticket is None:
            return
        ticket.chat_log = list(ticket.chat_log) + [event]

    async def append_chat_by_channel(self, channel_id: str, event: dict, session=None) -> None:
        for ticket in self.items.values():
            if ticket.channel_id == channel_id:
                ticket.chat_log = list(ticket.chat_log) + [event]
                return

    async def mark_closed(self, ticket_id: str, actor_id: str, reason: str, now, session=None) -> TicketRecord | None:
        ticket = self.items.get(ticket_id)
        if ticket is None or ticket.status is TicketStatus.CLOSED:
            return None
        ticket.status = TicketStatus.CLOSED
        ticket.closed_by = actor_id
        ticket.closed_at = now
        ticket.close_reason = reason
        ticket.version += 1
        return self._clone(ticket)


class NullUnitOfWork:
    session = None

    async def __aenter__(self) -> NullUnitOfWork:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class NullUnitOfWorkFactory:
    def begin(self) -> NullUnitOfWork:
        return NullUnitOfWork()
