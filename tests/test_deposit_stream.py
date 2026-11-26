from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from casino.services.deposit_service import DepositWatchTarget
from casino.solana_client.logs_subscribe import parse_logs_notification, transaction_subscribe_params
from casino.solana_client.websocket_url import websocket_url_from_rpc
from casino.workers.deposit_stream_worker import DepositStreamWorker


def test_helius_https_rpc_becomes_websocket() -> None:
    url = websocket_url_from_rpc("https://mainnet.helius-rpc.com/?api-key=secret")
    assert url == "wss://mainnet.helius-rpc.com/?api-key=secret"


def test_parse_logs_notification_extracts_signature() -> None:
    note = parse_logs_notification(
        {
            "jsonrpc": "2.0",
            "method": "logsNotification",
            "params": {
                "subscription": 7,
                "result": {
                    "context": {"slot": 1},
                    "value": {"signature": "sig-abc", "err": None, "logs": []},
                },
            },
        }
    )
    assert note is not None
    assert note.signature == "sig-abc"
    assert note.subscription == 7
    assert note.err is None


def test_parse_logs_notification_skips_failed_transactions() -> None:
    note = parse_logs_notification(
        {
            "method": "logsNotification",
            "params": {
                "subscription": 1,
                "result": {"value": {"signature": "sig-fail", "err": {"InstructionError": [0, "Custom"]}}},
            },
        }
    )
    assert note is not None
    assert note.err is not None


@pytest.mark.asyncio
async def test_stream_credits_mentioned_deposit_address() -> None:
    ingested: list[tuple[str, str]] = []

    recovered = {"n": 0}

    class Deposits:
        async def ingest_signature(self, signature: str, target: DepositWatchTarget, payload=None):
            ingested.append((signature, target.address, payload is not None))
            return None

        def targets_with_incoming(self, payload, targets, signature):
            return []

        async def recover_swept_deposit(self, target: DepositWatchTarget):
            recovered["n"] += 1
            return None

    worker = DepositStreamWorker(Deposits(), SimpleNamespace(solana_commitment="confirmed"))  # type: ignore[arg-type]
    target = DepositWatchTarget(address="Dep111111111111111111111111111111111111111", user_id="1")
    worker._targets = {target.address: target}
    worker._address_by_sub = {7: target.address}
    note = parse_logs_notification(
        {
            "method": "logsNotification",
            "params": {
                "subscription": 7,
                "result": {"value": {"signature": "sig-dep", "err": None}},
            },
        }
    )
    assert note is not None
    await worker.handle_notification(note)
    assert ingested == [("sig-dep", target.address, False)]
    assert recovered["n"] == 0


@pytest.mark.asyncio
async def test_stream_ignores_failed_log() -> None:
    ingested: list[str] = []

    class Deposits:
        async def ingest_signature(self, signature: str, target: DepositWatchTarget, payload=None):
            ingested.append(signature)
            return None

        def targets_with_incoming(self, payload, targets, signature):
            return []

    worker = DepositStreamWorker(Deposits(), SimpleNamespace())  # type: ignore[arg-type]
    worker._targets = {"A": DepositWatchTarget(address="A", user_id="1")}
    worker._address_by_sub = {1: "A"}
    note = parse_logs_notification(
        {
            "method": "logsNotification",
            "params": {"subscription": 1, "result": {"value": {"signature": "bad", "err": "fail"}}},
        }
    )
    assert note is not None
    await worker.handle_notification(note)
    assert ingested == []


def test_subscribe_payload_roundtrip_json() -> None:
    raw = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "logsNotification",
            "params": {"subscription": 3, "result": {"value": {"signature": "x", "err": None}}},
        }
    )
    note = parse_logs_notification(json.loads(raw))
    assert note is not None
    assert note.subscription == 3


def test_parse_transaction_notification_includes_payload() -> None:
    note = parse_logs_notification(
        {
            "method": "transactionNotification",
            "params": {
                "subscription": 9,
                "result": {
                    "signature": "sig-tx",
                    "transaction": {
                        "transaction": {"message": {"accountKeys": ["Dep111"]}},
                        "meta": {"err": None, "preBalances": [0], "postBalances": [1_000]},
                    },
                },
            },
        }
    )
    assert note is not None
    assert note.signature == "sig-tx"
    assert note.err is None
    assert note.payload is not None


def test_helius_transaction_subscribe_watches_all_addresses() -> None:
    params = transaction_subscribe_params(
        ["House1111111111111111111111111111111111111", "Player111111111111111111111111111111111"],
        "confirmed",
    )
    assert params[0]["accountInclude"] == [
        "House1111111111111111111111111111111111111",
        "Player111111111111111111111111111111111",
    ]
    assert params[0]["vote"] is False
    assert params[1]["encoding"] == "jsonParsed"
    assert params[1]["maxSupportedTransactionVersion"] == 1
    assert params[1]["commitment"] == "confirmed"


@pytest.mark.asyncio
async def test_stream_credits_helius_payload_for_matching_deposit_address() -> None:
    ingested: list[tuple[str, str, bool]] = []
    player = DepositWatchTarget(address="Dep111111111111111111111111111111111111111", user_id="1")
    house = DepositWatchTarget(address="House1111111111111111111111111111111111111", is_house=True)

    class Deposits:
        async def ingest_signature(self, signature: str, target: DepositWatchTarget, payload=None):
            ingested.append((signature, target.address, payload is not None))
            return None

        def targets_with_incoming(self, payload, targets, signature):
            return [target for target in targets if target.address == player.address]

    worker = DepositStreamWorker(Deposits(), SimpleNamespace(solana_commitment="confirmed"))  # type: ignore[arg-type]
    worker._targets = {player.address: player, house.address: house}
    worker._helius_sub_ids = {9}
    note = parse_logs_notification(
        {
            "method": "transactionNotification",
            "params": {
                "subscription": 9,
                "result": {
                    "signature": "sig-helius",
                    "transaction": {
                        "transaction": {
                            "message": {
                                "accountKeys": [
                                    "Sender111111111111111111111111111111111111",
                                    player.address,
                                ]
                            }
                        },
                        "meta": {
                            "err": None,
                            "preBalances": [5_000_000, 0],
                            "postBalances": [3_750_000, 1_250_000],
                        },
                    },
                },
            },
        }
    )
    assert note is not None
    await worker.handle_notification(note)
    assert ingested == [("sig-helius", player.address, True)]


