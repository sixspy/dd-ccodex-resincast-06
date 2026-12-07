"""SQLite  schema、迁移与种子导入。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.config import FIXTURES, db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  password TEXT NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resin_recipes (
  id INTEGER PRIMARY KEY,
  recipe_code TEXT NOT NULL UNIQUE,
  resin_type TEXT NOT NULL,
  hardener_pct REAL NOT NULL,
  filler_pct REAL NOT NULL,
  mix_minutes INTEGER NOT NULL,
  note TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS resin_pails (
  id INTEGER PRIMARY KEY,
  pail_code TEXT NOT NULL UNIQUE,
  recipe_id INTEGER NOT NULL REFERENCES resin_recipes(id),
  batch_lot TEXT NOT NULL,
  gross_kg REAL NOT NULL,
  remain_kg REAL NOT NULL,
  opened_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT '在库',
  location TEXT DEFAULT 'A区'
);

CREATE TABLE IF NOT EXISTS molds (
  id INTEGER PRIMARY KEY,
  mold_code TEXT NOT NULL UNIQUE,
  cavity_name TEXT NOT NULL,
  clamp_sensor_ok INTEGER NOT NULL DEFAULT 1,
  vacuum_line_ok INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT '空闲',
  last_job_id INTEGER DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS mold_claims (
  id INTEGER PRIMARY KEY,
  mold_id INTEGER NOT NULL REFERENCES molds(id),
  job_id INTEGER NOT NULL,
  lane TEXT NOT NULL,
  claimed_by TEXT NOT NULL,
  claimed_at TEXT NOT NULL,
  released_at TEXT DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS cure_bays (
  id INTEGER PRIMARY KEY,
  bay_code TEXT NOT NULL UNIQUE,
  zone TEXT NOT NULL,
  probe_ok INTEGER NOT NULL DEFAULT 1,
  target_c REAL NOT NULL,
  status TEXT NOT NULL DEFAULT '空闲',
  current_job_id INTEGER DEFAULT NULL,
  door_closed INTEGER NOT NULL DEFAULT 1,
  heating_on INTEGER NOT NULL DEFAULT 0
);

-- 房位传感器日志：房门磁吸（door_magnetic: open/closed）与温控探头
-- （temperature_probe: ok/broken，可带 reading_c）的审计流水。
CREATE TABLE IF NOT EXISTS bay_sensor_log (
  id INTEGER PRIMARY KEY,
  bay_id INTEGER NOT NULL REFERENCES cure_bays(id),
  sensor TEXT NOT NULL,
  state TEXT NOT NULL,
  reading_c REAL DEFAULT NULL,
  detail TEXT DEFAULT '',
  recorded_at TEXT NOT NULL,
  operator TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sensor_log_bay ON bay_sensor_log(bay_id, sensor, id);

-- 房门磁吸日志的专用只读视图（题面「房门磁吸日志」读取面）。
CREATE VIEW IF NOT EXISTS bay_door_log AS
  SELECT id, bay_id, state, recorded_at, operator, detail AS note
  FROM bay_sensor_log
  WHERE sensor = 'door_magnetic';

-- 固化计时行：path='formal' 为甲路径正式计时（指标/报表只认它）；
-- path='shadow' 为乙路径断线影子计时，升正后 formal 行从 0 起算。
CREATE TABLE IF NOT EXISTS cure_timers (
  id INTEGER PRIMARY KEY,
  bay_id INTEGER NOT NULL REFERENCES cure_bays(id),
  job_id INTEGER NOT NULL REFERENCES casting_jobs(id),
  path TEXT NOT NULL DEFAULT 'formal',
  state TEXT NOT NULL DEFAULT 'running',
  started_at TEXT NOT NULL,
  last_tick_at TEXT NOT NULL,
  ended_at TEXT DEFAULT '',
  elapsed_seconds INTEGER NOT NULL DEFAULT 0,
  promoted_from_id INTEGER DEFAULT NULL,
  operator TEXT DEFAULT '',
  note TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_cure_timers_job ON cure_timers(job_id, path, state);
CREATE INDEX IF NOT EXISTS idx_cure_timers_bay ON cure_timers(bay_id, path, state);

-- 起表门禁拒条落库：固化页据此长期展示拒绝原因，而不是只弹一句。
CREATE TABLE IF NOT EXISTS cure_start_rejections (
  id INTEGER PRIMARY KEY,
  bay_id INTEGER NOT NULL REFERENCES cure_bays(id),
  job_id INTEGER,
  path TEXT NOT NULL DEFAULT 'formal',
  reason TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  operator TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_rejections_bay ON cure_start_rejections(bay_id, id);

CREATE TABLE IF NOT EXISTS casting_jobs (
  id INTEGER PRIMARY KEY,
  job_code TEXT NOT NULL UNIQUE,
  mold_id INTEGER NOT NULL REFERENCES molds(id),
  recipe_id INTEGER NOT NULL REFERENCES resin_recipes(id),
  pail_id INTEGER REFERENCES resin_pails(id),
  status TEXT NOT NULL,
  is_trial INTEGER NOT NULL DEFAULT 0,
  pour_weight_g REAL DEFAULT 0,
  return_weight_g REAL DEFAULT 0,
  vacuum_kpa REAL DEFAULT 0,
  clamp_ok INTEGER NOT NULL DEFAULT 0,
  archived INTEGER NOT NULL DEFAULT 0,
  hardness_prefilled INTEGER NOT NULL DEFAULT 0,
  demold_checked INTEGER NOT NULL DEFAULT 0,
  bay_id INTEGER REFERENCES cure_bays(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  operator TEXT DEFAULT '',
  note TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS pour_events (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES casting_jobs(id),
  event_type TEXT NOT NULL,
  detail TEXT DEFAULT '',
  recorded_at TEXT NOT NULL,
  operator TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS hardness_samples (
  id INTEGER PRIMARY KEY,
  sample_code TEXT NOT NULL UNIQUE,
  job_id INTEGER NOT NULL REFERENCES casting_jobs(id),
  shored_hb REAL DEFAULT NULL,
  result TEXT NOT NULL DEFAULT '待检',
  taken_at TEXT NOT NULL,
  resulted_at TEXT DEFAULT '',
  operator TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS release_stamps (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES casting_jobs(id),
  vacuum_stamp INTEGER NOT NULL DEFAULT 0,
  hardness_stamp INTEGER NOT NULL DEFAULT 0,
  stamped_at TEXT DEFAULT '',
  operator TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS job_timeline (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES casting_jobs(id),
  phase TEXT NOT NULL,
  message TEXT NOT NULL,
  at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON casting_jobs(status);
CREATE INDEX IF NOT EXISTS idx_claims_active ON mold_claims(mold_id, active);
CREATE INDEX IF NOT EXISTS idx_bays_status ON cure_bays(status);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: Path | None = None) -> sqlite3.Connection:
    p = path or db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """对旧库补齐 resincast-06 新增列（CREATE TABLE IF NOT EXISTS 不改既有表）。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(cure_bays)").fetchall()}
    if "door_closed" not in cols:
        conn.execute(
            "ALTER TABLE cure_bays ADD COLUMN door_closed INTEGER NOT NULL DEFAULT 1"
        )
    if "heating_on" not in cols:
        conn.execute(
            "ALTER TABLE cure_bays ADD COLUMN heating_on INTEGER NOT NULL DEFAULT 0"
        )


