#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rclone WebUI - REST API + Static files
- 统一远程根目录：remote:remote_root/<basename>
- 校验不允许：选择目录B + 其子项A；以及多项 basename 冲突
- 顺序执行 rclone copy/sync，逐项独立日志
- 提供 systemd 常驻运行
"""
import os
import sqlite3
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Tuple

from flask import Flask, request, jsonify, send_from_directory, abort

# 路径（可按需改到 /var/lib 与 /var/log）
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "backup.db")
LOG_DIR = os.path.join(DATA_DIR, "logs")
STATIC_DIR = os.path.join(BASE_DIR, "static")

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

APP = Flask(__name__, static_folder=STATIC_DIR, static_url_path="")

# ===== 新增：工具函数 =====
def has_active_run() -> bool:
    """是否已有 pending/running 的批次，避免重叠自动执行"""
    with get_db() as conn:
        cur = conn.execute("SELECT COUNT(1) AS c FROM runs WHERE status IN ('pending','running')")
        return cur.fetchone()["c"] > 0

def list_enabled_items():
    with get_db() as conn:
        cur = conn.execute("SELECT * FROM items WHERE enabled=1 ORDER BY id ASC")
        return [dict(r) for r in cur.fetchall()]

# -----------------------------
# DB
# -----------------------------
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            src_path TEXT NOT NULL,
            additional_path TEXT NOT NULL,
            mode TEXT NOT NULL CHECK(mode IN ('copy','sync')),
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT,
            ended_at TEXT,
            status TEXT,  -- pending/running/success/error
            note TEXT
        );
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS run_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            item_id INTEGER NOT NULL,
            src_path TEXT NOT NULL,
            additional_path TEXT NOT NULL,
            mode TEXT NOT NULL,
            status TEXT, -- pending/running/success/error
            log_path TEXT,
            FOREIGN KEY(run_id) REFERENCES runs(id),
            FOREIGN KEY(item_id) REFERENCES items(id)
        );
        """)

def get_setting(key: str, default=""):
    with get_db() as conn:
        cur = conn.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = cur.fetchone()
        return row["value"] if row else default

def set_setting(key: str, value: str):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

# -----------------------------
# 路径与校验
# -----------------------------
def path_exists(path: str) -> bool:
    try:
        return Path(path).expanduser().resolve().exists()
    except Exception:
        return False

def path_type(path: str) -> str:
    p = Path(path).expanduser().resolve()
    if p.is_dir():
        return "dir"
    if p.is_file():
        return "file"
    return "none"

def normalize_abs(path: str) -> Path:
    return Path(path).expanduser().resolve()

