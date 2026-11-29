"""SQLite 持久化层：砖号、贴合线索、照片线索。

只保存已接收（不与既有试拼冲突）的线索，因此库内数据始终自洽；
每次查询都用全量线索重新求解，撤销线索后自然得到新结果。
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from typing import Iterator, Optional

from .cracks import CrackEndpoint, CrackSegmentRecord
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

-- 裂纹段：每块已登记砖最多登记一段（tile 唯一）
CREATE TABLE IF NOT EXISTS crack_segments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tile       TEXT NOT NULL UNIQUE,
    edge1      INTEGER CHECK (edge1 IS NULL OR edge1 BETWEEN 1 AND 4),
    percent1   INTEGER CHECK (percent1 IS NULL OR percent1 BETWEEN 1 AND 99),
    edge2      INTEGER CHECK (edge2 IS NULL OR edge2 BETWEEN 1 AND 4),
    percent2   INTEGER CHECK (percent2 IS NULL OR percent2 BETWEEN 1 AND 99),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 已补段：以裂纹段 id 为准，段随段号永存，拆组/合组不影响完工进度
CREATE TABLE IF NOT EXISTS repaired_segments (
    segment_id INTEGER PRIMARY KEY,
    repaired_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def get_db_path() -> str:
    return DEFAULT_DB_PATH


@contextmanager
def connect(db_path: Optional[str] = None) -> Iterator[sqlite3.Connection]:
    path = db_path or DEFAULT_DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # FastAPI 同步路由经 anyio 线程池调度，依赖生成器可能在与建连不同的工作线程收尾，
    # 故关闭同线程校验；请求内对连接始终串行使用，无并发访问。
    conn = sqlite3.connect(path, check_same_thread=False)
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


# ------------------------------------------------------------- 直接照片定位

def direct_photo_map(conn: sqlite3.Connection) -> dict[str, tuple[int, int, int]]:
    """直接登记了照片线索的砖 -> (row, col, up_edge)。

    库内同砖照片彼此一致（冲突照片入库时已被退回），取最小 id 一条即可。
    """
    rows = conn.execute(
        "SELECT tile, row, col, up_edge FROM photo_clues GROUP BY tile ORDER BY MIN(id)"
    ).fetchall()
    return {row["tile"]: (row["row"], row["col"], row["up_edge"]) for row in rows}


# ------------------------------------------------------------- 裂纹段

def find_crack_segment_by_tile(
    conn: sqlite3.Connection, tile: str
) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM crack_segments WHERE tile = ?", (tile,)
    ).fetchone()


def find_crack_segment_by_id(
    conn: sqlite3.Connection, segment_id: int
) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM crack_segments WHERE id = ?", (segment_id,)
    ).fetchone()


def insert_crack_segment(
    conn: sqlite3.Connection,
    tile: str,
    endpoint1: Optional[CrackEndpoint],
    endpoint2: Optional[CrackEndpoint],
) -> int:
    cur = conn.execute(
        "INSERT INTO crack_segments (tile, edge1, percent1, edge2, percent2)"
        " VALUES (?, ?, ?, ?, ?)",
        (
            tile,
            endpoint1.edge if endpoint1 else None,
            endpoint1.percent if endpoint1 else None,
            endpoint2.edge if endpoint2 else None,
            endpoint2.percent if endpoint2 else None,
        ),
    )
    return int(cur.lastrowid)


def delete_crack_segment(conn: sqlite3.Connection, segment_id: int) -> bool:
    conn.execute("DELETE FROM repaired_segments WHERE segment_id = ?", (segment_id,))
    cur = conn.execute("DELETE FROM crack_segments WHERE id = ?", (segment_id,))
    return cur.rowcount > 0


def load_crack_segments(conn: sqlite3.Connection) -> list[CrackSegmentRecord]:
    rows = conn.execute("SELECT * FROM crack_segments ORDER BY id").fetchall()

    def ep(edge, percent) -> Optional[CrackEndpoint]:
        if edge is None or percent is None:
            return None
        return CrackEndpoint(edge=edge, percent=percent)

    return [
        CrackSegmentRecord(
            id=row["id"],
            tile=row["tile"],
            endpoint1=ep(row["edge1"], row["percent1"]),
            endpoint2=ep(row["edge2"], row["percent2"]),
        )
        for row in rows
    ]


# ------------------------------------------------------------- 已补段

def load_repaired_ids(conn: sqlite3.Connection) -> set[int]:
    return {
        row["segment_id"]
        for row in conn.execute("SELECT segment_id FROM repaired_segments")
    }


def mark_repaired(conn: sqlite3.Connection, segment_ids: list[int]) -> list[int]:
    """登记已补段，返回本次新标记的段号（原本已补的不计）。"""
    existing = load_repaired_ids(conn)
    newly: list[int] = []
    for segment_id in segment_ids:
        if segment_id not in existing:
            conn.execute(
                "INSERT INTO repaired_segments (segment_id) VALUES (?)", (segment_id,)
            )
            newly.append(segment_id)
    return newly

