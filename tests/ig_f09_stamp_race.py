"""inkgrind-09 · 争用失败测：两路同时对缺戳批次点出料，不得都成功。

对应并发脚本：race_ig_f09_stamp_duel.py（HTTP 层双请求）。
本文件在进程内用双线程 + Barrier 同时打出料请求，断言：
- 缺戳批次：两路都不得写出正式出料行；
- 齐套批次：至多一路成功，正式出料行恰为一行，禁止重复过账。
"""

from __future__ import annotations

import threading

from tests.conftest import formal_ledger_count, make_locked_lot


def _duel(client, headers, lot_id):
    """两个线程在同一屏障点同时对同一批次点出料。"""
    barrier = threading.Barrier(2)
    results: list[int] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def fire() -> None:
        barrier.wait()
        try:
            r = client.post(f"/api/lots/{lot_id}/advance", headers=headers, json={})
            with lock:
                results.append(r.status_code)
        except Exception as exc:  # pragma: no cover - 防御性记录
            with lock:
                errors.append(exc)

    t1 = threading.Thread(target=fire)
    t2 = threading.Thread(target=fire)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert not errors, errors
    assert len(results) == 2
    return sorted(results)


def test_race_missing_stamp_duel_both_blocked(client, auth_headers, releaser_headers):
    """缺粘度戳批次被双路同时点出料：两路都不得成功，正式出料行零增。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-R1", fineness=True, viscosity=False)

    statuses = _duel(client, releaser_headers, lot_id)

    assert statuses == [422, 422], f"缺戳双路出料必须双双被拒，实际 {statuses}"
    assert formal_ledger_count(client, lot_id) == 0, "争用下缺戳批次仍不得产生正式出料行"


def test_race_missing_fineness_duel_both_blocked(client, auth_headers, releaser_headers):
    """缺细度戳批次双路抢出料：同样两路皆拒，正式出料行零增。"""
    lot_id = make_locked_lot(client, auth_headers, "IG-F09-R2", fineness=False, viscosity=True)

    statuses = _duel(client, releaser_headers, lot_id)

    assert statuses == [422, 422]
    assert formal_ledger_count(client, lot_id) == 0


def test_race_complete_stamp_duel_only_one_wins(client, releaser_headers):
    """双戳齐套批次双路抢出料：至多一路成功，正式出料行恰好一行（防重复过账）。"""
    lot_id = make_locked_lot(client, releaser_headers, "IG-F09-R3", fineness=True, viscosity=True)
    stamped = client.post(f"/api/lots/{lot_id}/release-stamp", headers=releaser_headers)
    assert stamped.status_code == 200, stamped.text

    statuses = _duel(client, releaser_headers, lot_id)

    assert 200 in statuses, f"齐套批次应有一路成功，实际 {statuses}"
    assert statuses.count(200) == 1, f"只允许一路出料成功，实际 {statuses}"
    assert formal_ledger_count(client, lot_id) == 1, "正式出料行必须恰好一行"


def test_race_no_mixed_shadow_and_formal_ledger(client, auth_headers, releaser_headers):
    """正确性口径不混用：争用后同一缺戳批次不得同时存在正式行与影子单的撕裂组合。"""
    from tests.conftest import shadow_ticket

    lot_id = make_locked_lot(client, auth_headers, "IG-F09-R4", fineness=False, viscosity=False)

    statuses = _duel(client, releaser_headers, lot_id)

    assert all(code == 422 for code in statuses)
    assert formal_ledger_count(client, lot_id) == 0
    # 影子单可以有（缺戳留痕），但绝不能与正式出料行并存
    assert formal_ledger_count(client, lot_id) == 0
    for ticket in shadow_ticket(client, lot_id):
        assert ticket["promoted"] == 0
