# -*- coding: utf-8 -*-
"""AI 模拟答辩的详细问答日志（管理员可查）。

答辩会话本身在内存里，重启即丢；这里把每一场、每一题、参考答案、
逐题诊断和最终报告追加到 data/defense/defense_log.jsonl，
供管理员在「问答 / 答辩记录」里查看。

事件类型：
  session    开场：用户、模式、难度、PPT/关键词、知识库
  answer     一题：问题、学员回答
  explain    参考答案/依据
  diagnosis  逐题诊断
  report     整场评分报告
  analysis   逐题解析/总体评价
"""
import json
import os
import threading
import time
from pathlib import Path

_LOCK = threading.RLock()
APP = Path(__file__).parent


def _data_dir():
    try:
        import llm
        d = Path(llm.load_config().get("data_dir", "app/data"))
    except Exception:
        d = APP / "data"
    if not d.is_absolute():
        alt = APP.parent / d
        d = alt if alt.exists() else APP / d
    return d


def _path():
    d = _data_dir() / "defense"
    d.mkdir(parents=True, exist_ok=True)
    return d / "defense_log.jsonl"


def _append(rec):
    try:
        rec = dict(rec or {})
        rec.setdefault("t", "event")
        rec.setdefault("ts", int(time.time()))
        p = _path()
        with _LOCK:
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return True
    except Exception as e:
        print(f"[defense_log] 记录失败: {e}", file=__import__("sys").stderr)
        return False


def log_session(sess, user=None):
    ppt = (sess or {}).get("ppt") or {}
    u = user or (sess or {}).get("user") or {}
    return _append({
        "t": "session",
        "sid": (sess or {}).get("id", ""),
        "uid": u.get("id") or (sess or {}).get("uid", ""),
        "user": u.get("name") or u.get("username") or "",
        "mode": (sess or {}).get("mode", "practice"),
        "difficulty": (sess or {}).get("difficulty", "basic"),
        "total": (sess or {}).get("total"),
        "kb_id": (sess or {}).get("kb_id", ""),
        "kb_name": (sess or {}).get("kb_name", ""),
        "source": (sess or {}).get("source", "ppt"),
        "ppt_name": ppt.get("name") or (sess or {}).get("keywords") or "",
        "keywords": (sess or {}).get("keywords", ""),
        "started": (sess or {}).get("started", ""),
        "ts": int(time.time()),
    })


def log_answer(sess, index, question, answer):
    return _append({
        "t": "answer", "sid": (sess or {}).get("id", ""),
        "index": int(index), "q": (question or "")[:4000],
        "a": (answer or "")[:8000], "ts": int(time.time()),
    })


def log_explain(sess, index, result):
    r = result or {}
    if not isinstance(r, dict):
        return False
    return _append({
        "t": "explain", "sid": (sess or {}).get("id", ""),
        "index": int(index),
        "reference": (r.get("answer") or r.get("text") or "")[:8000],
        "basis": (r.get("basis") or r.get("sources") or "")[:5000],
        "ts": int(time.time()),
    })


def log_diagnosis(sess, index, text):
    return _append({
        "t": "diagnosis", "sid": (sess or {}).get("id", ""),
        "index": int(index), "text": (text or "")[:8000],
        "ts": int(time.time()),
    })


def log_report(sess, report):
    return _append({
        "t": "report", "sid": (sess or {}).get("id", ""),
        "report": report or {}, "ts": int(time.time()),
    })


def log_analysis(sess, analysis):
    return _append({
        "t": "analysis", "sid": (sess or {}).get("id", ""),
        "analysis": analysis or {}, "ts": int(time.time()),
    })


def _iter(days=30):
    p = _path()
    if not p.exists():
        return
    cutoff = int(time.time()) - max(1, int(days)) * 86400
    with p.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            try:
                r = json.loads(line)
            except Exception:
                continue
            if int(r.get("ts") or 0) >= cutoff:
                yield r


def query(days=30, page=1, page_size=15, q="", uid=""):
    """按场聚合答辩记录，分页返回；详情包含逐题 Q/A、参考答案、诊断、报告。"""
    sessions = {}
    for r in _iter(days):
        sid = str(r.get("sid") or "")
        if not sid:
            continue
        s = sessions.setdefault(sid, {"id": sid, "answers": {}, "explain": {},
                                      "diagnosis": {}, "report": None,
                                      "analysis": None, "meta": {}})
        typ = r.get("t")
        if typ == "session":
            s["meta"] = r
            s["ts"] = r.get("ts", 0)
        elif typ == "answer":
            s["answers"][int(r.get("index") or 0)] = r
            s["ts"] = max(s.get("ts", 0), r.get("ts", 0))
        elif typ == "explain":
            s["explain"][int(r.get("index") or 0)] = r
        elif typ == "diagnosis":
            s["diagnosis"][int(r.get("index") or 0)] = r
        elif typ == "report":
            s["report"] = r.get("report")
        elif typ == "analysis":
            s["analysis"] = r.get("analysis")
    qn = (q or "").strip().lower()
    out = []
    for s in sessions.values():
        meta = s.get("meta") or {}
        if uid and meta.get("uid") != uid:
            continue
        qa = []
        for idx in sorted(s["answers"]):
            ans = s["answers"][idx]
            ex = s["explain"].get(idx) or {}
            di = s["diagnosis"].get(idx) or {}
            qa.append({"index": idx + 1, "q": ans.get("q", ""), "a": ans.get("a", ""),
                       "reference": ex.get("reference", ""), "basis": ex.get("basis", ""),
                       "diagnosis": di.get("text", "")})
        # 只展示真正答过题的场次；只点了开始、0 题的场次没有逐题内容，
        # 留在列表里会让人以为“详情没数据”。
        if not qa:
            continue
        if qn:
            hay = " ".join([str(meta.get("ppt_name") or ""), str(meta.get("keywords") or ""),
                            " ".join((x.get("q") or "") + " " + (x.get("a") or "") for x in qa)]).lower()
            if qn not in hay:
                continue
        report = s.get("report") or {}
        analysis = s.get("analysis") or {}
        item = {
            "id": s["id"], "type": "defense",
            "ts": s.get("ts", 0),
            "uid": meta.get("uid", ""), "user": meta.get("user", ""),
            "mode": meta.get("mode", ""), "difficulty": meta.get("difficulty", ""),
            "source": meta.get("source", ""),
            "ppt_name": meta.get("ppt_name", ""), "keywords": meta.get("keywords", ""),
            "kb_id": meta.get("kb_id", ""), "kb_name": meta.get("kb_name", ""),
            "started": meta.get("started", ""),
            "answered": len(qa), "total": meta.get("total") or len(qa),
            "first_question": qa[0]["q"] if qa else "",
            "last_question": qa[-1]["q"] if qa else "",
            "report": report, "analysis": analysis, "qa": qa,
        }
        out.append(item)
    out.sort(key=lambda x: x.get("ts", 0), reverse=True)
    total = len(out)
    page = max(1, int(page or 1))
    page_size = max(1, min(50, int(page_size or 15)))
    start = (page - 1) * page_size
    return {"total": total, "page": page, "page_size": page_size,
            "items": out[start:start + page_size]}
