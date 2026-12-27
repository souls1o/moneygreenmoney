from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal

from casino.crypto.altcoin_wallets import AltcoinDepositDeriver
from casino.crypto.eth_tx import ETH_TRANSFER_GAS, eth_address_from_private_key, sign_eth_legacy_transfer
from casino.crypto.ltc_tx import (
    LTC_DUST_SATS,
    LtcUtxo,
    build_p2wpkh_sweep,
    estimate_p2wpkh_vsize,
    ltc_address_from_private_key,
)
from casino.db.unit_of_work import UnitOfWorkFactory, is_transient_transaction_error
from casino.domain.enums import LedgerEntryType, TransactionType
from casino.domain.records import UserRecord
from casino.errors import AlreadyProcessedError, PriceUnavailableError
from casino.logging.logger import LogContext, get_logger
from casino.repositories.transaction_repository import TransactionRepository
from casino.services.balance_service import BalanceService
from casino.services.price_service import PriceService
from casino.services.user_service import UserService
from casino.solana_client.deposit_parser import ParsedIncomingTransfer
from casino.solana_client.keys import normalize_secret
from casino.utils.money import SolAmount, atomic_to_decimal, usd_to_sol_lamports

ETH_FEE_BUFFER_WEI = 50_000
LTC_FEE_SAT_PER_VB = 10
MAX_AUTO_CREDIT_AGE_SECONDS = 2 * 60 * 60


@dataclass(frozen=True, slots=True)
class AltcoinIncoming:
    chain: str
    txid: str
    index: int
    destination: str
    atomic_amount: int
    source: str | None = None

    @property
    def idempotency_key(self) -> str:
        if self.chain == "eth":
            return f"eth:{self.txid.lower()}"
        return f"{self.chain}:{self.txid.lower()}:{self.index}"


