#!/usr/bin/env python3
"""Fake Insta360 cloud for Ace Pro 2 (fw 2.0.51) cloud-backup interception.

Response schemas were recovered from the firmware parsers (fw 2.0.51, VA = raw + 0x50000):
  parse_uploading_list_json 0x432278  code must be the NUMBER 0, data must be an ARRAY
  parse_upload_record_json 0x432910  data{pageNumber,totalPage,list[]}
  parse_item_info_json    0x434aa4  POST upload/derivatives -> data{totalParts,completeParts,localMediaId,mediaId,
                                   uncompletedItems[{itemId,name,mode:"simple"|"mutipart",uncompletedParts[{offset,length,partNum}]}]}
  parse_url_info_json     0x435c68  GET upload/item/entrance?mediaId=&itemId=&sign=[&partNum=] ->
                                   data{localMediaId,mediaId,itemId,partNum,path{url,method,headers[{name,value}]}}
  parse_oss_response_header 0x436958 reads ETag; parse_report_response_header 0x436dec reads x-insta360-newtoken
Part uploads are PUTs to <oss_url_base>/oss/<mediaId>/<itemId>/<partNum>.
"""
import argparse, base64, hashlib, json, logging, logging.handlers, os, re, shutil, ssl, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote

CFG = {}
STATE = {}
LOCK = threading.Lock()
log = logging.getLogger("ap2cloud")
REQ_COUNTER = [0]
REQ_LOCK = threading.Lock()
API = "/cloud/service/camera/"
MIB = 1024 * 1024


# ---------------------------------------------------------------- state
def state_path():
    return os.path.join(CFG["data_dir"], "state", "state.json")


def load_state():
    p = state_path()
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            st = json.load(f)
        # drop entries written by older server versions (no "files" dict)
        st["items"] = {k: v for k, v in st.get("items", {}).items() if isinstance(v, dict) and "files" in v}
        return st
    return {"items": {}}


def save_state():
    os.makedirs(os.path.dirname(state_path()), exist_ok=True)
    tmp = state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(STATE, f, ensure_ascii=False, indent=1)
    os.replace(tmp, state_path())


def sanitize(name, default="item"):
    name = re.sub(r"[^A-Za-z0-9._() -]+", "_", str(name or "")).strip()
    return name[:120] or default


def get_item(local_media_id):
    """Stable mapping localMediaId -> server ids (persisted)."""
    items = STATE["items"]
    it = items.get(local_media_id)
    if it is None:
        it = items[local_media_id] = {
            "server_media_id": "sm-" + hashlib.md5(local_media_id.encode()).hexdigest()[:16],
            "first_seen": time.strftime("%Y-%m-%d %H:%M:%S"),
            "media_name": None, "media_type": None,
            "files": {},
            "finished": False, "reports": [],
        }
    return it


def find_item(media_id, item_id=None):
    for lmid, it in STATE["items"].items():
        if it.get("server_media_id") != media_id:
            continue
        if item_id is None:
            return lmid, it, None
        for name, f in it.get("files", {}).items():
            if f.get("item_id") == item_id:
                return lmid, it, name
    return None, None, None


def part_size():
    return int(CFG.get("part_size", 8 * MIB))


