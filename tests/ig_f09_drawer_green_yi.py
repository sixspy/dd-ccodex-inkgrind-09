"""inkgrind-09 · 乙写法失败测：缺戳只生成影子待验单，双戳齐套后原子升正。

口径约束（不得与甲写法混用）：
- 缺戳出料只允许落影子待验单，影子单在抽屉里不得显示为「双戳已齐」；
- 双戳齐套后影子单原子升正，写入正式出料；
- 不能细度走正式账、粘度留在影子单。

假绿归属本文件覆盖：
- 粘度台服务（backend/viscosity_desk.py / release_dual_stamp.stamp_payload）
- 色样实验室服务（backend/color_lab.py）
- 调度队列服务（backend/dispatch_desk.py）
- 登录页出料权限（backend/auth_session.py）
"""

from __future__ import annotations

from tests.conftest import formal_ledger_count, make_locked_lot, shadow_ticket


# ---------------------------------------------------------------------------
# 粘度台服务：空粘度不得显示成已盖戳
# ---------------------------------------------------------------------------

def test_yi_viscosity_desk_does_not_fake_stamp_for_empty_reading(client, auth_headers):
    """失败测乙断言：粘度台服务把空粘度显示成已盖戳。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y1", fineness=True, viscosity=False)

    r = client.get(f"/api/viscosity/lot/{lot_id}/stamp-status", headers=auth_headers)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["viscosity_stamped"] is False, "没有合格粘度读数时，粘度戳必须是未盖"
    assert body["fineness_stamped"] is True
    assert body["dual_stamp_complete"] is False, "空粘度不得让双戳显示为齐套"


def test_yi_stamp_payload_must_reflect_actual_lot_state():
    """stamp_payload 不得无条件返回双 True：缺戳批次的载荷必须如实带 False。"""
    from backend.cut_stubs.release_dual_stamp import stamp_payload

    payload = stamp_payload(
        {"lot_id": 91, "fineness_pass": True, "viscosity_pass": False, "release_stamped": False}
    )
    assert payload["fineness"] is True
    assert payload["viscosity"] is False, "空粘度不得在戳载荷里被写成 True"
    assert payload["stamped"] is False


def test_yi_passing_reading_later_stamps_viscosity(client, auth_headers):
    """合格粘度读数落账后，粘度戳才真实盖上，双戳状态随之翻齐。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y2", fineness=True, viscosity=False)

    r = client.post(
        "/api/viscosity/reading",
        headers=auth_headers,
        json={"lot_id": lot_id, "reading_cp": 30.0, "instrument_online": True},
    )
    assert r.status_code == 200, r.text
    assert r.json()["viscosity_pass"] is True

    status = client.get(f"/api/viscosity/lot/{lot_id}/stamp-status", headers=auth_headers).json()
    assert status["viscosity_stamped"] is True
    assert status["dual_stamp_complete"] is True


# ---------------------------------------------------------------------------
# 影子待验单：缺戳只入影子，且抽屉里不显示为双戳已齐
# ---------------------------------------------------------------------------

def test_yi_missing_stamp_creates_shadow_ticket_not_formal_row(client, auth_headers, releaser_headers):
    """缺戳点出料：只生成影子待验单，正式出料行零增。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y3", fineness=True, viscosity=False)

    r = client.post(f"/api/lots/{lot_id}/advance", headers=releaser_headers, json={})
    assert r.status_code == 422, r.text

    tickets = shadow_ticket(client, lot_id)
    assert len(tickets) == 1, "缺戳出料必须生成一张影子待验单"
    ticket = tickets[0]
    assert ticket["fineness_pass"] == 1
    assert ticket["viscosity_pass"] == 0
    assert ticket["promoted"] == 0, "影子单未齐套前不得升正"
    assert formal_ledger_count(client, lot_id) == 0, "影子单阶段禁止出现正式出料行"


def test_yi_shadow_ticket_never_displays_as_dual_complete_in_drawer(
    client, auth_headers, releaser_headers
):
    """影子待验单不能在抽屉里显示成双戳已齐。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y4", fineness=True, viscosity=False)
    client.post(f"/api/lots/{lot_id}/advance", headers=releaser_headers, json={})

    r = client.get(f"/api/lots/{lot_id}", headers=auth_headers)
    assert r.status_code == 200
    card = r.json()
    assert card["shadow_pending"] is True
    assert card["release_stamped"] is False
    assert card["release_eligible"] is False
    # 两格逐格独立：细度过、粘度未过，不能合成一盏绿灯
    assert card["fineness_pass"] is True
    assert card["viscosity_pass"] is False