class AltcoinDepositService:
    """Credit native ETH and LTC deposits as SOL, then sweep to the super wallets."""

    def __init__(
        self,
        user_service: UserService,
        balance_service: BalanceService,
        price_service: PriceService,
        transaction_repository: TransactionRepository,
        unit_of_work: UnitOfWorkFactory,
        http_client,
        settings,
        deriver: AltcoinDepositDeriver | None,
        clock,
    ) -> None:
        self._users = user_service
        self._balances = balance_service
        self._prices = price_service
        self._transactions = transaction_repository
        self._uow = unit_of_work
        self._http = http_client
        self._settings = settings
        self._deriver = deriver
        self._clock = clock
        self._on_credited = None
        self._logger = get_logger("casino.deposit.altcoin")
        self._tasks: set[asyncio.Task[None]] = set()

    def set_listeners(self, *, on_credited=None) -> None:
        self._on_credited = on_credited

    def can_show_addresses(self) -> bool:
        return self._deriver is not None

    def is_eth_watch_configured(self) -> bool:
        return bool(self._deriver and (self._settings.eth_rpc_url or "").strip())

    def is_ltc_watch_configured(self) -> bool:
        return bool(self._deriver and (self._settings.ltc_esplora_url or "").strip())

    def any_watch_configured(self) -> bool:
        return self.is_eth_watch_configured() or self.is_ltc_watch_configured()

    def credit_signature(self, incoming: AltcoinIncoming) -> str:
        return incoming.idempotency_key

    async def credit_incoming(self, user: UserRecord, incoming: AltcoinIncoming) -> UserRecord | None:
        key = incoming.idempotency_key
        existing = await self._transactions.find_by_signature(key)
        if existing is not None:
            return None
        quote = await self._prices.get_quote(allow_stale=True)
        sol_usd = quote.sol_price("USD")
        asset_id = "ethereum" if incoming.chain == "eth" else "litecoin"
        asset_usd = quote.asset_usd(asset_id)
        decimals = 18 if incoming.chain == "eth" else 8
        usd = atomic_to_decimal(incoming.atomic_amount, decimals) * asset_usd
        lamports = usd_to_sol_lamports(usd, sol_usd)
        if lamports <= 0:
            self._logger.info(
                "altcoin_deposit_dust",
                chain=incoming.chain,
                txid=incoming.txid,
                atomic=incoming.atomic_amount,
            )
            return None
        amount = SolAmount.from_lamports(lamports)
        unit = "ETH" if incoming.chain == "eth" else "LTC"
        description = (
            f"{unit} deposit {incoming.txid} ({atomic_to_decimal(incoming.atomic_amount, decimals)} "
            f"{unit} → {amount.lamports} lamports)"
        )
        parsed = ParsedIncomingTransfer(
            signature=key,
            lamports=lamports,
            destination=incoming.destination,
            source=incoming.source,
            memo=f"{incoming.chain}:{incoming.txid}",
        )
        with LogContext.bind(userId=user.discord_id, txSignature=key):
            try:
                for attempt in range(5):
                    try:
                        async with self._uow.begin() as uow:
                            mutation = await self._balances.credit(
                                user_id=user.discord_id,
                                amount=amount,
                                entry_type=LedgerEntryType.DEPOSIT,
                                transaction_type=TransactionType.DEPOSIT,
                                price_usd=sol_usd,
                                description=description,
                                solana_signature=key,
                                deposited=True,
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
            except AlreadyProcessedError:
                return None
            self._logger.info(
                "altcoin_deposit_credited",
                chain=incoming.chain,
                amountLamports=lamports,
                atomic=incoming.atomic_amount,
                destination=incoming.destination,
            )
            if self._on_credited is not None:
                self._spawn(
                    self._on_credited(mutation.user, parsed, sol_usd),
                    "altcoin_deposit_alert_failed",
                    key,
                )
            return mutation.user

    async def latest_eth_block(self) -> int:
        result = await self._eth_rpc("eth_blockNumber", [])
        return int(result, 16)

    async def fetch_eth_block(self, number: int) -> dict:
        result = await self._eth_rpc("eth_getBlockByNumber", [hex(int(number)), True])
        if not isinstance(result, dict):
            raise PriceUnavailableError("Ethereum RPC returned an empty block.")
        return result

    async def ingest_eth_block(self, block: dict, wallets: dict[str, str]) -> None:
        txs = block.get("transactions") or []
        if not isinstance(txs, list):
            return
        for tx in txs:
            if not isinstance(tx, dict):
                continue
            destination = (tx.get("to") or "").lower()
            user_id = wallets.get(destination)
            if not user_id:
                continue
            txid = str(tx.get("hash") or "")
            if not txid:
                continue
            value = int(tx.get("value") or "0x0", 16)
            if value <= 0:
                continue
            if not await self._eth_receipt_ok(txid):
                continue
            user = await self._users.get(user_id)
            if user is None:
                continue
            incoming = AltcoinIncoming(
                chain="eth",
                txid=txid,
                index=0,
                destination=tx.get("to") or "",
                atomic_amount=value,
                source=tx.get("from"),
            )
            credited = await self.credit_incoming(user, incoming)
            if credited is not None:
                self._spawn(self._safe_sweep_eth(user_id), "eth_sweep_failed", user_id)

    async def ingest_ltc_address(self, user_id: str, address: str) -> None:
        payload = await self._ltc_get(f"/address/{address}/txs")
        if not isinstance(payload, list):
            return
        now_ts = int(self._clock.now().timestamp())
        credited_any = False
        for tx in payload:
            if not isinstance(tx, dict):
                continue
            status = tx.get("status") or {}
            if not status.get("confirmed"):
                continue
            block_time = int(status.get("block_time") or 0)
            if block_time and now_ts - block_time > MAX_AUTO_CREDIT_AGE_SECONDS:
                continue
            txid = str(tx.get("txid") or "")
            vins = tx.get("vin") or []
            own_spend = all(
                isinstance(vin, dict)
                and ((vin.get("prevout") or {}).get("scriptpubkey_address") == address)
                for vin in vins
            ) and bool(vins)
            if own_spend:
                continue
            for index, vout in enumerate(tx.get("vout") or []):
                if not isinstance(vout, dict):
                    continue
                if vout.get("scriptpubkey_address") != address:
                    continue
                value = int(vout.get("value") or 0)
                if value <= 0:
                    continue
                user = await self._users.get(user_id)
                if user is None:
                    continue
                incoming = AltcoinIncoming(
                    chain="ltc",
                    txid=txid,
                    index=index,
                    destination=address,
                    atomic_amount=value,
                    source=None,
                )
                credited = await self.credit_incoming(user, incoming)
                if credited is not None:
                    credited_any = True
        if credited_any:
            self._spawn(self._safe_sweep_ltc(user_id), "ltc_sweep_failed", user_id)
        else:
            await self._safe_sweep_ltc(user_id)

    async def sweep_eth_user(self, discord_id: str) -> str | None:
        secret = self._eth_super_secret()
        deriver = self._deriver
        if secret is None or deriver is None:
            return None
        user = await self._users.get(discord_id)
        if user is None or not user.eth_deposit_address:
            return None
        from_secret = deriver.eth_secret_for(discord_id)
        from_addr = user.eth_deposit_address
        to_addr = eth_address_from_private_key(secret)
        balance = int(await self._eth_rpc("eth_getBalance", [from_addr, "latest"]), 16)
        gas_price = int(await self._eth_rpc("eth_gasPrice", []), 16)
        fee = gas_price * ETH_TRANSFER_GAS + ETH_FEE_BUFFER_WEI
        value = balance - fee
        if value <= 0:
            return None
        nonce = int(await self._eth_rpc("eth_getTransactionCount", [from_addr, "pending"]), 16)
        raw = sign_eth_legacy_transfer(
            private_key=from_secret,
            nonce=nonce,
            gas_price_wei=gas_price,
            to=to_addr,
            value_wei=value,
            chain_id=int(self._settings.eth_chain_id),
        )
        txid = await self._eth_rpc("eth_sendRawTransaction", ["0x" + raw.hex()])
        self._logger.info("eth_swept", userId=discord_id, txid=txid, wei=value)
        return str(txid)

    async def sweep_ltc_user(self, discord_id: str) -> str | None:
        secret = self._ltc_super_secret()
        deriver = self._deriver
        if secret is None or deriver is None:
            return None
        user = await self._users.get(discord_id)
        if user is None or not user.ltc_deposit_address:
            return None
        address = user.ltc_deposit_address
        payload = await self._ltc_get(f"/address/{address}/utxo")
        if not isinstance(payload, list):
            return None
        utxos = [
            LtcUtxo(txid=str(item["txid"]), vout=int(item["vout"]), value=int(item["value"]))
            for item in payload
            if isinstance(item, dict) and (item.get("status") or {}).get("confirmed", True)
            and int(item.get("value") or 0) > 0
        ]
        if not utxos:
            return None
        vsize = estimate_p2wpkh_vsize(len(utxos), 1)
        fee = max(vsize * LTC_FEE_SAT_PER_VB, 1000)
        total = sum(item.value for item in utxos)
        if total - fee < LTC_DUST_SATS:
            return None
        destination = ltc_address_from_private_key(secret)
        raw = build_p2wpkh_sweep(
            secret=deriver.ltc_secret_for(discord_id),
            utxos=utxos,
            destination=destination,
            fee_sats=fee,
        )
        txid = await self._ltc_post_tx(raw.hex())
        self._logger.info("ltc_swept", userId=discord_id, txid=txid, sats=total - fee)
        return str(txid)

    async def eth_wallets(self) -> dict[str, str]:
        wallets = await self._users.list_eth_deposit_wallets()
        return {address.lower(): user_id for user_id, address in wallets if address}

    async def ltc_wallets(self) -> list[tuple[str, str]]:
        return await self._users.list_ltc_deposit_wallets()

    async def _eth_receipt_ok(self, txid: str) -> bool:
        receipt = await self._eth_rpc("eth_getTransactionReceipt", [txid])
        if not isinstance(receipt, dict):
            return False
        status = receipt.get("status")
        if status is None:
            return True
        return int(status, 16) == 1

    async def _eth_rpc(self, method: str, params: list) -> object:
        url = (self._settings.eth_rpc_url or "").strip()
        if not url:
            raise PriceUnavailableError("ETH_RPC_URL is not set.")
        response = await self._http.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=20.0,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("error"):
            raise RuntimeError(str(payload["error"]))
        return payload.get("result")

    async def _ltc_get(self, path: str) -> object:
        url = (self._settings.ltc_esplora_url or "").rstrip("/") + path
        response = await self._http.get(url, timeout=20.0)
        response.raise_for_status()
        return response.json()

    async def _ltc_post_tx(self, raw_hex: str) -> str:
        url = (self._settings.ltc_esplora_url or "").rstrip("/") + "/tx"
        response = await self._http.post(url, content=raw_hex, timeout=20.0)
        response.raise_for_status()
        return response.text.strip()

    def _eth_super_secret(self) -> bytes | None:
        raw = self._settings.eth_super_private_key
        if raw is None:
            return None
        text = normalize_secret(raw.get_secret_value())
        if text.startswith(("0x", "0X")):
            text = text[2:]
        return bytes.fromhex(text)

    def _ltc_super_secret(self) -> bytes | None:
        raw = self._settings.ltc_super_private_key
        if raw is None:
            return None
        text = normalize_secret(raw.get_secret_value())
        if text.startswith(("0x", "0X")):
            text = text[2:]
        return bytes.fromhex(text)

    async def _safe_sweep_eth(self, discord_id: str) -> None:
        try:
            await self.sweep_eth_user(discord_id)
        except Exception:
            self._logger.exception("eth_sweep_failed", userId=discord_id)

    async def _safe_sweep_ltc(self, discord_id: str) -> None:
        try:
            await self.sweep_ltc_user(discord_id)
        except Exception:
            self._logger.exception("ltc_sweep_failed", userId=discord_id)

    def _spawn(self, coro, log_event: str, detail: str) -> None:
        task = asyncio.create_task(self._run_background(coro, log_event, detail))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_background(self, coro, log_event: str, detail: str) -> None:
        try:
            await coro
        except Exception:
            self._logger.exception(log_event, detail=detail)
