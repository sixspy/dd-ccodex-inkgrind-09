#!/usr/bin/env python3
"""inkgrind-09 并发双请求脚本：两路同时对缺戳批次点出料。

用法：
    python race_ig_f09_stamp_duel.py                # 默认：缺粘度戳批次
    python race_ig_f09_stamp_duel.py --case both    # 两戳皆空
    python race_ig_f09_stamp_duel.py --case fineness  # 缺细度戳
    python race_ig_f09_stamp_duel.py --case complete  # 双戳齐套（对照：只许一路成功）

脚本自带临时 SQLite、启动 uvicorn、造数、双线程屏障同时发请求，
结束后打印两路 HTTP 结果与正式出料账/影子待验单计数。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

# -I 隔离模式下 sys.path 不含脚本目录，显式加入工作区根以导入 backend
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uvicorn

RELEASER = {"username": "releaser01", "password": "releaser01"}
OPERATOR = {"username": "mixer01", "password": "mixer01"}


def _http(method: str, url: str, token: str | None = None, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode() or "{}")
        except json.JSONDecodeError:
            body = {}
        return exc.code, body


def _wait_ready(base: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            _http("GET", f"{base}/api/health")
            return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError("服务未在超时内就绪")


def _seed_releaser(db_path: str) -> None:
    import hashlib

    digest = hashlib.sha256(f"inkgrind-mixer-salt-v1:{RELEASER['password']}".encode()).hexdigest()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO users(username,password_hash,display_name,role,created_at)
            VALUES(?,?,?,?,datetime('now'))
            """,
            (RELEASER["username"], digest, "出料员一号", "releaser"),
        )
        conn.commit()
    finally:
        conn.close()


def _prepare_lot(base: str, token: str, case: str) -> int:
    """先让双戳齐套走通「研磨→比对→锁定」全流程，再把戳抹成目标缺法。

    缺戳批次本就会被细度/色样闸挡在更早栏位；抹戳后批次停在「已锁定配方」，
    对决才能真正打到出料双戳闸，而不是被前置闸口拦下。
    """
    code = f"IG-DUEL-{int(time.time() * 1000) % 1000000}"
    _, body = _http("POST", f"{base}/api/lots", token,
                    {"lot_code": code, "hue_name": "琥珀金", "kettle_no": 1, "trial_batch": False})
    lot_id = body["id"]

    # 造数阶段双戳先齐套
    _http("POST", f"{base}/api/lots/{lot_id}/fineness", token, {"hegman": 7.5})
    _http("POST", f"{base}/api/lots/{lot_id}/advance", token, {})
    _http("POST", f"{base}/api/viscosity/reading", token,
          {"lot_id": lot_id, "reading_cp": 28.0, "instrument_online": True})
    _http("POST", f"{base}/api/lab/swatch", token, {
        "lot_id": lot_id, "target_l": 50, "target_a": 10, "target_b": 20,
        "measured_l": 50, "measured_a": 10, "measured_b": 20,
    })
    locked = _http("POST", f"{base}/api/lab/lock-formula", token, {"lot_id": lot_id})
    assert locked[0] == 200, locked

    # case：viscosity（缺粘度，细度过）/ fineness（缺细度，粘度过）/ both（双缺）/ complete（双过）
    fineness_pass = case not in ("fineness", "both")
    viscosity_pass = case not in ("viscosity", "both")
    conn = sqlite3.connect(os.environ["INKGRIND_DB"])
    try:
        conn.execute(
            "UPDATE ink_lots SET fineness_pass=?, viscosity_pass=? WHERE id=?",
            (1 if fineness_pass else 0, 1 if viscosity_pass else 0, lot_id),
        )
        conn.commit()
    finally:
        conn.close()

    if case == "complete":
        stamped = _http("POST", f"{base}/api/lots/{lot_id}/release-stamp", token)
        assert stamped[0] == 200, stamped
    return lot_id


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=["viscosity", "fineness", "both", "complete"],
                        default="viscosity")
    parser.add_argument("--port", type=int, default=13591)
    args = parser.parse_args()

    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    os.environ["INKGRIND_DB"] = db_path

    from backend.main import app  # noqa: E402

    config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{args.port}"
    _wait_ready(base)
    _seed_releaser(db_path)

    try:
        _, login = _http("POST", f"{base}/api/auth/login", None, RELEASER)
        token = login["token"]
        lot_id = _prepare_lot(base, token, args.case)
        print(f"[setup] case={args.case} lot_id={lot_id} 对缺戳/齐套批次双路同时点出料")

        barrier = threading.Barrier(2)
        outcomes: list[tuple[str, int, dict]] = []
        lock = threading.Lock()

        def fire(name: str) -> None:
            barrier.wait()
            status, body = _http("POST", f"{base}/api/lots/{lot_id}/advance", token, {})
            with lock:
                outcomes.append((name, status, body))

        t1 = threading.Thread(target=fire, args=("路A",))
        t2 = threading.Thread(target=fire, args=("路B",))
        t1.start(); t2.start()
        t1.join(timeout=20); t2.join(timeout=20)

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            formal = conn.execute(
                "SELECT COUNT(*) c FROM formal_release_ledger WHERE lot_id=?", (lot_id,)
            ).fetchone()["c"]
            shadow = conn.execute(
                "SELECT COUNT(*) c FROM shadow_release_tickets WHERE lot_id=?", (lot_id,)
            ).fetchone()["c"]
            column = conn.execute(
                "SELECT board_column c FROM ink_lots WHERE id=?", (lot_id,)
            ).fetchone()["c"]
        except sqlite3.OperationalError as exc:
            print(f"[verify] 账表缺失（红阶段预期）：{exc}")
            formal, shadow, column = -1, -1, "?"
        finally:
            conn.close()

        for name, status, body in sorted(outcomes):
            print(f"[result] {name}: HTTP {status} {body.get('detail', '')}")
        print(f"[verify] 正式出料行={formal} 影子待验单={shadow} 看板栏={column}")

        if args.case == "complete":
            ok = formal == 1 and sorted(s for _, s, _ in outcomes).count(200) == 1
        else:
            ok = formal == 0 and all(s == 422 for _, s, _ in outcomes)
        print("[verdict]", "PASS 双戳并发口径正确" if ok else "FAIL 缺戳批次被放出/重复过账")
        return 0 if ok else 1
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        try:
            os.remove(db_path)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
