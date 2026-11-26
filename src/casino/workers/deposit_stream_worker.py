from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from websockets.asyncio.client import connect as websocket_connect

from casino.logging.logger import get_logger
from casino.services.deposit_service import (
    DepositService,
    DepositTransactionPendingError,
    DepositWatchTarget,
)
from casino.solana_client.logs_subscribe import (
    HELIUS_ACCOUNT_INCLUDE_LIMIT,
    LogNotification,
    logs_subscribe_params,
    parse_logs_notification,
    subscription_id,
    transaction_subscribe_params,
)

MAX_LOG_SUBSCRIPTIONS = 1_000
SUBSCRIBE_REFRESH_SECONDS = 10.0
INGEST_RETRY_DELAYS = (0.15, 0.25, 0.4, 0.6, 0.9, 1.2)
SLOW_RETRY_DELAYS = (2.0, 5.0, 10.0, 20.0)


class DepositStreamWorker:
    """Credit from Helius transactionSubscribe payloads for every deposit address."""

    def __init__(
        self,
        deposit_service: DepositService,
        settings,
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._deposits = deposit_service
        self._settings = settings
        self._connect = connect or _default_connect
        self._targets: dict[str, DepositWatchTarget] = {}
        self._sub_by_address: dict[str, int] = {}
        self._address_by_sub: dict[int, str] = {}
        self._helius_sub_ids: set[int] = set()
        self._helius_addresses: tuple[str, ...] = ()
        self._helius_enabled = True
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._jobs: set[asyncio.Task[None]] = set()
        self._req_id = 0
        self._ws = None
        self._sync_requested = asyncio.Event()
        self._logger = get_logger("casino.worker.deposit_stream")

    def request_sync(self) -> None:
        self._sync_requested.set()

    async def run(self) -> None:
        delay = 1.0
        while True:
            try:
                await self._run_session()
                delay = 1.0
            except asyncio.CancelledError:
                raise
            except Exception:
                self._logger.exception("deposit_stream_disconnected")
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)

    async def handle_notification(self, notification: LogNotification) -> None:
        if notification.err is not None:
            return
        targets = self._targets_for_notification(notification)
        if not targets:
            return
        pending: list[DepositWatchTarget] = []
        for target in targets:
            if await self._ingest(notification, target):
                continue
            pending.append(target)
        for target in pending:
            self._spawn(self._retry_ingest(notification, target))

    def _targets_for_notification(self, notification: LogNotification) -> list[DepositWatchTarget]:
        if notification.payload is not None:
            matched = self._deposits.targets_with_incoming(
                notification.payload,
                list(self._targets.values()),
                notification.signature,
            )
            if matched:
                return matched
        address = self._address_by_sub.get(notification.subscription)
        if not address:
            return []
        target = self._targets.get(address)
        return [target] if target is not None else []

    async def _ingest(self, notification: LogNotification, target: DepositWatchTarget) -> bool:
        last_error: Exception | None = None
        for delay in INGEST_RETRY_DELAYS:
            try:
                await self._deposits.ingest_signature(
                    notification.signature,
                    target,
                    payload=notification.payload,
                )
                return True
            except DepositTransactionPendingError as exc:
                last_error = exc
                await asyncio.sleep(delay)
            except Exception as exc:
                last_error = exc
                self._logger.warning(
                    "deposit_stream_ingest_error",
                    txSignature=notification.signature,
                    address=target.address,
                    error=str(exc),
                )
                await asyncio.sleep(min(delay, 0.4))
        if last_error is not None:
            self._logger.warning(
                "deposit_stream_ingest_pending",
                txSignature=notification.signature,
                address=target.address,
                error=str(last_error),
            )
        return False

    async def _retry_ingest(self, notification: LogNotification, target: DepositWatchTarget) -> None:
        for delay in SLOW_RETRY_DELAYS:
            await asyncio.sleep(delay)
            try:
                await self._deposits.ingest_signature(notification.signature, target)
                return
            except DepositTransactionPendingError:
                continue
            except Exception:
                self._logger.exception(
                    "deposit_stream_ingest_retry_failed",
                    txSignature=notification.signature,
                )
                return
        self._logger.warning(
            "deposit_stream_ingest_gave_up",
            txSignature=notification.signature,
            address=target.address,
        )

    async def _run_session(self) -> None:
        url = self._settings.resolved_solana_ws_url()
        async with self._connect(url) as ws:
            self._ws = ws
            self._sub_by_address.clear()
            self._address_by_sub.clear()
            self._helius_sub_ids.clear()
            self._helius_addresses = ()
            self._helius_enabled = True
            self._pending.clear()
            self._req_id = 0
            self._logger.info("deposit_stream_connected", url=_redact_ws_url(url))
            await self._sync_subscriptions()
            reader = asyncio.create_task(self._read_loop(ws), name="deposit-stream-read")
            syncer = asyncio.create_task(self._sync_loop(), name="deposit-stream-sync")
            try:
                done, pending = await asyncio.wait(
                    {reader, syncer},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    exc = task.exception() if not task.cancelled() else None
                    if exc is not None:
                        raise exc
            finally:
                self._ws = None
                for job in list(self._jobs):
                    job.cancel()

    async def _read_loop(self, ws) -> None:
        async for raw in ws:
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            req_id = message.get("id")
            waiter = self._pending.get(req_id) if req_id is not None else None
            if waiter is not None and not waiter.done():
                waiter.set_result(message)
                continue
            notification = parse_logs_notification(message)
            if notification is None:
                continue
            self._spawn(self.handle_notification(notification))

    def _spawn(self, coro) -> None:
        job = asyncio.create_task(coro)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _sync_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._sync_requested.wait(), timeout=SUBSCRIBE_REFRESH_SECONDS)
            except TimeoutError:
                pass
            self._sync_requested.clear()
            await self._sync_subscriptions()

    async def _sync_subscriptions(self) -> None:
        targets = await self._deposits.watch_targets()
        house = [target for target in targets if target.is_house]
        users = [target for target in targets if not target.is_house]
        selected = house + users
        self._targets = {target.address: target for target in selected}
        if self._helius_enabled and await self._sync_helius([target.address for target in selected]):
            await self._clear_log_subscriptions()
            return
        self._helius_enabled = False
        await self._clear_helius_subscriptions()
        await self._sync_logs(selected)

    async def _sync_helius(self, addresses: list[str]) -> bool:
        wanted = tuple(addresses)
        if wanted == self._helius_addresses and self._helius_sub_ids:
            return True
        await self._clear_helius_subscriptions()
        if not wanted:
            self._helius_addresses = ()
            return True
        chunks = [
            wanted[index : index + HELIUS_ACCOUNT_INCLUDE_LIMIT]
            for index in range(0, len(wanted), HELIUS_ACCOUNT_INCLUDE_LIMIT)
        ]
        commitment = str(getattr(self._settings, "solana_commitment", None) or "confirmed")
        subscribed: list[int] = []
        try:
            for chunk in chunks:
                result = await self._rpc(
                    "transactionSubscribe",
                    transaction_subscribe_params(list(chunk), commitment),
                )
                sub_id = subscription_id(result)
                subscribed.append(sub_id)
                self._helius_sub_ids.add(sub_id)
            self._helius_addresses = wanted
            self._logger.info(
                "deposit_stream_helius_subscribed",
                addresses=len(wanted),
                subscriptions=len(subscribed),
                commitment=commitment,
            )
            return True
        except Exception as exc:
            for sub_id in subscribed:
                await self._unsubscribe_helius(sub_id)
            self._logger.warning("deposit_stream_helius_subscribe_failed", error=str(exc))
            return False

    async def _sync_logs(self, selected: list[DepositWatchTarget]) -> None:
        watching = selected[:MAX_LOG_SUBSCRIPTIONS]
        wanted = {target.address: target for target in watching}
        self._targets = {target.address: target for target in selected}
        for address in list(self._sub_by_address):
            if address not in wanted:
                await self._unsubscribe_logs(address)
        for target in watching:
            if target.address not in self._sub_by_address:
                await self._subscribe_logs(target.address)
        if len(selected) > MAX_LOG_SUBSCRIPTIONS:
            self._logger.warning(
                "deposit_stream_subscription_cap",
                watching=len(watching),
                total=len(selected),
                cap=MAX_LOG_SUBSCRIPTIONS,
            )

    async def _subscribe_logs(self, address: str) -> None:
        try:
            result = await self._rpc("logsSubscribe", logs_subscribe_params(address, "confirmed"))
            sub_id = subscription_id(result)
        except Exception as exc:
            self._logger.warning("deposit_stream_subscribe_failed", address=address, error=str(exc))
            return
        self._sub_by_address[address] = sub_id
        self._address_by_sub[sub_id] = address
        self._logger.info("deposit_stream_subscribed", address=address, subscription=sub_id)

    async def _unsubscribe_logs(self, address: str) -> None:
        sub_id = self._sub_by_address.pop(address, None)
        if sub_id is None:
            return
        self._address_by_sub.pop(sub_id, None)
        try:
            await self._rpc("logsUnsubscribe", [sub_id])
        except Exception:
            self._logger.warning("deposit_stream_unsubscribe_failed", address=address)

    async def _clear_log_subscriptions(self) -> None:
        for address in list(self._sub_by_address):
            await self._unsubscribe_logs(address)

    async def _clear_helius_subscriptions(self) -> None:
        for sub_id in list(self._helius_sub_ids):
            await self._unsubscribe_helius(sub_id)
        self._helius_addresses = ()

    async def _unsubscribe_helius(self, sub_id: int) -> None:
        self._helius_sub_ids.discard(sub_id)
        try:
            await self._rpc("transactionUnsubscribe", [sub_id])
        except Exception:
            self._logger.warning("deposit_stream_helius_unsubscribe_failed", subscription=sub_id)

    async def _rpc(self, method: str, params: list[object]) -> Any:
        if self._ws is None:
            raise RuntimeError("Deposit stream is not connected.")
        self._req_id += 1
        req_id = self._req_id
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = waiter
        await self._ws.send(
            json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        )
        try:
            message = await asyncio.wait_for(waiter, timeout=15)
        finally:
            self._pending.pop(req_id, None)
        error = message.get("error")
        if error:
            raise RuntimeError(str(error))
        return message.get("result")


def _default_connect(url: str):
    return websocket_connect(url, ping_interval=20, ping_timeout=20)


def _redact_ws_url(url: str) -> str:
    lower = url.lower()
    marker = "api-key="
    index = lower.find(marker)
    if index < 0:
        return url
    return url[: index + len(marker)] + "***"
