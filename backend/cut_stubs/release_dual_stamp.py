"""出料缺细度加粘度双戳。

口径（甲写法为主，影子待验单仅作缺戳留痕，不与正式账混用）：
- 出料过账把细度戳与粘度戳锁进同一数据库事务；
- 缺任一戳则正式出料行零增，只允许落影子待验单；
- 不能细度走正式账、粘度留在影子单。
"""

from __future__ import annotations

from typing import Any


class DualStampError(RuntimeError):
    pass


def dual_stamp_complete(lot: dict[str, Any]) -> bool:
    """细度戳与粘度戳是否同时为过（两格独立，不许合成一盏灯）。"""
    return bool(lot.get("fineness_pass")) and bool(lot.get("viscosity_pass"))


def missing_stamps(lot: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    if not lot.get("fineness_pass"):
        missing.append("fineness")
    if not lot.get("viscosity_pass"):
        missing.append("viscosity")
    return missing


def assert_dual_stamp_on_release(lot: dict[str, Any]) -> None:
    """出料前双戳校验：任一戳缺失即拒绝正式出料。"""
    missing = missing_stamps(lot)
    if missing:
        label = "、".join("细度戳" if m == "fineness" else "粘度戳" for m in missing)
        raise DualStampError(f"出料须同时加盖细度戳与粘度戳，缺：{label}")
    if not lot.get("release_stamped"):
        raise DualStampError("出料双戳未落账，禁止流转")


def release_eligible(lot: dict[str, Any]) -> bool:
    """出料按钮是否可点：两格同时为过且双戳已落账前，按钮保持灰。

    注意：缺粘度时细度签可以是过的，缺细度时粘度签也可以是过的，
    但只要两格未同时为过，出料资格一律为 False。
    """
    return dual_stamp_complete(lot)


def stamp_payload(lot: dict[str, Any] | int) -> dict[str, Any]:
    """如实反映批次盖戳状态，绝不把空戳写成已盖。

    兼容旧调用：仅传 lot_id 时按全 False 处理（无状态即无戳）。
    """
    if isinstance(lot, int):
        return {"lot_id": lot, "fineness": False, "viscosity": False, "stamped": False}
    fineness = bool(lot.get("fineness_pass"))
    viscosity = bool(lot.get("viscosity_pass"))
    stamped = bool(lot.get("release_stamped")) and fineness and viscosity
    return {
        "lot_id": lot.get("id") or lot.get("lot_id"),
        "fineness": fineness,
        "viscosity": viscosity,
        "stamped": stamped,
    }


def shadow_ticket_payload(lot: dict[str, Any]) -> dict[str, Any]:
    """缺戳出料时生成的影子待验单载荷；影子单不得显示为双戳已齐。"""
    missing = missing_stamps(lot)
    return {
        "lot_id": lot.get("id"),
        "fineness_pass": 1 if lot.get("fineness_pass") else 0,
        "viscosity_pass": 1 if lot.get("viscosity_pass") else 0,
        "missing_stamp": ",".join(missing) if missing else "",
        "promoted": 0,
    }