def _insert_user(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO users (id, username, password, display_name, role) VALUES (?,?,?,?,?)",
        (row["id"], row["username"], row["password"], row["display_name"], row["role"]),
    )


def _insert_recipe(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO resin_recipes
        (id, recipe_code, resin_type, hardener_pct, filler_pct, mix_minutes, note)
        VALUES (?,?,?,?,?,?,?)""",
        (
            row["id"],
            row["recipe_code"],
            row["resin_type"],
            row["hardener_pct"],
            row["filler_pct"],
            row["mix_minutes"],
            row.get("note", ""),
        ),
    )


def _insert_pail(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO resin_pails
        (id, pail_code, recipe_id, batch_lot, gross_kg, remain_kg, opened_at, status, location)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            row["id"],
            row["pail_code"],
            row["recipe_id"],
            row["batch_lot"],
            row["gross_kg"],
            row["remain_kg"],
            row["opened_at"],
            row.get("status", "在库"),
            row.get("location", "A区"),
        ),
    )


def _insert_mold(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO molds
        (id, mold_code, cavity_name, clamp_sensor_ok, vacuum_line_ok, status, last_job_id)
        VALUES (?,?,?,?,?,?,?)""",
        (
            row["id"],
            row["mold_code"],
            row["cavity_name"],
            row.get("clamp_sensor_ok", 1),
            row.get("vacuum_line_ok", 1),
            row.get("status", "空闲"),
            row.get("last_job_id"),
        ),
    )


