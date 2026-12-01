#!/usr/bin/env python3
"""Wrap a raw AArch64 firmware image as a minimal ELF64 so a decompiler (Ghidra / REA / IDA) can load it.

The Ace Pro 2 main application is a raw ThreadX image loaded at VA 0x50000 (header load_address_raw
327680), i.e. VA = raw file offset + 0x50000. Ghidra refuses ET_REL stubs made with objcopy for this
target, but happily imports a hand-built ET_EXEC with one read-only segment for the whole image and one
read-execute segment around the function you want to analyse.

usage: mkslice.py IMAGE RAW_START ENTRY_RAW [SIZE] [--base 0x50000] [--out slice.elf]
Prints the entry VA. Load the result in Ghidra with base 0 (addresses already are VAs).
"""
import argparse, struct, sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image"); ap.add_argument("raw_start", type=lambda x: int(x, 0)); ap.add_argument("entry_raw", type=lambda x: int(x, 0))
    ap.add_argument("size", nargs="?", type=lambda x: int(x, 0), default=0x6000)
    ap.add_argument("--base", type=lambda x: int(x, 0), default=0x50000); ap.add_argument("--out", default="slice.elf")
    a = ap.parse_args()
    data = open(a.image, "rb").read()
    PAD = 0x1000
    ident = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\0" * 8
    eh = struct.pack("<16sHHIQQQIHHHHHH", ident, 2, 183, 1, a.entry_raw + a.base, 64, 0, 0, 64, 56, 2, 0, 0, 0)
    ph1 = struct.pack("<IIQQQQQQ", 1, 4, PAD, a.base, a.base, len(data), len(data), 0x1000)
    ph2 = struct.pack("<IIQQQQQQ", 1, 5, PAD + a.raw_start, a.raw_start + a.base, a.raw_start + a.base, a.size, a.size, 0x1000)
    blob = eh + ph1 + ph2
    blob += b"\0" * (PAD - len(blob))
    open(a.out, "wb").write(blob + data)
    print("entry VA %#x -> %s" % (a.entry_raw + a.base, a.out))


if __name__ == "__main__":
    main()
