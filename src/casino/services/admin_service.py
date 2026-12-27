from __future__ import annotations

import asyncio

from dataclasses import dataclass
from datetime import UTC, datetime

from casino.db.unit_of_work import UnitOfWorkFactory, is_transient_transaction_error
from casino.domain.enums import LedgerEntryType, TransactionType, UserRole
from casino.domain.investor import equity_lamports, shares_to_burn
from casino.domain.records import HOUSE_USER_ID, HouseTreasuryRecord, UserRecord
from casino.errors import ConfigurationError, InsufficientHouseReserveError, ValidationError, WithdrawalError
from casino.logging.logger import get_logger
from casino.repositories.house_repository import HouseRepository
from casino.repositories.transaction_repository import TransactionRepository
from casino.services.balance_service import BalanceService
from casino.services.game_service import GameService
from casino.services.investor_service import InvestorService
from casino.services.price_service import PriceService
from casino.services.user_service import UserService
from casino.solana_client.addresses import SolanaAddressValidator
from casino.solana_client.rpc import (
    SWEEP_FEE_LAMPORTS,
    SolanaRpcGateway,
    SolanaTransferUnconfirmedError,
)
from casino.utils.money import SolAmount


@dataclass(frozen=True, slots=True)
class HouseWithdrawalResult:
    amount: SolAmount
    destination: str
    signature: str


