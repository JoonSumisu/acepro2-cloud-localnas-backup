#!/usr/bin/env python3
"""HTTP-level regression for fake_cloud.py (plain HTTP, temp data dir, 1 MiB parts)."""
import importlib.util, json, os, sys, tempfile, threading, time, urllib.request, urllib.error

src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_cloud.py")
spec = importlib.util.spec_from_file_location("fc", src)
fc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fc)
tmp = tempfile.mkdtemp(prefix="fctest_")
port_holder = {}
fc.CFG.update({"data_dir": tmp, "log_dir": os.path.join(tmp, "logs"), "config_path": os.path.join(tmp, "config.json"),
               "part_size": 1024 * 1024, "save_requests": False, "uploaded_list_mode": "empty",
               "oss_url_base": "http://127.0.0.1:0"})
fc.STATE = fc.load_state()
srv = fc.Server(("127.0.0.1", 0), fc.Handler)
port = srv.server_address[1]
fc.CFG["oss_url_base"] = "http://127.0.0.1:%d" % port
threading.Thread(target=srv.serve_forever, daemon=True).start()
API = "http://127.0.0.1:%d/cloud/service/camera/" % port

def call(method, url, body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.loads(e.read() or b"{}")

def api(method, ep, js=None):
    h = {"Content-Type": "application/json"} if js is not None else {}
    return call(method, API + ep, json.dumps(js).encode() if js is not None else None, h)

fails = []
def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)

MIB = 1024 * 1024
lmid = "VID_TEST_SNXXXXXXXXXXXXXXX_0123456789ABCDEF"
print("1. derivatives (multipart, 2.5 MB -> 3 parts)")
st, hd, js = api("POST", "upload/derivatives", {"localMediaId": lmid, "mediaType": "flat_video", "mediaName": "VID_TEST.mp4", "shootTime": 1700000000000,
     "items": [{"name": "VID_TEST.mp4", "suffix": "mp4", "size": 2500000}, {"name": "IMG_TEST.jpg", "suffix": "jpg", "size": 1000}]})
check(st == 200 and js["code"] == 0, "derivatives 200 code 0")
d = js["data"]; check(d["totalParts"] == 4 and d["completeParts"] == 0, "totalParts 4 completeParts 0")
un = {u["name"]: u for u in d["uncompletedItems"]}
check(len(un["VID_TEST.mp4"]["uncompletedParts"]) == 3 and un["IMG_TEST.jpg"]["mode"] == "simple" and "uncompletedParts" not in un["IMG_TEST.jpg"], "3 uncompleted parts + simple item")
media_id, item_id = d["mediaId"], un["VID_TEST.mp4"]["itemId"]

print("2. entrance + PUT parts 0..2 + report")
st, hd, js = api("GET", "upload/item/entrance?mediaId=%s&itemId=%s&partNum=0&sign=abc" % (media_id, item_id))
hdrs = {h["name"]: h["value"] for h in js["data"]["path"]["headers"]}
check(st == 200 and hdrs.get("Content-MD5") == "abc" and js["data"]["partNum"] == 0, "entrance carries Content-MD5=sign")
for pn in range(3):
    body = b"x" * (MIB if pn < 2 else 2500000 - 2 * MIB)
    st, hd, js = call("PUT", "http://127.0.0.1:%d/oss/%s/%s/%d" % (port, media_id, item_id, pn), body, {"Content-MD5": "ignored"})
    check(st == 200 and hd.get("ETag"), "PUT part %d -> 200 + ETag" % pn)
st, hd, js = api("POST", "upload/item/status/report", {"mediaId": media_id, "itemId": item_id, "etag": "x", "partNum": 2})
check(st == 200, "report part 2 -> 200")
it = fc.STATE["items"][lmid]
check(len(it["reports"]) == 1 and it["files"]["VID_TEST.mp4"]["parts"]["2"].get("reported") is True, "report stored on item and part flagged reported")

print("3. assembled -> nothing uncompleted")
out = None
for _ in range(40):
    out = fc.STATE["items"][lmid]["files"]["VID_TEST.mp4"].get("assembled")
    if out: break
    time.sleep(0.1)
