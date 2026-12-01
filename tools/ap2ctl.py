#!/usr/bin/env python3
"""ap2ctl - minimal client for the Insta360 Ace Pro 2 control channel (TCP 6666).

The camera accepts this protocol in AP mode (192.168.42.1) and in station mode
(whatever IP your DHCP server gives it). It is the same channel the phone app
uses over Wi-Fi; the BLE side is only used for the handshake + telling the
camera which Wi-Fi to join.

Framing (little endian):
  frame   = uint32 total_len (includes the 4 length bytes) + payload
  payload = 12-byte header + protobuf body
  header  = 04 00 00 | uint16 code | 02 | uint24 seq | 80 | 00 00
  handshake payload = 06 00 00 "syNceNdinS"  -> camera echoes the same 16 bytes
  keepalive payload = 05 00 00               -> camera closes after ~10 s idle

Commands used here (same numbering on BLE and 6666):
   1 START_LIVE_STREAM        2 STOP_LIVE_STREAM
 112 SET_WIFI_CONNECTION_INFO
 160 GET_CLOUD_STORAGE_UPLOAD_STATUS      -> CloudStorageUploadParams
 161 SET_CLOUD_STORAGE_UPLOAD_STATUS      <- CloudStorageUploadParams (nested, field 1)
 162 GET_CLOUD_STORAGE_BIND_STATUS        -> CloudStorageBindStatus
 163 SET_CLOUD_STORAGE_BIND_STATUS        (protobuf, not reversed - returns 400)
Notifications seen: 8250 (upload params changed), 8288 (upload running), 8203/8279 (file delete).

Usage:
  ap2ctl.py status                 # GET 160, decoded
  ap2ctl.py bind                   # GET 162, decoded
  ap2ctl.py wifi                   # GET 113 (saved Wi-Fi, contains the PSK!)
  ap2ctl.py toggle [--gap 4]       # 161 off -> wait -> 161 on (re-triggers a backup)
  ap2ctl.py raw --code 160 [--body HEX] [--listen 3]
  ap2ctl.py listen [--seconds 30]  # just print notifications
Options: --host (default 192.168.42.1) --port (default 6666)

During an active backup the camera still completes the handshake and sends
keepalives but does not answer commands within 10 s. That is normal.
"""
import argparse, socket, struct, sys, time

SYNC = bytes([0x06, 0x00, 0x00]) + b"syNceNdinS"
KEEPALIVE = bytes([0x05, 0x00, 0x00])


def frame(payload: bytes) -> bytes:
    return struct.pack("<I", len(payload) + 4) + payload


def msg(cmd: int, seq: int, body: bytes = b"") -> bytes:
    hdr = bytearray(12)
    hdr[0] = 0x04
    struct.pack_into("<H", hdr, 3, cmd)
    hdr[5] = 0x02
    hdr[6] = seq & 0xFF
    hdr[7] = (seq >> 8) & 0xFF
    hdr[8] = (seq >> 16) & 0xFF
    hdr[9] = 0x80
    return frame(bytes(hdr) + body)


def recv_pkt(sock, buf):
    """Return (payload, rest_of_buffer). Raises ConnectionError when closed."""
    while True:
        if len(buf) >= 4:
            total = struct.unpack("<I", buf[:4])[0]
            if total >= 4 and len(buf) >= total:
                return buf[4:total], buf[total:]
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError("closed by camera")
        buf += chunk


def parse(payload: bytes):
    if len(payload) < 12:
        return None
    return {"code": struct.unpack("<H", payload[3:5])[0],
            "seq": payload[6] | payload[7] << 8 | payload[8] << 16,
            "body": payload[12:]}


def decode_pb(b: bytes) -> list:
    """Generic protobuf decoder: [(field, wire_type, value)]. Good enough for status messages."""
    out, i = [], 0
    while i < len(b):
        key = b[i]; i += 1
        f, wt = key >> 3, key & 7
        if wt == 0:
            v = s = 0
            while True:
                c = b[i]; i += 1
                v |= (c & 0x7F) << s; s += 7
                if not c & 0x80: break
        elif wt == 1:
            v = struct.unpack("<Q", b[i:i + 8])[0]; i += 8
        elif wt == 2:
            n = s = 0
            while True:
                c = b[i]; i += 1
                n |= (c & 0x7F) << s; s += 7
                if not c & 0x80: break
            v = b[i:i + n]; i += n
        elif wt == 5:
            v = struct.unpack("<I", b[i:i + 4])[0]; i += 4
        else:
            raise ValueError("wire type %d at %d" % (wt, i))
        out.append((f, wt, v))
    return out


UPLOAD_PARAM_NAMES = {1: "upload_status", 2: "total_num", 3: "current_num",
                      4: "is_auto_upload_flag", 5: "is_delete_after_upload_flag",
                      6: "upload_size(f32 bits)", 7: "upload_session_id"}
