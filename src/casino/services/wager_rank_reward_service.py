from __future__ import annotations

from decimal import Decimal

from casino.db.unit_of_work import UnitOfWorkFactory, is_transient_transaction_error
from casino.domain.enums import LedgerEntryType, TransactionType
from casino.domain.wager_ranks import WagerRank, earned_wager_ranks, wager_rank_reward_usd
from casino.errors import InsufficientHouseReserveError
from casino.logging.logger import get_logger
from casino.repositories.user_repository import UserRepository
from casino.services.balance_service import BalanceService
from casino.services.guild_config_service import GuildConfigService
from casino.services.price_service import PriceService
from casino.services.user_service import UserService
from casino.utils.clock import Clock
from casino.utils.money import MathService


class WagerRankRewardService:
    """Pays each wager-rank reward once, from the house book to the player."""

    def __init__(
        self,
        users: UserService,
        user_repository: UserRepository,
        guild_configs: GuildConfigService,
        balances: BalanceService,
        prices: PriceService,
        math: MathService,
        clock: Clock,
        unit_of_work: UnitOfWorkFactory,
    ) -> None:
        self._users = users
        self._user_repo = user_repository
        self._guild_configs = guild_configs
        self._balances = balances
        self._prices = prices
        self._math = math
        self._clock = clock
        self._uow = unit_of_work
        self._logger = get_logger("casino.wager_rank_rewards")

    async def pay_earned(self, guild_id: str, discord_id: str, total_wagered_usd: Decimal) -> list[WagerRank]:
        config = await self._guild_configs.get(guild_id)
        user = await self._users.get(discord_id)
        already_paid = set(user.paid_wager_rank_ids) if user is not None else set()
        paid: list[WagerRank] = []
        for rank in earned_wager_ranks(config.wager_ranks, total_wagered_usd):
            if rank.role_id in already_paid:
                continue
            if await self._pay_rank(discord_id, rank):
                paid.append(rank)
                already_paid.add(rank.role_id)
        return paid

    async def _pay_rank(self, discord_id: str, rank: WagerRank) -> bool:
        reward_usd = wager_rank_reward_usd(rank)
        if reward_usd <= 0:
            return False
        quote = await self._prices.get_quote(allow_stale=True)
        usd_price = quote.sol_price("USD")
        amount = self._math.fiat_to_sol(reward_usd, usd_price)
        if amount.is_zero():
            self._logger.warning("wager_rank_reward_rounds_to_zero", userId=discord_id, roleId=rank.role_id)
            return False
        await self._users.get_or_create(discord_id)
        try:
            for attempt in range(5):
                try:
                    async with self._uow.begin() as uow:
                        now = self._clock.now()
                        claimed = await self._user_repo.claim_wager_rank_reward(
                            discord_id,
                            rank.role_id,
                            now,
                            session=uow.session,
                        )
                        if claimed is None:
                            return False
                        try:
                            _book, debit = await self._balances.debit_house_reserve(
                                amount=amount,
                                price_usd=usd_price,
                                description=f"Wager rank reward {rank.role_id} for {discord_id}",
                                entry_type=LedgerEntryType.WAGER_RANK,
                                transaction_type=TransactionType.WAGER_RANK,
                                session=uow.session,
                            )
                            credit = await self._balances.credit(
                                user_id=discord_id,
                                amount=amount,
                                entry_type=LedgerEntryType.WAGER_RANK,
                                transaction_type=TransactionType.WAGER_RANK,
                                price_usd=usd_price,
                                description=f"Wager rank reward {rank.role_id}",
                                session=uow.session,
                            )
                        except Exception:
                            await self._user_repo.release_wager_rank_reward(
                                discord_id,
                                rank.role_id,
                                now,
                                session=uow.session,
                            )
                            raise
                        self._logger.info(
                            "wager_rank_reward_paid",
                            userId=discord_id,
                            roleId=rank.role_id,
                            rewardUsd=str(reward_usd),
                            amountLamports=amount.lamports,
                            houseLedgerId=debit.entry_id,
                            playerLedgerId=credit.ledger_entry.entry_id,
                        )
                        return True
                    break
                except InsufficientHouseReserveError:
                    self._logger.warning(
                        "wager_rank_reward_unfunded",
                        userId=discord_id,
                        roleId=rank.role_id,
                    )
                    return False
                except Exception as exc:
                    if not is_transient_transaction_error(exc) or attempt == 4:
                        raise
                    self._logger.warning("transaction_retry", attempt=attempt + 1, error=str(exc))
        except InsufficientHouseReserveError:
            return False
        return False
