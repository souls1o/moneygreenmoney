from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from casino.services.deposit_service import DepositTransactionPendingError, DepositWatchTarget
from casino.solana_client.rpc import RENT_EXEMPT_FALLBACK_LAMPORTS, SolanaRpcUnavailableError
from casino.workers.deposit_worker import DepositMonitorWorker
from tests.conftest import FrozenClock

FUNDED = RENT_EXEMPT_FALLBACK_LAMPORTS + 1_000_000


def _deposits(targets: list[DepositWatchTarget], ingest=None):
    return SimpleNamespace(
        watch_targets=AsyncMock(return_value=targets),
        ingest_signature=ingest or AsyncMock(return_value=None),
        sync_house_wallet=AsyncMock(return_value=None),
        sweep_target=AsyncMock(return_value=None),
    )


@pytest.mark.asyncio
async def test_deposit_worker_stops_and_backs_off_after_rpc_failure() -> None:
    clock = FrozenClock()
    calls = {"n": 0}

    async def get_balances(_addresses):
        calls["n"] += 1
        raise SolanaRpcUnavailableError("balances unavailable")

    deposits = _deposits([DepositWatchTarget(address="addr1", user_id="1")])
    rpc = SimpleNamespace(is_configured=True, get_balances=get_balances)
    worker = DepositMonitorWorker(deposits, rpc, SimpleNamespace(), clock)  # type: ignore[arg-type]

    await worker.tick()
    assert calls["n"] == 1
    await worker.tick()
    assert calls["n"] == 1
    clock.advance(16)
    await worker.tick()
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_deposit_worker_ignores_empty_wallets() -> None:
    clock = FrozenClock()
    ingest = AsyncMock(return_value=None)
    users = [DepositWatchTarget(address=f"u{i}", user_id=str(i)) for i in range(6)]
    deposits = _deposits(users, ingest=ingest)

    async def get_balances(addresses):
        return {address: 0 for address in addresses}

    rpc = SimpleNamespace(is_configured=True, get_balances=get_balances, get_signatures=AsyncMock())
    worker = DepositMonitorWorker(deposits, rpc, SimpleNamespace(), clock)  # type: ignore[arg-type]
    await worker.tick()
    ingest.assert_not_awaited()
    rpc.get_signatures.assert_not_awaited()


@pytest.mark.asyncio
async def test_deposit_worker_ingests_funded_wallet() -> None:
    clock = FrozenClock()
    ingested: list[str] = []

    async def ingest_signature(signature, target, payload=None):
        ingested.append(signature)
        return SimpleNamespace(discord_id="1")

    target = DepositWatchTarget(address="addr1", user_id="1")
    deposits = _deposits([target], ingest=ingest_signature)
    now = int(clock.now().timestamp())

    async def get_balances(addresses):
        return {address: FUNDED for address in addresses}

    async def get_signature_infos(*_args, **_kwargs):
        return [("sig-new", now - 5)]

    rpc = SimpleNamespace(
        is_configured=True,
        get_balances=get_balances,
        get_signature_infos=get_signature_infos,
    )
    worker = DepositMonitorWorker(deposits, rpc, SimpleNamespace(), clock)  # type: ignore[arg-type]
    await worker.tick()
    assert ingested == ["sig-new"]
    if worker._house_sync_task is not None:
        await worker._house_sync_task
    deposits.sync_house_wallet.assert_awaited()


@pytest.mark.asyncio
async def test_deposit_worker_skips_old_signatures_on_funded_wallet() -> None:
    clock = FrozenClock()
    ingested: list[str] = []

    async def ingest_signature(signature, target, payload=None):
        ingested.append(signature)
        return None

    deposits = _deposits(
        [DepositWatchTarget(address="addr1", user_id="1")],
        ingest=ingest_signature,
    )
    now = int(clock.now().timestamp())

    async def get_balances(_addresses):
        return {"addr1": FUNDED}

    async def get_signature_infos(*_args, **_kwargs):
        return [("sig-new", now - 30), ("sig-old", now - 86_400)]

    rpc = SimpleNamespace(
        is_configured=True,
        get_balances=get_balances,
        get_signature_infos=get_signature_infos,
    )
    worker = DepositMonitorWorker(deposits, rpc, SimpleNamespace(), clock)  # type: ignore[arg-type]
    await worker.tick()
    assert ingested == ["sig-new"]


