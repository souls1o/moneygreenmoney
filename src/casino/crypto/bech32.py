from __future__ import annotations

CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_GEN = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)


def _polymod(values: list[int]) -> int:
    chk = 1
    for value in values:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ value
        for index, gen in enumerate(_GEN):
            if (top >> index) & 1:
                chk ^= gen
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(char) >> 5 for char in hrp] + [0] + [ord(char) & 31 for char in hrp]


def _create_checksum(hrp: str, data: list[int]) -> list[int]:
    values = _hrp_expand(hrp) + data
    polymod = _polymod(values + [0, 0, 0, 0, 0, 0]) ^ 1
    return [(polymod >> 5 * (5 - index)) & 31 for index in range(6)]


def convertbits(data: bytes | list[int], from_bits: int, to_bits: int, *, pad: bool = True) -> list[int] | None:
    acc = 0
    bits = 0
    result: list[int] = []
    max_value = (1 << to_bits) - 1
    max_acc = (1 << (from_bits + to_bits - 1)) - 1
    for value in data:
        if value < 0 or value >> from_bits:
            return None
        acc = ((acc << from_bits) | value) & max_acc
        bits += from_bits
        while bits >= to_bits:
            bits -= to_bits
            result.append((acc >> bits) & max_value)
    if pad:
        if bits:
            result.append((acc << (to_bits - bits)) & max_value)
    elif bits >= from_bits or ((acc << (to_bits - bits)) & max_value):
        return None
    return result


def encode_segwit(hrp: str, witver: int, witprog: bytes) -> str:
    data = [witver] + (convertbits(witprog, 8, 5) or [])
    combined = data + _create_checksum(hrp, data)
    return hrp + "1" + "".join(CHARSET[value] for value in combined)


def decode_segwit(hrp: str, address: str) -> tuple[int, bytes] | None:
    if address.rfind("1") < 1:
        return None
    pos = address.rfind("1")
    found_hrp, data_part = address[:pos], address[pos + 1 :]
    if found_hrp.lower() != hrp.lower():
        return None
    try:
        data = [CHARSET.index(char) for char in data_part.lower()]
    except ValueError:
        return None
    if _polymod(_hrp_expand(found_hrp.lower()) + data) != 1 or len(data) < 7:
        return None
    decoded = convertbits(data[1:-6], 5, 8, pad=False)
    if decoded is None:
        return None
    return data[0], bytes(decoded)