def _insert_bay(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO cure_bays
        (id, bay_code, zone, probe_ok, target_c, status, current_job_id,
         door_closed, heating_on)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            row["id"],
            row["bay_code"],
            row["zone"],
            row.get("probe_ok", 1),
            row["target_c"],
            row.get("status", "空闲"),
            row.get("current_job_id"),
            row.get("door_closed", 1),
            row.get("heating_on", 0),
        ),
    )


def _insert_sensor_log(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO bay_sensor_log
        (id, bay_id, sensor, state, reading_c, detail, recorded_at, operator)
        VALUES (?,?,?,?,?,?,?,?)""",
        (
            row["id"],
            row["bay_id"],
            row["sensor"],
            row["state"],
            row.get("reading_c"),
            row.get("detail", ""),
            row["recorded_at"],
            row.get("operator", ""),
        ),
    )


def _insert_timer(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO cure_timers
        (id, bay_id, job_id, path, state, started_at, last_tick_at, ended_at,
         elapsed_seconds, promoted_from_id, operator, note)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            row["id"],
            row["bay_id"],
            row["job_id"],
            row.get("path", "formal"),
            row.get("state", "running"),
            row["started_at"],
            row.get("last_tick_at", row["started_at"]),
            row.get("ended_at", ""),
            row.get("elapsed_seconds", 0),
            row.get("promoted_from_id"),
            row.get("operator", ""),
            row.get("note", ""),
        ),
    )


def _insert_job(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO casting_jobs
        (id, job_code, mold_id, recipe_id, pail_id, status, is_trial, pour_weight_g,
         return_weight_g, vacuum_kpa, clamp_ok, archived, hardness_prefilled,
         demold_checked, bay_id, created_at, updated_at, operator, note)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            row["id"],
            row["job_code"],
            row["mold_id"],
            row["recipe_id"],
            row.get("pail_id"),
            row["status"],
            row.get("is_trial", 0),
            row.get("pour_weight_g", 0),
            row.get("return_weight_g", 0),
            row.get("vacuum_kpa", 0),
            row.get("clamp_ok", 0),
            row.get("archived", 0),
            row.get("hardness_prefilled", 0),
            row.get("demold_checked", 0),
            row.get("bay_id"),
            row["created_at"],
            row["updated_at"],
            row.get("operator", ""),
            row.get("note", ""),
        ),
    )


def _insert_sample(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO hardness_samples
        (id, sample_code, job_id, shored_hb, result, taken_at, resulted_at, operator)
        VALUES (?,?,?,?,?,?,?,?)""",
        (
            row["id"],
            row["sample_code"],
            row["job_id"],
            row.get("shored_hb"),
            row.get("result", "待检"),
            row["taken_at"],
            row.get("resulted_at", ""),
            row.get("operator", ""),
        ),
    )


def load_seed(conn: sqlite3.Connection, fixture_path: Path | None = None) -> None:
    path = fixture_path or FIXTURES
    if not path.exists():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    for u in data.get("users", []):
        _insert_user(conn, u)
    for r in data.get("resin_recipes", []):
        _insert_recipe(conn, r)
    for p in data.get("resin_pails", []):
        _insert_pail(conn, p)
    for m in data.get("molds", []):
        _insert_mold(conn, m)
    for b in data.get("cure_bays", []):
        _insert_bay(conn, b)
    for s in data.get("bay_sensor_log", []):
        _insert_sensor_log(conn, s)
    for j in data.get("casting_jobs", []):
        _insert_job(conn, j)
    # 计时行外键指向 casting_jobs，必须在工单入库之后再装
    for t in data.get("cure_timers", []):
        _insert_timer(conn, t)
    for s in data.get("hardness_samples", []):
        _insert_sample(conn, s)
    conn.commit()


def bootstrap(path: Path | None = None) -> sqlite3.Connection:
    conn = connect(path)
    init_schema(conn)
    n = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if n == 0:
        load_seed(conn)
    return conn


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}