@pytest.mark.asyncio
async def test_deposit_worker_credits_downtime_signature_after_restart() -> None:
    clock = FrozenClock()
    ingested: list[str] = []

    async def ingest_signature(signature, target, payload=None):
        ingested.append(signature)
        return None

    deposits = _deposits(
        [DepositWatchTarget(address="addr1", user_id="1")],
        ingest=ingest_signature,
    )
    now = int(clock.now().timestamp())
    stored = SimpleNamespace(value=str(now - 6 * 60 * 60))

    async def get_cursor(_name):
        return stored

    async def set_cursor(*_args, **_kwargs):
        return None

    async def get_balances(_addresses):
        return {"addr1": FUNDED}

    async def get_signature_infos(*_args, **_kwargs):
        return [("sig-downtime", now - 5 * 60 * 60), ("sig-ancient", now - 86_400)]

    rpc = SimpleNamespace(
        is_configured=True,
        get_balances=get_balances,
        get_signature_infos=get_signature_infos,
    )
    worker = DepositMonitorWorker(
        deposits,
        rpc,
        SimpleNamespace(get=get_cursor, set=set_cursor),
        clock,  # type: ignore[arg-type]
    )
    await worker.tick()
    assert ingested == ["sig-downtime"]


@pytest.mark.asyncio
async def test_deposit_worker_credits_oldest_recent_signature_first() -> None:
    clock = FrozenClock()
    ingested: list[str] = []

    async def ingest_signature(signature, target, payload=None):
        ingested.append(signature)
        return None

    deposits = _deposits(
        [DepositWatchTarget(address="addr1", user_id="1")],
        ingest=ingest_signature,
    )
    now = int(clock.now().timestamp())

    async def get_balances(_addresses):
        return {"addr1": FUNDED}

    async def get_signature_infos(*_args, **_kwargs):
        return [("sig-sweep", now - 1), ("sig-deposit", now - 10)]

    rpc = SimpleNamespace(
        is_configured=True,
        get_balances=get_balances,
        get_signature_infos=get_signature_infos,
    )
    worker = DepositMonitorWorker(deposits, rpc, SimpleNamespace(), clock)  # type: ignore[arg-type]
    await worker.tick()
    assert ingested == ["sig-deposit", "sig-sweep"]


@pytest.mark.asyncio
async def test_deposit_worker_stops_at_pending_signature() -> None:
    clock = FrozenClock()

    async def ingest_signature(signature, target, payload=None):
        raise DepositTransactionPendingError(signature)

    deposits = _deposits(
        [DepositWatchTarget(address="addr1", user_id="1")],
        ingest=ingest_signature,
    )

    async def get_balances(_addresses):
        return {"addr1": FUNDED}

    async def get_signatures(*_args, **_kwargs):
        return ["sig-new"]

    rpc = SimpleNamespace(is_configured=True, get_balances=get_balances, get_signatures=get_signatures)
    worker = DepositMonitorWorker(deposits, rpc, SimpleNamespace(), clock)  # type: ignore[arg-type]
    await worker.tick()
    deposits.sweep_target.assert_not_awaited()


@pytest.mark.asyncio
async def test_deposit_worker_syncs_house_even_without_user_deposits() -> None:
    clock = FrozenClock()
    deposits = _deposits(
        [DepositWatchTarget(address="house", is_house=True, user_id="house")]
    )
    rpc = SimpleNamespace(
        is_configured=True,
        get_balances=AsyncMock(return_value={}),
        get_signatures=AsyncMock(return_value=[]),
    )
    worker = DepositMonitorWorker(deposits, rpc, SimpleNamespace(), clock)  # type: ignore[arg-type]
    await worker.tick()
    if worker._house_sync_task is not None:
        await worker._house_sync_task
    deposits.sync_house_wallet.assert_awaited_once()
    rpc.get_balances.assert_not_awaited()


@pytest.mark.asyncio
async def test_deposit_worker_ingests_house_wallet_before_align() -> None:
    clock = FrozenClock()
    ingested: list[tuple[str, bool]] = []

    async def ingest_signature(signature, target, payload=None):
        ingested.append((signature, target.is_house))
        return None

    deposits = _deposits(
        [DepositWatchTarget(address="house", is_house=True, user_id="house")],
        ingest=ingest_signature,
    )
    now = int(clock.now().timestamp())

    async def get_signature_infos(*_args, **_kwargs):
        return [("house-deposit", now - 20)]

    rpc = SimpleNamespace(
        is_configured=True,
        get_balances=AsyncMock(return_value={}),
        get_signature_infos=get_signature_infos,
    )
    worker = DepositMonitorWorker(deposits, rpc, SimpleNamespace(), clock)  # type: ignore[arg-type]
    await worker.tick()
    if worker._house_sync_task is not None:
        await worker._house_sync_task
    assert ingested == [("house-deposit", True)]
    deposits.sync_house_wallet.assert_awaited()
