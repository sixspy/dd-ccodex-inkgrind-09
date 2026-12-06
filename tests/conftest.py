import os
import tempfile

import pytest


@pytest.fixture()
def client(monkeypatch):
    import backend.sqlite_boot as boot

    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    monkeypatch.setenv("INKGRIND_DB", path)
    boot._shared_db = None
    db = boot.Database(path)
    boot._shared_db = db

    from fastapi.testclient import TestClient
    from backend.main import app

    with TestClient(app) as tc:
        yield tc

    db.close()
    boot._shared_db = None
    try:
        os.remove(path)
    except OSError:
        pass


@pytest.fixture()
def auth_headers(client):
    res = client.post("/api/auth/login", json={"username": "mixer01", "password": "mixer01"})
    assert res.status_code == 200
    token = res.json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def releaser_headers(client):
    """出料员账号（具备出料权限）。

    红阶段产品代码尚无角色体系，夹具直接在测试库建档，
    让失败落在「出料权限」断言上，而不是账号不存在。
    """
    import backend.sqlite_boot as boot
    from backend.sqlite_boot import password_digest

    db = boot.get_database()
    db.conn.execute(
        """
        INSERT OR IGNORE INTO users(username,password_hash,display_name,role,created_at)
        VALUES(?,?,?,?,datetime('now'))
        """,
        ("releaser01", password_digest("releaser01"), "出料员一号", "releaser"),
    )
    db.conn.commit()
    res = client.post("/api/auth/login", json={"username": "releaser01", "password": "releaser01"})
    assert res.status_code == 200, res.text
    token = res.json()["token"]
    return {"Authorization": f"Bearer {token}"}


def _db_path(client) -> str:
    import backend.sqlite_boot as boot

    return boot.get_database().path


def make_locked_lot(client, headers, lot_code, fineness=True, viscosity=True):
    """经 API 造一个「已锁定配方」栏批次，再按参数抹掉细度/粘度戳。

    造数时先让双戳齐套走完「研磨→比对→锁定」全流程（缺戳批次本就会被
    色样实验室拒绝），落锁后再直接置回目标戳位，模拟缺戳批次卡在锁定栏
    等待出料的现场（琥珀金批次即两戳皆缺）。
    """
    import backend.sqlite_boot as boot

    create = client.post(
        "/api/lots",
        headers=headers,
        json={"lot_code": lot_code, "hue_name": "测试色相", "kettle_no": 1, "trial_batch": False},
    )
    assert create.status_code == 200, create.text
    lot_id = create.json()["id"]

    # 造数阶段双戳先齐套，保证色样比对/配方锁定能正常走通
    r = client.post(f"/api/lots/{lot_id}/fineness", headers=headers, json={"hegman": 7.5})
    assert r.status_code == 200, r.text
    # 研磨中 -> 待色样比对
    r = client.post(f"/api/lots/{lot_id}/advance", headers=headers, json={})
    assert r.status_code == 200, r.text

    r = client.post(
        "/api/viscosity/reading",
        headers=headers,
        json={
            "lot_id": lot_id,
            "reading_cp": 28.0,
            "instrument_online": True,
            "eye_substitute_flag": False,
        },
    )
    assert r.status_code == 200, r.text

    # 色样比对通过并锁定配方
    r = client.post(
        "/api/lab/swatch",
        headers=headers,
        json={
            "lot_id": lot_id,
            "target_l": 50.0,
            "target_a": 10.0,
            "target_b": 20.0,
            "measured_l": 50.0,
            "measured_a": 10.0,
            "measured_b": 20.0,
        },
    )
    assert r.status_code == 200, r.text
    r = client.post("/api/lab/lock-formula", headers=headers, json={"lot_id": lot_id})
    assert r.status_code == 200, r.text

    # 落锁后按用例把戳抹回目标缺法
    db = boot.get_database()
    if not fineness:
        db.conn.execute("UPDATE ink_lots SET fineness_pass=0 WHERE id=?", (lot_id,))
    if not viscosity:
        db.conn.execute("UPDATE ink_lots SET viscosity_pass=0 WHERE id=?", (lot_id,))
    db.conn.commit()
    return lot_id


def formal_ledger_count(client, lot_id) -> int:
    import backend.sqlite_boot as boot

    db = boot.get_database()
    row = db.conn.execute(
        "SELECT COUNT(*) AS c FROM formal_release_ledger WHERE lot_id=?", (lot_id,)
    ).fetchone()
    return int(row["c"]) if row else 0


def shadow_ticket(client, lot_id):
    import backend.sqlite_boot as boot

    db = boot.get_database()
    rows = db.conn.execute(
        "SELECT * FROM shadow_release_tickets WHERE lot_id=? ORDER BY id DESC", (lot_id,)
    ).fetchall()
    return [dict(r) for r in rows]