check(bool(out) and os.path.getsize(out) == 2500000, "assembled size 2500000")
check(out == os.path.join(tmp, "files", "Video", "VID_TEST.mp4"), "assembled into files/Video/<name> (by media prefix)")
check(os.path.getmtime(out) == 1700000000, "mtime = shootTime from derivatives")
check(os.path.exists(os.path.join(tmp, "meta", "VID_TEST.mp4.meta.json")), "sidecar in meta/")
st, hd, js = api("POST", "upload/derivatives", {"localMediaId": lmid, "mediaType": "flat_video", "mediaName": "VID_TEST.mp4",
     "items": [{"name": "VID_TEST.mp4", "suffix": "mp4", "size": 2500000}, {"name": "IMG_TEST.jpg", "suffix": "jpg", "size": 1000}]})
un = {u["name"]: u for u in js["data"]["uncompletedItems"]}
check("VID_TEST.mp4" not in un and "IMG_TEST.jpg" in un and js["data"]["completeParts"] == 3, "multipart complete, simple still pending")

print("4. __reack part 1 -> listed again; re-PUT clears it")
st, hd, js = call("GET", "http://127.0.0.1:%d/__reack?mediaId=%s&itemId=%s&parts=1" % (port, media_id, item_id))
check(st == 200 and js["reack"] == [1], "__reack sets [1]")
st, hd, js = api("POST", "upload/derivatives", {"localMediaId": lmid, "mediaType": "flat_video", "mediaName": "VID_TEST.mp4",
     "items": [{"name": "VID_TEST.mp4", "suffix": "mp4", "size": 2500000}]})
un = {u["name"]: u for u in js["data"]["uncompletedItems"]}
check(un["VID_TEST.mp4"]["uncompletedParts"] == [{"offset": MIB, "length": MIB, "partNum": 1}] and js["data"]["completeParts"] == 2, "reack part listed with offset/length, completeParts 2")
st, hd, js = call("PUT", "http://127.0.0.1:%d/oss/%s/%s/1" % (port, media_id, item_id), b"y" * MIB, {})
check(st == 200 and hd.get("ETag"), "re-PUT part 1 -> 200 + ETag")
check(fc.STATE["items"][lmid]["files"]["VID_TEST.mp4"]["reack"] == [], "reack cleared after re-PUT")
check(os.path.getsize(out) == 2500000 and open(out, "rb").read(MIB) == b"x" * MIB, "assembled file untouched by re-PUT")
st, hd, js = api("POST", "upload/item/status/report", {"mediaId": media_id, "itemId": item_id, "etag": "x"})
check(fc.STATE["items"][lmid]["files"]["VID_TEST.mp4"].get("final_report") is True, "final report flagged")

print("5. simple item upload + lists")
sid = fc.STATE["items"][lmid]["files"]["IMG_TEST.jpg"]["item_id"]
st, hd, js = call("PUT", "http://127.0.0.1:%d/oss/%s/%s/0" % (port, media_id, sid), b"j" * 1000, {})
check(st == 200, "simple PUT -> 200")
time.sleep(0.5)
st, hd, js = api("POST", "media/uploading/list", [lmid]); check(st == 200 and js["data"] == [], "uploading/list -> []")
st, hd, js = api("GET", "media/uploaded/list?pageNumber=1&pageSize=1000"); check(st == 200 and js["data"]["list"] == [] and js["data"]["pageNumber"] == 1, "uploaded/list empty mode")
st, hd, js = api("GET", "upload/config"); check(st == 200 and js["data"]["concurrency"] == 1, "upload/config")
st, hd, js = call("GET", "http://127.0.0.1:%d/__status" % port); check(st == 200 and lmid in js and js[lmid]["files"]["VID_TEST.mp4"]["reack"] == [], "__status has reack")
st, hd, js = call("GET", "http://127.0.0.1:%d/__reack?mediaId=%s&itemId=%s&parts=-1" % (port, media_id, item_id)); check(js["reack"] == [], "__reack -1 clears")
print("6. skip_ext (.lrv received, acknowledged, not kept)")
liv = "LIV_TEST_SNXXXXXXXXXXXXXXX_0123456789ABCDEF"
st, hd, js = api("POST", "upload/derivatives", {"localMediaId": liv, "mediaType": "live_photo", "mediaName": "LIV_TEST.jpg",
     "items": [{"name": "LIV_TEST.jpg", "suffix": "jpg", "size": 1000}, {"name": "LIV_TEST.lrv", "suffix": "lrv", "size": 500}]})
