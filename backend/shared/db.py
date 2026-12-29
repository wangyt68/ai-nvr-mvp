"""SQLite 连接与引擎工厂（WAL + foreign_keys ON，对齐 MVP-03 关键提醒）。

PRAGMA foreign_keys 为连接级开关，每次新建连接（含 SQLAlchemy connect 事件）
必须显式执行 PRAGMA foreign_keys=ON，否则外键不生效。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_DB_PATH = os.environ.get("NVR_DB", "project/backend/nvr.db")

PRAGMAS = (
    "PRAGMA journal_mode = WAL;",
    "PRAGMA foreign_keys = ON;",
    "PRAGMA busy_timeout = 5000;",
    "PRAGMA synchronous = NORMAL;",
    "PRAGMA temp_store = MEMORY;",
)


def apply_pragmas(con: sqlite3.Connection) -> None:
    for stmt in PRAGMAS:
        con.execute(stmt)


def connect(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """原生 sqlite3 连接（row_factory=Row，自动应用 PRAGMA）。"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    apply_pragmas(con)
    return con


def init_db(db_path: str = DEFAULT_DB_PATH, sql_file: str | None = None) -> int:
    """执行 database.sql 建库（幂等），返回执行语句数。"""
    if sql_file is None:
        sql_file = str(
            Path(__file__).resolve().parents[2] / "sql" / "database.sql"
        )
    con = connect(db_path)
    try:
        script = Path(sql_file).read_text(encoding="utf-8")
        con.executescript(script)
        con.commit()
        return len(script.split(";"))
    finally:
        con.close()


def make_engine(db_path: str = DEFAULT_DB_PATH):
    """SQLAlchemy 2 引擎，connect 事件显式开启 foreign_keys。"""
    from sqlalchemy import create_engine, event

    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        for stmt in PRAGMAS:
            cursor.execute(stmt)
        cursor.close()

    return engine
