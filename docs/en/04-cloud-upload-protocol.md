# 04 · The cloud upload protocol

[← Overview](../../README.md) · [中文](../zh/04-cloud-upload-protocol.md) · Previous: [TLS & certificates](03-tls-and-certificates.md) · Next: [firmware analysis](05-firmware-analysis.md)

Once the camera trusts our server it runs a fixed loop. Everything below is what the camera
actually sent to our fake cloud (firmware 2.0.51), cross-checked against the parsers in the
firmware (addresses in 05). `fake_cloud/fake_cloud.py` implements exactly this.

## 1. The loop

~~~
 camera                                          fake cloud (any name, valid chain)
   |── GET  /cloud/service/camera/upload/config ──▶  {"code":0,"data":{"concurrency":2,...}}
   |── GET  /cloud/service/camera/media/uploading/list ──▶  {"code":0,"data":["<localMediaId>", ...]}
   |── GET  /cloud/service/camera/media/uploaded/list?pageNumber=1&pageSize=1000
   |                                                ◀──  {"code":0,"data":{"pageNumber":1,"totalPage":N,"list":[...]}}
   |── GET  /cloud/service/camera/userInfo/usage/detail ──▶  {"code":0,"data":{"total":…,"usage":…}}   (MB)
   |
   │ for each local media the camera wants to back up:
   |── POST /cloud/service/camera/upload/derivatives {localMediaId, mediaType, shootTime, duration,
   |                                                   framerate, items:[{name,size,...}]}
   |                                                ◀──  {"code":0,"data":"..."}   (just an ack)
   |
   │ for each file, for each 8 MiB part:
   |     camera computes MD5(part) → base64 → "sign"
   |── GET  /cloud/service/camera/upload/item/entrance?mediaId=…&itemId=…&sign=…&partNum=N
   |                                                ◀──  data: {localMediaId, mediaId, itemId, partNum,
   |                                                        path:{url, method:"PUT", headers:[{name,value}]}}
   |── PUT  <url>   (headers from above + Content-Length + Content-MD5: <base64 md5>)
   |                                                ◀──  200, ETag header
   |── POST /cloud/service/camera/upload/item/status/report
   |             {mediaId,itemId,etag,partNum}      ◀──  {"code":0}     (after every part)
   |             {mediaId,itemId,etag}              ◀──  {"code":0}     (when the item is done)
   |── POST /cloud/service/camera/upload/item/status/report  (task summary; we answer code 0)
   |
   │ when everything is uploaded it polls upload/config every ~10 s (we return the same config)
   └── idle until the switch is toggled again
~~~

Every request carries the headers shown in 03 (`Host: service-cloud-test.insta360.com`,
`Authentication: <JWT>`, `User-Agent: insta360/iac3`, `Connection: Close`). The JWT is not
validated by the fake cloud; log it if you own several cameras.

## 2. Response rules the firmware enforces

These were the cause of every "camera connects but nothing happens" moment:

| Endpoint | Rule | Symptom if violated |
|---|---|---|
| all | top-level `code` must be a **JSON number 0** (not `"0"`, not missing) | "Response error code: %d" in the camera log, request retried forever |
| upload/config | `data.concurrency` must be a number | "Invalid or missing concurrency field", no upload at all |
| media/uploading/list | `data` must be an **array of strings** (local media ids in progress) | parse failure |
| media/uploaded/list | `data.pageNumber`, `data.totalPage` numbers + `data.list[]` of `{localMediaId, mediaId, uploadFinishTime}` | parse failure |
| item/entrance | each entry needs `localMediaId`, `mediaId`, `itemId`, `partNum` and `path{url, method, headers}`; **a header named `Content-MD5` is mandatory** | camera builds the PUT request with a NULL md5 and never connects - no DNS, no SYN, nothing |
| OSS PUT | the URL is used **as given** (no query is appended); body is the raw part; `Content-MD5` is base64(MD5(part)) | - |

The Content-MD5 rule is the one that cost us half a day: the firmware's `parse_url_info_json`
copies only that header into its request structure, and the PUT builder bails out when it is
NULL. Echoing the camera's own `sign` back as the header value is enough.

`Content-Length` in the headers list is ignored by the camera (it computes its own); every other
header is dropped too, so you cannot inject auth headers into the PUT - protect the OSS path by
path obscurity or by the TLS layer, not by headers.

## 3. Parts, retries and what the server must remember

* Files larger than 8 MiB are split into 8,388,608-byte parts; the last part is the remainder.
  A 9.6 GB video is 1151 parts. The camera asks `item/entrance` per part, roughly 3 parts ahead
  of the PUTs it is sending (we measured entrance → PUT done ≈ 3.5 s, next entrance 2.5 s
  before the previous PUT finished).
* The camera treats a part as done **only when it has received the HTTP response for that
  PUT**. If your server is slow to answer (we once concatenated 1056 parts inside the request
  thread, 2 min 10 s), the camera times out after ~3 s and will consider the part missing.
  So: `write part → record → reply 200 immediately`, assemble in the background.
* Truncated bodies happen (we saw 11 of ~10,000 PUTs end early). The camera notices the
  failed response and resends the same part ~1.6 s later with the correct length; just
  overwrite.
* When the camera reconnects it asks `derivatives` again and expects the server to list what
  is still missing: respond with the parts you do not have (`uncompletedParts` with offset and
  length). Parts whose 200 never reached the camera must be listed again even though you
  already have them - answer the re-upload with a plain 200 and do not write (the `reack` set in
  `fake_cloud.py`). Without this the camera shows "cannot connect to server" with 1 item pending
  forever.
* `media/uploaded/list` is what keeps the camera from re-sending finished media. Returning an
  empty list is fine for a one-shot run; the server can also answer with the assembled set
  (`uploaded_list_mode = "finished"`).

## 4. Numbers from a real run

| Metric | Value |
|---|---|
| Media in the first run | 233 items (103 photos, 82 videos, 48 "live" photos = jpg + mp4 + lrv) |
| PUTs / bytes | 9,866 PUTs, 80.7 GB, ~1,300 PUTs per hour on a 9–10 MB/s Wi-Fi uplink |
| Throughput | 9–10 MB/s per connection (≈74 Mbps); the camera's HTTP download does 23 MB/s on the same radio - the upload path is the limit on the camera side, and we saw no gain with `concurrency: 2` |
| Failures self-healed by the camera | 11 truncated bodies, all resent |
| Largest item | 9.65 GB video, 1151 parts, 20 min |

## 5. The JSON we serve (abbreviated)

~~~
GET /cloud/service/camera/upload/config
{"code":0,"msg":"ok","data":{"concurrency":2,"partSize":8388608,"maxConcurrency":2,"uploadOrder":0}}

GET /cloud/service/camera/upload/item/entrance?mediaId=sm-…&itemId=it-…&sign=…&partNum=17
{"code":0,"data":{"localMediaId":"VID_20250920_191133_380_<SN>_<HASH>",:"sm-…","itemId":"it-…","partNum":17,
  "path":{"url":"https://cam.example.com/oss/sm-…/it-…/17","method":"PUT",
          "headers":[{"name":"Content-Type","value":"application/octet-stream"},
                     {"name":"Content-MD5","value":"<the sign from the query>"}]}}}

POST /cloud/service/camera/upload/item/status/report
{"code":0}
~~~

Endpoints the camera probes that need only a `code 0`: `/userInfo/binding/status?deviceId=…`,
`/upload/item/status/report`, `/upload/derivatives`. The firmware also contains strings for
`/upload/item/info` (per-item part list), `/media/uploading/list` and capacity reporting - see
the string list in 05 if your firmware version behaves differently.
