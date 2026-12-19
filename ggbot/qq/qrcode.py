"""最小 QR Code 生成器：固定 Version 5、纠错等级 L、字节模式、掩码 0。

只服务于 QQ 扫码绑定那一条固定形态的 URL（95 字节，低于 V5-L 的 106 字节容量），
因此不引入 qrcode 依赖，也不做多版本/多掩码选择；不依赖任何第三方库，输出 SVG data URL。
结构按 ISO/IEC 18004：功能图形、Reed-Solomon（GF(256), 0x11D）、数据填格与格式信息。
"""

from __future__ import annotations

import base64

VERSION = 5
SIZE = 17 + VERSION * 4  # 37
DATA_CODEWORDS = 108
ECC_CODEWORDS = 26
ECL_BITS = 1  # L = 01
MAX_BYTES = 106


def _gf_mul(a: int, b: int) -> int:
    out = 0
    for _ in range(8):
        if b & 1:
            out ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1D
        b >>= 1
    return out


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 2)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _encode_data(text: str) -> list[int]:
    payload = text.encode("utf-8")
    if len(payload) > MAX_BYTES:
        raise ValueError(f"QR 内容 {len(payload)} 字节，超过 V5-L 上限 {MAX_BYTES}")
    bits: list[int] = []
    def add(value: int, n: int) -> None:
        for i in range(n - 1, -1, -1):
            bits.append((value >> i) & 1)
    add(0b0100, 4)          # 字节模式
    add(len(payload), 8)    # V1-9 字符计数 8 bit
    for b in payload:
        add(b, 8)
    cap_bits = DATA_CODEWORDS * 8
    bits.extend([0] * min(4, cap_bits - len(bits)))  # 终止符
    while len(bits) % 8:
        bits.append(0)
    out = [sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(out) < DATA_CODEWORDS:
        out.append(pad)
        pad = 0x11 if pad == 0xEC else 0xEC
    return out


def encode(text: str) -> list[list[int]]:
    """返回 37×37 的布尔矩阵（True = 黑块）。"""
    data = _encode_data(text)
    ecc = _rs_remainder(data, _rs_divisor(ECC_CODEWORDS))
    codewords = data + ecc
    bits = [(cw >> (7 - i)) & 1 for cw in codewords for i in range(8)]

    modules = [[0] * SIZE for _ in range(SIZE)]
    func = [[False] * SIZE for _ in range(SIZE)]

    def set_func(x: int, y: int, dark: bool) -> None:
        if 0 <= x < SIZE and 0 <= y < SIZE:
            modules[y][x] = 1 if dark else 0
            func[y][x] = True

    # 定位图形（含四周 1 格白边），坐标先画时序再让定位图形覆盖边缘
    for i in range(SIZE):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (SIZE - 4, 3), (3, SIZE - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                dist = max(abs(dx), abs(dy))
                set_func(cx + dx, cy + dy, dist not in (2, 4))

    # 校正图形：V5 只有右下角 (30,30) 一处（其余组合会压到定位图形）
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            set_func(SIZE - 7 + dx, SIZE - 7 + dy, max(abs(dx), abs(dy)) != 1)

    def draw_format(mask: int) -> None:
        ecl = ECL_BITS
        rem = ecl << 3 | mask
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits_fmt = ((ecl << 3 | mask) << 10 | rem) & 0x7FFF
        bits_fmt ^= 0x5412
        def bit(i: int) -> int:
            return (bits_fmt >> i) & 1
        for i in range(6):
            set_func(8, i, bool(bit(i)))
        set_func(8, 7, bool(bit(6)))
        set_func(8, 8, bool(bit(7)))
        set_func(7, 8, bool(bit(8)))
        for i in range(9, 15):
            set_func(14 - i, 8, bool(bit(i)))
        for i in range(8):
            set_func(SIZE - 1 - i, 8, bool(bit(i)))
        for i in range(8, 15):
            set_func(8, SIZE - 15 + i, bool(bit(i)))
        set_func(8, SIZE - 8, True)  # 固定黑模块

    draw_format(0)

    # 数据填格：右向左两列一组，跳过第 6 列（垂直时序）
    idx = 0
    right = SIZE - 1
    while right >= 1:
        if right == 6:
            right = 5
        upward = ((right + 1) & 2) == 0
        for vert in range(SIZE):
            y = SIZE - 1 - vert if upward else vert
            for j in range(2):
                x = right - j
                if not func[y][x]:
                    if idx < len(bits):
                        modules[y][x] = bits[idx]
                        idx += 1
                    # 余下的 remainder 位保持 0，随后参与掩码
        right -= 2

    # 掩码 0：(x + y) % 2 == 0 反色
    for y in range(SIZE):
        for x in range(SIZE):
            if not func[y][x] and (x + y) % 2 == 0:
                modules[y][x] ^= 1
    return [[bool(v) for v in row] for row in modules]


def svg(text: str, margin: int = 4) -> str:
    matrix = encode(text)
    box = SIZE + margin * 2
    path = []
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                path.append(f"M{x + margin},{y + margin}h1v1h-1z")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {box} {box}" '
        f'shape-rendering="crispEdges"><rect width="{box}" height="{box}" fill="#fff"/>'
        f'<path d="{"".join(path)}" fill="#000"/></svg>'
    )


def data_url(text: str) -> str:
    raw = svg(text).encode("utf-8")
    return "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")