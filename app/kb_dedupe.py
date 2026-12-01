# -*- coding: utf-8 -*-
"""知识库重复文档检测 / 检索排除。

目的：同一份资料在多个项目目录下被拷贝多次时，检索候选被重复副本占满，
去重后真正有效内容反而变少。这里按“整份文档的正文指纹”分组，
允许知识库归属人/管理员把重复副本标记为“不参与检索”（不删除文件）。

存储：<kb_dir>/retrieval_duplicates.json
  {"ignored_paths": ["相对路径", ...]}
"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

_LOCK = threading.RLock()
_CACHE = {}       # kb_id -> (chunks_mtime, groups)
_FILTER_CACHE = {}  # kb_id -> (mtime, set(paths))


def _kb_dir(kb_id):
    import indexer
    return Path(indexer._kb_dir(kb_id))


def _filter_path(kb_id):
    return _kb_dir(kb_id) / "retrieval_duplicates.json"


def _clean_paths(raw):
    out = []
    seen = set()
    for x in raw if isinstance(raw, list) else []:
        p = str(x or "").strip().replace("\\", "/")
        if not p or p in seen:
            continue
        seen.add(p)
        out.append(p)
        if len(out) >= 5000:
            break
    return out


def load_ignored(kb_id):
    if not kb_id:
        return set()
    try:
        p = _filter_path(kb_id)
        mt = p.stat().st_mtime
    except Exception:
        return set()
    with _LOCK:
        hit = _FILTER_CACHE.get(kb_id)
        if hit and hit[0] == mt:
            return set(hit[1])
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return set()
    out = set(_clean_paths(data.get("ignored_paths") if isinstance(data, dict) else []))
    with _LOCK:
        _FILTER_CACHE[kb_id] = (mt, out)
    return set(out)


def save_ignored(kb_id, paths):
    if not kb_id:
        raise ValueError("kb_id 为空")
    p = _filter_path(kb_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    clean = _clean_paths(paths)
    tmp = p.with_name(f"{p.name}.{os.getpid()}_{threading.get_ident()}_{time.time_ns()}.tmp")
    with _LOCK:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ignored_paths": clean}, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        _FILTER_CACHE.pop(kb_id, None)
    return clean


def _norm_text(s):
    return "".join((s or "").split())


def scan(kb_id):
    """按整份文档正文指纹分组，返回重复组和当前排除状态。"""
    d = _kb_dir(kb_id)
    cp = d / "chunks.jsonl"
    try:
        mt = cp.stat().st_mtime
    except Exception:
        return {"groups": [], "ignored": [], "files": 0, "duplicate_groups": 0}
    with _LOCK:
        hit = _CACHE.get(kb_id)
        if hit and hit[0] == mt:
            groups = hit[1]
            ignored = load_ignored(kb_id)
            break_cache = False
        else:
            break_cache = True
    if not break_cache:
        # attach current ignored flags to cached groups without rescanning
        out = []
        for g in groups:
            gg = dict(g)
            gg["paths"] = [dict(x, ignored=(x["path"] in ignored)) for x in g["paths"]]
            gg["recommended"] = _pick_keep(gg["paths"])
            out.append(gg)
        return {"groups": out, "ignored": sorted(ignored),
                "files": sum(len(g["paths"]) for g in out),
                "duplicate_groups": len(out)}
    meta = {}
    try:
        import indexer
        fd = indexer.list_kb_files(kb_id) or {}
        for f in fd.get("files") or []:
            meta[str(f.get("path") or "").replace("\\", "/")] = f
    except Exception:
        pass
    hashers = {}
    try:
        with cp.open(encoding="utf-8", errors="ignore") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                path = str(rec.get("path") or "").replace("\\", "/")
                text = _norm_text(rec.get("text") or "")
                if not path or not text:
                    continue
                h = hashers.get(path)
                if h is None:
                    h = hashlib.md5()
                    hashers[path] = h
                h.update(text.encode("utf-8"))
                h.update(b"\x1e")
    except Exception:
        return {"groups": [], "ignored": [], "files": 0, "duplicate_groups": 0}
    groups_map = {}
    for path, h in hashers.items():
        groups_map.setdefault(h.hexdigest(), []).append(path)
    ignored = load_ignored(kb_id)
    groups = []
    for digest, paths in groups_map.items():
        if len(paths) < 2:
            continue
        items = []
        for p in paths:
            m = meta.get(p, {})
            items.append({
                "path": p,
                "name": m.get("name") or Path(p).name,
                "size": m.get("size") or 0,
                "mtime": m.get("mtime") or 0,
                "source": m.get("source") or "",
                "root": m.get("root") or "",
                "ignored": p in ignored,
            })
        items.sort(key=lambda x: (-(x["mtime"] or 0), len(x["path"]), x["path"]))
        keep = _pick_keep(items)
        wasted = sum(int(x.get("size") or 0) for x in items if x["path"] != keep)
        groups.append({"digest": digest, "paths": items, "recommended": keep,
                       "count": len(items), "wasted_bytes": wasted})
    groups.sort(key=lambda g: (-g["wasted_bytes"], -g["count"], g["paths"][0]["name"]))
    with _LOCK:
        _CACHE[kb_id] = (mt, groups)
    return {"groups": groups, "ignored": sorted(ignored),
            "files": len(hashers), "duplicate_groups": len(groups)}


def _pick_keep(items):
    if not items:
        return ""
    # 优先未排除的；再优先最新修改；最后路径短
    pool = [x for x in items if not x.get("ignored")] or items
    pool.sort(key=lambda x: (-(x.get("mtime") or 0), len(x["path"]), x["path"]))
    return pool[0]["path"]