class AdminService:
    def __init__(
        self,
        user_service: UserService,
        balance_service: BalanceService,
        game_service: GameService,
        house_repository: HouseRepository,
        price_service: PriceService,
        unit_of_work: UnitOfWorkFactory,
        rpc: SolanaRpcGateway,
        address_validator: SolanaAddressValidator,
        transactions: TransactionRepository,
        investors: InvestorService | None = None,
    ) -> None:
        self._users = user_service
        self._balances = balance_service
        self._games = game_service
        self._house = house_repository
        self._prices = price_service
        self._uow = unit_of_work
        self._rpc = rpc
        self._addresses = address_validator
        self._transactions = transactions
        self._investors = investors
        self._logger = get_logger("casino.admin")

    async def adjust(
        self,
        *,
        target_discord_id: str,
        amount: SolAmount,
        credit: bool,
        reason: str,
        actor_id: str,
    ) -> UserRecord:
        await self._users.get_or_create(target_discord_id)
        quote = await self._prices.get_quote(allow_stale=True)
        usd_price = quote.sol_price("USD")
        description = f"Admin adjustment by {actor_id}: {reason}"
        for attempt in range(5):
            try:
                async with self._uow.begin() as uow:
                    if credit:
                        mutation = await self._balances.credit(
                            user_id=target_discord_id,
                            amount=amount,
                            entry_type=LedgerEntryType.ADJUSTMENT,
                            transaction_type=TransactionType.ADJUSTMENT,
                            price_usd=usd_price,
                            description=description,
                            session=uow.session,
                        )
                    else:
                        mutation = await self._balances.debit(
                            user_id=target_discord_id,
                            amount=amount,
                            entry_type=LedgerEntryType.ADJUSTMENT,
                            transaction_type=TransactionType.ADJUSTMENT,
                            price_usd=usd_price,
                            description=description,
                            session=uow.session,
                        )
                break
            except Exception as exc:
                if not is_transient_transaction_error(exc) or attempt == 4:
                    raise
                self._logger.warning(
                    "transaction_retry",
                    attempt=attempt + 1,
                    error=str(exc),
                )
                await asyncio.sleep(0.05 * (attempt + 1))
        self._logger.info(
            "admin_adjustment",
            userId=target_discord_id,
            actorId=actor_id,
            credit=credit,
            amountLamports=amount.lamports,
        )
        return mutation.user

    async def grant_role(self, target_discord_id: str, role: UserRole) -> UserRecord:
        return await self._users.grant_role(target_discord_id, role)

    async def cancel_game(self, game_id: str, actor_id: str) -> None:
        await self._games.cancel_game(game_id, actor_id, admin=True)

    async def expire_games(self) -> int:
        expired = await self._games.expire_open_games()
        return len(expired)

    async def house_treasury(self) -> HouseTreasuryRecord:
        return await self._house.get()

    async def founder_withdrawable(self) -> SolAmount:
        treasury = await self._capitalized_treasury()
        return SolAmount.from_lamports(
            equity_lamports(
                treasury.founder_shares,
                treasury.sol_balance_lamports,
                treasury.pool_shares(),
            )
        )

    async def reset_house_stats(self, actor_id: str) -> HouseTreasuryRecord:
        treasury = await self._house.reset_stats(datetime.now(UTC))
        self._logger.info("house_stats_reset", actorId=actor_id)
        return treasury

    async def clear_house_balance(self, actor_id: str) -> HouseTreasuryRecord:
        quote = await self._prices.get_quote(allow_stale=True)
        usd_price = quote.sol_price("USD")
        for attempt in range(5):
            try:
                async with self._uow.begin() as uow:
                    treasury = await self._house.get(session=uow.session)
                    amount = SolAmount.from_lamports(max(treasury.sol_balance_lamports, 0))
                    if amount.is_zero():
                        return treasury
                    treasury, _entry = await self._balances.debit_house_reserve(
                        amount=amount,
                        price_usd=usd_price,
                        description=f"Admin cleared house book by {actor_id}",
                        entry_type=LedgerEntryType.ADJUSTMENT,
                        transaction_type=TransactionType.ADJUSTMENT,
                        session=uow.session,
                    )
                break
            except Exception as exc:
                if not is_transient_transaction_error(exc) or attempt == 4:
                    raise
                self._logger.warning(
                    "transaction_retry",
                    attempt=attempt + 1,
                    error=str(exc),
                )
                await asyncio.sleep(0.05 * (attempt + 1))
        self._logger.info(
            "house_balance_cleared",
            actorId=actor_id,
            amountLamports=amount.lamports,
            userId=HOUSE_USER_ID,
        )
        return treasury

    async def fund_house(self, amount: SolAmount, actor_id: str) -> HouseTreasuryRecord:
        quote = await self._prices.get_quote(allow_stale=True)
        usd_price = quote.sol_price("USD")
        for attempt in range(5):
            try:
                async with self._uow.begin() as uow:
                    before = await self._house.get(session=uow.session)
                    treasury, _entry = await self._balances.credit_house_reserve(
                        amount=amount,
                        entry_type=LedgerEntryType.ADJUSTMENT,
                        transaction_type=TransactionType.ADJUSTMENT,
                        price_usd=usd_price,
                        description=f"Admin house funding by {actor_id}",
                        session=uow.session,
                    )
                    if self._investors is not None:
                        treasury = await self._investors.on_founder_inflow(
                            amount, book_before=before.sol_balance_lamports, session=uow.session
                        )
                break
            except Exception as exc:
                if not is_transient_transaction_error(exc) or attempt == 4:
                    raise
                self._logger.warning(
                    "transaction_retry",
                    attempt=attempt + 1,
                    error=str(exc),
                )
                await asyncio.sleep(0.05 * (attempt + 1))
        self._logger.info(
            "house_funded",
            actorId=actor_id,
            amountLamports=amount.lamports,
            userId=HOUSE_USER_ID,
        )
        return treasury

    async def withdraw_house(
        self,
        amount: SolAmount,
        destination: str,
        actor_id: str,
    ) -> HouseWithdrawalResult:
        if amount.is_zero():
            raise ValidationError("Enter a withdrawal amount greater than zero.")
        if not self._rpc.house_address:
            raise ConfigurationError("House withdrawals need SOLANA_PRIVATE_KEY.")
        wallet_raw = destination.strip()
        if not wallet_raw:
            raise ValidationError("Enter a destination wallet.")
        wallet = self._addresses.parse(wallet_raw)
        if wallet in {self._rpc.house_address, self._rpc.super_address}:
            raise ValidationError("Choose a different destination wallet.")

        house_balance = await self._rpc.get_balance(self._rpc.house_address)
        rent = await self._rpc.get_rent_exempt_lamports()
        needed = amount.lamports + SWEEP_FEE_LAMPORTS + rent
        if house_balance < needed:
            raise WithdrawalError(
                "The house wallet does not have enough on-chain SOL to pay this house withdrawal right now."
            )

        quote = await self._prices.get_quote(allow_stale=True)
        usd_price = quote.sol_price("USD")
        founder_shares_burned = 0
        try:
            for attempt in range(5):
                try:
                    async with self._uow.begin() as uow:
                        founder_shares_burned = await self._founder_shares_to_burn(
                            amount, session=uow.session
                        )
                        _treasury, entry = await self._balances.debit_house_reserve(
                            amount=amount,
                            price_usd=usd_price,
                            description=f"House withdrawal by {actor_id} to {wallet}",
                            entry_type=LedgerEntryType.WITHDRAWAL,
                            transaction_type=TransactionType.WITHDRAWAL,
                            session=uow.session,
                            align_wallet=False,
                        )
                        await self._apply_founder_share_delta(-founder_shares_burned, session=uow.session)
                    break
                except Exception as exc:
                    if not is_transient_transaction_error(exc) or attempt == 4:
                        raise
                    self._logger.warning(
                        "transaction_retry",
                        attempt=attempt + 1,
                        error=str(exc),
                    )
                    await asyncio.sleep(0.05 * (attempt + 1))
        except InsufficientHouseReserveError as exc:
            raise WithdrawalError("The house book does not have enough SOL for this withdrawal.") from exc

        try:
            signature = await self._rpc.send_from_house(wallet, amount)
        except SolanaTransferUnconfirmedError as exc:
            self._logger.warning(
                "house_withdrawal_unconfirmed_refunding",
                destination=wallet,
                amountLamports=amount.lamports,
                actorId=actor_id,
                txSignature=exc.signature,
            )
            await self._refund_house(amount, usd_price, wallet, actor_id, founder_shares_burned)
            raise WithdrawalError(
                "Solana never confirmed this house withdrawal on-chain. The house book was refunded."
            ) from exc
        except Exception as exc:
            self._logger.exception(
                "house_withdrawal_send_failed",
                destination=wallet,
                amountLamports=amount.lamports,
                actorId=actor_id,
                error=str(exc),
            )
            await self._refund_house(amount, usd_price, wallet, actor_id, founder_shares_burned)
            raise WithdrawalError(_house_send_error(exc)) from exc

        if entry.related_tx_id:
            try:
                await self._transactions.attach_signature(entry.related_tx_id, signature)
            except Exception:
                self._logger.exception("house_withdrawal_signature_attach_failed", txId=entry.related_tx_id)
        self._logger.info(
            "house_withdrawal_sent",
            actorId=actor_id,
            amountLamports=amount.lamports,
            destination=wallet,
            txSignature=signature,
            userId=HOUSE_USER_ID,
        )
        return HouseWithdrawalResult(amount=amount, destination=wallet, signature=signature)

    async def _refund_house(
        self,
        amount: SolAmount,
        usd_price,
        wallet: str,
        actor_id: str,
        founder_shares_burned: int = 0,
    ) -> None:
        try:
            for attempt in range(5):
                try:
                    async with self._uow.begin() as uow:
                        await self._balances.credit_house_reserve(
                            amount=amount,
                            entry_type=LedgerEntryType.REFUND,
                            transaction_type=TransactionType.REFUND,
                            price_usd=usd_price,
                            description=f"Refund failed house withdrawal by {actor_id} to {wallet}",
                            session=uow.session,
                            align_wallet=False,
                        )
                        await self._apply_founder_share_delta(founder_shares_burned, session=uow.session)
                    break
                except Exception as exc:
                    if not is_transient_transaction_error(exc) or attempt == 4:
                        raise
                    self._logger.warning(
                        "transaction_retry",
                        attempt=attempt + 1,
                        error=str(exc),
                    )
                    await asyncio.sleep(0.05 * (attempt + 1))
        except Exception:
            self._logger.exception(
                "house_withdrawal_refund_failed",
                actorId=actor_id,
                amountLamports=amount.lamports,
            )

    async def _capitalized_treasury(self, session=None) -> HouseTreasuryRecord:
        if self._investors is not None:
            return await self._investors.ensure_capitalized(session=session)
        treasury = await self._house.get(session=session)
        if treasury.pool_shares() == 0 and treasury.sol_balance_lamports > 0:
            return await self._house.seed_founder_shares(
                treasury.sol_balance_lamports, datetime.now(UTC), session=session
            )
        return treasury

    async def _founder_shares_to_burn(self, amount: SolAmount, session=None) -> int:
        if self._investors is not None:
            return await self._investors.founder_outflow_shares(amount, session=session)
        treasury = await self._capitalized_treasury(session=session)
        burned = shares_to_burn(
            amount.lamports,
            treasury.sol_balance_lamports,
            treasury.pool_shares(),
            treasury.founder_shares,
        )
        if burned is None:
            cap = SolAmount.from_lamports(
                equity_lamports(
                    treasury.founder_shares,
                    treasury.sol_balance_lamports,
                    treasury.pool_shares(),
                )
            )
            raise WithdrawalError(
                "House withdrawals can only come from founder share. "
                f"Founder can withdraw up to `{cap.to_decimal()} SOL`."
            )
        return burned

    async def _apply_founder_share_delta(self, shares: int, session=None) -> None:
        if shares == 0:
            return
        if self._investors is not None:
            await self._investors.apply_founder_share_delta(shares, session=session)
            return
        await self._house.adjust_shares(
            founder_delta=shares, now=datetime.now(UTC), session=session
        )


def _house_send_error(exc: BaseException) -> str:
    detail = str(exc).lower()
    if "blockhash" in detail:
        return "Solana rejected the transaction. House reserves were refunded. Try again."
    if "insufficient" in detail or "no record of a prior credit" in detail:
        return "The house wallet could not pay this house withdrawal. House reserves were refunded."
    if "rate" in detail or "too many" in detail or "forbidden" in detail or "method not found" in detail:
        return "The Solana RPC could not send the house withdrawal. House reserves were refunded."
    return "The house withdrawal could not be sent. House reserves were refunded."