d = js["data"]; un = {u["name"]: u for u in d["uncompletedItems"]}
check(st == 200 and d["totalParts"] == 2 and set(un) == {"LIV_TEST.jpg", "LIV_TEST.lrv"}, "lrv is still offered for upload (camera must get its ETag)")
check(fc.STATE["items"][liv]["files"]["LIV_TEST.lrv"]["skip"] is True and fc.STATE["items"][liv]["files"]["LIV_TEST.jpg"]["skip"] is False, "skip flag set per file")
for nm, body in (("LIV_TEST.jpg", b"j" * 1000), ("LIV_TEST.lrv", b"l" * 500)):
    iid = fc.STATE["items"][liv]["files"][nm]["item_id"]
    st, hd, js = call("PUT", "http://127.0.0.1:%d/oss/%s/%s/0" % (port, d["mediaId"], iid), body, {})
    check(st == 200 and hd.get("ETag"), "PUT %s -> 200 + ETag" % nm)
time.sleep(0.5)
lf = fc.STATE["items"][liv]["files"]
check(lf["LIV_TEST.lrv"]["assembled"] == "discarded" and lf["LIV_TEST.lrv"].get("discarded") is True, "lrv marked discarded")
check(bool(lf["LIV_TEST.jpg"]["assembled"]) and os.path.exists(lf["LIV_TEST.jpg"]["assembled"]), "jpg assembled on disk")
check(lf["LIV_TEST.jpg"]["assembled"] == os.path.join(tmp, "files", "Live", "LIV_TEST.jpg") and os.listdir(os.path.join(tmp, "files", "Live")) == ["LIV_TEST.jpg"], "live photo folder holds only the jpg (lrv not kept)")
check(os.path.exists(os.path.join(tmp, "meta", "LIV_TEST.jpg.meta.json")) and not os.path.exists(lf["LIV_TEST.jpg"]["assembled"] + ".meta.json"), "sidecar in meta/, none next to the media")
check(fc.is_complete(fc.STATE["items"][liv]), "media complete with discarded lrv")
fc.CFG["uploaded_list_mode"] = "finished"
st, hd, js = api("GET", "media/uploaded/list?pageNumber=1&pageSize=1000")
check(liv in [r["localMediaId"] for r in js["data"]["list"]], "uploaded/list (finished) includes the live photo")
st, hd, js = call("GET", "http://127.0.0.1:%d/__status" % port)
check(js[liv]["files"]["LIV_TEST.lrv"]["assembled"] == "discarded" and js[liv]["files"]["LIV_TEST.lrv"]["skip"] is True, "__status shows discarded + skip")
st, hd, js = api("POST", "upload/derivatives", {"localMediaId": liv, "mediaName": "LIV_TEST.jpg", "mediaType": "live_photo",
     "items": [{"name": "LIV_TEST.jpg", "suffix": "jpg", "size": 1000}, {"name": "LIV_TEST.lrv", "suffix": "lrv", "size": 500}]})
check(js["data"]["uncompletedItems"] == [] and js["data"]["completeParts"] == 2, "derivatives again -> nothing uncompleted")

print("7. __apply_skip removes lrv stored before the policy")
fc.CFG["skip_ext"] = []
old = "VID_OLD_SNXXXXXXXXXXXXXXX_0123456789ABCDEF"
st, hd, js = api("POST", "upload/derivatives", {"localMediaId": old, "mediaName": "VID_OLD.mp4", "mediaType": "flat_video",
     "items": [{"name": "VID_OLD.mp4", "suffix": "mp4", "size": 300}, {"name": "VID_OLD.lrv", "suffix": "lrv", "size": 200}]})
