#!/usr/bin/env python3
"""Summarise TLS ClientHello messages captured in a classic pcap (Ethernet/IPv4/TCP).

Used to answer "what will this client accept?" before spending time on certificates:
SNI, supported_versions, cipher list, groups, signature algorithms, ALPN, key shares.

usage: parse_clienthello.py capture.pcap [--dport 443] [--limit 8]
No dependencies; reassembles each TCP stream by sequence number and parses the
first handshake record (assumes it fits in the first segments; fine for a 472-byte hello).
"""
import argparse, collections, struct, sys

EXT = {0: "server_name", 10: "supported_groups", 13: "signature_algorithms", 16: "alpn", 43: "supported_versions", 51: "key_share"}


def read_pcap(path):
    d = open(path, "rb").read()
    magic = d[:4]
    if magic == b"\x0a\x0d\x0d\x0a":
        sys.exit("pcapng not supported - convert with: editcap -F pcap in.pcapng out.pcap")
    end = "<" if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1") else ">"
    off, pkts = 24, []
    while off + 16 <= len(d):
        ts, tu, incl, orig = struct.unpack(end + "IIII", d[off:off + 16]); off += 16
        pkts.append(d[off:off + incl]); off += incl
    return pkts


def tcp_streams(pkts, dport):
    streams = collections.defaultdict(list)
    for pkt in pkts:
        if len(pkt) < 34 or pkt[12:14] != b"\x08\x00":   # Ethernet + IPv4 only
            continue
        ip = pkt[14:]
        if ip[9] != 6:
            continue
        ihl = (ip[0] & 0xF) * 4
        tot = struct.unpack(">H", ip[2:4])[0]
        src, dst = ".".join(map(str, ip[12:16])), ".".join(map(str, ip[16:20]))
        tcp = ip[ihl:tot]
        sport, dport_ = struct.unpack(">HH", tcp[0:4])
        if dport_ != dport:
            continue
        seq = struct.unpack(">I", tcp[4:8])[0]
        streams[(src, sport, dst)].append((seq, tcp[(tcp[12] >> 4) * 4:]))
    return streams


def parse_clienthello(b):
    if len(b) < 6:
        return "short"
    if b[0] == 21:
        return "ALERT level=%d desc=%d" % (b[5], b[6])
    if b[0] != 22 or b[5] != 1:
        return "not a ClientHello (record type %d handshake type %d)" % (b[0], b[5] if len(b) > 5 else -1)
    q = 9
    ver = b[q:q + 2]; q += 2 + 32
    q += 1 + b[q]
    cl = struct.unpack(">H", b[q:q + 2])[0]; q += 2
    ciphers = [b[q + i:q + i + 2].hex() for i in range(0, cl, 2)]; q += cl
    q += 1 + b[q]
    out = ["legacy_version=" + ver.hex(), "ciphers=" + ",".join(ciphers)]
    if q + 2 > len(b):
        return " ".join(out)
    el = struct.unpack(">H", b[q:q + 2])[0]; q += 2
    end, exts = q + el, []
    while q + 4 <= min(end, len(b)):
        et, ln = struct.unpack(">HH", b[q:q + 4]); q += 4
        data = b[q:q + ln]; exts.append(EXT.get(et, str(et)))
        if et == 0:
            nl = struct.unpack(">H", data[1:3])[0]; out.append("sni=" + data[3:3 + nl].decode("latin1"))
        elif et == 43:
            out.append("supported_versions=" + ",".join("0x%04x" % data[i + 1] for i in range(1, len(data), 2)))
        elif et == 10:
            out.append("groups=" + ",".join(data[i:i + 2].hex() for i in range(2, len(data), 2)))
        elif et == 13:
            out.append("sigalgs=" + ",".join(data[i:i + 2].hex() for i in range(2, len(data), 2)))
        elif et == 16:
            out.append("alpn=" + data.hex())
        elif et == 51:
            out.append("key_shares=" + ",".join(data[i:i + 2].hex() for i in range(2, len(data), 2)))
        q += ln
    out.append("extensions=" + ",".join(exts))
    return " ".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pcap"); ap.add_argument("--dport", type=int, default=443); ap.add_argument("--limit", type=int, default=8)
    a = ap.parse_args()
    streams = tcp_streams(read_pcap(a.pcap), a.dport)
    n = 0
    for key, segs in streams.items():
        segs.sort(key=lambda x: x[0])
        buf = b"".join(p for _, p in segs)
        if not buf:
            continue
        n += 1
        print("%s:%d -> %s  %d bytes" % (key[0], key[1], key[2], len(buf)))
        print("   ", parse_clienthello(buf))
        if n >= a.limit:
            break
    print("streams to port %d: %d" % (a.dport, len(streams)))


if __name__ == "__main__":
    main()