def is_parent(parent: Path, child: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False

def validate_selection(items: List[Dict]) -> Tuple[bool, List[str]]:
    """
    items: [{'id':..,'src_path':..,'mode':'copy'|'sync'}]
    规则：
    1) 不允许选择“目录B + 其子项A”
    2) 不允许 basename 冲突
    """
    errors = []
    norm = []
    for it in items:
        sp = it["src_path"]
        if not path_exists(sp):
            errors.append(f"路径不存在：{sp}")
            continue
        p = normalize_abs(sp)
        t = path_type(sp)
        if t == "none":
            errors.append(f"非法路径：{sp}")
            continue
        norm.append({"id": it["id"], "path": p, "type": t, "mode": it["mode"], "basename": p.name})

    if errors:
        return False, errors

    # 目录 + 子项
    dirs = [n for n in norm if n["type"] == "dir"]
    for d in dirs:
        for n in norm:
            if d["id"] == n["id"]:
                continue
            if is_parent(d["path"], n["path"]):
                errors.append(f"不合法：已选择目录 [{d['path']}]，又选择了其子项 [{n['path']}]")

    # basename 冲突
    name_map = {}
    for n in norm:
        name_map.setdefault(n["basename"], []).append(str(n["path"]))
    for bn, paths in name_map.items():
        if len(paths) > 1:
            errors.append(f"远程根目录将发生同名冲突（{bn}）：{', '.join(paths)}")

    return (len(errors) == 0), errors

# -----------------------------
# rclone 执行
# -----------------------------
def build_rclone_cmd(mode: str, src_path: Path, remote: str, remote_root: str, rclone_user: str, additional_path: str) -> list:
    if rclone_user == 'root':
        config_path = "/root/.config/rclone/rclone.conf"
    else:
        config_path = f"/home/{rclone_user}/.config/rclone/rclone.conf"
    if additional_path.strip():
        if not additional_path.endswith('/'):
            additional_path += '/'
        if additional_path.startswith('/'):
            additional_path = additional_path[1:]
    dest = f"{remote}:{remote_root}/{additional_path}"
    if src_path.is_dir():
        dest += src_path.name + "/"
    return ["rclone", '--config', config_path, '--local-no-check-updated', mode, "-P", str(src_path), dest]

def run_worker(run_id: int):
    remote = get_setting("remote", "gdrive")
    remote_root = get_setting("remote_root", "backups")
    rlcone_user = get_setting("rclone_user", "root")

    with get_db() as conn:
        cur = conn.execute("SELECT * FROM run_items WHERE run_id=? ORDER BY id ASC", (run_id,))
        run_items = [dict(r) for r in cur.fetchall()]
        conn.execute("UPDATE runs SET started_at=?, status=? WHERE id=?",
                     (datetime.utcnow().isoformat(timespec="seconds"), "running", run_id))

    overall_ok = True

    for ri in run_items:
        src_path = Path(ri["src_path"])
        additional_path = ri["additional_path"]
        mode = ri["mode"]
        log_path = ri["log_path"]

        with get_db() as conn:
            conn.execute("UPDATE run_items SET status=? WHERE id=?", ("running", ri["id"]))

        cmd = build_rclone_cmd(mode, src_path, remote, remote_root, rlcone_user, additional_path)
        with open(log_path, "a", encoding="utf-8") as lf:
            lf.write(f"\n==== 开始执行 [{mode}] {src_path} → {remote}:{remote_root}/{src_path.name} ====\n")
            lf.write(f"$ {' '.join(cmd)}\n")
            lf.flush()
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            except FileNotFoundError:
                lf.write("错误：未找到 rclone，可执行文件不在 PATH。\n")
                with get_db() as conn:
                    conn.execute("UPDATE run_items SET status=? WHERE id=?", ("error", ri["id"]))
                overall_ok = False
                break

            for line in proc.stdout:
                lf.write(line)
                lf.flush()

            code = proc.wait()
            if code == 0:
                lf.write("---- 完成 ----\n")
                with get_db() as conn:
                    conn.execute("UPDATE run_items SET status=? WHERE id=?", ("success", ri["id"]))
            else:
                lf.write(f"**** 失败，退出码：{code} ****\n")
                with get_db() as conn:
                    conn.execute("UPDATE run_items SET status=? WHERE id=?", ("error", ri["id"]))
                overall_ok = False
                # 如需失败即停止，可 break

    with get_db() as conn:
        conn.execute("UPDATE runs SET ended_at=?, status=? WHERE id=?",
                     (datetime.utcnow().isoformat(timespec="seconds"), "success" if overall_ok else "error", run_id))

# -----------------------------
# 静态页面
# -----------------------------
@APP.get("/")
def serve_index():
    return send_from_directory(STATIC_DIR, "index.html")

@APP.get("/run.html")
def serve_run():
    return send_from_directory(STATIC_DIR, "run.html")

# -----------------------------
# API - Settings
# -----------------------------
@APP.get("/api/settings")
def api_get_settings():
    return jsonify({
        "remote": get_setting("remote", "gdrive"),
        "remote_root": get_setting("remote_root", "backups"),
        "rclone_user": get_setting("rclone_user", "root"),
    })

@APP.post("/api/settings")
def api_set_settings():
    data = request.get_json(force=True, silent=True) or {}
    remote = (data.get("remote") or "").strip() or "gdrive"
    remote_root = (data.get("remote_root") or "").strip() or "backups"
    rclone_user = (data.get("rclone_user") or "").strip() or "root"
    set_setting("remote", remote)
    set_setting("remote_root", remote_root)
    set_setting("rclone_user", rclone_user)
    return jsonify({"ok": True})

# -----------------------------
# API - Items
# -----------------------------
@APP.get("/api/items")
def api_list_items():
    with get_db() as conn:
        cur = conn.execute("SELECT * FROM items ORDER BY id DESC")
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["ptype"] = path_type(r["src_path"])
    return jsonify(rows)

@APP.post("/api/items")
def api_add_item():
    data = request.get_json(force=True, silent=True) or {}
    name = (data.get("name") or "").strip()
    src_path = (data.get("src_path") or "").strip()
    additional_path = (data.get("additional_path") or "").strip()
    mode = data.get("mode") or "copy"
    if mode not in ("copy", "sync"):
        mode = "copy"
    if not src_path:
        return jsonify({"ok": False, "error": "必须提供本地路径"}), 400
    try:
        p = normalize_abs(src_path)
    except Exception:
        return jsonify({"ok": False, "error": "路径非法/无法解析"}), 400
    if not p.exists():
        return jsonify({"ok": False, "error": "路径不存在"}), 400
    with get_db() as conn:
        conn.execute("INSERT INTO items(name, src_path, additional_path, mode) VALUES(?,?,?,?)", (name, str(p), additional_path, mode))
    return jsonify({"ok": True})

@APP.patch("/api/items/<int:item_id>")
def api_patch_item(item_id: int):
    data = request.get_json(force=True, silent=True) or {}
    fields = []
    args = []
    if "enabled" in data:
        en = 1 if bool(data["enabled"]) else 0
        fields.append("enabled=?"); args.append(en)
    if "name" in data:
        fields.append("name=?"); args.append((data.get("name") or "").strip())
    if fields:
        args.append(item_id)
        with get_db() as conn:
            conn.execute(f"UPDATE items SET {', '.join(fields)} WHERE id=?", args)
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "no fields"}), 400

