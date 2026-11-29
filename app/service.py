"""业务编排层：录入/撤销线索，试拼冲突时回滚新线索、保留原试拼。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Optional

from . import database as db
from .solver import ConflictError, PhotoBatchSession, PhotoClue, Solution, solve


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
    """批量录入：逐条试拼，冲突的退回，其余照常接收（互相冲突时只收先成立的一条）。

    纯照片批次走增量试拼：整墙只在批次开始时通读求解一次，之后每张照片
    只重算其所在拼块；混合批次维持逐条全量重拼，受理结果不变。
    """
    if payloads and all(p.get("clue_type") == "photo" for p in payloads):
        return _add_photo_batch(conn, payloads)
    return _add_clues_one_by_one(conn, payloads)


def _add_clues_one_by_one(
    conn: sqlite3.Connection, payloads: list[dict[str, Any]]
) -> list[ClueResult]:
    """逐条录入：每条都在全量线索上重新试拼（混合批次与单条入口沿用）。"""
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


def _add_photo_batch(
    conn: sqlite3.Connection, payloads: list[dict[str, Any]]
) -> list[ClueResult]:
    """纯照片批次的增量试拼：受理顺序、回执与落库结果和逐条全量重拼一致。"""
    try:
        session = PhotoBatchSession(
            db.all_tile_ids(conn), db.load_fit_clues(conn), db.load_photo_clues(conn)
        )
    except ConflictError:
        # 库内线索理论上恒自洽；万一不一致则退回逐条全量重拼，行为不变
        return _add_clues_one_by_one(conn, payloads)

    results: list[ClueResult] = []
    for payload in payloads:
        try:
            tile = str(payload["tile"])
            row = int(payload["row"])
            col = int(payload["col"])
            up_edge = int(payload["up_edge"])
        except KeyError as exc:
            results.append(ClueResult("invalid", "photo", reason=f"缺少字段 {exc}"))
            continue
        existing = db.find_photo_clue(conn, tile, row, col, up_edge)
        if existing is not None:
            results.append(ClueResult("duplicate", "photo", clue_id=existing["id"]))
            continue
        if tile not in session:
            _ensure_tiles(conn, [tile])  # 新砖落库登记；照片退回后砖号照旧保留
        new_id = db.insert_photo_clue(conn, tile, row, col, up_edge)
        try:
            session.try_add_photo(PhotoClue(id=new_id, tile=tile, row=row, col=col, up_edge=up_edge))
        except ConflictError as exc:
            # 退回新线索，保留原试拼（会话占格未变，后续仍按退回前计算）
            db.delete_photo_clue(conn, new_id)
            results.append(
                ClueResult("conflict", "photo", conflict_tiles=exc.conflict_tiles, reason=exc.reason)
            )
        else:
            results.append(ClueResult("accepted", "photo", clue_id=new_id))
    return results


def revoke_clue(conn: sqlite3.Connection, clue_type: str, clue_id: int) -> ClueResult:
    if clue_type == "fit":
        ok = db.delete_fit_clue(conn, clue_id)
    elif clue_type == "photo":
        ok = db.delete_photo_clue(conn, clue_id)
    else:
        return ClueResult("invalid", clue_type, reason="clue_type 必须是 fit 或 photo")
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
