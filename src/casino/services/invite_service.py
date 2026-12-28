from __future__ import annotations

import asyncio

from decimal import Decimal

from casino.db.unit_of_work import UnitOfWorkFactory, is_transient_transaction_error
from casino.domain.enums import LedgerEntryType, TransactionType
from casino.domain.invite import (
    INVITE_REWARD_USD,
    InviteJoinRecord,
    InviteJoinStatus,
    InviteLinkRecord,
    InviteStats,
)
from casino.domain.records import is_house_seat
from casino.errors import InsufficientHouseReserveError, InviteError
from casino.logging.logger import get_logger
from casino.repositories.invite_repository import InviteRepository
from casino.services.balance_service import BalanceService
from casino.services.price_service import PriceService
from casino.services.user_service import UserService
from casino.utils.clock import Clock
from casino.utils.money import MathService, SolAmount


class InviteService:
    """Member invite links. A join pays only after the invitee receives the member role."""

    def __init__(
        self,
        invites: InviteRepository,
        users: UserService,
        balances: BalanceService,
        prices: PriceService,
        math: MathService,
        clock: Clock,
        unit_of_work: UnitOfWorkFactory,
        reward_usd: Decimal = INVITE_REWARD_USD,
        enabled: bool = True,
    ) -> None:
        self._invites = invites
        self._users = users
        self._balances = balances
        self._prices = prices
        self._math = math
        self._clock = clock
        self._uow = unit_of_work
        self._reward_usd = reward_usd
        self._enabled = enabled
        self._logger = get_logger("casino.invite")

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def reward_usd(self) -> Decimal:
        return self._reward_usd

    async def save_link(self, guild_id: str, user_id: str, code: str, url: str) -> InviteLinkRecord:
        if is_house_seat(user_id):
            raise InviteError("The house cannot create an invite link.")
        await self._users.get_or_create(user_id)
        link = InviteLinkRecord(
            guild_id=guild_id,
            user_id=user_id,
            code=code,
            url=url,
            created_at=self._clock.now(),
        )
        saved = await self._invites.upsert_link(link)
        self._logger.info("invite_link_saved", guildId=guild_id, userId=user_id, code=code)
        return saved

    async def get_link(self, guild_id: str, user_id: str) -> InviteLinkRecord | None:
        return await self._invites.find_link(guild_id, user_id)

    async def is_tracked_code(self, code: str) -> bool:
        return await self._invites.find_link_by_code(code) is not None

    async def resolve_inviter(
        self,
        guild_id: str,
        invite_code: str,
        discord_inviter_id: str | None,
        *,
        bot_user_id: str | None = None,
    ) -> str | None:
        link = await self._invites.find_link_by_code(invite_code)
        if link is not None and link.guild_id == guild_id:
            return link.user_id
        if not discord_inviter_id or is_house_seat(discord_inviter_id):
            return None
        if bot_user_id and discord_inviter_id == bot_user_id:
            return None
        return discord_inviter_id

    async def record_join(
        self,
        guild_id: str,
        invitee_id: str,
        invite_code: str,
        inviter_id: str | None = None,
        *,
        bot_user_id: str | None = None,
    ) -> InviteJoinRecord | None:
        if not self._enabled:
            return None
        if not invite_code or is_house_seat(invitee_id):
            return None
        existing = await self._invites.find_join(guild_id, invitee_id)
        if existing is not None:
            return existing
        owner_id = await self.resolve_inviter(
            guild_id,
            invite_code,
            inviter_id,
            bot_user_id=bot_user_id,
        )
        if owner_id is None:
            return None
        if owner_id == invitee_id:
            self._logger.info("invite_self_join_ignored", guildId=guild_id, userId=invitee_id)
            return None
        await self._users.get_or_create(invitee_id)
        await self._users.get_or_create(owner_id)
        join = InviteJoinRecord(
            guild_id=guild_id,
            invitee_id=invitee_id,
            inviter_id=owner_id,
            invite_code=invite_code,
            status=InviteJoinStatus.JOINED,
            joined_at=self._clock.now(),
        )
        inserted = await self._invites.insert_join(join)
        if not inserted:
            return await self._invites.find_join(guild_id, invitee_id)
        self._logger.info(
            "invite_join_recorded",
            guildId=guild_id,
            inviteeId=invitee_id,
            inviterId=owner_id,
            code=invite_code,
        )
        return join

    async def repair_invite(
        self,
        guild_id: str,
        inviter_id: str,
        invitee_id: str,
        *,
        verified: bool,
    ) -> InviteJoinRecord:
        if not self._enabled:
            raise InviteError("The invite event has ended.")
        if is_house_seat(inviter_id) or is_house_seat(invitee_id):
            raise InviteError("The house cannot be used for invite repairs.")
        if inviter_id == invitee_id:
            raise InviteError("A player cannot invite themselves.")
        await self._users.get_or_create(invitee_id)
        await self._users.get_or_create(inviter_id)
        join = await self._invites.find_join(guild_id, invitee_id)
        if join is None:
            join = InviteJoinRecord(
                guild_id=guild_id,
                invitee_id=invitee_id,
                inviter_id=inviter_id,
                invite_code="admin-fix",
                status=InviteJoinStatus.JOINED,
                joined_at=self._clock.now(),
            )
            inserted = await self._invites.insert_join(join)
            if not inserted:
                join = await self._invites.find_join(guild_id, invitee_id)
                if join is None:
                    raise InviteError("Could not save that invite.")
        if join.inviter_id != inviter_id:
            if join.is_paid():
                raise InviteError("That player is already credited to another inviter.")
            join.inviter_id = inviter_id
            join.invite_code = "admin-fix"
            if not await self._invites.replace_join(join):
                latest = await self._invites.find_join(guild_id, invitee_id)
                if latest is None or latest.inviter_id != inviter_id:
                    raise InviteError("Could not move that invite to this inviter.")
                join = latest
        self._logger.info(
            "invite_repaired",
            guildId=guild_id,
            inviteeId=invitee_id,
            inviterId=inviter_id,
            verified=verified,
        )
        if verified:
            paid = await self.on_verified(guild_id, invitee_id)
            return paid or join
        return join

    async def on_verified(self, guild_id: str, invitee_id: str) -> InviteJoinRecord | None:
        if not self._enabled:
            return None
        join = await self._invites.find_join(guild_id, invitee_id)
        if join is None:
            return None
        if join.is_paid():
            return join
        now = self._clock.now()
        if join.verified_at is None:
            marked = await self._invites.mark_verified(guild_id, invitee_id, now)
            join = marked or await self._invites.find_join(guild_id, invitee_id)
            if join is None:
                return None
            if join.is_paid():
                return join
        return await self._pay(join)

    async def retry_unpaid(self, guild_id: str) -> list[InviteJoinRecord]:
        if not self._enabled:
            return []
        paid: list[InviteJoinRecord] = []
        for join in await self._invites.list_pending(guild_id):
            if join.verified_at is None:
                continue
            settled = await self._pay(join)
            if settled is not None and settled.is_paid():
                paid.append(settled)
        return paid

    async def pending_joins(self, guild_id: str) -> list[InviteJoinRecord]:
        return await self._invites.list_pending(guild_id)

    async def find_join(self, guild_id: str, invitee_id: str) -> InviteJoinRecord | None:
        return await self._invites.find_join(guild_id, invitee_id)

    async def list_for_inviter(self, guild_id: str, inviter_id: str) -> list[InviteJoinRecord]:
        return await self._invites.list_for_inviter(guild_id, inviter_id)

    async def stats(self, guild_id: str, user_id: str) -> InviteStats:
        await self._users.get_or_create(user_id)
        joins = await self._invites.list_for_inviter(guild_id, user_id)
        paid = [join for join in joins if join.is_paid()]
        pending = [join for join in joins if not join.is_paid()]
        unverified = [join for join in joins if join.verified_at is None]
        unverified.sort(key=lambda join: (join.joined_at is None, join.joined_at, join.invitee_id))
        return InviteStats(
            reward_usd=self._reward_usd,
            valid_invites=len(paid),
            pending_invites=len(pending),
            paid_lamports=sum(join.payout_lamports for join in paid),
            paid_usd=sum((join.payout_usd for join in paid), Decimal("0")),
            unverified_ids=tuple(join.invitee_id for join in unverified),
        )

    async def _pay(self, join: InviteJoinRecord) -> InviteJoinRecord:
        quote = await self._prices.get_quote(allow_stale=True)
        usd_price = quote.sol_price("USD")
        amount = self._math.fiat_to_sol(self._reward_usd, usd_price)
        if amount.is_zero():
            self._logger.warning("invite_reward_rounds_to_zero", inviteeId=join.invitee_id)
            return join
        await self._users.get_or_create(join.inviter_id)
        try:
            for attempt in range(5):
                try:
                    async with self._uow.begin() as uow:
                        current = await self._invites.find_join(join.guild_id, join.invitee_id, session=uow.session)
                        if current is None:
                            return join
                        if current.is_paid():
                            return current
                        if current.verified_at is None:
                            return current
                        now = self._clock.now()
                        claimed = await self._invites.claim_payout(
                            current.guild_id,
                            current.invitee_id,
                            paid_at=now,
                            payout_lamports=amount.lamports,
                            payout_usd=self._reward_usd,
                            session=uow.session,
                        )
                        if claimed is None:
                            latest = await self._invites.find_join(
                                current.guild_id, current.invitee_id, session=uow.session
                            )
                            return latest or current
                        try:
                            _book, debit = await self._balances.debit_house_reserve(
                                amount=amount,
                                price_usd=usd_price,
                                description=f"Invite reward for {claimed.invitee_id}",
                                entry_type=LedgerEntryType.INVITE,
                                transaction_type=TransactionType.INVITE,
                                session=uow.session,
                            )
                            credit = await self._balances.credit(
                                user_id=claimed.inviter_id,
                                amount=amount,
                                entry_type=LedgerEntryType.INVITE,
                                transaction_type=TransactionType.INVITE,
                                price_usd=usd_price,
                                description=f"Invite reward for {claimed.invitee_id}",
                                session=uow.session,
                            )
                        except Exception:
                            await self._invites.release_payout(
                                claimed.guild_id, claimed.invitee_id, session=uow.session
                            )
                            raise
                        self._logger.info(
                            "invite_paid",
                            inviterId=claimed.inviter_id,
                            inviteeId=claimed.invitee_id,
                            amountLamports=amount.lamports,
                            houseLedgerId=debit.entry_id,
                            playerLedgerId=credit.ledger_entry.entry_id,
                        )
                        return claimed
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
        except InsufficientHouseReserveError:
            self._logger.warning(
                "invite_payout_unfunded",
                inviterId=join.inviter_id,
                inviteeId=join.invitee_id,
            )
            latest = await self._invites.find_join(join.guild_id, join.invitee_id)
            return latest or join
        return join
