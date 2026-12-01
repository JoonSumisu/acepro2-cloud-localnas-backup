# 04 · 云上传协议

[← 总览](../../README.zh-CN.md) · [English](../en/04-cloud-upload-protocol.md) · 上一篇：[TLS 与证书](03-tls-and-certificates.md) · 下一篇：[固件分析](05-firmware-analysis.md)

一旦相机信任了我们的服务器，它就跑一个固定循环。下面全部是相机实际发给假云的内容
（固件 2.0.51），并与固件里的解析器交叉核对过（地址见 05）。`fake_cloud/fake_cloud.py` 实现
的就是这个。

## 1. 循环

~~~
 camera                                          fake cloud（任意域名，证书链有效）
   |── GET  /cloud/service/camera/upload/config ──▶  {"code":0,"data":{"concurrency":2,...}}
   |── GET  /cloud/service/camera/media/uploading/list ──▶  {"code":0,"data":["<localMediaId>", ...]}
   |── GET  /cloud/service/camera/media/uploaded/list?pageNumber=1&pageSize=1000
   |                                                ◀──  {"code":0,"data":{"pageNumber":1,"totalPage":N,"list":[...]}}
   |── GET  /cloud/service/camera/userInfo/usage/detail ──▶  {"code":0,"data":{"total":…,"usage":…}}   (MB)
   |
   │ 对每一个想备份的本地媒体：
   |── POST /cloud/service/camera/upload/derivatives {localMediaId, mediaType, shootTime, duration,
   |                                                   framerate, items:[{name,size,...}]}
   |                                                ◀──  {"code":0,"data":"..."}   (只是确认)
   |
   │ 对每个文件的每个 8 MiB 分片：
   |     相机算 MD5(part) → base64 → "sign"
   |── GET  /cloud/service/camera/upload/item/entrance?mediaId=…&itemId=…&sign=…&partNum=N
   |                                                ◀──  data: {localMediaId, mediaId, itemId, partNum,
   |                                                        path:{url, method:"PUT", headers:[{name,value}]}}
   |── PUT  <url>   (上面的 headers + Content-Length + Content-MD5: <base64 md5>)
   |                                                ◀──  200，ETag 头
   |── POST /cloud/service/camera/upload/item/status/report
   |             {mediaId,itemId,etag,partNum}      ◀──  {"code":0}     (每片之后)
   |             {mediaId,itemId,etag}              ◀──  {"code":0}     (整个条目完成时)
   |── POST /cloud/service/camera/upload/item/status/report  (任务汇总；我们回 code 0)
   |
   │ 全部传完后每 ~10 s 轮询一次 upload/config（返回同一份配置）
   └── 空闲，直到开关再拨一次
~~~

每个请求都带 03 里那些头（`Host: service-cloud-test.insta360.com`、`Authentication: <JWT>`、
`User-Agent: insta360/iac3`、`Connection: Close`）。假云不校验 JWT；有多台相机就把它记进日志。

## 2. 固件强制的响应规则

每一次「相机连上了却没动静」都是这些造成的：

| 端点 | 规则 | 违反后的症状 |
|---|---|---|
| 全部 | 顶层 `code` 必须是 **JSON 数字 0**（不是 `"0"`，也不能缺） | 相机日志 "Response error code: %d"，请求无限重试 |
| upload/config | `data.concurrency` 必须是数字 | "Invalid or missing concurrency field"，完全不上传 |
| media/uploading/list | `data` 必须是**字符串数组**（进行中的本地媒体 id） | 解析失败 |
| media/uploaded/list | `data.pageNumber`、`data.totalPage` 数字 + `data.list[]` 的 `{localMediaId, mediaId, uploadFinishTime}` | 解析失败 |
| item/entrance | 每条要有 `localMediaId`、`mediaId`、`itemId`、`partNum` 和 `path{url, method, headers}`；**名为 `Content-MD5` 的 header 必须有** | 相机以 NULL md5 构造 PUT 请求然后直接放弃 —— 没有 DNS、没有 SYN、什么都没有 |
| OSS PUT | URL **原样使用**（不追加 query）；body 是原始分片；`Content-MD5` 是 base64(MD5(part)) | - |