def file_parts(f):
    """[(partNum, offset, length)] for every part of a file item."""
    size = int(f.get("size") or 0)
    if f.get("mode") == "simple":
        return [(0, 0, size)]
    ps = part_size()
    n = max(1, -(-size // ps))
    return [(i, i * ps, min(ps, size - i * ps)) for i in range(n)]


def parts_complete(f):
    return all(str(pn) in f["parts"] for pn, _, _ in file_parts(f))


def is_skip(name):
    """Files whose extension is in CFG skip_ext (default .lrv, the low-res previews) are
    received and acknowledged like any other file -- the camera needs an ETag for every
    part before it closes a media -- but never written to disk."""
    return os.path.splitext(name)[1].lower() in [e.lower() for e in CFG.get("skip_ext", [".lrv"])]


PHOTO_EXT = (".jpg", ".jpeg", ".dng", ".raw", ".insp", ".heic", ".png")
VIDEO_EXT = (".mp4", ".mov", ".insv", ".wav", ".aac")


def media_kind(name):
    """files/<kind>/ folder for a media: by the camera's name prefix (IMG_/VID_/LIV_), so a
    live photo's .jpg and .mp4 stay together; unknown prefixes fall back to the extension."""
    base = os.path.basename(str(name or ""))
    ext = os.path.splitext(base)[1].lower()
    pre = base.split("_", 1)[0].upper()
    if pre in ("IMG", "VID", "LIV"):
        return {"IMG": "Photo", "VID": "Video", "LIV": "Live"}[pre]
    if ext in PHOTO_EXT:
        return "Photo"
    if ext in VIDEO_EXT:
        return "Video"
    return "Other"


def target_path(media_name, name):
    """files/<kind>/<name>; a name clash with a different file gets _1, _2 ... appended."""
    d = os.path.join(CFG["data_dir"], "files", media_kind(media_name or name))
    os.makedirs(d, exist_ok=True)
    base, ext = os.path.splitext(sanitize(name))
    p = os.path.join(d, base + ext)
    n = 1
    while os.path.exists(p) or os.path.exists(p + ".tmp"):
        p = os.path.join(d, "%s_%d%s" % (base, n, ext))
        n += 1
    return p


def meta_path(out):
    """Provenance sidecar lives in meta/, so the media folders hold only media."""
    d = os.path.join(CFG["data_dir"], "meta")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, os.path.basename(out) + ".meta.json")


_NAME_TS = re.compile(r"_(\d{8})_(\d{6})_")

def shoot_time_epoch(st, name=None):
    """Shooting time as a Unix timestamp for the file mtime.
    The camera shootTime is its wall clock encoded as if it were UTC (233/233 items: epoch read as UTC == name
    clock, i.e. 8 h ahead of the real instant), so prefer the YYYYMMDD_HHMMSS in the file name, read as local time."""
    m = _NAME_TS.search(name or "")
    if m:
        try:
            return time.mktime(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"))
        except (ValueError, OverflowError):
            pass
    # fall back to shootTime from the derivatives request (epoch ms, sometimes s)
    try:
        v = float(st)
    except (TypeError, ValueError):
        return None
    v = v / 1000.0 if v > 1e11 else v
    return v if 946684800 <= v <= 4102444800 else None  # sane range 2000..2100


def prune_empty_dirs(root):
    """Remove empty directories under root (bottom-up, repeated until stable); returns how many."""
    n = 0
    while True:
        removed = 0
        for d, dirs, files in os.walk(root, topdown=False):
            if d != root and not dirs and not files:
                try:
                    os.rmdir(d)
                    removed += 1
                except OSError:
                    pass
        n += removed
        if not removed:
            return n


def register_derivatives(body):
    """Create/refresh the media + file items from a derivatives request; returns (lmid, it)."""
    lmid = body.get("localMediaId")
    it = get_item(lmid)
    it["media_name"] = body.get("mediaName") or it.get("media_name")
    it["media_type"] = body.get("mediaType") or it.get("media_type")
    it["shoot_time"] = body.get("shootTime") or it.get("shoot_time")  # keep the last known value
    ps = part_size()
    for fi in body.get("items") or []:
        if not isinstance(fi, dict) or not isinstance(fi.get("name"), str):
            continue
        name = fi["name"]
        size = int(fi.get("size") or 0)
        f = it["files"].setdefault(name, {"item_id": "it-" + hashlib.md5(("it:" + lmid + ":" + name).encode()).hexdigest()[:16],
                                           "parts": {}, "assembled": None})
        f["size"] = size
        f["suffix"] = fi.get("suffix")
        f["mode"] = "simple" if (CFG.get("force_simple") or size <= ps) else "mutipart"
        f["skip"] = is_skip(name)
    return lmid, it


def is_complete(it):
    files = it.get("files") or {}
    return bool(files) and all(f.get("assembled") for f in files.values())


def finish_time_ms(lmid, it):
    """uploadFinishTime (epoch ms): stamped the first time the item is reported complete."""
    if not it.get("finish_ms"):
        it["finish_ms"] = int(time.time() * 1000)
    return it["finish_ms"]


def uploaded_records(page, size):
    """Items with every file assembled, paged like the real cloud's uploaded/list.
    (parse_upload_record_json: data{pageNumber, totalPage, list[{localMediaId, mediaId,
    uploadFinishTime(number)}]}). uploaded_list_mode=empty keeps the old behaviour."""
    with LOCK:
        if CFG.get("uploaded_list_mode", "empty") == "finished":
            done = [(lmid, it) for lmid, it in STATE["items"].items() if is_complete(it)]
        else:
            done = []
        total_pages = max(1, -(-len(done) // max(1, size)))
        page = min(max(1, page), total_pages)
        recs = [{"localMediaId": lmid, "mediaId": it["server_media_id"], "uploadFinishTime": finish_time_ms(lmid, it)}
                for lmid, it in done[(page - 1) * size: page * size]]
    return {"pageNumber": page, "totalPage": total_pages, "list": recs}


def item_info(lmid, it):
    """Server view of one media item. Parts whose PUT response never reached the camera
    (f["reack"]) are listed as uncompleted even when the file is already assembled, so the
    camera re-sends them and can close its own bookkeeping (it drops an item from
    media/uploading/list only once every part got an ETag)."""
    uncompleted = []
    total = 0
    done = 0
    for name, f in it["files"].items():
        parts = file_parts(f)
        total += len(parts)
        if f.get("assembled"):
            reack = set(f.get("reack") or [])
            done += len(parts) - len(reack)
            if reack:
                e = {"itemId": f["item_id"], "name": name, "mode": f["mode"]}
                if f["mode"] == "mutipart":
                    e["uncompletedParts"] = [{"offset": off, "length": ln, "partNum": pn} for pn, off, ln in parts if pn in reack]
                uncompleted.append(e)
            continue
        if parts_complete(f):
            done += len(parts)
            continue
        e = {"itemId": f["item_id"], "name": name, "mode": f["mode"]}
        if f["mode"] == "mutipart":
            e["uncompletedParts"] = [{"offset": off, "length": ln, "partNum": pn} for pn, off, ln in parts if str(pn) not in f["parts"]]
        uncompleted.append(e)
    return {"totalParts": total, "completeParts": done, "localMediaId": lmid, "mediaId": it["server_media_id"],
            "uncompletedItems": uncompleted}


def url_info(lmid, it, name, part_num, sign=""):
    # parse_url_info_json (fw 0x435c68) only copies a header named "Content-MD5" into
    # oss_url_info[3]; sprintf_httpc_put_oss_req_payload (0x4378c0) fails on NULL md5,
    # so the camera never connects unless the url info carries Content-MD5 = sign.
    f = it["files"][name]
    url = "%s/oss/%s/%s/%d" % (CFG["oss_url_base"].rstrip("/"), it["server_media_id"], f["item_id"], part_num)
    if CFG.get("oss_url_query"):
        url += "?" + CFG["oss_url_query"]
    hdr = dict(CFG.get("oss_headers") or {"Content-Type": "application/octet-stream"})
    if sign:
        hdr["Content-MD5"] = sign
    headers = [{"name": k, "value": v} for k, v in hdr.items()]
    return {"localMediaId": lmid, "mediaId": it["server_media_id"], "itemId": f["item_id"], "partNum": part_num,
            "path": {"url": url, "method": "PUT", "headers": headers}}


def save_request(method, path, headers, body, kind="api"):
    if not CFG.get("save_requests", True):
        return
    REQ_LOCK.acquire()
    REQ_COUNTER[0] += 1
    n = REQ_COUNTER[0]
    REQ_LOCK.release()
    d = os.path.join(CFG["log_dir"], "requests")
    os.makedirs(d, exist_ok=True)
    name = "%s-%04d-%s.json" % (time.strftime("%Y%m%d-%H%M%S"), n, kind)
    rec = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "method": method, "path": path,
           "headers": dict(headers.items())}
    if kind == "oss":
        rec["body_len"] = len(body)
        rec["body_md5"] = hashlib.md5(body).hexdigest()
    else:
        try:
            rec["body_json"] = json.loads(body.decode("utf-8")) if body else None
        except Exception:
            rec["body_text"] = body.decode("utf-8", "replace")[:20000]
    with open(os.path.join(d, name), "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)


assemble_lock = threading.Lock()


def _remove_parts(srcs):
    if CFG.get("keep_parts", False):
        return
    for _, _, _, fp in srcs:
        try:
            os.remove(fp)
        except OSError:
            pass
    if srcs:
        try:
            os.rmdir(os.path.dirname(srcs[0][3]))
        except OSError:
            pass


def assemble(lmid, name):
    """Background: join all received parts of one file -> files/<Photo|Video|Live>/<name>
    (+ meta/<name>.meta.json, mtime = shooting time). Runs outside LOCK (the camera's read
    timeout is 3 s; a multi-GB join takes minutes), then flips state and drops the raw
    parts unless keep_parts."""
    with LOCK:
        it = STATE["items"].get(lmid)
        f = it and it["files"].get(name)
        if not f or f.get("assembled") or not parts_complete(f):
            if f:
                f["assembling"] = False
            return None
        srcs = [(pn, off, ln, f["parts"][str(pn)]["file"]) for pn, off, ln in file_parts(f)]
        snap = json.loads(json.dumps(f))  # copy for .meta.json, without racing later updates
        media_name, media_type, shoot_time = it.get("media_name"), it.get("media_type"), it.get("shoot_time")
        server_media_id = it["server_media_id"]
    out = None
    try:
        with assemble_lock:
            out = target_path(media_name, name)
            with open(out + ".tmp", "wb") as fo:
                for _, _, _, fp in srcs:
                    with open(fp, "rb") as p:
                        shutil.copyfileobj(p, fo, MIB)
            size = os.path.getsize(out + ".tmp")
            if snap.get("size") and size != int(snap["size"]):
                raise IOError("size mismatch: got %d, expected %d" % (size, snap["size"]))
            os.replace(out + ".tmp", out)
            ts = shoot_time_epoch(shoot_time, name)
            if ts:
                os.utime(out, (ts, ts))
        with open(meta_path(out), "w", encoding="utf-8") as mf:
            json.dump({"localMediaId": lmid, "mediaId": server_media_id, "itemId": snap["item_id"], "name": name,
                       "size": snap.get("size"), "mode": snap["mode"],
                       "parts": {k: {kk: vv for kk, vv in v.items() if kk != "file"} for k, v in snap["parts"].items()},
                       "mediaName": media_name, "mediaType": media_type, "shootTime": shoot_time,
                       "assembled_at": time.strftime("%Y-%m-%d %H:%M:%S")}, mf, ensure_ascii=False, indent=1)
        with LOCK:
            f["assembled"] = out
            f["assembling"] = False
            save_state()
        _remove_parts(srcs)
        log.info("ASSEMBLED %s/%s -> %s (%d bytes)", lmid, name, out, size)
        return out
    except Exception:
        log.exception("assemble failed %s/%s", lmid, name)
        if out:
            try:
                os.remove(out + ".tmp")
            except OSError:
                pass
        with LOCK:
            f["assembling"] = False
            if os.path.exists(out + ".tmp") is False and not os.path.exists(out):
                # nothing usable on disk: make the camera re-send the whole file next time
                _remove_parts([(None, None, None, v["file"]) for v in f["parts"].values()])
                f["parts"] = {}
            save_state()
        return None


def purge_parts():
    """Startup housekeeping: raw parts of already assembled files are redundant."""
    with LOCK:
        jobs = [(lmid, name, [v["file"] for v in f["parts"].values() if v.get("file")])
                for lmid, it in STATE["items"].items() for name, f in it.get("files", {}).items()
                if f.get("assembled") and f.get("parts")]
    for lmid, name, files in jobs:
        _remove_parts([(None, None, None, fp) for fp in files])
        with LOCK:
            f = STATE["items"][lmid]["files"][name]
            if f.get("assembled"):
                f["parts"] = {}
    if jobs:
        with LOCK:
            save_state()
    # orphan part files (not referenced by state any more) and empty leftovers
    with LOCK:
        referenced = {v["file"] for it in STATE["items"].values() for f in it.get("files", {}).values()
                      for v in (f.get("parts") or {}).values() if v.get("file")}
    orphans = 0
    parts_root = os.path.join(CFG["data_dir"], "parts")
    for d, _, files in os.walk(parts_root):
        for n in files:
            fp = os.path.join(d, n)
            if fp not in referenced:
                try:
                    os.remove(fp)
                    orphans += 1
                except OSError:
                    pass
    pruned = prune_empty_dirs(parts_root) + prune_empty_dirs(os.path.join(CFG["data_dir"], "files"))
    log.info("purge_parts: %d assembled files checked, %d orphan part files, %d empty dirs removed", len(jobs), orphans, pruned)


# ---------------------------------------------------------------- handlers
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, status=200, extra=None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def ok(self, data, msg="success"):
        return self.send_json({"code": 0, "msg": msg, "data": data})

    def read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def handle_one(self):
        try:
            self.dispatch()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError):
            pass
        except Exception:
            log.exception("handler error %s %s", self.command, self.path)
            try:
                self.send_json({"code": -1, "msg": "server error"}, 500)
            except Exception:
                pass

    def dispatch(self):
        u = urlsplit(self.path)
        path, qs = u.path, parse_qs(u.query)
        body = self.read_body()
        is_api = path.startswith(API)
        if is_api or path.startswith("/oss/") or path.startswith("oss/"):
            save_request(self.command, self.path, self.headers, body, "api" if is_api else "oss")
        js = None
        if is_api:
            if body:
                try:
                    js = json.loads(body.decode("utf-8"))
                except Exception:
                    js = None
            log.info("API %s %s%s len=%d ua=%s", self.command, path, ("?" + u.query) if u.query else "", len(body),
                     self.headers.get("User-Agent"))
        ep = path[len(API):] if is_api else path.lstrip("/")

        if ep == "__status":
            with LOCK:
                st = {lmid: {"mediaId": it["server_media_id"], "mediaName": it.get("media_name"), "finished": it.get("finished"),
                              "files": {n: {"itemId": f["item_id"], "size": f.get("size"), "mode": f["mode"], "parts": sorted(int(k) for k in f["parts"]),
                                            "assembled": f.get("assembled"), "skip": f.get("skip", False), "reack": f.get("reack") or [],
                                            "finalReport": f.get("final_report", False)} for n, f in it.get("files", {}).items()}}
                          for lmid, it in STATE["items"].items()}
            return self.send_json(st)
        if ep == "__config":
            return self.send_json({k: v for k, v in CFG.items() if k not in ("key",)})
        if ep == "__set":
            with LOCK:
                new = json.loads(body.decode("utf-8") or "{}")
                CFG.update(new)
                with open(CFG["config_path"], "w", encoding="utf-8") as f:
                    json.dump({k: v for k, v in CFG.items() if k not in ("config_path",)}, f, ensure_ascii=False, indent=1)
                save_state()
            log.info("config updated: %s", json.dumps(new, ensure_ascii=False))
            return self.send_json({"ok": True, "config": {k: v for k, v in CFG.items() if k != "key"}})
        if ep == "__reack":
            # /__reack?mediaId=sm-..&itemId=it-..&parts=1056[,1057]  (parts=-1 clears): force the
            # camera to re-send parts of an (assembled) file whose ETag it never received.
            media_id = (qs.get("mediaId") or [None])[0]
            item_id = (qs.get("itemId") or [None])[0]
            with LOCK:
                lmid, it, name = find_item(media_id, item_id)
                if not it or not name:
                    return self.send_json({"ok": False, "msg": "unknown mediaId/itemId"}, 404)
                f = it["files"][name]
                f["reack"] = [] if (qs.get("parts") or [""])[0] == "-1" else sorted({int(p) for p in (qs.get("parts") or [""])[0].split(",") if p.strip().isdigit()})
                save_state()
                info = item_info(lmid, it)
            log.info("REACK set %s/%s -> %s", media_id, item_id, f["reack"])
            return self.send_json({"ok": True, "lmid": lmid, "name": name, "reack": f["reack"], "uncompletedItems": info["uncompletedItems"]})
        if ep == "__apply_skip":
            # retro-apply skip_ext: delete already-stored files that are skipped now
            removed, freed = [], 0
            with LOCK:
                for it in STATE["items"].values():
                    for name, f in it.get("files", {}).items():
                        f["skip"] = is_skip(name)
                        if f["skip"] and f.get("assembled") and f["assembled"] != "discarded":
                            for p in (f["assembled"], meta_path(f["assembled"])):
                                try:
                                    freed += os.path.getsize(p)
                                    os.remove(p)
                                except OSError:
                                    pass
                            removed.append(f["assembled"])
                            f["assembled"], f["discarded"] = "discarded", True
                save_state()
            pruned = prune_empty_dirs(os.path.join(CFG["data_dir"], "files"))
            log.info("apply_skip: removed %d files (%d bytes), %d empty dirs", len(removed), freed, pruned)
            return self.send_json({"ok": True, "removed": len(removed), "freed_bytes": freed})

        if ep.startswith("oss/"):
            return self.handle_oss(ep, body)
        if not is_api:
            return self.send_json({"code": 404, "msg": "not found"}, 404)

        if ep == "userInfo/binding/status":
            return self.ok({"status": 1, "result": 1, "isBind": 1, "bindStatus": 1, "subscribed": True})
        if ep == "userInfo/usage/detail":
            return self.ok({"total": int(CFG.get("capacity_total_mb", 3 * 1024 * 1024)), "usage": int(CFG.get("capacity_used_mb", 0))})
        if ep == "upload/config":
            return self.ok({"concurrency": int(CFG.get("concurrency", 1)), "partSize": part_size(), "maxConcurrency": 2, "uploadOrder": 0})
        if ep == "media/uploaded/list":
            return self.handle_uploaded_list(qs)
        if ep == "media/uploading/list":
            return self.ok([])
        if ep == "upload/derivatives":
            return self.handle_derivatives(js)
        if ep == "upload/item/entrance":
            return self.handle_entrance(qs, js)
        if ep == "upload/item/status/report":
            return self.handle_report(qs, js)
        return self.ok({})

    def handle_uploaded_list(self, qs):
        try:
            page = int((qs.get("pageNumber") or ["1"])[0])
            size = int((qs.get("pageSize") or ["1000"])[0])
        except ValueError:
            page, size = 1, 1000
        recs = uploaded_records(page, size)
        log.info("UPLOADED_LIST page=%d size=%d -> %d records, %d pages", page, size, len(recs["list"]), recs["totalPage"])
        return self.ok(recs)

    def handle_derivatives(self, js):
        body = js if isinstance(js, dict) else {}
        with LOCK:
            lmid, it = register_derivatives(body)
            info = item_info(lmid, it)
            save_state()
        log.info("DERIVATIVES %s (%s) files=%s -> %s", lmid, body.get("mediaType"),
                 [(fi.get("name"), fi.get("size")) for fi in body.get("items") or []],
                 json.dumps(info["uncompletedItems"], ensure_ascii=False)[:600])
        return self.ok(info)

    def handle_entrance(self, qs, js):
        media_id = (qs.get("mediaId") or [None])[0] or (js or {}).get("mediaId")
        item_id = (qs.get("itemId") or [None])[0] or (js or {}).get("itemId")
        sign = unquote((qs.get("sign") or [""])[0])
        try:
            part_num = int((qs.get("partNum") or ["0"])[0])
        except ValueError:
            part_num = 0
        with LOCK:
            lmid, it, name = find_item(media_id, item_id)
            if not it or not name:
                log.info("ENTRANCE unknown mediaId=%s itemId=%s", media_id, item_id)
                return self.send_json({"code": 1, "msg": "unknown item"}, 200)
            info = url_info(lmid, it, name, part_num, sign)
            it["files"][name].setdefault("signs", {})[str(part_num)] = sign[:64]
            save_state()
        log.info("ENTRANCE %s/%s part=%d sign=%s -> %s", media_id, item_id, part_num, sign[:32], info["path"]["url"])
        return self.ok(info)

    def handle_report(self, qs, js):
        body = js if isinstance(js, dict) else {}
        log.info("REPORT %s", json.dumps(body, ensure_ascii=False)[:1500])
        with LOCK:
            # report shapes seen on the wire: {mediaId,itemId,etag,partNum} per part and
            # {mediaId,itemId,etag} per item; older firmware keys are snake_case.
            media_id = body.get("mediaId") or body.get("media_id")
            lmid, it, name = find_item(media_id, body.get("itemId")) if media_id else (None, None, None)
            if not it:
                ids = [body.get(k) for k in ("task_id", "cloud_file_id", "local_media_id", "mediaId", "itemId") if isinstance(body.get(k), str)]
                lmid, it, name = None, None, None
                for k, cand in STATE["items"].items():
                    if k in ids or cand["server_media_id"] in ids or any(f.get("item_id") in ids for f in cand.get("files", {}).values()):
                        lmid, it = k, cand
                        break
            if it:
                reps = it.setdefault("reports", [])
                if len(reps) < 300:
                    reps.append(body)
                it["report_count"] = it.get("report_count", 0) + 1
                if body.get("finish_status") not in (None, 0, "0"):
                    it["finished"] = True
                pn = body.get("partNum")
                if name and pn is not None:
                    f = it["files"][name]
                    if str(pn) in f.get("parts", {}):  # parts of assembled files are purged
                        f["parts"][str(pn)]["reported"] = True
                    f["reack"] = [p for p in (f.get("reack") or []) if p != int(pn)]
                elif name:
                    it["files"][name]["final_report"] = True
            save_state()
        return self.ok({})

    def handle_oss(self, ep, body):
        # /oss/<mediaId>/<itemId>/<partNum>
        seg = [s for s in ep.split("/") if s][1:]
        if self.command != "PUT" or len(seg) < 3:
            return self.send_json({"code": -1, "msg": "bad path"}, 400)
        media_id, item_id, part = seg[0], seg[1], int(seg[2])
        md5 = hashlib.md5(body).hexdigest()
        cmd5 = self.headers.get("Content-MD5")
        md5_ok = True
        if cmd5:
            try:
                md5_ok = base64.b64decode(cmd5).hex() == md5
            except Exception:
                md5_ok = False
        with LOCK:
            lmid, it, name = find_item(media_id, item_id)
            if not it or not name:
                log.info("OSS PUT unknown %s/%s", media_id, item_id)
                return self.send_json({"code": 1, "msg": "unknown item"}, 200)
            f = it["files"][name]
            skip = bool(f.get("skip"))
            already = bool(f.get("assembled"))
            fp = None
            if not already and not skip:
                d = os.path.join(CFG["data_dir"], "parts", sanitize(media_id), sanitize(item_id))
                os.makedirs(d, exist_ok=True)
                fp = os.path.join(d, "%06d.bin" % part)
        if not already and not skip:
            with open(fp + ".tmp", "wb") as fo:
                fo.write(body)
            os.replace(fp + ".tmp", fp)
        with LOCK:
            if not already:
                f["parts"][str(part)] = {"file": fp, "size": len(body), "md5": md5, "md5_ok": md5_ok,
                                         "time": time.strftime("%Y-%m-%d %H:%M:%S"), "sign": unquote((parse_qs(urlsplit(self.path).query).get("sign") or [""])[0])[:64]}
            start_join = (not already) and parts_complete(f) and not f.get("assembled") and not f.get("assembling")
            discarded = False
            if start_join and skip:
                f["assembled"], f["discarded"] = "discarded", True  # acknowledged, nothing kept
                discarded, start_join = True, False
            elif start_join:
                f["assembling"] = True
            save_state()
        if start_join:
            threading.Thread(target=assemble, args=(lmid, name), daemon=True).start()
        log.info("OSS PUT %s/%s part=%d len=%d md5_ok=%s%s%s%s", media_id, item_id, part, len(body), md5_ok,
                 " DISCARDED (skip_ext)" if discarded else "", " ASSEMBLING" if start_join else "",
                 " (already assembled, re-ack only)" if already else "")
        try:
            self.send_json({}, 200, {"ETag": chr(34) + md5 + chr(34), "x-insta360-newtoken": self.headers.get("Authentication", "") or ""})
        except (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError, ssl.SSLError, OSError) as ex:
            # the camera never got this ETag: list the part as uncompleted until it is re-sent
            with LOCK:
                f.setdefault("reack", [])
                if part not in f["reack"]:
                    f["reack"].append(part)
                save_state()
            log.warning("OSS PUT %s/%s part=%d response not delivered (%s) -> reack", media_id, item_id, part, ex)
            raise
        with LOCK:
            if part in (f.get("reack") or []):
                f["reack"] = [p for p in f["reack"] if p != part]
                save_state()
            elif str(part) in f["parts"]:
                f["parts"][str(part)]["acked"] = True  # persisted with the next save_state()
        return None

    do_GET = do_POST = do_PUT = do_HEAD = do_DELETE = handle_one


def make_ssl():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(CFG["cert"], CFG["key"])
    return ctx


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        """TLS handshake failures / client aborts land here: keep them in cloud.log."""
        import traceback
        exc = traceback.format_exc().strip().splitlines()
        log.warning("CONN-ERROR from %s: %s", client_address, exc[-1] if exc else "?")

    def get_request(self):
        try:
            return self.socket.accept()
        except (ssl.SSLEOFError, ConnectionResetError, OSError) as ex:
            log.warning("ACCEPT-ERROR from %s: %r", ex.__dict__.get("addr", "?"), ex)
            raise


def main():
    global CFG, STATE
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    a = ap.parse_args()
    with open(a.config, "r", encoding="utf-8") as f:
        CFG = json.load(f)
    CFG["config_path"] = a.config
    base = os.path.dirname(CFG["config_path"])
    CFG.setdefault("data_dir", os.path.dirname(base))
    CFG.setdefault("log_dir", os.path.join(CFG["data_dir"], "logs"))
    CFG.setdefault("cert", os.path.join(base, "certs", "fullchain2.pem"))
    CFG.setdefault("key", os.path.join(base, "certs", "key.pem"))
    if not CFG.get("oss_url_base"):
        sys.exit("config.json: oss_url_base is required (public https base the camera will PUT parts to, e.g. https://cam.example.com)")
    CFG.setdefault("concurrency", 1)
    CFG.setdefault("part_size", 8 * MIB)
    CFG.setdefault("skip_ext", [".lrv"])
    os.makedirs(CFG["log_dir"], exist_ok=True)
    os.makedirs(os.path.join(CFG["data_dir"], "state"), exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.handlers.RotatingFileHandler(os.path.join(CFG["log_dir"], "cloud.log"), maxBytes=20 * 1024 * 1024, backupCount=5),
                                  logging.StreamHandler(sys.stdout)])
    log.info("starting ap2cloud config=%s", json.dumps({k: v for k, v in CFG.items() if k != "key"}, ensure_ascii=False))
    STATE = load_state()
    threading.Thread(target=purge_parts, daemon=True).start()
    https = Server(("0.0.0.0", int(CFG.get("https_port", 8443))), Handler)
    https.socket = make_ssl().wrap_socket(https.socket, server_side=True)
    if CFG.get("http_port"):
        http = Server(("0.0.0.0", int(CFG["http_port"])), Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        log.info("plain HTTP on :%d", int(CFG["http_port"]))
    log.info("HTTPS on :%d oss_url_base=%s part_size=%d", int(CFG.get("https_port", 8443)), CFG["oss_url_base"], part_size())
    https.serve_forever()


if __name__ == "__main__":
    main()
