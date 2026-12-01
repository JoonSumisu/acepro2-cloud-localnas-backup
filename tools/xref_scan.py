#!/usr/bin/env python3
"""Find ADRP+ADD / ADRP+LDR references to given addresses in a raw AArch64 image (string cross-references).

Decoders often miss these because the image is raw (no relocations, no symbols). Pass string raw offsets
(or --find TEXT to locate strings first) and get every instruction that computes their address.

usage: xref_scan.py IMAGE [--base 0x50000] [--offset 0x193d0a8 ...] [--find cacert.pem]
"""
import argparse, struct, sys


def sext(v, b):
    m = 1 << (b - 1)
    return (v ^ m) - m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image"); ap.add_argument("--base", type=lambda x: int(x, 0), default=0x50000)
    ap.add_argument("--offset", type=lambda x: int(x, 0), action="append", default=[])
    ap.add_argument("--find", action="append", default=[])
    a = ap.parse_args()
    data = open(a.image, "rb").read()
    for s in a.find:
        i = data.find(s.encode())
        while i != -1:
            a.offset.append(i); i = data.find(s.encode(), i + 1)
    targets = {a.base + o: o for o in a.offset}
    n = len(data) // 4
    words = struct.unpack("<%dI" % n, data[:n * 4])
    hits = []
    for i in range(n - 3):
        w = words[i]
        if (w & 0x9F000000) != 0x90000000:
            continue
        rd = w & 0x1F
        imm = sext((((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 3), 21) << 12
        va = a.base + 4 * i
        page = (va & ~0xFFF) + imm
        for k in (1, 2, 3):
            w2 = words[i + k]
            if (w2 & 0xFF800000) == 0x91000000 or (w2 & 0x7F800000) == 0x11000000:
                if (w2 >> 5) & 0x1F != rd:
                    continue
                imm12 = (w2 >> 10) & 0xFFF
                tgt = page + (imm12 << (12 if (w2 >> 22) & 1 else 0)) if (w2 & 0x7F800000) == 0x11000000 else page + imm12
            elif (w2 & 0xFFC00000) == 0xF9400000:
                if (w2 >> 5) & 0x1F != rd:
                    continue
                tgt = page + ((w2 >> 10) & 0xFFF) * 8
            else:
                continue
            if tgt in targets:
                hits.append((i, k, tgt))
    print("hits", len(hits))
    for i, k, tgt in hits:
        print("instr VA 0x%x (raw 0x%x) -> string VA 0x%x (raw 0x%x)" % (a.base + 4 * i, 4 * i, tgt, tgt - a.base))


if __name__ == "__main__":
    main()