BIND_NAMES = {1: "is_bound", 2: "", 3: "", 4: "", 5: "", 6: "device_sn", 7: "device_name", 8: ""}


def fmt_v(v):
    if isinstance(v, bytes):
        try:
            return repr(v.decode("utf-8"))
        except UnicodeDecodeError:
            return v.hex()
    return v


def show(m):
    body = m["body"]
    line = "%s code=%-5d seq=%-4d body=%s" % (time.strftime("%H:%M:%S"), m["code"], m["seq"], body.hex() or "(empty)")
    print(line)
    names = UPLOAD_PARAM_NAMES if m["code"] in (160, 161, 8250, 8288) else BIND_NAMES if m["code"] == 162 else {}
    try:
        for f, wt, v in decode_pb(body):
            print("    field %d %-28s = %s" % (f, names.get(f, ""), fmt_v(v)))
    except Exception:
        pass


class Cam:
    def __init__(self, host, port, timeout=6):
        self.s = socket.create_connection((host, port), timeout)
        self.s.settimeout(timeout)
        self.buf = b""
        self.s.sendall(frame(SYNC))
        p, self.buf = recv_pkt(self.s, self.buf)
        if p[3:11] != b"syNceNdinS":
            raise RuntimeError("unexpected handshake echo: %s" % p.hex())
        self.seq = 1

    def send(self, code, body=b""):
        self.s.sendall(msg(code, self.seq, body))
        self.seq += 1

    def recv(self, timeout=3):
        self.s.settimeout(timeout)
        p, self.buf = recv_pkt(self.s, self.buf)
        return parse(p)

    def request(self, code, body=b"", timeout=6):
        self.send(code, body)
        end = time.time() + timeout
        while time.time() < end:
            try:
                m = self.recv(max(0.1, end - time.time()))
            except socket.timeout:
                self.s.sendall(frame(KEEPALIVE))
                continue
            if m and m["code"] == code:
                return m
        return None

    def keepalive(self):
        self.s.sendall(frame(KEEPALIVE))


def cmd_set161(value: int) -> bytes:
    """SET 161 body = CloudStorageUploadParams{field1: CloudStorageUploadStatus{field1: value}}
    value 0 = change settings only, 1 = start upload, 2/4 = stop."""
    return bytes.fromhex("0a02 08%02x" % value)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="192.168.42.1")
    ap.add_argument("--port", type=int, default=6666)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status"); sub.add_parser("bind"); sub.add_parser("wifi")
    t = sub.add_parser("toggle"); t.add_argument("--gap", type=float, default=4.0); t.add_argument("--listen", type=float, default=30)
    sub.add_parser("listen").add_argument("--seconds", type=float, default=30)
    r = sub.add_parser("raw"); r.add_argument("--code", type=int, required=True); r.add_argument("--body", default=""); r.add_argument("--listen", type=float, default=3)
    a = ap.parse_args()

    cam = Cam(a.host, a.port)
    print("handshake ok with %s:%d" % (a.host, a.port))
    if a.cmd == "status":
        m = cam.request(160); show(m) if m else print("no answer (backup running? camera busy?)")
    elif a.cmd == "bind":
        m = cam.request(162); show(m) if m else print("no answer")
    elif a.cmd == "wifi":
        m = cam.request(113)
        if not m: print("no answer"); return 1
        show(m)
        try:
            for f, wt, v in decode_pb(m["body"]):
                if isinstance(v, bytes) and f in (2, 3, 4, 5):   # ssid/psk live in length-delimited fields
                    print("    field %d text = %r" % (f, v.decode("utf-8", "replace")))
        except Exception:
            pass
    elif a.cmd == "toggle":
        show(cam.request(161, cmd_set161(0)) or {"code": 161, "seq": -1, "body": b""})
        time.sleep(a.gap)
        show(cam.request(161, cmd_set161(1)) or {"code": 161, "seq": -1, "body": b""})
        m = cam.request(160)
        if m: show(m)
        end = time.time() + a.listen
        while time.time() < end:
            try:
                m = cam.recv(2)
            except socket.timeout:
                cam.keepalive(); continue
            if m: show(m)
    elif a.cmd == "listen":
        end = time.time() + a.seconds
        while time.time() < end:
            try:
                m = cam.recv(2)
            except socket.timeout:
                cam.keepalive(); continue
            if m: show(m)
    elif a.cmd == "raw":
        m = cam.request(a.code, bytes.fromhex(a.body) if a.body else b"", timeout=a.listen)
        if m: show(m)
        else:
            end = time.time() + a.listen
            while time.time() < end:
                try:
                    m = cam.recv(2)
                except socket.timeout:
                    cam.keepalive(); continue
                if m: show(m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