@APP.delete("/api/items/<int:item_id>")
def api_delete_item(item_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM items WHERE id=?", (item_id,))
    return jsonify({"ok": True})

# -----------------------------
# API - Runs
# -----------------------------
@APP.post("/api/run")
def api_start_run():
    data = request.get_json(force=True, silent=True) or {}
    ids = data.get("ids") or []
    if not ids:
        return jsonify({"ok": False, "error": "请至少选择一个项目"}), 400

    with get_db() as conn:
        cur = conn.execute(
            f"SELECT * FROM items WHERE id IN ({','.join(['?']*len(ids))})",
            ids
        )
        sel_items = [dict(r) for r in cur.fetchall()]

    if not sel_items:
        return jsonify({"ok": False, "error": "未找到所选项目"}), 400

    prepared = [{"id": it["id"], "src_path": it["src_path"], "additional_path": it["additional_path"], "mode": it["mode"]} for it in sel_items]
    ok, errs = validate_selection(prepared)
    if not ok:
        return jsonify({"ok": False, "errors": errs}), 400

    with get_db() as conn:
        cur = conn.execute("INSERT INTO runs(started_at,status) VALUES(?,?)", (None, "pending"))
        run_id = cur.lastrowid
        for it in sel_items:
            log_path = os.path.join(LOG_DIR, f"run_{run_id}_item_{it['id']}.log")
            conn.execute("""INSERT INTO run_items(run_id,item_id,src_path,additional_path,mode,status,log_path)
                            VALUES(?,?,?,?,?,?,?)""",
                         (run_id, it["id"], it["src_path"], it["additional_path"], it["mode"], "pending", log_path))

    th = threading.Thread(target=run_worker, args=(run_id,), daemon=True)
    th.start()

    return jsonify({"ok": True, "run_id": run_id})

@APP.get("/api/runs")
def api_recent_runs():
    with get_db() as conn:
        cur = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 20")
        runs = [dict(x) for x in cur.fetchall()]
    return jsonify(runs)

@APP.get("/api/run/<int:run_id>")
def api_run_detail(run_id: int):
    with get_db() as conn:
        cur = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,))
        run = cur.fetchone()
        if not run:
            return abort(404)
        cur2 = conn.execute("SELECT * FROM run_items WHERE run_id=? ORDER BY id ASC", (run_id,))
        run_items = [dict(r) for r in cur2.fetchall()]
    return jsonify({"run": dict(run), "items": run_items})

@APP.get("/api/run/<int:run_id>/status")
def api_run_status(run_id: int):
    with get_db() as conn:
        cur = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,))
        run = cur.fetchone()
        if not run:
            return abort(404)
        cur2 = conn.execute("SELECT id,status FROM run_items WHERE run_id=? ORDER BY id ASC", (run_id,))
        items = [dict(r) for r in cur2.fetchall()]
    return jsonify({
        "id": run_id,
        "status": run["status"],
        "started_at": run["started_at"],
        "ended_at": run["ended_at"],
        "items": items
    })

