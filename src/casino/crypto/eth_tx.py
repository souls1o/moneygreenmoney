from __future__ import annotations

from eth_account import Account

from casino.crypto.altcoin_wallets import eth_address_from_secret

ETH_TRANSFER_GAS = 21_000


def eth_address_from_private_key(secret: str | bytes) -> str:
    if isinstance(secret, str):
        raw = secret.strip()
        if raw.startswith(("0x", "0X")):
            raw = raw[2:]
        return Account.from_key(bytes.fromhex(raw)).address
    return eth_address_from_secret(secret)


def sign_eth_legacy_transfer(
    *,
    private_key: str | bytes,
    nonce: int,
    gas_price_wei: int,
    to: str,
    value_wei: int,
    chain_id: int,
) -> bytes:
    signed = Account.sign_transaction(
        {
            "nonce": int(nonce),
            "gasPrice": int(gas_price_wei),
            "gas": ETH_TRANSFER_GAS,
            "to": to,
            "value": int(value_wei),
            "data": b"",
            "chainId": int(chain_id),
        },
        private_key,
    )
    raw = getattr(signed, "raw_transaction", None) or signed.rawTransaction
    return bytes(raw)
