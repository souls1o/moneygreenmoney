from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from casino.crypto.altcoin_wallets import AltcoinDepositDeriver
from casino.crypto.bech32 import decode_segwit
from casino.crypto.ltc_tx import LtcUtxo, build_p2wpkh_sweep, estimate_p2wpkh_vsize
from casino.domain.records import CursorRecord, UserRecord
from casino.services.altcoin_deposit_service import AltcoinDepositService, AltcoinIncoming
from casino.services.balance_service import BalanceService
from casino.services.ledger_service import LedgerService
from casino.services.user_service import UserService
from casino.utils.identifiers import IdentifierFactory
from casino.utils.money import WEI_PER_ETH, usd_to_sol_lamports
from casino.workers.altcoin_deposit_worker import ETH_CURSOR, AltcoinDepositWorker
from tests.conftest import FrozenClock, StubPriceService, StubSettings
from tests.fakes import (
    MemoryHouseRepository,
    MemoryLedgerRepository,
    MemoryTransactionRepository,
    MemoryUserRepository,
    NullUnitOfWorkFactory,
)


class MemoryCursorRepository:
    def __init__(self) -> None:
        self.items: dict[str, CursorRecord] = {}

    async def get(self, name: str) -> CursorRecord | None:
        return self.items.get(name)

    async def set(self, name: str, value: str, now: datetime) -> None:
        self.items[name] = CursorRecord(name=name, value=value, updated_at=now)


def test_eth_and_ltc_addresses_are_stable_and_unique() -> None:
    deriver = AltcoinDepositDeriver("master-secret-for-tests")
    eth_a = deriver.eth_address_for("42")
    eth_b = deriver.eth_address_for("42")
    eth_c = deriver.eth_address_for("43")
    ltc_a = deriver.ltc_address_for("42")
    ltc_c = deriver.ltc_address_for("43")
    assert eth_a == eth_b
    assert eth_a.startswith("0x") and len(eth_a) == 42
    assert eth_a != eth_c
    assert ltc_a.startswith("ltc1q")
    assert ltc_a != ltc_c
    decoded = decode_segwit("ltc", ltc_a)
    assert decoded is not None
    assert decoded[0] == 0
    assert len(decoded[1]) == 20


@pytest.mark.asyncio
async def test_new_users_get_eth_and_ltc_deposit_addresses() -> None:
    deriver = AltcoinDepositDeriver("master-secret-for-tests")
    users = UserService(
        MemoryUserRepository(),
        IdentifierFactory(),
        FrozenClock(),
        StubSettings(),  # type: ignore[arg-type]
        altcoin_wallets=deriver,
    )
    first = await users.get_or_create("42")
    second = await users.get_or_create("42")
    assert first.eth_deposit_address == deriver.eth_address_for("42")
    assert first.ltc_deposit_address == deriver.ltc_address_for("42")
    assert second.eth_deposit_address == first.eth_deposit_address
    assert second.ltc_deposit_address == first.ltc_deposit_address


def test_usd_to_sol_lamports_rounds_down() -> None:
    # 1 ETH at $3000, SOL at $150 → 20 SOL
    usd = Decimal("3000")
    assert usd_to_sol_lamports(usd, Decimal("150")) == 20_000_000_000
    assert usd_to_sol_lamports(Decimal("0.01"), Decimal("100")) == 100_000


def _altcoin_service(assets: dict[str, Decimal] | None = None):
    clock = FrozenClock()
    ids = IdentifierFactory()
    users_repo = MemoryUserRepository()
    tx_repo = MemoryTransactionRepository()
    ledger_repo = MemoryLedgerRepository()
    house_repo = MemoryHouseRepository()
    deriver = AltcoinDepositDeriver("master-secret-for-tests")
    users = UserService(
        users_repo,
        ids,
        clock,
        StubSettings(),  # type: ignore[arg-type]
        altcoin_wallets=deriver,
    )
    balances = BalanceService(
        users_repo,
        tx_repo,
        house_repo,
        LedgerService(ledger_repo, ids, clock),
        ids,
        clock,
    )
    settings = SimpleNamespace(
        eth_rpc_url="https://example.invalid",
        eth_chain_id=1,
        eth_confirmations=12,
        eth_super_private_key=None,
        ltc_esplora_url=None,
        ltc_super_private_key=None,
    )
    prices = StubPriceService(usd=Decimal("150"), assets_usd=assets or {"ethereum": Decimal("3000"), "litecoin": Decimal("75")})
    service = AltcoinDepositService(
        users,
        balances,
        prices,
        tx_repo,
        NullUnitOfWorkFactory(),
        None,
        settings,
        deriver,
        clock,
    )
    return service, users_repo, tx_repo, clock, deriver


