from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from eth_keys import keys

from casino.crypto.altcoin_wallets import compressed_pubkey, hash160, ltc_p2wpkh_from_secret
from casino.crypto.bech32 import decode_segwit

SIGHASH_ALL = 0x01
SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
LTC_DUST_SATS = 546
LTC_HRP = "ltc"


@dataclass(frozen=True, slots=True)
class LtcUtxo:
    txid: str
    vout: int
    value: int


def dsha256(payload: bytes) -> bytes:
    return sha256(sha256(payload).digest()).digest()


def compact_size(value: int) -> bytes:
    if value < 0xFD:
        return bytes([value])
    if value <= 0xFFFF:
        return b"\xfd" + value.to_bytes(2, "little")
    if value <= 0xFFFFFFFF:
        return b"\xfe" + value.to_bytes(4, "little")
    return b"\xff" + value.to_bytes(8, "little")


def _script_pubkey_p2wpkh(program: bytes) -> bytes:
    return b"\x00\x14" + program


def decode_ltc_p2wpkh(address: str) -> bytes:
    decoded = decode_segwit(LTC_HRP, address)
    if decoded is None:
        raise ValueError("Not a Litecoin bech32 address.")
    witver, program = decoded
    if witver != 0 or len(program) != 20:
        raise ValueError("Only Litecoin P2WPKH addresses are supported.")
    return program


def ltc_address_from_private_key(secret: str | bytes) -> str:
    raw = _secret_bytes(secret)
    return ltc_p2wpkh_from_secret(raw)


def _secret_bytes(secret: str | bytes) -> bytes:
    if isinstance(secret, bytes):
        return secret
    raw = secret.strip()
    if raw.startswith(("0x", "0X")):
        raw = raw[2:]
    return bytes.fromhex(raw)


def _der_integer(value: int) -> bytes:
    payload = value.to_bytes(32, "big").lstrip(b"\x00") or b"\x00"
    if payload[0] & 0x80:
        payload = b"\x00" + payload
    return b"\x02" + bytes([len(payload)]) + payload


def _der_signature(r: int, s: int) -> bytes:
    if s > SECP256K1_N // 2:
        s = SECP256K1_N - s
    body = _der_integer(r) + _der_integer(s)
    return b"\x30" + bytes([len(body)]) + body + bytes([SIGHASH_ALL])


def _sign_digest(secret: bytes, digest: bytes) -> bytes:
    signature = keys.PrivateKey(secret).sign_msg_hash(digest)
    return _der_signature(int(signature.r), int(signature.s))


def _outpoint(txid: str, vout: int) -> bytes:
    return bytes.fromhex(txid)[::-1] + int(vout).to_bytes(4, "little")


def _output(value: int, script: bytes) -> bytes:
    return int(value).to_bytes(8, "little") + compact_size(len(script)) + script


def estimate_p2wpkh_vsize(input_count: int, output_count: int) -> int:
    # marker/flag + overhead; witness discounted
    return 10 + input_count * 68 + output_count * 31


def build_p2wpkh_sweep(
    *,
    secret: bytes,
    utxos: list[LtcUtxo],
    destination: str,
    fee_sats: int,
) -> bytes:
    if not utxos:
        raise ValueError("No Litecoin UTXOs to sweep.")
    total = sum(item.value for item in utxos)
    send = total - int(fee_sats)
    if send < LTC_DUST_SATS:
        raise ValueError("Litecoin sweep amount is below dust after fees.")
    dest_program = decode_ltc_p2wpkh(destination)
    pubkey = compressed_pubkey(secret)
    from_program = hash160(pubkey)
    script_code = b"\x19\x76\xa9\x14" + from_program + b"\x88\xac"
    version = (1).to_bytes(4, "little")
    sequence = b"\xff\xff\xff\xff"
    locktime = (0).to_bytes(4, "little")
    hash_type = (SIGHASH_ALL).to_bytes(4, "little")
    hash_prevouts = dsha256(b"".join(_outpoint(item.txid, item.vout) for item in utxos))
    hash_sequence = dsha256(sequence * len(utxos))
    outputs = _output(send, _script_pubkey_p2wpkh(dest_program))
    hash_outputs = dsha256(outputs)
    witnesses: list[bytes] = []
    for item in utxos:
        preimage = (
            version
            + hash_prevouts
            + hash_sequence
            + _outpoint(item.txid, item.vout)
            + script_code
            + int(item.value).to_bytes(8, "little")
            + sequence
            + hash_outputs
            + locktime
            + hash_type
        )
        sig = _sign_digest(secret, dsha256(preimage))
        witnesses.append(compact_size(2) + compact_size(len(sig)) + sig + compact_size(len(pubkey)) + pubkey)
    vin = compact_size(len(utxos)) + b"".join(
        _outpoint(item.txid, item.vout) + compact_size(0) + sequence for item in utxos
    )
    vout = compact_size(1) + outputs
    return version + b"\x00\x01" + vin + vout + b"".join(witnesses) + locktime
