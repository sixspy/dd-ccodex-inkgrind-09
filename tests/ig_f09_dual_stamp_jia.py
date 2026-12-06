"""inkgrind-09 · 甲写法失败测：研磨看板服务出料双戳原子事务。

主链路：出料缺细度加粘度双戳。
甲写法口径：出料过账把细度戳与粘度戳锁进同一数据库事务，
缺任一戳则「正式出料行零增」——不允许细度走正式账、粘度留在影子单。

本文件全部针对研磨看板服务（backend/lot_board.py）。
三种缺法分开断言：只盖细度、只盖粘度、两戳都空，绝不合成一种。
"""

from __future__ import annotations

from tests.conftest import formal_ledger_count, make_locked_lot

ADVANCE_PATH = "/api/lots/{lot_id}/advance"
STAMP_PATH = "/api/lots/{lot_id}/release-stamp"


def _advance(client, headers, lot_id):
    return client.post(ADVANCE_PATH.format(lot_id=lot_id), headers=headers, json={})


def _card(client, headers, lot_id):
    r = client.get(f"/api/lots/{lot_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# 三种缺法分开断言：缺戳时正式出料行零增
# ---------------------------------------------------------------------------

def test_jia_missing_viscosity_only_formal_ledger_zero(client, auth_headers, releaser_headers):
    """细度过、粘度空：缺粘度戳时看板服务仍写正式出料（当前应失败的红）。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-J1", fineness=True, viscosity=False)

    r = _advance(client, releaser_headers, lot_id)

    assert r.status_code == 422, f"缺粘度戳必须拒绝出料，实际 {r.status_code}: {r.text}"
    assert formal_ledger_count(client, lot_id) == 0, "缺粘度戳时正式出料行必须零增"
    card = _card(client, auth_headers, lot_id)
    assert card["board_column"] == "已锁定配方", "缺戳批次不得被推进到可调度栏"


def test_jia_missing_fineness_only_formal_ledger_zero(client, auth_headers, releaser_headers):
    """粘度过、细度空：缺细度戳时看板服务仍写正式出料（当前应失败的红）。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-J2", fineness=False, viscosity=True)

    r = _advance(client, releaser_headers, lot_id)

    assert r.status_code == 422, f"缺细度戳必须拒绝出料，实际 {r.status_code}: {r.text}"
    assert formal_ledger_count(client, lot_id) == 0, "缺细度戳时正式出料行必须零增"
    card = _card(client, auth_headers, lot_id)
    assert card["board_column"] == "已锁定配方"


def test_jia_both_stamps_missing_formal_ledger_zero(client, auth_headers, releaser_headers):
    """细度、粘度两戳都空（琥珀金现场）：正式出料行零增（当前应失败的红）。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-J3", fineness=False, viscosity=False)

    r = _advance(client, releaser_headers, lot_id)

    assert r.status_code == 422
    assert formal_ledger_count(client, lot_id) == 0, "两戳皆空时禁止任何正式出料行"
    card = _card(client, auth_headers, lot_id)
    assert card["board_column"] == "已锁定配方"


# ---------------------------------------------------------------------------
# 甲写法核心：双戳在同一事务内落账，正式出料只增一行
# ---------------------------------------------------------------------------

def test_jia_dual_stamps_commit_together_single_formal_row(client, auth_headers, releaser_headers):
    """双戳齐套后出料：细度戳、粘度戳与正式出料行在同一事务原子写入。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-J4", fineness=True, viscosity=True)
    assert formal_ledger_count(client, lot_id) == 0
    stamped = client.post(STAMP_PATH.format(lot_id=lot_id), headers=releaser_headers)
    assert stamped.status_code == 200, stamped.text

    r = _advance(client, releaser_headers, lot_id)

    assert r.status_code == 200, r.text
    assert formal_ledger_count(client, lot_id) == 1, "双戳齐套只允许新增一行正式出料"
    card = _card(client, auth_headers, lot_id)
    assert card["board_column"] == "可调度"
    assert card["fineness_pass"] is True
    assert card["viscosity_pass"] is True


def test_jia_release_stamp_and_ledger_same_transaction(client, auth_headers, releaser_headers):
    """落双戳与正式出料账必须同事务：不存在 release_stamped=1 却无正式出料行的撕裂态。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-J5", fineness=True, viscosity=True)

    r = client.post(STAMP_PATH.format(lot_id=lot_id), headers=releaser_headers)
    assert r.status_code == 200, r.text

    advance = _advance(client, releaser_headers, lot_id)
    assert advance.status_code == 200, advance.text
    assert formal_ledger_count(client, lot_id) == 1
    card = _card(client, auth_headers, lot_id)
    assert card["release_stamped"] is True
    assert card["board_column"] == "可调度"


def test_jia_missing_stamp_never_releases_formal_even_if_column_forced(
    client, auth_headers, releaser_headers
):
    """禁止用看板列位/调度标志掩盖缺戳：即便直接置成可调度标志，缺戳批次也不得有正式出料行。"""
    import backend.sqlite_boot as boot

    lot_id = make_locked_lot(client, auth_headers, "IG-F09-J6", fineness=True, viscosity=False)
    db = boot.get_database()
    db.conn.execute("UPDATE dispatch_slots SET schedulable=1 WHERE lot_id=?", (lot_id,))
    db.conn.commit()

    r = _advance(client, releaser_headers, lot_id)

    assert r.status_code == 422
    assert formal_ledger_count(client, lot_id) == 0


# ---------------------------------------------------------------------------
# 抽屉双格与出料按钮灰置（看板服务返回口径）
# ---------------------------------------------------------------------------

def test_jia_drawer_exposes_two_separate_stamp_slots(client, auth_headers):
    """抽屉细度签、粘度签必须分两格独立呈现，不能合成一盏绿灯。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-J7", fineness=True, viscosity=False)

    card = _card(client, auth_headers, lot_id)

    assert card["fineness_pass"] is True, "缺粘度时细度签可以是过的"
    assert card["viscosity_pass"] is False, "粘度格必须独立显示未过"
    assert card["release_eligible"] is False, "两格未同时为过，出料按钮须灰"


def test_jia_release_button_grey_until_both_slots_pass(client, auth_headers, releaser_headers):
    """只把细度灯改绿、只把粘度灯改绿，按钮都仍灰；两格齐过才可出。"""
    fineness_only = make_locked_lot(client, auth_headers, "IG-F09-J8A", fineness=True, viscosity=False)
    viscosity_only = make_locked_lot(client, auth_headers, "IG-F09-J8B", fineness=False, viscosity=True)

    assert _card(client, auth_headers, fineness_only)["release_eligible"] is False
    assert _card(client, auth_headers, viscosity_only)["release_eligible"] is False

    # 把缺的粘度补上
    r = client.post(
        "/api/viscosity/reading",
        headers=releaser_headers,
        json={"lot_id": fineness_only, "reading_cp": 25.0, "instrument_online": True},
    )
    assert r.status_code == 200
    assert _card(client, auth_headers, fineness_only)["release_eligible"] is True