@pytest.mark.asyncio
async def test_eth_deposit_credits_sol_and_is_idempotent() -> None:
    service, users_repo, tx_repo, clock, deriver = _altcoin_service()
    address = deriver.eth_address_for("7")
    users_repo.users["7"] = UserRecord(
        discord_id="7",
        eth_deposit_address=address,
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    incoming = AltcoinIncoming(
        chain="eth",
        txid="0xabc",
        index=0,
        destination=address,
        atomic_amount=WEI_PER_ETH,
    )
    first = await service.credit_incoming(users_repo.users["7"], incoming)
    second = await service.credit_incoming(users_repo.users["7"], incoming)
    assert first is not None
    assert first.sol_balance_lamports == 20_000_000_000
    assert second is None
    assert "eth:0xabc" in tx_repo.by_signature


@pytest.mark.asyncio
async def test_ltc_deposit_credits_sol() -> None:
    service, users_repo, _tx_repo, clock, deriver = _altcoin_service()
    address = deriver.ltc_address_for("8")
    users_repo.users["8"] = UserRecord(
        discord_id="8",
        ltc_deposit_address=address,
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    incoming = AltcoinIncoming(
        chain="ltc",
        txid="aa" * 32,
        index=0,
        destination=address,
        atomic_amount=100_000_000,
    )
    credited = await service.credit_incoming(users_repo.users["8"], incoming)
    assert credited is not None
    # 1 LTC at $75, SOL at $150 → 0.5 SOL
    assert credited.sol_balance_lamports == 500_000_000


@pytest.mark.asyncio
async def test_eth_worker_starts_at_tip_and_credits_new_blocks() -> None:
    service, users_repo, _tx_repo, clock, deriver = _altcoin_service()
    address = deriver.eth_address_for("9")
    users_repo.users["9"] = UserRecord(
        discord_id="9",
        eth_deposit_address=address,
        created_at=clock.now(),
        updated_at=clock.now(),
    )

    class FakeEth(AltcoinDepositService):
        def __init__(self, inner: AltcoinDepositService) -> None:
            self.__dict__.update(inner.__dict__)
            self.latest = 1000
            self.blocks: dict[int, dict] = {}

        async def latest_eth_block(self) -> int:
            return self.latest

        async def fetch_eth_block(self, number: int) -> dict:
            return self.blocks.get(number, {"number": hex(number), "transactions": []})

        async def _eth_receipt_ok(self, txid: str) -> bool:
            return True

    fake = FakeEth(service)
    fake.blocks[989] = {
        "number": hex(989),
        "transactions": [
            {
                "hash": "0xdep1",
                "to": address,
                "from": "0x1111111111111111111111111111111111111111",
                "value": hex(WEI_PER_ETH),
            }
        ],
    }
    cursors = MemoryCursorRepository()
    worker = AltcoinDepositWorker(
        fake,
        cursors,  # type: ignore[arg-type]
        clock,
        SimpleNamespace(eth_confirmations=12),
    )
    await worker._tick_eth()
    assert cursors.items[ETH_CURSOR].value == "988"
    assert users_repo.users["9"].sol_balance_lamports == 0
    fake.latest = 1001
    await worker._tick_eth()
    assert users_repo.users["9"].sol_balance_lamports == 20_000_000_000


def test_ltc_sweep_tx_serializes() -> None:
    deriver = AltcoinDepositDeriver("master-secret-for-tests")
    secret = deriver.ltc_secret_for("1")
    dest = deriver.ltc_address_for("super")
    utxos = [LtcUtxo(txid="ab" * 32, vout=0, value=20_000)]
    fee = estimate_p2wpkh_vsize(1, 1) * 10
    raw = build_p2wpkh_sweep(secret=secret, utxos=utxos, destination=dest, fee_sats=fee)
    assert raw[:4] == (1).to_bytes(4, "little")
    assert raw[4:6] == b"\x00\x01"
    assert len(raw) > 100
