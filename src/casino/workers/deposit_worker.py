from __future__ import annotations

import asyncio
from datetime import timedelta

from solana.exceptions import SolanaRpcException

from casino.logging.logger import get_logger
from casino.repositories.cursor_repository import CursorRepository
from casino.services.deposit_service import (
    DepositService,
    DepositTransactionPendingError,
    DepositWatchTarget,
)
from casino.solana_client.rpc import (
    RENT_EXEMPT_FALLBACK_LAMPORTS,
    SolanaRpcGateway,
    SolanaRpcUnavailableError,
)
from casino.utils.clock import Clock

RPC_BACKOFF = timedelta(seconds=15)
MAX_AUTO_CREDIT_AGE_SECONDS = 2 * 60 * 60
SCAN_OVERLAP_SECONDS = 5 * 60
PAGE_SIZE = 25
MAX_SIGNATURE_PAGES = 8
SCAN_CURSOR = "sol_deposit_scan_at"


class DepositMonitorWorker:
    """Credit wallets that currently hold more SOL than rent. Ignore idle addresses."""

    def __init__(
        self,
        deposit_service: DepositService,
        rpc: SolanaRpcGateway,
        cursors: CursorRepository,
        clock: Clock,
        settings=None,
    ) -> None:
        self._deposits = deposit_service
        self._rpc = rpc
        self._cursors = cursors
        self._clock = clock
        self._cooldown_until = None
        self._logger = get_logger("casino.worker.deposits")
        self._house_sync_task: asyncio.Task[None] | None = None

    async def tick(self) -> None:
        if not self._rpc.is_configured:
            return
        now = self._clock.now()
        if self._cooldown_until is not None and now < self._cooldown_until:
            return
        try:
            min_ts = await self._scan_min_timestamp(now)
            targets = await self._deposits.watch_targets()
            house = [target for target in targets if target.is_house]
            users = [target for target in targets if not target.is_house]
            for target in house:
                await self._ingest_recent(target, min_ts=min_ts)
            funded = await self._funded_targets(users)
            for target in funded:
                await self._ingest_recent(target, min_ts=min_ts)
            await self._store_scan_cursor(now)
            self._schedule_house_sync()
        except (SolanaRpcException, SolanaRpcUnavailableError) as exc:
            self._cooldown_until = now + RPC_BACKOFF
            cause = getattr(exc, "__cause__", None)
            self._logger.warning(
                "deposit_rpc_unavailable",
                error=str(cause or exc) or type(exc).__name__,
                retrySeconds=int(RPC_BACKOFF.total_seconds()),
            )

    async def _scan_min_timestamp(self, now) -> int:
        default_min = int(now.timestamp()) - MAX_AUTO_CREDIT_AGE_SECONDS
        getter = getattr(self._cursors, "get", None)
        if getter is None:
            return default_min
        stored = await getter(SCAN_CURSOR)
        if stored is None or not str(stored.value).strip():
            return default_min
        try:
            last_scan = int(stored.value)
        except (TypeError, ValueError):
            return default_min
        return min(default_min, last_scan - SCAN_OVERLAP_SECONDS)

    async def _store_scan_cursor(self, now) -> None:
        setter = getattr(self._cursors, "set", None)
        if setter is None:
            return
        await setter(SCAN_CURSOR, str(int(now.timestamp())), now)

    async def _funded_targets(self, users: list[DepositWatchTarget]) -> list[DepositWatchTarget]:
        if not users:
            return []
        getter = getattr(self._rpc, "get_balances", None)
        if getter is None:
            return users
        balances = await getter([target.address for target in users])
        return [
            target
            for target in users
            if int(balances.get(target.address, 0) or 0) > RENT_EXEMPT_FALLBACK_LAMPORTS
        ]

    async def _ingest_recent(self, target: DepositWatchTarget, *, min_ts: int) -> None:
        infos = await self._signature_infos_since(target.address, min_ts=min_ts)
        recent: list[str] = []
        for signature, block_time in infos:
            if block_time is not None and int(block_time) < min_ts:
                break
            recent.append(signature)
        for signature in reversed(recent):
            try:
                credited = await self._deposits.ingest_signature(signature, target)
            except DepositTransactionPendingError:
                self._logger.info(
                    "deposit_signature_pending",
                    txSignature=signature,
                    address=target.address,
                )
                return
            except Exception:
                self._logger.exception(
                    "deposit_signature_failed", txSignature=signature, address=target.address
                )
                return
            if credited is not None:
                self._logger.info(
                    "deposit_auto_credited",
                    txSignature=signature,
                    userId=credited.discord_id,
                    address=target.address,
                )

    async def _signature_infos_since(
        self,
        address: str,
        *,
        min_ts: int,
    ) -> list[tuple[str, int | None]]:
        collected: list[tuple[str, int | None]] = []
        before: str | None = None
        for _ in range(MAX_SIGNATURE_PAGES):
            page = await self._signature_infos(address, limit=PAGE_SIZE, before=before)
            if not page:
                break
            collected.extend(page)
            last_signature, last_time = page[-1]
            if last_time is not None and int(last_time) < min_ts:
                break
            if len(page) < PAGE_SIZE:
                break
            before = last_signature
        return collected

    async def _signature_infos(
        self,
        address: str,
        *,
        limit: int = PAGE_SIZE,
        before: str | None = None,
    ) -> list[tuple[str, int | None]]:
        getter = getattr(self._rpc, "get_signature_infos", None)
        if getter is not None:
            try:
                return list(await getter(address, limit=limit, before=before))
            except TypeError:
                return list(await getter(address, limit=limit))
        signatures = await self._rpc.get_signatures(address, limit=limit)
        return [(signature, None) for signature in signatures]

    def _schedule_house_sync(self) -> None:
        if self._house_sync_task is not None and not self._house_sync_task.done():
            return
        self._house_sync_task = asyncio.create_task(self._run_house_sync())

    async def _run_house_sync(self) -> None:
        try:
            await self._deposits.sync_house_wallet()
        except Exception:
            self._logger.exception("deposit_house_sync_failed")