@APP.get("/api/logs/<int:run_item_id>")
def api_view_log(run_item_id: int):
    with get_db() as conn:
        cur = conn.execute("SELECT log_path FROM run_items WHERE id=?", (run_item_id,))
        ri = cur.fetchone()
        if not ri:
            return abort(404)
        log_path = ri["log_path"]
    if not os.path.exists(log_path):
        return "暂无日志", 200, {"Content-Type": "text/plain; charset=utf-8"}
    with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()
    return content, 200, {"Content-Type": "text/plain; charset=utf-8"}

@APP.get("/api/run/<int:run_id>/log_mix")
def api_run_log_mix(run_id: int):
    with get_db() as conn:
        cur = conn.execute("SELECT log_path FROM run_items WHERE run_id=? ORDER BY id ASC", (run_id,))
        paths = [r["log_path"] for r in cur.fetchall()]
    text = ""
    for p in paths:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    text += f.read()
            except Exception:
                pass
    frm = int(request.args.get("from", "0") or "0")
    if frm < 0 or frm > len(text):
        frm = 0
    return text[frm:], 200, {"Content-Type": "text/plain; charset=utf-8"}

# ===== 新增：API - 触发所有启用项目的自动执行 =====
@APP.post("/api/run/all_enabled")
def api_run_all_enabled():
    if has_active_run():
        # 避免多次并发
        return jsonify({"ok": False, "error": "已有任务在运行，跳过本次自动执行"}), 409

    sel_items = list_enabled_items()
    if not sel_items:
        return jsonify({"ok": False, "error": "没有启用的项目"}), 400

    prepared = [{"id": it["id"], "src_path": it["src_path"], "additional_path": it["additional_path"], "mode": it["mode"]} for it in sel_items]
    ok, errs = validate_selection(prepared)
    if not ok:
        # 校验失败，返回详细原因，便于在 journal 里看到
        return jsonify({"ok": False, "errors": errs}), 400

    # 建立 run，note 标记为 auto
    with get_db() as conn:
        cur = conn.execute("INSERT INTO runs(started_at,status,note) VALUES(?,?,?)", (None, "pending", "auto"))
        run_id = cur.lastrowid
        for it in sel_items:
            log_path = os.path.join(LOG_DIR, f"run_{run_id}_item_{it['id']}.log")
            conn.execute("""INSERT INTO run_items(run_id,item_id,src_path,additional_path,mode,status,log_path)
                            VALUES(?,?,?,?,?,?,?)""",
                         (run_id, it["id"], it["src_path"], it["additional_path"], it["mode"], "pending", log_path))

    th = threading.Thread(target=run_worker, args=(run_id,), daemon=True)
    th.start()

    return jsonify({"ok": True, "run_id": run_id})

# ===== 新增：API - 只读查看是否有在跑的批次（可选） =====
@APP.get("/api/run/active")
def api_run_active():
    return jsonify({"active": has_active_run()})

# === 日志：统一写入项目根 server.log，支持轮转 ===
import logging
from logging.handlers import RotatingFileHandler

BASE_DIR = os.path.abspath(os.path.dirname(__file__))  # 你已有
LOG_FILE_COMBINED = os.path.join(BASE_DIR, "server.log")  # 新增：应用统一日志（项目根）

def setup_logging():
    os.makedirs(BASE_DIR, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handler = RotatingFileHandler(LOG_FILE_COMBINED, maxBytes=10*1024*1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # 避免重复加 handler
    if not any(isinstance(h, RotatingFileHandler) and getattr(h, 'baseFilename', None) == LOG_FILE_COMBINED for h in root.handlers):
        root.addHandler(handler)

    # Flask / Gunicorn 相关 logger 接到同一文件
    for name in ("gunicorn.error", "gunicorn.access", "werkzeug"):
        lg = logging.getLogger(name)
        lg.setLevel(logging.INFO)
        if not any(getattr(h, 'baseFilename', None) == LOG_FILE_COMBINED for h in lg.handlers):
            lg.addHandler(handler)

setup_logging()
APP.logger.info("Rclone WebUI starting, data at %s", DATA_DIR)
init_db()
# -----------------------------
# 启动
# -----------------------------

if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    APP.run(host=host, port=port, debug=False)