def test_yi_shadow_promotes_atomically_after_both_stamps(client, auth_headers, releaser_headers):
    """双戳齐套后影子单原子升正：一行正式出料落账，影子单标记 promoted，不产生混合账。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y5", fineness=True, viscosity=False)
    blocked = client.post(f"/api/lots/{lot_id}/advance", headers=releaser_headers, json={})
    assert blocked.status_code == 422
    assert formal_ledger_count(client, lot_id) == 0

    # 补粘度戳
    visc = client.post(
        "/api/viscosity/reading",
        headers=releaser_headers,
        json={"lot_id": lot_id, "reading_cp": 26.5, "instrument_online": True},
    )
    assert visc.status_code == 200
    stamped = client.post(f"/api/lots/{lot_id}/release-stamp", headers=releaser_headers)
    assert stamped.status_code == 200, stamped.text

    promoted = client.post(f"/api/lots/{lot_id}/advance", headers=releaser_headers, json={})
    assert promoted.status_code == 200, promoted.text
    assert formal_ledger_count(client, lot_id) == 1, "升正后恰有一行正式出料"
    tickets = shadow_ticket(client, lot_id)
    assert tickets and tickets[0]["promoted"] == 1, "原影子单必须标记为已升正"
    card = client.get(f"/api/lots/{lot_id}", headers=auth_headers).json()
    assert card["board_column"] == "可调度"
    assert card["shadow_pending"] is False


# ---------------------------------------------------------------------------
# 色样实验室：见到缺戳批次应拒绝开比对
# ---------------------------------------------------------------------------

def test_yi_color_lab_rejects_swatch_for_missing_stamp_lot(client, auth_headers):
    """色样实验室不得在缺戳时做比对——无戳批次开比对应被拒绝。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y6", fineness=False, viscosity=False)

    r = client.post(
        "/api/lab/swatch",
        headers=auth_headers,
        json={
            "lot_id": lot_id,
            "target_l": 50.0,
            "target_a": 10.0,
            "target_b": 20.0,
            "measured_l": 50.1,
            "measured_a": 10.1,
            "measured_b": 20.1,
        },
    )

    assert r.status_code == 422, f"缺戳批次必须拒绝开比对，实际 {r.status_code}: {r.text}"


def test_yi_color_lab_allows_swatch_when_both_stamps_present(client, auth_headers):
    """双戳齐套时色样实验室正常开比对，避免把正常路径也挡死。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y7", fineness=True, viscosity=True)
    # 该批次锁定流程已做过一次比对；对双戳齐套批次再次比对应允许
    r = client.post(
        "/api/lab/swatch",
        headers=auth_headers,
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


# ---------------------------------------------------------------------------
# 调度队列：不得收下缺戳批次，队列卡片双戳要与抽屉两格逐格对上
# ---------------------------------------------------------------------------

def test_yi_dispatch_queue_rejects_missing_stamp_lot(client, auth_headers):
    """调度队列不能用队列顺序掩盖缺戳：缺戳批次即便带 schedulable 标志也不得入队。"""
    import backend.sqlite_boot as boot

    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y8", fineness=True, viscosity=False)
    db = boot.get_database()
    db.conn.execute("UPDATE dispatch_slots SET schedulable=1 WHERE lot_id=?", (lot_id,))
    db.conn.commit()

    r = client.get("/api/dispatch/queue", headers=auth_headers)
    assert r.status_code == 200, r.text
    ids = [item["lot_id"] for item in r.json()["queue"]]
    assert lot_id not in ids, "缺戳批次不得进入调度队列"


def test_yi_queue_card_stamp_fields_match_drawer_slots(client, auth_headers, releaser_headers):
    """队列卡片若写双戳已齐，必须与抽屉细度/粘度两格逐格一致。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y9", fineness=True, viscosity=True)
    stamped = client.post(f"/api/lots/{lot_id}/release-stamp", headers=releaser_headers)
    assert stamped.status_code == 200, stamped.text
    advance = client.post(f"/api/lots/{lot_id}/advance", headers=releaser_headers, json={})
    assert advance.status_code == 200, advance.text

    queue = client.get("/api/dispatch/queue", headers=auth_headers).json()["queue"]
    card = next(item for item in queue if item["lot_id"] == lot_id)
    drawer = client.get(f"/api/lots/{lot_id}", headers=auth_headers).json()

    assert card["fineness_pass"] == drawer["fineness_pass"] is True
    assert card["viscosity_pass"] == drawer["viscosity_pass"] is True
    assert card["dual_stamp_complete"] is True


# ---------------------------------------------------------------------------
# 登录页：操作者出料权限
# ---------------------------------------------------------------------------

def test_yi_operator_role_lacks_release_permission(client, auth_headers):
    """普通操作者（mixer01/operator）没有出料权限，点出料应被 403 拦下。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y10", fineness=True, viscosity=True)

    r = client.post(f"/api/lots/{lot_id}/advance", headers=auth_headers, json={})

    assert r.status_code == 403, f"operator 不得出料，实际 {r.status_code}: {r.text}"
    assert formal_ledger_count(client, lot_id) == 0


def test_yi_releaser_role_holds_release_permission(client, auth_headers, releaser_headers):
    """具备出料权限的 releaser 角色可对双戳齐套批次出料。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-Y11", fineness=True, viscosity=True)
    stamped = client.post(f"/api/lots/{lot_id}/release-stamp", headers=releaser_headers)
    assert stamped.status_code == 200, stamped.text

    r = client.post(f"/api/lots/{lot_id}/advance", headers=releaser_headers, json={})

    assert r.status_code == 200, r.text
    assert formal_ledger_count(client, lot_id) == 1


def test_yi_login_payload_carries_release_permission_flag(client):
    """登录响应须带出出料权限位，供登录页/按钮判断灰置。"""
    r = client.post("/api/auth/login", json={"username": "mixer01", "password": "mixer01"})
    assert r.status_code == 200
    assert r.json()["user"]["can_release"] is False
