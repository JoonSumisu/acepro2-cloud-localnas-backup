#!/usr/bin/env python3
"""Dump ProtobufC field descriptors (field number/name/type/offset) from a raw AArch64 firmware image.

nanopb/protobuf-c keep the .proto schema inside the binary as an array of
ProtobufCFieldDescriptor (48 bytes each, little endian):
    const char *name; uint32 id; ProtobufCLabel label; ProtobufCType type;
    uint32 quantifier_offset; uint32 offset; const void *descriptor;
    uintptr_t default_value; uint32 flags; (4 bytes padding)

usage: pbfields.py IMAGE --base 0x50000 --name upload_session_id --name is_delete_after_upload_flag
Pointer values in the image are VA = raw offset + base, hence --base.
"""
import argparse, struct, sys


def find_all(b, s):
    out, i = b.find(s), []
    while i != -1:
        out.append(i); i = b.find(s, i + 1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image"); ap.add_argument("--base", type=lambda x: int(x, 0), default=0x50000)
    ap.add_argument("--name", action="append", required=True, help="field name to look for (repeatable)")
    a = ap.parse_args()
    b = open(a.image, "rb").read()
    VA = a.base

    def cstr(p):
        if not VA <= p - VA < len(b):
            return None
        e = b.find(b"\0", p - VA, p - VA + 64)
        return b[p - VA:e].decode("latin1") if e > 0 else None

    def field_at(p):
        name_ptr, fid, label, ftype, qoff, off, desc, dflt, flags = struct.unpack_from("<QIII II QQ I", b, p)
        return cstr(name_ptr), fid, label, ftype, qoff, off, flags

    for name in a.name:
        needle = name.encode()
        for o in find_all(b, needle):
            if not (o == 0 or b[o - 1:o] == b"\0") or b[o + len(needle):o + len(needle) + 1] != b"\0":
                continue
            for q in find_all(b, struct.pack("<Q", o + VA)):
                if q % 8:
                    continue
                start = q
                while start >= 48:
                    np = struct.unpack_from("<Q", b, start - 48)[0]
                    nm = cstr(np)
                    if not nm or not nm.replace("_", "").isalnum():
                        break
                    start -= 48
                print("--- descriptor array using %r (raw %#x, VA %#x):" % (name, q, q + VA))
                k = start
                while True:
                    try:
                        nm, fid, label, ftype, qoff, off, flags = field_at(k)
                    except struct.error:
                        break
                    if not nm or not nm.replace("_", "").isalnum():
                        break
                    print("   field %-3d type=%-2d label=%d struct_offset=%-4d name=%s" % (fid, ftype, label, off, nm))
                    k += 48


if __name__ == "__main__":
    main()
