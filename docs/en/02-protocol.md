# 02 · The 6666 control channel

[← Overview](../../README.md) · [中文](../zh/02-protocol.md) · Previous: [recon](01-recon.md) · Next: [TLS & certificates](03-tls-and-certificates.md)

Everything the phone app does over Wi-Fi goes through **TCP 6666** on the camera
(`192.168.42.1` in AP mode, DHCP address in station mode). The BLE side uses the same
command numbering; only the transport differs. `tools/ap2ctl.py` implements the subset we need.

## 1. Framing

~~~
frame   : uint32_le total_length (includes the 4 length bytes themselves)  payload
payload : 12-byte header  protobuf body (may be empty)

header  : 04 00 00 | uint16_le code | 02 | uint24_le seq | 80 | 00 00
          0  1  2    3  4          5    6  7  8           9    10 11
~~~

* **Handshake:** send payload `06 00 00 73 79 4E 63 65 4E 64 69 6E 53` (`06 00 00` + ASCII
  `syNceNdinS`, 13 bytes, so the length prefix is 17). The camera answers 16 bytes:
  `06 00 00 06 00 00` + the same magic.
* **Keepalive:** payload `05 00 00`. The camera drops the connection after roughly 10 s
  without frames and sends its own keepalives every few seconds; echo nothing, just send yours.
* **Responses** repeat the command code and sequence number; the body is protobuf. We did not
  pin down which header byte carries the OK/error status - `ap2ctl.py` prints the raw frame so you
  can see it yourself (a good SET 161 came back with body `08 01`, a rejected one with an error
  body). Notifications use other codes (`8250`, `8288`, `8203`, `8279`, …) and arrive unsolicited.
* Sequence numbers are echoed; one connection can carry many commands.

## 2. Cloud-backup commands

| Code | Name | Body | Notes |
|---|---|---|---|
| **160** | GET_CLOUD_STORAGE_UPLOAD_STATUS | – | Returns `CloudStorageUploadStatus`: field 1 = upload params, field 6 = 64-bit size. |
| **161** | SET_CLOUD_STORAGE_UPLOAD_STATUS | `field1 { field1 = value }` | value 0 = change settings only, 1 = start upload, 2/4 = stop. A bare `08 01` is **rejected with 400** - the value must sit inside the nested message. |
| **162** | GET_CLOUD_STORAGE_BIND_STATUS | – | Field 1 = nested bind status {1 is_bound, 6 device_sn, 7 device_name, 8 = 1 when bound}. |
| **163** | SET_CLOUD_STORAGE_BIND_STATUS | protobuf | Returns 400 for everything we tried. Binding is done by the app and not needed for the fake cloud. |
| **112** | SET_WIFI_CONNECTION_INFO | Wi-Fi credentials | Pushes the camera into station mode; the app also uses it before enabling cloud features. |
| 1 / 2 | START / STOP_LIVE_STREAM | `StartLiveStream{…, is_for_live}` | RTMP; see insta360ctl's docs. |

**Upload params message** (same on 160 and 161, recovered from the protobuf-c descriptors in
firmware 2.0.51 with `tools/pbfields.py`):

| Field | Name | Type |
|---|---|---|
| 1 | upload_status | enum (0 settings only, 1 start, 2/4 stop) |
| 2 / 3 | total_num / current_num | uint32 (how many items are pending / done) |
| 4 | is_auto_upload_flag | bool |
| 5 | is_delete_after_upload_flag | bool (no effect on this firmware - see recon) |
| 6 | upload_size | float |
| 7 | upload_session_id | string |

### What a real exchange looks like

~~~
-> handshake  06 00 00 "syNceNdinS"
<- 06 00 00 06 00 00 "syNceNdinS"
-> 160 (seq 1)
<- 160 (seq 1) body 0a13 0801 1000 1800 2000 2800 31 00000000c033f540
                 \_____/ field 1 = upload params: status=1, total=0, current=0, auto=0, delete=0
                                                                     \_______/ field 6 = size (fixed64)
-> 161 body 0a02 0800   (settings only, value 0)
<- 161 body 0801        (status 200)
-> 161 body 0a02 0801   (start upload)
<- 161 body 0801
<- 8288 body 0802       (notification: upload running)
<- 8250 body 0800       (notification: params changed)
~~~

The `08 01` reply to SET 161 echoes the upload_status value inside a nested field; `ap2ctl.py`
prints the raw hex next to a generic decode, so nothing here depends on knowing the schema by
heart.

## 3. Using the tool

~~~
python3 tools/ap2ctl.py --host 192.168.42.1 status      # GET 160 decoded
python3 tools/ap2ctl.py --host 192.168.42.1 bind        # GET 162 decoded
python3 tools/ap2ctl.py --host 192.168.42.1 wifi        # GET 113: saved SSID + PSK (handle with care)
python3 tools/ap2ctl.py --host 192.168.42.1 toggle      # 161 off, wait 4 s, 161 on, then print notifications
python3 tools/ap2ctl.py --host 192.168.42.1 raw --code 160 --body "" --listen 3
python3 tools/ap2ctl.py --host 192.168.42.1 listen --seconds 60
~~~

`toggle` is the "please start a backup now" button: the camera re-reads its pending list and
begins the upload flow described in [04-cloud-upload-protocol](04-cloud-upload-protocol.md).

## 4. Notes and open questions

* `160`'s `total_num` grows while the camera scans the card (233 in our case) and
  `current_num` climbs during the backup; field 6 turned into a size once the upload started.
* Whether the camera starts a backup without an Insta360+ binding is untested; in our run it was
  bound through the app first (162 field 1 flipped to 1) and we never needed to replay 163 (all
  simple bodies we tried were rejected).
* `ap2ctl.py` uses a generic protobuf decoder; it prints field numbers and values, not the
  schema names for messages other than 160/161/162.
