"""SQLite 持久化层：砖号、贴合线索、照片线索。

只保存已接收（不与既有试拼冲突）的线索，因此库内数据始终自洽；
每次查询都用全量线索重新求解，撤销线索后自然得到新结果。
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from typing import Iterator, Optional

from .solver import FitClue, PhotoClue, fit_endpoint_key

DEFAULT_DB_PATH = os.environ.get(
    "TILE_DB_PATH", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "tiles.db")
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tiles (
    tile_id   TEXT PRIMARY KEY,
    note      TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS fit_clues (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    tile_a    TEXT NOT NULL,
    edge_a    INTEGER NOT NULL CHECK (edge_a BETWEEN 1 AND 4),
    tile_b    TEXT NOT NULL,
    edge_b    INTEGER NOT NULL CHECK (edge_b BETWEEN 1 AND 4),
    endpoint_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS photo_clues (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    tile      TEXT NOT NULL,
    row       INTEGER NOT NULL,
    col       INTEGER NOT NULL,
    up_edge   INTEGER NOT NULL CHECK (up_edge BETWEEN 1 AND 4),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(tile, row, col, up_edge)
);
"""


def get_db_path() -> str:
    return DEFAULT_DB_PATH


@contextmanager
def connect(db_path: Optional[str] = None) -> Iterator[sqlite3.Connection]:
    path = db_path or DEFAULT_DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: Optional[str] = None) -> None:
    with connect(db_path) as conn:
        conn.executescript(_SCHEMA)


# ---------------------------------------------------------------- 砖号

def register_tiles(conn: sqlite3.Connection, tile_ids: list[str], note: Optional[str] = None) -> list[str]:
    """登记砖号，已存在的跳过，返回本次新登记的砖号（保持入参顺序去重）。"""
    existing = {row["tile_id"] for row in conn.execute("SELECT tile_id FROM tiles")}
    created: list[str] = []
    for tile_id in dict.fromkeys(tile_ids):  # 去重保序
        if tile_id not in existing:
            conn.execute("INSERT INTO tiles (tile_id, note) VALUES (?, ?)", (tile_id, note))
            created.append(tile_id)
    return created


def all_tile_ids(conn: sqlite3.Connection) -> set[str]:
    return {row["tile_id"] for row in conn.execute("SELECT tile_id FROM tiles")}


# ------------------------------------------------------------- 贴合线索

def find_fit_clue_by_endpoints(
    conn: sqlite3.Connection, tile_a: str, edge_a: int, tile_b: str, edge_b: int
) -> Optional[sqlite3.Row]:
    key = repr(fit_endpoint_key(tile_a, edge_a, tile_b, edge_b))
    return conn.execute(
        "SELECT * FROM fit_clues WHERE endpoint_key = ?", (key,)
    ).fetchone()


def insert_fit_clue(
    conn: sqlite3.Connection, tile_a: str, edge_a: int, tile_b: str, edge_b: int
) -> int:
    key = repr(fit_endpoint_key(tile_a, edge_a, tile_b, edge_b))
    cur = conn.execute(
        "INSERT INTO fit_clues (tile_a, edge_a, tile_b, edge_b, endpoint_key)"
        " VALUES (?, ?, ?, ?, ?)",
        (tile_a, edge_a, tile_b, edge_b, key),
    )
    return int(cur.lastrowid)


def delete_fit_clue(conn: sqlite3.Connection, clue_id: int) -> bool:
    cur = conn.execute("DELETE FROM fit_clues WHERE id = ?", (clue_id,))
    return cur.rowcount > 0


def load_fit_clues(conn: sqlite3.Connection) -> list[FitClue]:
    rows = conn.execute("SELECT * FROM fit_clues ORDER BY id").fetchall()
    return [
        FitClue(
            id=row["id"],
            tile_a=row["tile_a"],
            edge_a=row["edge_a"],
            tile_b=row["tile_b"],
            edge_b=row["edge_b"],
        )
        for row in rows
    ]


# ------------------------------------------------------------- 照片线索

def find_photo_clue(
    conn: sqlite3.Connection, tile: str, row: int, col: int, up_edge: int
) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM photo_clues WHERE tile = ? AND row = ? AND col = ? AND up_edge = ?",
        (tile, row, col, up_edge),
    ).fetchone()


def insert_photo_clue(
    conn: sqlite3.Connection, tile: str, row: int, col: int, up_edge: int
) -> int:
    cur = conn.execute(
        "INSERT INTO photo_clues (tile, row, col, up_edge) VALUES (?, ?, ?, ?)",
        (tile, row, col, up_edge),
    )
    return int(cur.lastrowid)


def delete_photo_clue(conn: sqlite3.Connection, clue_id: int) -> bool:
    cur = conn.execute("DELETE FROM photo_clues WHERE id = ?", (clue_id,))
    return cur.rowcount > 0


def load_photo_clues(conn: sqlite3.Connection) -> list[PhotoClue]:
    rows = conn.execute("SELECT * FROM photo_clues ORDER BY id").fetchall()
    return [
        PhotoClue(
            id=row["id"],
            tile=row["tile"],
            row=row["row"],
            col=row["col"],
            up_edge=row["up_edge"],
        )
        for row in rows
    ]


def list_clues(conn: sqlite3.Connection) -> dict:
    fit_rows = conn.execute("SELECT * FROM fit_clues ORDER BY id").fetchall()
    photo_rows = conn.execute("SELECT * FROM photo_clues ORDER BY id").fetchall()
    return {
        "fit_clues": [dict(row) for row in fit_rows],
        "photo_clues": [dict(row) for row in photo_rows],
    }
