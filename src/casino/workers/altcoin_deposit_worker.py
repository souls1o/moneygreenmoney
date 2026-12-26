from __future__ import annotations

from casino.logging.logger import get_logger
from casino.repositories.cursor_repository import CursorRepository
from casino.services.altcoin_deposit_service import AltcoinDepositService

ETH_CURSOR = "eth_deposit_head"
LTC_OFFSET_CURSOR = "ltc_deposit_wallet_offset"
ETH_CATCHUP_LIMIT = 20
ETH_SKIP_GAP = 500
LTC_BATCH = 20


class AltcoinDepositWorker:
    """Watch new ETH blocks and LTC addresses. Never replay ancient history."""

    def __init__(
        self,
        deposits: AltcoinDepositService,
        cursors: CursorRepository,
        clock,
        settings,
    ) -> None:
        self._deposits = deposits
        self._cursors = cursors
        self._clock = clock
        self._settings = settings
        self._logger = get_logger("casino.worker.altcoin")

    async def tick(self) -> None:
        if self._deposits.is_eth_watch_configured():
            try:
                await self._tick_eth()
            except Exception:
                self._logger.exception("eth_deposit_tick_failed")
        if self._deposits.is_ltc_watch_configured():
            try:
                await self._tick_ltc()
            except Exception:
                self._logger.exception("ltc_deposit_tick_failed")

    async def _tick_eth(self) -> None:
        latest = await self._deposits.latest_eth_block()
        confirmations = int(self._settings.eth_confirmations)
        finalized = max(latest - confirmations, 0)
        stored = await self._cursors.get(ETH_CURSOR)
        if stored is None:
            await self._cursors.set(ETH_CURSOR, str(finalized), self._clock.now())
            self._logger.info("eth_deposit_cursor_initialized", block=finalized)
            return
        head = int(stored.value)
        if head >= finalized:
            return
        if finalized - head > ETH_SKIP_GAP:
            await self._cursors.set(ETH_CURSOR, str(finalized), self._clock.now())
            self._logger.warning(
                "eth_deposit_gap_skipped",
                fromBlock=head,
                toBlock=finalized,
            )
            return
        wallets = await self._deposits.eth_wallets()
        if not wallets:
            await self._cursors.set(ETH_CURSOR, str(finalized), self._clock.now())
            return
        to_block = min(head + ETH_CATCHUP_LIMIT, finalized)
        for number in range(head + 1, to_block + 1):
            block = await self._deposits.fetch_eth_block(number)
            await self._deposits.ingest_eth_block(block, wallets)
            await self._cursors.set(ETH_CURSOR, str(number), self._clock.now())

    async def _tick_ltc(self) -> None:
        wallets = await self._deposits.ltc_wallets()
        if not wallets:
            return
        stored = await self._cursors.get(LTC_OFFSET_CURSOR)
        offset = int(stored.value) if stored is not None else 0
        start = offset % len(wallets)
        batch = wallets[start : start + LTC_BATCH]
        if len(batch) < LTC_BATCH:
            batch.extend(wallets[: LTC_BATCH - len(batch)])
        for user_id, address in batch:
            try:
                await self._deposits.ingest_ltc_address(user_id, address)
            except Exception:
                self._logger.exception("ltc_address_scan_failed", userId=user_id)
        nxt = (start + len(batch)) % len(wallets)
        await self._cursors.set(LTC_OFFSET_CURSOR, str(nxt), self._clock.now())
