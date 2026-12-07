"""班组报表与汇总导出（只读）。

resincast-06 口径：报表里的「固化时长」只允许汇总 ``cure_timers.path='formal'``
的正式计时行；探头断线期间的影子秒数（path='shadow'）单列审计，绝不算进
固化时长。房位热力只认「正式计时在跑 + 探头好 + 磁吸闭合 + 加热通电」。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from backend.casting import jobs as job_svc


def daily_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    buckets = job_svc.metrics_buckets(conn)
    trials = conn.execute(
        "SELECT COUNT(*) FROM casting_jobs WHERE is_trial = 1"
    ).fetchone()[0]
    scrap = conn.execute(
        "SELECT COUNT(*) FROM casting_jobs WHERE status IN ('整模报废','影子隔离')"
    ).fetchone()[0]
    return {
        "buckets": buckets,
        "trial_jobs": int(trials),
        "scrap_or_shadow": int(scrap),
    }


def mold_utilization(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT m.mold_code, m.status, COUNT(c.id) AS claim_count
        FROM molds m
        LEFT JOIN mold_claims c ON c.mold_id = m.id
        GROUP BY m.id
        ORDER BY claim_count DESC
        """
    ).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]


def pail_turnover(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT pail_code, gross_kg, remain_kg,
               ROUND(100.0 * remain_kg / gross_kg, 1) AS remain_pct
        FROM resin_pails
        ORDER BY remain_pct ASC
        """
    ).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]


def cure_timing_report(conn: sqlite3.Connection) -> dict[str, Any]:
    """正式/影子计时分列：断线秒数不得抬进正式固化时长。"""
    rows = conn.execute(
        """
        SELECT t.id, t.bay_id, b.bay_code, b.zone, t.job_id, j.job_code,
               t.path, t.state, t.started_at, t.ended_at, t.elapsed_seconds,
               t.promoted_from_id, t.operator, t.note
        FROM cure_timers t
        JOIN cure_bays b ON b.id = t.bay_id
        JOIN casting_jobs j ON j.id = t.job_id
        ORDER BY t.id ASC
        """
    ).fetchall()
    timers = [{k: r[k] for k in r.keys()} for r in rows]

    def _sum(path: str) -> int:
        return int(
            conn.execute(
                "SELECT COALESCE(SUM(elapsed_seconds), 0) FROM cure_timers WHERE path = ?",
                (path,),
            ).fetchone()[0]
        )

    per_bay: dict[int, dict[str, int]] = {}
    for t in timers:
        slot = per_bay.setdefault(
            int(t["bay_id"]), {"formal_seconds": 0, "shadow_seconds": 0}
        )
        if t["path"] == "formal":
            slot["formal_seconds"] += int(t["elapsed_seconds"] or 0)
        else:
            slot["shadow_seconds"] += int(t["elapsed_seconds"] or 0)

    bay_rows = conn.execute("SELECT id, bay_code FROM cure_bays ORDER BY id").fetchall()
    bays = [
        {
            "bay_id": int(r["id"]),
            "bay_code": r["bay_code"],
            **per_bay.get(int(r["id"]), {"formal_seconds": 0, "shadow_seconds": 0}),
        }
        for r in bay_rows
    ]
    return {
        "timers": timers,
        "formal_seconds_total": _sum("formal"),
        "shadow_seconds_total": _sum("shadow"),
        "bays": bays,
    }


def bay_heatmap(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    timing = {
        int(b["bay_id"]): b
        for b in cure_timing_report(conn)["bays"]
    }
    rows = conn.execute(
        """
        SELECT bay_code, zone, status, probe_ok, target_c,
               door_closed, heating_on
        FROM cure_bays ORDER BY zone, bay_code
        """
    ).fetchall()
    out = []
    for r in rows:
        row = {k: r[k] for k in r.keys()}
        bay_id = conn.execute(
            "SELECT id FROM cure_bays WHERE bay_code = ?", (r["bay_code"],)
        ).fetchone()[0]
        t = timing.get(int(bay_id), {"formal_seconds": 0, "shadow_seconds": 0})
        row["cure_duration_seconds"] = int(t["formal_seconds"])
        row["formal_elapsed_seconds"] = int(t["formal_seconds"])
        row["shadow_elapsed_seconds"] = int(t["shadow_seconds"])
        probe_ok = int(r["probe_ok"]) == 1
        door_closed = int(r["door_closed"]) == 1
        heating_on = int(r["heating_on"]) == 1
        # 加热排只在「正式固化运行 + 探头有读数 + 磁吸闭合 + 通电」时出热力；
        # 探头断线/门开一律 0.0，影子计时绝不产生热力。
        if not probe_ok or not door_closed:
            row["heat"] = 0.0
        elif r["status"] == "固化中" and heating_on:
            row["heat"] = 1.0
        else:
            row["heat"] = 0.2
        out.append(row)
    return out


def compose_shift_report(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "summary": daily_summary(conn),
        "molds": mold_utilization(conn),
        "pails": pail_turnover(conn),
        "bays": bay_heatmap(conn),
        "cure_timing": cure_timing_report(conn),
    }
