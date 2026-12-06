"""看板列与批次卡片。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from backend.auth_session import (
    ReleasePermissionDenied,
    can_release,
    require_release_permission,
    require_user,
)
from backend.cut_stubs.fineness_block_release import FinenessGateError, assert_fineness_before_release
from backend.cut_stubs.release_dual_stamp import (
    dual_stamp_complete,
    missing_stamps,
    release_eligible,
)
from backend.cut_stubs.swatch_before_lock import SwatchLockGateError
from backend.sqlite_boot import (
    BOARD_COLUMNS,
    Database,
    fetch_all,
    fetch_one,
    get_database,
)

router = APIRouter(tags=["board"])


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


COLUMN_ORDER = {name: idx for idx, name in enumerate(BOARD_COLUMNS)}


def next_column(current: str) -> str | None:
    idx = COLUMN_ORDER.get(current)
    if idx is None or idx >= len(BOARD_COLUMNS) - 1:
        return None
    return BOARD_COLUMNS[idx + 1]


def lot_card(conn, lot_id: int) -> dict[str, Any]:
    lot = fetch_one(conn, "SELECT * FROM ink_lots WHERE id=?", (lot_id,))
    if not lot:
        return {}
    sw = fetch_one(conn, "SELECT * FROM swatch_board WHERE lot_id=?", (lot_id,))
    disp = fetch_one(conn, "SELECT * FROM dispatch_slots WHERE lot_id=?", (lot_id,))
    feeds = fetch_all(
        conn,
        "SELECT * FROM feed_registrations WHERE lot_id=? ORDER BY id DESC LIMIT 5",
        (lot_id,),
    )
    visc = fetch_all(
        conn,
        "SELECT * FROM viscosity_readings WHERE lot_id=? ORDER BY id DESC LIMIT 3",
        (lot_id,),
    )
    shadow = fetch_one(
        conn,
        "SELECT * FROM shadow_release_tickets WHERE lot_id=? AND promoted=0 ORDER BY id DESC LIMIT 1",
        (lot_id,),
    )
    formal = fetch_one(
        conn,
        "SELECT id FROM formal_release_ledger WHERE lot_id=?",
        (lot_id,),
    )
    return {
        "id": lot["id"],
        "lot_code": lot["lot_code"],
        "hue_name": lot["hue_name"],
        "board_column": lot["board_column"],
        "kettle_no": lot["kettle_no"],
        "trial_batch": bool(lot["trial_batch"]),
        "sale_color_code": lot["sale_color_code"],
        "formula_locked": bool(lot["formula_locked"]),
        "lock_effective_at": lot["lock_effective_at"],
        "fineness_pass": bool(lot["fineness_pass"]),
        "fineness_hegman": lot["fineness_hegman"],
        "viscosity_pass": bool(lot["viscosity_pass"]),
        "swatch_compared": bool(lot["swatch_compared"]),
        "batch_archived": bool(lot["batch_archived"]),
        "hue": {"l": lot["hue_l"], "a": lot["hue_a"], "b": lot["hue_b"]},
        "release_stamped": bool(lot["release_stamped"]),
        "grind_timer_started": bool(lot["grind_timer_started"]),
        # 双戳两格独立呈现 + 出料按钮灰置口径
        "dual_stamp_complete": dual_stamp_complete(lot),
        "release_eligible": release_eligible(lot),
        "shadow_pending": shadow is not None,
        "shadow_ticket": shadow,
        "formally_released": formal is not None,
        "notes": lot["notes"],
        "swatch": sw,
        "dispatch": disp,
        "recent_feeds": feeds,
        "recent_viscosity": visc,
        "created_at": lot["created_at"],
        "updated_at": lot["updated_at"],
    }


@router.get("/api/board")
def get_board(
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    columns: list[dict[str, Any]] = []
    for col in BOARD_COLUMNS:
        rows = fetch_all(
            db.conn,
            """
            SELECT id FROM ink_lots WHERE board_column=? ORDER BY updated_at DESC
            """,
            (col,),
        )
        cards = [lot_card(db.conn, r["id"]) for r in rows]
        columns.append({"name": col, "cards": cards, "count": len(cards)})
    stats = fetch_all(
        db.conn,
        """
        SELECT board_column AS name, COUNT(*) AS count
        FROM ink_lots GROUP BY board_column
        """,
    )
    return {
        "columns": columns,
        "stats": stats,
        "theme": {"accent": "amber-violet", "layout": "kanban"},
    }


class LotCreate(BaseModel):
    lot_code: str = Field(min_length=3, max_length=24)
    hue_name: str = Field(min_length=2, max_length=48)
    kettle_no: int | None = None
    trial_batch: bool = False
    notes: str = ""


@router.get("/api/lots")
def list_lots(
    column: str | None = Query(default=None),
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    if column:
        rows = fetch_all(
            db.conn,
            "SELECT id FROM ink_lots WHERE board_column=? ORDER BY id DESC",
            (column,),
        )
    else:
        rows = fetch_all(db.conn, "SELECT id FROM ink_lots ORDER BY id DESC")
    return {"lots": [lot_card(db.conn, r["id"]) for r in rows]}


@router.post("/api/lots")
def create_lot(
    body: LotCreate,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    dup = fetch_one(db.conn, "SELECT id FROM ink_lots WHERE lot_code=?", (body.lot_code,))
    if dup:
        raise HTTPException(status_code=409, detail="批号已存在")
    now = _now()
    cur = db.conn.execute(
        """
        INSERT INTO ink_lots(
            lot_code,hue_name,board_column,kettle_no,trial_batch,notes,created_at,updated_at
        ) VALUES(?,?,?,?,?,?,?,?)
        """,
        (
            body.lot_code,
            body.hue_name,
            BOARD_COLUMNS[0],
            body.kettle_no,
            1 if body.trial_batch else 0,
            body.notes,
            now,
            now,
        ),
    )
    lot_id = cur.lastrowid
    db.conn.execute(
        "INSERT INTO dispatch_slots(lot_id,schedulable,marked_retail,priority) VALUES(?,0,0,50)",
        (lot_id,),
    )
    db.conn.commit()
    db.conn.execute(
        """
        INSERT INTO board_audit(lot_id,from_column,to_column,actor,detail,created_at)
        VALUES(?,?,?,?,?,?)
        """,
        (lot_id, None, BOARD_COLUMNS[0], user["username"], "新建批次", now),
    )
    db.conn.commit()
    return lot_card(db.conn, lot_id)


class AdvanceBody(BaseModel):
    target_column: str | None = None


@router.post("/api/lots/{lot_id}/advance")
def advance_lot(
    lot_id: int,
    body: AdvanceBody | None = None,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    lot = fetch_one(db.conn, "SELECT * FROM ink_lots WHERE id=?", (lot_id,))
    if not lot:
        raise HTTPException(status_code=404, detail="批次不存在")
    current = lot["board_column"]
    target = (body.target_column if body and body.target_column else None) or next_column(current)
    if not target:
        raise HTTPException(status_code=400, detail="已在最后一栏")
    if target not in BOARD_COLUMNS:
        raise HTTPException(status_code=400, detail="未知看板列")
    # 只能前进一栏
    if COLUMN_ORDER[target] != COLUMN_ORDER[current] + 1:
        raise HTTPException(status_code=400, detail="只能移入下一栏")
    is_release = target == "可调度" and current == "已锁定配方"

    # 非出料移栏：保留原有细度/色样闸口
    if not is_release:
        try:
            assert_fineness_before_release(lot, target)
            if target == "已锁定配方" and not lot["formula_locked"]:
                sw = fetch_one(db.conn, "SELECT * FROM swatch_board WHERE lot_id=?", (lot_id,))
                if not sw or not sw.get("approved"):
                    raise SwatchLockGateError("色样未比对，禁止进入已锁定配方栏")
        except (FinenessGateError, SwatchLockGateError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        now = _now()
        db.conn.execute(
            "UPDATE ink_lots SET board_column=?, updated_at=? WHERE id=?",
            (target, now, lot_id),
        )
        db.conn.execute(
            """
            INSERT INTO board_audit(lot_id,from_column,to_column,actor,detail,created_at)
            VALUES(?,?,?,?,?,?)
            """,
            (lot_id, current, target, user["username"], "看板移栏", now),
        )
        db.conn.commit()
        return lot_card(db.conn, lot_id)

    # ---- 出料过账：权限闸 + 双戳原子事务（甲写法）----
    if not can_release(user):
        raise ReleasePermissionDenied("当前操作者无出料权限，正式出料须由出料员执行")

    now = _now()
    with db.immediate_transaction() as conn:
        # 事务内重读，避免两路并发都读到旧快照后双双放行
        fresh = fetch_one(conn, "SELECT * FROM ink_lots WHERE id=?", (lot_id,))
        if fresh is None:
            raise HTTPException(status_code=404, detail="批次不存在")
        already = fetch_one(
            conn, "SELECT id FROM formal_release_ledger WHERE lot_id=?", (lot_id,)
        )
        if already:
            raise HTTPException(status_code=409, detail="该批次已正式出料，禁止重复过账")
        missing = missing_stamps(fresh)
        if missing or not fresh["release_stamped"]:
            # 缺戳或双戳未落账：正式出料行零增。
            # 仅在确有缺戳时落影子待验单（逐格记录两戳实况，绝不显示双戳已齐），
            # 影子留痕随本事务正常提交，随后在事务外抛 422，不回滚影子单。
            if missing:
                conn.execute(
                    """
                    INSERT INTO shadow_release_tickets(
                        lot_id,fineness_pass,viscosity_pass,missing_stamp,promoted,
                        actor,created_at
                    ) VALUES(?,?,?,?,0,?,?)
                    """,
                    (
                        lot_id,
                        1 if fresh["fineness_pass"] else 0,
                        1 if fresh["viscosity_pass"] else 0,
                        ",".join(missing),
                        user["username"],
                        now,
                    ),
                )
            conn.execute(
                "UPDATE ink_lots SET updated_at=? WHERE id=?",
                (now, lot_id),
            )
            shadow_missing = list(missing)
        else:
            shadow_missing = []
            # 双戳齐套：细度戳、粘度戳与正式出料行在同一事务内原子写入
            conn.execute(
                """
                INSERT INTO formal_release_ledger(
                    lot_id,fineness_pass,viscosity_pass,release_stamped,actor,posted_at
                ) VALUES(?,?,?,?,?,?)
                """,
                (
                    lot_id,
                    1 if fresh["fineness_pass"] else 0,
                    1 if fresh["viscosity_pass"] else 0,
                    1 if fresh["release_stamped"] else 0,
                    user["username"],
                    now,
                ),
            )
            conn.execute(
                "UPDATE ink_lots SET board_column=?, updated_at=? WHERE id=?",
                (target, now, lot_id),
            )
            conn.execute(
                "UPDATE dispatch_slots SET schedulable=1 WHERE lot_id=?",
                (lot_id,),
            )
            # 若存在历史影子单，齐套升正时同步标记 promoted，杜绝影子/正式混合账
            conn.execute(
                "UPDATE shadow_release_tickets SET promoted=1, promoted_at=? WHERE lot_id=? AND promoted=0",
                (now, lot_id),
            )
            conn.execute(
                """
                INSERT INTO board_audit(lot_id,from_column,to_column,actor,detail,created_at)
                VALUES(?,?,?,?,?,?)
                """,
                (lot_id, current, target, user["username"], "双戳齐套正式出料", now),
            )

    # 事务已提交；缺戳/未落账在事务外转 422，影子留痕得以保留
    if shadow_missing:
        label = "、".join("细度戳" if m == "fineness" else "粘度戳" for m in shadow_missing)
        raise HTTPException(status_code=422, detail=f"出料须同时加盖细度戳与粘度戳，缺：{label}")
    if not fetch_one(db.conn, "SELECT id FROM ink_lots WHERE id=? AND release_stamped=1", (lot_id,)):
        raise HTTPException(status_code=422, detail="出料双戳未落账，禁止流转")
    return lot_card(db.conn, lot_id)


@router.get("/api/lots/{lot_id}")
def get_lot(
    lot_id: int,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    card = lot_card(db.conn, lot_id)
    if not card:
        raise HTTPException(status_code=404, detail="批次不存在")
    audit = fetch_all(
        db.conn,
        "SELECT * FROM board_audit WHERE lot_id=? ORDER BY id DESC LIMIT 20",
        (lot_id,),
    )
    card["audit"] = audit
    return card


class FinenessBody(BaseModel):
    hegman: float = Field(ge=0, le=15)


@router.post("/api/lots/{lot_id}/fineness")
def record_fineness(
    lot_id: int,
    body: FinenessBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    passed = body.hegman >= 7.0
    db.conn.execute(
        """
        UPDATE ink_lots SET fineness_hegman=?, fineness_pass=?, updated_at=? WHERE id=?
        """,
        (body.hegman, 1 if passed else 0, _now(), lot_id),
    )
    db.conn.commit()
    return lot_card(db.conn, lot_id)


class HueBody(BaseModel):
    hue_l: float
    hue_a: float
    hue_b: float


@router.patch("/api/lots/{lot_id}/hue")
def patch_hue(
    lot_id: int,
    body: HueBody,
    user: dict[str, Any] = Depends(require_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    from backend.cut_stubs.batch_archive_hue_lock import ArchivedHueError, assert_hue_editable_when_open
    from backend.cut_stubs.prelock_hue_edit import PrelockHueError, assert_hue_locked_when_formula_pending

    lot = fetch_one(db.conn, "SELECT * FROM ink_lots WHERE id=?", (lot_id,))
    if not lot:
        raise HTTPException(status_code=404, detail="批次不存在")
    try:
        assert_hue_editable_when_open(lot)
        assert_hue_locked_when_formula_pending(lot, editing=True)
    except (ArchivedHueError, PrelockHueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.conn.execute(
        """
        UPDATE ink_lots SET hue_l=?, hue_a=?, hue_b=?, updated_at=? WHERE id=?
        """,
        (body.hue_l, body.hue_a, body.hue_b, _now(), lot_id),
    )
    db.conn.commit()
    return lot_card(db.conn, lot_id)


@router.post("/api/lots/{lot_id}/release-stamp")
def apply_release_stamp(
    lot_id: int,
    user: dict[str, Any] = Depends(require_release_permission),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    lot = fetch_one(db.conn, "SELECT * FROM ink_lots WHERE id=?", (lot_id,))
    if not lot:
        raise HTTPException(status_code=404, detail="批次不存在")
    if not lot["fineness_pass"] or not lot["viscosity_pass"]:
        raise HTTPException(status_code=422, detail="细度或粘度未达标，无法双戳")
    with db.immediate_transaction() as conn:
        conn.execute(
            "UPDATE ink_lots SET release_stamped=1, updated_at=? WHERE id=?",
            (_now(), lot_id),
        )
    return lot_card(db.conn, lot_id)