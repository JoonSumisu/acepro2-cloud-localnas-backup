#!/usr/bin/env python3
"""One-off migration of the fake cloud data dir to the flat layout (run with ap2cloud stopped).

   old: files/<mediaName>/<name>            + files/<mediaName>/<name>.meta.json
   new: files/<Photo|Video|Live>/<name>     + meta/<name>.meta.json

Also removes leftover empty folders under files/ and parts/ and part files no longer
referenced by state.json. Dry-run by default; --apply performs the moves and rewrites
state.json (a timestamped copy is kept next to it).

   python3 migrate_layout.py --config ../config.json            # show the plan
   python3 migrate_layout.py --config ../config.json --apply    # do it
"""
import argparse, importlib.util, json, os, shutil, sys, time


def load_fc(path):
    spec = importlib.util.spec_from_file_location("fc", path)
    fc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fc)
    return fc


def _free(d, base, ext, taken):
    """Path in d not existing on disk and not in the planned set (same rule as target_path)."""
    p, n = os.path.join(d, base + ext), 1
    while p in taken or os.path.exists(p):
        p = os.path.join(d, "%s_%d%s" % (base, n, ext))
        n += 1
    taken.add(p)
    return p


def run(fc, apply=False, set_mtime=True, say=print):
    """Returns a summary dict. fc.CFG/fc.STATE are used in place."""
    data_dir = fc.CFG["data_dir"]
    files_root = os.path.join(data_dir, "files")
    parts_root = os.path.join(data_dir, "parts")
    taken, plan, missing, placed = set(), [], [], 0
    for lmid, it in sorted(fc.STATE["items"].items()):
        for name, f in sorted((it.get("files") or {}).items()):
            old = f.get("assembled")
            if not old or old == "discarded":
                continue
            if not os.path.exists(old):
                missing.append(old)
                continue
            kind = fc.media_kind(it.get("media_name") or name)
            new_dir = os.path.join(files_root, kind)
            base, ext = os.path.splitext(os.path.basename(old))
            fname = os.path.basename(old)
            meta_new = os.path.join(data_dir, "meta", fname + ".meta.json")
            # sidecar candidates: next to the file (current layout) or in the old per-media folder
            legacy_dir = os.path.join(files_root, os.path.splitext(it.get("media_name") or name)[0])
            meta_old = next((c for c in (old + ".meta.json", os.path.join(legacy_dir, fname + ".meta.json")) if os.path.exists(c)), None)
            if os.path.dirname(old) == new_dir:
                placed += 1
                new = old
            else:
                new = _free(new_dir, base, ext, taken)
                plan.append({"old": old, "new": new, "lmid": lmid, "name": name})
            if meta_old and not os.path.exists(meta_new):
                # sidecar move is attached to the file move, or done on its own when the file is already placed
                if os.path.dirname(old) == new_dir:
                    plan.append({"old": meta_old, "new": meta_new, "lmid": lmid, "name": name, "meta_only": True})
                else:
                    plan[-1]["meta_old"], plan[-1]["meta_new"] = meta_old, meta_new
            ts = fc.shoot_time_epoch(it.get("shoot_time"), fname)
            if ts and abs(os.path.getmtime(old) - ts) > 1:
                plan.append({"lmid": lmid, "name": name, "utime": ts})
    moves = [p for p in plan if p.get("old")]
    utimes = [p for p in plan if p.get("utime")]
    for p in moves[:200]:
        say("  %s %s -> %s%s" % ("meta " if p.get("meta_only") else "move ", p["old"], p["new"],
                                   "  (+meta)" if p.get("meta_old") else ""))
    if len(moves) > 200:
        say("  ... %d more" % (len(moves) - 200))
    say("plan: %d file moves, %d already placed, %d sidecar moves, %d mtime updates, %d missing" % (
        len([p for p in moves if not p.get("meta_only")]), placed, len([p for p in moves if p.get("meta_old") or p.get("meta_only")]),
        len(utimes), len(missing)))
    summary = {"moved": 0, "sidecars": 0, "utimes": 0, "missing": missing, "pruned_dirs": 0, "orphan_parts": 0, "errors": []}
    if not apply:
        say("dry run: nothing changed (use --apply)")
        return summary
    sp = fc.state_path()
    bak = sp + ".bak-" + time.strftime("%Y%m%d-%H%M%S")
    shutil.copy2(sp, bak)
    say("state backup: %s" % bak)
    os.makedirs(os.path.join(data_dir, "meta"), exist_ok=True)
    for p in moves:
        try:
            os.makedirs(os.path.dirname(p["new"]), exist_ok=True)
            os.rename(p["old"], p["new"])
        except OSError as ex:
            summary["errors"].append("%s: %s" % (p["old"], ex))
            continue
        if p.get("meta_only"):
            summary["sidecars"] += 1
            continue
        summary["moved"] += 1
        fc.STATE["items"][p["lmid"]]["files"][p["name"]]["assembled"] = p["new"]
        if p.get("meta_old") and os.path.exists(p["meta_old"]):
            try:
                os.rename(p["meta_old"], p["meta_new"])
                summary["sidecars"] += 1
            except OSError as ex:
                summary["errors"].append("%s: %s" % (p["meta_old"], ex))
    for p in utimes:
        if not set_mtime:
            break
        f = fc.STATE["items"][p["lmid"]]["files"][p["name"]]
        try:
            os.utime(f["assembled"], (p["utime"], p["utime"]))
            summary["utimes"] += 1
        except OSError as ex:
            summary["errors"].append("utime %s: %s" % (f["assembled"], ex))
    fc.save_state()
    # leftovers: part files no longer referenced, empty dirs under parts/ and files/
    referenced = {v["file"] for it in fc.STATE["items"].values() for f in (it.get("files") or {}).values()
                  for v in (f.get("parts") or {}).values() if v.get("file")}
    for d, _, files in os.walk(parts_root):
        for n in files:
            fp = os.path.join(d, n)
            if fp not in referenced:
                try:
                    os.remove(fp)
                    summary["orphan_parts"] += 1
                except OSError as ex:
                    summary["errors"].append("rm %s: %s" % (fp, ex))
    summary["pruned_dirs"] = fc.prune_empty_dirs(parts_root) + fc.prune_empty_dirs(files_root)
    bad = [f["assembled"] for it in fc.STATE["items"].values() for f in (it.get("files") or {}).values()
           if f.get("assembled") and f["assembled"] != "discarded" and not os.path.exists(f["assembled"])]
    summary["missing"] = bad
    say("done: moved %d, sidecars %d, mtime %d, orphan part files %d, empty dirs removed %d, errors %d, missing %d" % (
        summary["moved"], summary["sidecars"], summary["utimes"], summary["orphan_parts"], summary["pruned_dirs"],
        len(summary["errors"]), len(bad)))
    for e in summary["errors"][:20]:
        say("  ERROR " + e)
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--apply", action="store_true", help="perform the migration (default: dry run)")
    ap.add_argument("--no-mtime", action="store_true", help="do not set file mtime = shooting time")
    a = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    fc = load_fc(os.path.join(here, "fake_cloud.py"))
    with open(a.config, "r", encoding="utf-8") as f:
        fc.CFG.update(json.load(f))
    fc.CFG["config_path"] = a.config
    base = os.path.dirname(fc.CFG["config_path"])
    fc.CFG.setdefault("data_dir", os.path.dirname(base))
    fc.STATE = fc.load_state()
    if a.apply:
        try:
            import subprocess
            if subprocess.run(["systemctl", "is-active", "--quiet", "ap2cloud"]).returncode == 0:
                sys.exit("ap2cloud is running: systemctl stop ap2cloud first (state.json would race)")
        except OSError:
            pass
    run(fc, apply=a.apply, set_mtime=not a.no_mtime)


if __name__ == "__main__":
    main()
