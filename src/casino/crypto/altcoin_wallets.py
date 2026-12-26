from __future__ import annotations

import hmac
from hashlib import sha256

from Crypto.Hash import RIPEMD160, SHA256
from eth_account import Account
from eth_keys import keys

from casino.crypto.bech32 import encode_segwit

SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
ETH_INFO_PREFIX = b"eth:"
LTC_INFO_PREFIX = b"ltc:"
LTC_HRP = "ltc"


def hmac_secp256k1_seed(master: bytes, info: bytes) -> bytes:
    digest = hmac.new(master, info, sha256).digest()
    if _valid_secret(digest):
        return digest
    for extra in range(1, 256):
        digest = hmac.new(master, info + bytes([extra]), sha256).digest()
        if _valid_secret(digest):
            return digest
    raise RuntimeError("Could not derive a valid secp256k1 secret.")


def _valid_secret(digest: bytes) -> bool:
    value = int.from_bytes(digest, "big")
    return 0 < value < SECP256K1_N


def hash160(payload: bytes) -> bytes:
    sha = SHA256.new(payload).digest()
    return RIPEMD160.new(sha).digest()


def compressed_pubkey(secret: bytes) -> bytes:
    return keys.PrivateKey(secret).public_key.to_compressed_bytes()


def eth_address_from_secret(secret: bytes) -> str:
    return Account.from_key(secret).address


def ltc_p2wpkh_from_secret(secret: bytes) -> str:
    program = hash160(compressed_pubkey(secret))
    return encode_segwit(LTC_HRP, 0, program)


class AltcoinDepositDeriver:
    """Stable per-player ETH and LTC keys from the same deposit master secret."""

    def __init__(self, master_secret: str) -> None:
        self._master = master_secret.encode("utf-8")

    def eth_secret_for(self, discord_id: str) -> bytes:
        return hmac_secp256k1_seed(self._master, ETH_INFO_PREFIX + discord_id.encode("utf-8"))

    def ltc_secret_for(self, discord_id: str) -> bytes:
        return hmac_secp256k1_seed(self._master, LTC_INFO_PREFIX + discord_id.encode("utf-8"))

    def eth_address_for(self, discord_id: str) -> str:
        return eth_address_from_secret(self.eth_secret_for(discord_id))

    def ltc_address_for(self, discord_id: str) -> str:
        return ltc_p2wpkh_from_secret(self.ltc_secret_for(discord_id))
