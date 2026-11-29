"""业务编排层：录入/撤销线索，试拼冲突时回滚新线索、保留原试拼；裂纹接续与报工。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Optional

from . import database as db
from .cracks import CrackEndpoint, CrackSegmentRecord, build_crack_groups
from .solver import ConflictError, Solution, solve


@dataclass
class ClueResult:
    status: str            # "accepted" | "duplicate" | "conflict" | "invalid"
    clue_type: str         # "fit" | "photo"
    clue_id: Optional[int] = None
    conflict_tiles: Optional[list[str]] = None
    reason: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        out = {"status": self.status, "clue_type": self.clue_type}
        if self.clue_id is not None:
            out["clue_id"] = self.clue_id
        if self.conflict_tiles is not None:
            out["conflict_tiles"] = self.conflict_tiles
        if self.reason is not None:
            out["reason"] = self.reason
        return out


def _rebuild_and_solve(conn: sqlite3.Connection) -> Solution:
    tiles = db.all_tile_ids(conn)
    fit_clues = db.load_fit_clues(conn)
    photo_clues = db.load_photo_clues(conn)
    return solve(tiles, fit_clues, photo_clues)


def _ensure_tiles(conn: sqlite3.Connection, tile_ids: list[str]) -> None:
    db.register_tiles(conn, tile_ids)


def add_fit_clue(
    conn: sqlite3.Connection,
    tile_a: str,
    edge_a: int,
    tile_b: str,
    edge_b: int,
) -> ClueResult:
    if tile_a == tile_b:
        return ClueResult(
            "invalid", "fit", reason="一条贴合线索的两块砖必须不同", conflict_tiles=[tile_a]
        )
    # 重复线索（无向规范化后相同）幂等处理
    existing = db.find_fit_clue_by_endpoints(conn, tile_a, edge_a, tile_b, edge_b)
    if existing is not None:
        return ClueResult("duplicate", "fit", clue_id=existing["id"])

    _ensure_tiles(conn, [tile_a, tile_b])
    new_id = db.insert_fit_clue(conn, tile_a, edge_a, tile_b, edge_b)
    try:
        _rebuild_and_solve(conn)
    except ConflictError as exc:
        # 退回新线索，保留原试拼
        db.delete_fit_clue(conn, new_id)
        return ClueResult("conflict", "fit", conflict_tiles=exc.conflict_tiles, reason=exc.reason)
    return ClueResult("accepted", "fit", clue_id=new_id)


def add_photo_clue(
    conn: sqlite3.Connection,
    tile: str,
    row: int,
    col: int,
    up_edge: int,
) -> ClueResult:
    existing = db.find_photo_clue(conn, tile, row, col, up_edge)
    if existing is not None:
        return ClueResult("duplicate", "photo", clue_id=existing["id"])

    _ensure_tiles(conn, [tile])
    new_id = db.insert_photo_clue(conn, tile, row, col, up_edge)
    try:
        _rebuild_and_solve(conn)
    except ConflictError as exc:
        db.delete_photo_clue(conn, new_id)
        return ClueResult("conflict", "photo", conflict_tiles=exc.conflict_tiles, reason=exc.reason)
    return ClueResult("accepted", "photo", clue_id=new_id)


def add_clue(conn: sqlite3.Connection, payload: dict[str, Any]) -> ClueResult:
    """统一入口：按 payload 的类型分派。"""
    clue_type = payload.get("clue_type")
    if clue_type == "fit":
        return add_fit_clue(
            conn,
            str(payload["tile_a"]),
            int(payload["edge_a"]),
            str(payload["tile_b"]),
            int(payload["edge_b"]),
        )
    if clue_type == "photo":
        return add_photo_clue(
            conn,
            str(payload["tile"]),
            int(payload["row"]),
            int(payload["col"]),
            int(payload["up_edge"]),
        )
    return ClueResult("invalid", str(clue_type or "unknown"), reason="clue_type 必须是 fit 或 photo")


def add_clues(conn: sqlite3.Connection, payloads: list[dict[str, Any]]) -> list[ClueResult]:
    """批量录入：逐条试拼，冲突的退回，其余照常接收（互相冲突时只收先成立的一条）。"""
    results: list[ClueResult] = []
    for payload in payloads:
        try:
            results.append(add_clue(conn, payload))
        except KeyError as exc:
            results.append(
                ClueResult("invalid", str(payload.get("clue_type", "unknown")),
                           reason=f"缺少字段 {exc}")
            )
    return results


def revoke_clue(conn: sqlite3.Connection, clue_type: str, clue_id: int) -> ClueResult:
    if clue_type == "fit":
        ok = db.delete_fit_clue(conn, clue_id)
    elif clue_type == "photo":
        ok = db.delete_photo_clue(conn, clue_id)
    else:
        return ClueResult("invalid", clue_type, reason="clue_type 必须是 fit、photo 或 crack")
    if not ok:
        return ClueResult("not_found", clue_type, reason=f"{clue_type} 线索 id={clue_id} 不存在")
    # 撤销后重新求解；库内只剩曾经成立的线索，理论上不会冲突
    _rebuild_and_solve(conn)
    return ClueResult("revoked", clue_type, clue_id=clue_id)


def current_solution(conn: sqlite3.Connection) -> dict[str, Any]:
    solution = _rebuild_and_solve(conn)
    return {
        "tiles": solution.as_list(),
        "pieces": sorted(solution.pieces.values(), key=lambda p: p["piece_id"]),
    }


# ---------------------------------------------------------------- 裂纹段

def add_crack_segment(
    conn: sqlite3.Connection,
    tile: str,
    endpoint1: Optional[dict[str, Any]],
    endpoint2: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """登记一段裂纹：每块已登记砖至多一段，至多两个端点，两端点须落在不同砖边。"""
    if tile not in db.all_tile_ids(conn):
        return {"status": "invalid", "reason": f"砖号 {tile} 尚未登记，请先登记砖"}
    if db.find_crack_segment_by_tile(conn, tile) is not None:
        return {
            "status": "conflict",
            "reason": f"砖 {tile} 已登记过一段裂纹，每块砖最多记一段；如需修改请先撤销原段",
        }

    def _ep(raw: Optional[dict[str, Any]]) -> Optional[CrackEndpoint]:
        if raw is None:
            return None
        return CrackEndpoint(edge=int(raw["edge"]), percent=int(raw["percent"]))

    ep1, ep2 = _ep(endpoint1), _ep(endpoint2)
    if ep1 is None and ep2 is not None:
        ep1, ep2 = ep2, None
    if ep1 is not None and ep2 is not None and ep1.edge == ep2.edge:
        return {
            "status": "invalid",
            "reason": "两个端点必须落在不同的砖边上（一条边至多记一个端点）",
        }

    segment_id = db.insert_crack_segment(conn, tile, ep1, ep2)
    return {
        "status": "accepted",
        "segment_id": segment_id,
        "tile": tile,
        "endpoint1": endpoint1,
        "endpoint2": endpoint2,
    }


def revoke_crack_segment(conn: sqlite3.Connection, segment_id: int) -> dict[str, Any]:
    """撤销一段裂纹登记；其已补进度随段一并清除（段号不复用）。"""
    if db.find_crack_segment_by_id(conn, segment_id) is None:
        return {"status": "not_found", "reason": f"裂纹段 id={segment_id} 不存在"}
    db.delete_crack_segment(conn, segment_id)
    return {"status": "revoked", "segment_id": segment_id}


def current_cracks(conn: sqlite3.Connection) -> dict[str, Any]:
    """实时计算裂纹分组：查询列出每道裂纹的段号和其中已补的段。"""
    segments = db.load_crack_segments(conn)
    direct_photos = db.direct_photo_map(conn)
    groups = build_crack_groups(segments, direct_photos)
    repaired_ids = db.load_repaired_ids(conn)
    seg_by_id = {seg.id: seg for seg in segments}

    cracks: list[dict[str, Any]] = []
    for crack_id, member_ids in groups.items():
        members = [seg_by_id[sid] for sid in member_ids]
        cracks.append(
            {
                "crack_id": crack_id,
                "segment_ids": member_ids,
                "repaired_segment_ids": sorted(sid for sid in member_ids if sid in repaired_ids),
                "fully_repaired": all(sid in repaired_ids for sid in member_ids),
                "segments": [_segment_view(seg, direct_photos, repaired_ids) for seg in members],
            }
        )
    return {
        "cracks": cracks,
        "total_segments": len(segments),
        "total_repaired_segments": len(repaired_ids),
    }


def _segment_view(
    seg: CrackSegmentRecord,
    direct_photos: dict[str, tuple[int, int, int]],
    repaired_ids: set[int],
) -> dict[str, Any]:
    def _ep_view(ep: Optional[CrackEndpoint]) -> Optional[dict[str, Any]]:
        if ep is None:
            return None
        return {"edge": ep.edge, "percent": ep.percent}

    return {
        "segment_id": seg.id,
        "tile": seg.tile,
        "endpoint1": _ep_view(seg.endpoint1),
        "endpoint2": _ep_view(seg.endpoint2),
        "photo_located": seg.tile in direct_photos,
        "repaired": seg.id in repaired_ids,
    }


def complete_repair(
    conn: sqlite3.Connection, segment_ids: list[int]
) -> dict[str, Any]:
    """报完工：提交整组段号，必须恰好组成当前一道裂纹，否则整笔退回、原进度照旧。"""
    if not segment_ids:
        return {"status": "invalid", "reason": "segment_ids 不能为空"}
    if len(set(segment_ids)) != len(segment_ids):
        return {"status": "invalid", "reason": "segment_ids 含有重复段号"}

    segments = db.load_crack_segments(conn)
    existing_ids = {seg.id for seg in segments}
    unknown = sorted(set(segment_ids) - existing_ids)
    if unknown:
        return {
            "status": "invalid",
            "reason": f"段号不存在：{unknown}",
        }

    direct_photos = db.direct_photo_map(conn)
    groups = build_crack_groups(segments, direct_photos)
    submitted = sorted(segment_ids)

    matched: Optional[list[int]] = None
    for member_ids in groups.values():
        if member_ids == submitted:
            matched = member_ids
            break
    if matched is None:
        return {
            "status": "rejected",
            "reason": (
                "提交的段必须恰好组成一道裂纹（不能只报其中一部分，"
                "也不能把多道裂纹或未接通的段混在一起）；本次整笔退回，原进度不变"
            ),
            "submitted_segment_ids": submitted,
        }

    repaired_before = db.load_repaired_ids(conn)
    newly = db.mark_repaired(conn, matched)
    return {
        "status": "completed",
        "crack_id": min(matched),
        "segment_ids": matched,
        "newly_repaired": newly,
        "already_repaired": sorted(sid for sid in matched if sid in repaired_before),
    }