for nm, body in (("VID_OLD.mp4", b"v" * 300), ("VID_OLD.lrv", b"l" * 200)):
    iid = fc.STATE["items"][old]["files"][nm]["item_id"]
    call("PUT", "http://127.0.0.1:%d/oss/%s/%s/0" % (port, d["mediaId"] if False else fc.STATE["items"][old]["server_media_id"], iid), body, {})
time.sleep(0.5)
old_dir = os.path.dirname(fc.STATE["items"][old]["files"]["VID_OLD.mp4"]["assembled"])
lrv_path = fc.STATE["items"][old]["files"]["VID_OLD.lrv"]["assembled"]
check(os.path.exists(lrv_path) and old_dir == os.path.join(tmp, "files", "Video"), "lrv stored while skip_ext empty")
fc.CFG["skip_ext"] = [".lrv"]
st, hd, js = call("GET", "http://127.0.0.1:%d/__apply_skip" % port)
check(st == 200 and js["removed"] == 1 and js["freed_bytes"] >= 200, "__apply_skip removed 1 (%s)" % json.dumps(js))
check(not os.path.exists(lrv_path) and not os.path.exists(os.path.join(tmp, "meta", "VID_OLD.lrv.meta.json")) and os.path.exists(fc.STATE["items"][old]["files"]["VID_OLD.mp4"]["assembled"]), "lrv + its sidecar removed, mp4 kept")
check(fc.STATE["items"][old]["files"]["VID_OLD.lrv"]["assembled"] == "discarded" and fc.is_complete(fc.STATE["items"][old]), "state consistent after cleanup")
st, hd, js = call("GET", "http://127.0.0.1:%d/__apply_skip" % port)
check(js["removed"] == 0, "__apply_skip idempotent")
print("8. migrate_layout: old per-media dirs -> Photo/Video/Live + meta/")
import importlib.util as _il
_spec8 = _il.spec_from_file_location("ml", os.path.join(os.path.dirname(os.path.abspath(src)), "migrate_layout.py"))
ml = _il.module_from_spec(_spec8); _spec8.loader.exec_module(ml)
quiet = lambda *a, **k: None
def _old_item(key, media, fname, shoot=None):
    d = os.path.join(tmp, "files", os.path.splitext(media)[0]); os.makedirs(d)
    with open(os.path.join(d, fname), "wb") as fh: fh.write(b"o" * 300)
    with open(os.path.join(d, fname + ".meta.json"), "w") as fh: fh.write("{}")
    fc.STATE["items"][key] = {"server_media_id": "sm-" + key[:8], "media_name": media, "media_type": "photo", "shoot_time": shoot,
                              "files": {fname: {"item_id": "it-" + key[:8], "mode": "simple", "parts": {}, "assembled": os.path.join(d, fname)}}}
    return d
