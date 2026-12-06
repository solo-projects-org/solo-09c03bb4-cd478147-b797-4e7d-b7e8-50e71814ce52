"""SQLite 持久化层：试验、管段（表号/起终节点/标定倍率）、轮次、读数、节点补水、退回日志。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from flask import current_app, g

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "circulating_water.db"

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS experiment (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    conclusion  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS segment (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id INTEGER NOT NULL REFERENCES experiment(id) ON DELETE CASCADE,
    meter_no      TEXT NOT NULL,
    start_node    TEXT NOT NULL,
    end_node      TEXT NOT NULL,
    cal_num       INTEGER NOT NULL CHECK (cal_num > 0),
    cal_den       INTEGER NOT NULL CHECK (cal_den > 0),
    sort_order    INTEGER NOT NULL DEFAULT 0,
    UNIQUE (experiment_id, meter_no)
);

CREATE TABLE IF NOT EXISTS round (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id INTEGER NOT NULL REFERENCES experiment(id) ON DELETE CASCADE,
    round_no      INTEGER NOT NULL,
    source        TEXT NOT NULL DEFAULT 'manual',  -- csv / manual
    filename      TEXT NOT NULL DEFAULT '',
    csv_text      TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (experiment_id, round_no)
);

CREATE TABLE IF NOT EXISTS reading (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id   INTEGER NOT NULL REFERENCES round(id) ON DELETE CASCADE,
    segment_id INTEGER NOT NULL REFERENCES segment(id) ON DELETE CASCADE,
    liters     INTEGER NOT NULL CHECK (liters >= 0),
    UNIQUE (round_id, segment_id)
);

CREATE TABLE IF NOT EXISTS node_makeup (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER NOT NULL REFERENCES round(id) ON DELETE CASCADE,
    node     TEXT NOT NULL,
    liters   INTEGER NOT NULL,  -- 净补水量 = 补水 - 外排，允许为负
    UNIQUE (round_id, node)
);

CREATE TABLE IF NOT EXISTS submission_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id INTEGER NOT NULL REFERENCES experiment(id) ON DELETE CASCADE,
    round_no      INTEGER,
    filename      TEXT NOT NULL DEFAULT '',
    action        TEXT NOT NULL,   -- csv_accepted / csv_replaced / csv_rejected / manual_saved / manual_rejected / round_deleted
    status        TEXT NOT NULL,   -- accepted / rejected / info
    reason        TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_segment_exp ON segment(experiment_id);
CREATE INDEX IF NOT EXISTS idx_round_exp ON round(experiment_id);
CREATE INDEX IF NOT EXISTS idx_reading_round ON reading(round_id);
CREATE INDEX IF NOT EXISTS idx_makeup_round ON node_makeup(round_id);
CREATE INDEX IF NOT EXISTS idx_log_exp ON submission_log(experiment_id);
"""


def db_path() -> Path:
    path = Path(current_app.config["DB_PATH"])
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(str(db_path()), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc: BaseException | None = None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db(path: str | Path | None = None) -> None:
    """直接按路径初始化（供种子脚本/测试在无 app 上下文时使用）。"""
    p = Path(path) if path is not None else DEFAULT_DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def init_app(app: Any) -> None:
    app.teardown_appcontext(close_db)


# ---------------------------------------------------------------------------
# 查询辅助
# ---------------------------------------------------------------------------

def get_experiment(conn: sqlite3.Connection, exp_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM experiment WHERE id = ?", (exp_id,)).fetchone()


def list_experiments(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM experiment ORDER BY id ASC"
    ).fetchall()


def list_segments(conn: sqlite3.Connection, exp_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM segment WHERE experiment_id = ? ORDER BY sort_order, id",
        (exp_id,),
    ).fetchall()


def list_rounds(conn: sqlite3.Connection, exp_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM round WHERE experiment_id = ? ORDER BY round_no ASC",
        (exp_id,),
    ).fetchall()


def get_round(conn: sqlite3.Connection, round_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM round WHERE id = ?", (round_id,)).fetchone()


def get_round_by_no(conn: sqlite3.Connection, exp_id: int, round_no: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM round WHERE experiment_id = ? AND round_no = ?",
        (exp_id, round_no),
    ).fetchone()


def load_round_data(conn: sqlite3.Connection, round_row: sqlite3.Row):
    from .balance import RoundData

    readings = conn.execute(
        "SELECT segment_id, liters FROM reading WHERE round_id = ?", (round_row["id"],)
    ).fetchall()
    makeups = conn.execute(
        "SELECT node, liters FROM node_makeup WHERE round_id = ?", (round_row["id"],)
    ).fetchall()
    return RoundData(
        id=round_row["id"],
        round_no=round_row["round_no"],
        readings={r["segment_id"]: r["liters"] for r in readings},
        makeup={r["node"]: r["liters"] for r in makeups},
    )


def load_segments_objects(conn: sqlite3.Connection, exp_id: int):
    from .balance import Segment

    return [Segment.from_row(r) for r in list_segments(conn, exp_id)]


def load_rounds_objects(conn: sqlite3.Connection, exp_id: int):
    rounds = list_rounds(conn, exp_id)
    return [load_round_data(conn, r) for r in rounds]


def add_log(conn: sqlite3.Connection, exp_id: int, action: str, status: str,
            reason: str = "", round_no: int | None = None, filename: str = "") -> None:
    conn.execute(
        "INSERT INTO submission_log (experiment_id, round_no, filename, action, status, reason)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (exp_id, round_no, filename, action, status, reason),
    )


def list_logs(conn: sqlite3.Connection, exp_id: int, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM submission_log WHERE experiment_id = ?"
        " ORDER BY id DESC LIMIT ?",
        (exp_id, limit),
    ).fetchall()