Content-MD5 这条花了我们半天：固件的 `parse_url_info_json` 只把这一个 header 拷进请求结构，
PUT 构造器发现它是 NULL 就退出。把相机自己带来的 `sign` 原样作为这个 header 的值回过去即可。

headers 列表里的 `Content-Length` 相机会忽略（它自己算）；其它 header 也全部丢弃，所以你不能
往 PUT 里注入鉴权头 —— 保护 OSS 路径靠路径不可猜或者 TLS 层，不靠 header。

## 3. 分片、重试与服务器必须记住的事

* 大于 8 MiB 的文件按 8,388,608 字节分片，最后一片是余数。9.6 GB 的视频是 1151 片。相机每片
  问一次 `item/entrance`，大约领先它正在发的 PUT 3 片（我们测到 entrance → PUT 完成 ≈ 3.5 s，
  下一个 entrance 比上一个 PUT 结束早 2.5 s）。
* 相机**只有收到了某个 PUT 的 HTTP 响应**才算这一片完成。如果你的服务器应答慢（我们曾在请求
  线程里拼 1056 片，2 分 10 秒），相机 ~3 秒后超时并认为这一片丢了。所以：`写分片 → 记录 →
  立刻回 200`，组装放后台。
* 截断的 body 会发生（约 10,000 次 PUT 里有 11 次提前结束）。相机发现交换失败后约 1.6 秒重发
  同一片，长度正确；直接覆盖。
* 相机重连后会再问 `derivatives`，期望服务器列出还缺什么：把你没有的分片作为 `uncompletedParts`
  （offset + length）返回。那些 200 没送到相机的分片必须再次列为未完成，尽管你已经有它 ——
  对重传只回 200、不写盘（`fake_cloud.py` 里的 `reack` 集合）。不这样做，相机会一直显示
  「无法连接服务器」、1 项待传。
* `media/uploaded/list` 是让相机不重发已完成媒体的关键。一次性运行回空列表就行；服务器也可以
  回已组装的集合（`uploaded_list_mode = "finished"`）。

## 4. 一次真实运行的数据

| 指标 | 值 |
|---|---|
| 第一次运行的媒体 | 233 项（103 张照片、82 个视频、48 张实况照片 = jpg + mp4 + lrv） |
| PUT 次数 / 字节 | 9,866 次 PUT，80.7 GB，9–10 MB/s 的 Wi-Fi 上行约每小时 1,300 次 PUT |
| 吞吐 | 单连接 9–10 MB/s（≈74 Mbps）；同一 radio 下相机 HTTP 下载能到 23 MB/s —— 瓶颈在相机侧上传通路，`concurrency: 2` 没看到提升 |
| 相机自愈的失败 | 11 次截断 body，全部重发 |
| 最大条目 | 9.65 GB 视频，1151 片，20 分钟 |

## 5. 我们回的 JSON（节选）

~~~
GET /cloud/service/camera/upload/config
{"code":0,"msg":"ok","data":{"concurrency":2,"partSize":8388608,"maxConcurrency":2,"uploadOrder":0}}

GET /cloud/service/camera/upload/item/entrance?mediaId=sm-…&itemId=it-…&sign=…&partNum=17
{"code":0,"data":{"localMediaId":"VID_20250920_191133_380_<SN>_<HASH>","mediaId":"sm-…","itemId":"it-…","partNum":17,
  "path":{"url":"https://cam.example.com/oss/sm-…/it-…/17","method":"PUT",
          "headers":[{"name":"Content-Type","value":"application/octet-stream"},
                     {"name":"Content-MD5","value":"<query 里的 sign>"}]}}}

POST /cloud/service/camera/upload/item/status/report
{"code":0}
~~~

相机会探测、只需 `code 0` 的端点：`/userInfo/binding/status?deviceId=…`、
`/upload/item/status/report`、`/upload/derivatives`。固件里还有 `/upload/item/info`（按条目列
分片）、`/media/uploading/list` 和容量上报的字符串 —— 如果你的固件版本行为不同，去看 05 的
字符串列表。