om, om2 = "IMG_OLD_SNXXXXXXXXXXXXXXX_0000000000000001", "IMG_OLD_SNXXXXXXXXXXXXXXX_0000000000000002"
d1, d2 = _old_item(om, "IMG_OLD.jpg", "IMG_OLD.jpg", 1690000000000), _old_item(om2, "IMG_OLD_2.jpg", "IMG_OLD.jpg")
os.makedirs(os.path.join(tmp, "parts", "sm-orphan", "it-x")); open(os.path.join(tmp, "parts", "sm-orphan", "it-x", "000000.bin"), "wb").write(b"p")
os.makedirs(os.path.join(tmp, "files", "EMPTY_LEFTOVER"))
held = os.path.join(tmp, "meta_held"); os.rename(os.path.join(tmp, "meta"), held)   # meta/ must be created by the migration itself
s8 = ml.run(fc, apply=False, say=quiet); check(s8["moved"] == 0 and os.path.exists(d1), "dry run changes nothing")
s8 = ml.run(fc, apply=True, say=quiet)
for _n in os.listdir(held): os.rename(os.path.join(held, _n), os.path.join(tmp, "meta", _n))
os.rmdir(held)
check(s8["moved"] == 2 and s8["sidecars"] >= 1 and not s8["errors"], "2 files + sidecars moved (%s)" % json.dumps({k: v for k, v in s8.items() if k != "missing"}))
a1, a2 = fc.STATE["items"][om]["files"]["IMG_OLD.jpg"]["assembled"], fc.STATE["items"][om2]["files"]["IMG_OLD.jpg"]["assembled"]
check(a1 == os.path.join(tmp, "files", "Photo", "IMG_OLD.jpg") and a2 == os.path.join(tmp, "files", "Photo", "IMG_OLD_1.jpg") and os.path.exists(a2), "Photo/IMG_OLD.jpg, name clash -> IMG_OLD_1.jpg")
check(os.path.exists(os.path.join(tmp, "meta", "IMG_OLD.jpg.meta.json")) and not os.path.exists(d1) and not os.path.exists(d2), "sidecar moved to meta/, old per-media dirs gone")
check(os.path.getmtime(a1) == 1690000000 and s8["utimes"] == 1, "mtime = shootTime after migration")
check(not os.path.exists(os.path.join(tmp, "parts", "sm-orphan")) and not os.path.exists(os.path.join(tmp, "files", "EMPTY_LEFTOVER")) and s8["pruned_dirs"] >= 3, "orphan part file + empty dirs removed")
check(fc.load_state()["items"][om]["files"]["IMG_OLD.jpg"]["assembled"] == a1 and s8["missing"] == [], "state.json rewritten, every assembled path exists")
s8 = ml.run(fc, apply=True, say=quiet); check(s8["moved"] == 0 and s8["utimes"] == 0, "migration idempotent")
# a sidecar left in the old per-media folder after an interrupted run (meta/ missing) is picked up on the next run
os.makedirs(os.path.join(tmp, "files", "IMG_OLD")); open(os.path.join(tmp, "files", "IMG_OLD", "IMG_OLD.jpg.meta.json"), "w").write("{}")
os.remove(os.path.join(tmp, "meta", "IMG_OLD.jpg.meta.json"))
s8 = ml.run(fc, apply=True, say=quiet)
check(s8["moved"] == 0 and s8["sidecars"] == 1 and os.path.exists(os.path.join(tmp, "meta", "IMG_OLD.jpg.meta.json")) and not os.path.exists(os.path.join(tmp, "files", "IMG_OLD")), "leftover sidecar in old folder -> meta/, folder pruned")
print("9. layout helpers")
check(fc.media_kind("LIV_x.jpg") == "Live" and fc.media_kind("VID_x.mp4") == "Video" and fc.media_kind("IMG_x.jpg") == "Photo" and fc.media_kind("xyz.mp4") == "Video" and fc.media_kind("xyz.bin") == "Other", "media_kind by prefix, fallback by extension")
check(fc.shoot_time_epoch(1789931493000) == 1789931493 and fc.shoot_time_epoch(1789931493) == 1789931493 and fc.shoot_time_epoch("x") is None and fc.shoot_time_epoch(1e30) is None, "shoot_time_epoch ms/s/garbage")
# camera shootTime = wall clock encoded as UTC (8 h ahead in CST): the name clock wins and is read as local time
import time as _time
_lt = _time.localtime(fc.shoot_time_epoch(1789931493000, "LIV_20261130_161149_446.mp4"))
check(_lt.tm_mon == 11 and _lt.tm_mday == 30 and (_lt.tm_hour, _lt.tm_min, _lt.tm_sec) == (16, 11, 49), "name clock -> local time (%s)" % _time.strftime("%F %T", _lt))
check(fc.shoot_time_epoch(1700000000000, "VID_TEST.mp4") == 1700000000 and fc.shoot_time_epoch(None, "IMG_x_20261399_000000_1.jpg") is None, "no/invalid name clock -> shootTime / None")
srv.shutdown()
print("RESULT:", "PASS" if not fails else "FAIL (%d)" % len(fails))
sys.exit(1 if fails else 0)
