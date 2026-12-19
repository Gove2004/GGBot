"""纯 Python 的 AES-256-GCM 解密。

只用于解开 QQ 扫码绑定回传的 AppSecret（单次 16~64 字节），没必要为这一处
把 cryptography 整包加进依赖。实现严格按 FIPS-197 / NIST SP 800-38D：
AES-256 分组加密 + GHASH + GCTR，标签比较用 hmac.compare_digest 防时序侧信道。
"""

from __future__ import annotations

import hmac
import struct


def _gf_mul(a: int, b: int) -> int:
    """GF(2^8) 乘法，模多项式 x^8 + x^4 + x^3 + x + 1（0x11B）。"""
    out = 0
    for _ in range(8):
        if b & 1:
            out ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return out


def _gf_pow(a: int, n: int) -> int:
    out = 1
    while n:
        if n & 1:
            out = _gf_mul(out, a)
        a = _gf_mul(a, a)
        n >>= 1
    return out


def _rotl8(x: int, n: int) -> int:
    return ((x << n) | (x >> (8 - n))) & 0xFF


def _make_sbox() -> tuple[int, ...]:
    """按定义算 S 盒：GF(2^8) 求逆后做仿射变换，避免手抄 256 字节常量出错。"""
    out = []
    for x in range(256):
        inv = 0 if x == 0 else _gf_pow(x, 254)
        s = inv ^ _rotl8(inv, 1) ^ _rotl8(inv, 2) ^ _rotl8(inv, 3) ^ _rotl8(inv, 4) ^ 0x63
        out.append(s)
    return tuple(out)


_SBOX = _make_sbox()
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36, 0x6C, 0xD8, 0xAB, 0x4D)
_R = 0xE1 << 120  # GHASH 约简常数 x^128 + x^7 + x^2 + x + 1 的低位部分


def _expand_key(key: bytes) -> list[list[int]]:
    """AES-256 密钥扩展：60 个 32-bit 字，按轮切成 15 组 16 字节轮密钥。"""
    if len(key) != 32:
        raise ValueError("AES-256 需要 32 字节密钥")
    nk, nr = 8, 14
    w = [list(key[i:i + 4]) for i in range(0, 32, 4)]
    for i in range(nk, 4 * (nr + 1)):
        temp = list(w[i - 1])
        if i % nk == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= _RCON[i // nk - 1]
        elif i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        w.append([w[i - nk][j] ^ temp[j] for j in range(4)])
    return [sum(w[r * 4:r * 4 + 4], []) for r in range(nr + 1)]


def _add_round_key(state: list[int], rk: list[int]) -> None:
    for i in range(16):
        state[i] ^= rk[i]


def _sub_shift(state: list[int]) -> None:
    # 列优先存放：state[r + 4*c]；ShiftRows 把第 r 行左移 r 格
    for r in range(1, 4):
        row = [state[r + 4 * c] for c in range(4)]
        for c in range(4):
            state[r + 4 * c] = row[(c + r) % 4]


def _mix_columns(state: list[int]) -> None:
    for c in range(4):
        i = 4 * c
        a0, a1, a2, a3 = state[i:i + 4]
        state[i] = _gf_mul(2, a0) ^ _gf_mul(3, a1) ^ a2 ^ a3
        state[i + 1] = a0 ^ _gf_mul(2, a1) ^ _gf_mul(3, a2) ^ a3
        state[i + 2] = a0 ^ a1 ^ _gf_mul(2, a2) ^ _gf_mul(3, a3)
        state[i + 3] = _gf_mul(3, a0) ^ a1 ^ a2 ^ _gf_mul(2, a3)


def aes_encrypt_block(key: bytes, block: bytes) -> bytes:
    """AES-256 加密单个 16 字节分组。"""
    if len(block) != 16:
        raise ValueError("AES 分组必须是 16 字节")
    rks = _expand_key(key)
    state = [block[i] ^ rks[0][i] for i in range(16)]
    for rnd in range(1, 14):
        state = [_SBOX[b] for b in state]
        _sub_shift(state)
        _mix_columns(state)
        _add_round_key(state, rks[rnd])
    state = [_SBOX[b] for b in state]
    _sub_shift(state)
    _add_round_key(state, rks[14])
    return bytes(state)


def _ghash_mul(x: int, y: int) -> int:
    z = 0
    v = y
    for i in range(128):
        if (x >> (127 - i)) & 1:
            z ^= v
        v = (v >> 1) ^ _R if v & 1 else v >> 1
    return z


def _ghash(h: int, data: bytes) -> int:
    y = 0
    for i in range(0, len(data), 16):
        block = data[i:i + 16].ljust(16, b"\x00")
        y = _ghash_mul(y ^ int.from_bytes(block, "big"), h)
    return y


def _gctr(key: bytes, j0: int, data: bytes) -> bytes:
    out = bytearray()
    ctr = j0
    for i in range(0, len(data), 16):
        ctr = (ctr & ~0xFFFFFFFF) | ((ctr + 1) & 0xFFFFFFFF)
        stream = aes_encrypt_block(key, ctr.to_bytes(16, "big"))
        chunk = data[i:i + 16]
        out.extend(a ^ b for a, b in zip(chunk, stream))
    return bytes(out)


def aes_gcm_decrypt(key: bytes, nonce: bytes, ciphertext: bytes, tag: bytes) -> bytes:
    """AES-GCM 解密（无 AAD）；标签不匹配或长度不对时抛 ValueError。"""
    if len(key) != 32:
        raise ValueError("AES-256-GCM 需要 32 字节密钥")
    if len(nonce) != 12:
        raise ValueError("仅支持 12 字节 nonce")
    if len(tag) != 16:
        raise ValueError("GCM 标签必须是 16 字节")
    h = int.from_bytes(aes_encrypt_block(key, b"\x00" * 16), "big")
    j0 = int.from_bytes(nonce + b"\x00\x00\x00\x01", "big")
    # 无 AAD：GHASH 输入为 C || pad || 0^64 || len(C)_bits
    pad = (-len(ciphertext)) % 16
    ghash_in = (ciphertext + b"\x00" * pad
                + struct.pack(">QQ", 0, len(ciphertext) * 8))
    expected = _ghash(h, ghash_in) ^ int.from_bytes(aes_encrypt_block(key, j0.to_bytes(16, "big")), "big")
    if not hmac.compare_digest(expected.to_bytes(16, "big"), tag):
        raise ValueError("GCM 标签校验失败")
    return _gctr(key, j0, ciphertext)