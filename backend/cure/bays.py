"""固化房位占用、房门磁吸/探头闸、正式计时行（甲）与影子计时条（乙）。

resincast-06 主链路：「温控探头断禁开固化计时」。

两条写路径严格互斥、口径不混：
  * 甲 ``start_formal_cure``（默认正式起表，动作写口 ``actions_svc.enter_curing``
    走这里）：门禁（探头有读数 + 房门磁吸闭合 + 房位空闲）与
    工单转固化、正式计时行、房位占用、加热通电、时间线/事件在**同一事务**内
    一次提交；门禁不过则只落一条 ``cure_start_rejections`` 拒条并抛
    ``RuleError``，正式效果零写入。房位抢占用条件 UPDATE 原子完成，并发下
    只有一个赢家。
  * 乙 ``start_shadow_timer`` / ``promote_shadow_timer``：探头/磁吸异常期间
    允许登记 ``path='shadow'`` 的影子计时条，影子秒数单独累计；它不改工单
    状态、不占房、不通加热、不进指标固化桶与报表固化时长。传感器恢复后
    ``promote_shadow_timer`` 在同一事务内封存影子行并新建从 0 起的正式行，
    断线秒数永不抬入正式计时。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from backend.casting import jobs as job_svc
from backend.config import JOB_STATUS_CURING, JOB_STATUS_POURING
from backend.db import row_to_dict, utc_now
from backend.rules import RuleError

# 计时行路径 / 状态
PATH_FORMAL = "formal"
PATH_SHADOW = "shadow"
TIMER_RUNNING = "running"
TIMER_PROMOTED = "promoted"
TIMER_STOPPED = "stopped"

# 灯态
LAMP_FAULT_YELLOW = "fault_yellow"
LAMP_RUN_GREEN = "run_green"
LAMP_IDLE_OFF = "idle_off"


# ---------------------------------------------------------------------------
# 只读查询
# ---------------------------------------------------------------------------


def list_bays(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.*, j.job_code
        FROM cure_bays b
        LEFT JOIN casting_jobs j ON j.id = b.current_job_id
        ORDER BY b.bay_code
        """
    ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def bay_detail(conn: sqlite3.Connection, bay_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM cure_bays WHERE id = ?", (bay_id,)).fetchone()
    if not row:
        raise RuleError("固化房位不存在")
    return row_to_dict(row)  # type: ignore[return-value]


def door_log(
    conn: sqlite3.Connection, bay_id: int | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """房门磁吸日志（bay_door_log 视图，源自 bay_sensor_log）。"""
    if bay_id is None:
        rows = conn.execute(
            "SELECT * FROM bay_door_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM bay_door_log WHERE bay_id = ? ORDER BY id ASC LIMIT ?",
            (bay_id, limit),
        ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def list_rejections(
    conn: sqlite3.Connection, bay_id: int | None = None, limit: int = 20
) -> list[dict[str, Any]]:
    if bay_id is None:
        rows = conn.execute(
            "SELECT * FROM cure_start_rejections ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM cure_start_rejections WHERE bay_id = ? ORDER BY id DESC LIMIT ?",
            (bay_id, limit),
        ).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def timer_view(conn: sqlite3.Connection, timer_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM cure_timers WHERE id = ?", (timer_id,)).fetchone()
    if not row:
        raise RuleError("计时行不存在")
    return row_to_dict(row)  # type: ignore[return-value]


def list_timers(
    conn: sqlite3.Connection,
    *,
    bay_id: int | None = None,
    job_id: int | None = None,
    path: str | None = None,
    state: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM cure_timers WHERE 1=1"
    args: list[Any] = []
    if bay_id is not None:
        sql += " AND bay_id = ?"
        args.append(bay_id)
    if job_id is not None:
        sql += " AND job_id = ?"
        args.append(job_id)
    if path is not None:
        sql += " AND path = ?"
        args.append(path)
    if state is not None:
        sql += " AND state = ?"
        args.append(state)
    sql += " ORDER BY id ASC"
    rows = conn.execute(sql, args).fetchall()
    return [row_to_dict(r) for r in rows]  # type: ignore[misc]


def cure_timer_buckets(conn: sqlite3.Connection) -> dict[str, int]:
    """指标台用计时分桶：只数活动行，影子与正式严格分开。"""
    formal_running = conn.execute(
        "SELECT COUNT(DISTINCT job_id) FROM cure_timers "
        "WHERE path = ? AND state = ?",
        (PATH_FORMAL, TIMER_RUNNING),
    ).fetchone()[0]
    shadow_running = conn.execute(
        "SELECT COUNT(DISTINCT job_id) FROM cure_timers "
        "WHERE path = ? AND state = ?",
        (PATH_SHADOW, TIMER_RUNNING),
    ).fetchone()[0]
    return {
        "formal_running": int(formal_running),
        "shadow_running": int(shadow_running),
    }


def formal_cure_seconds_for_job(conn: sqlite3.Connection, job_id: int) -> int:
    """工单口径的正式固化秒数：只汇总 path='formal'，影子秒永不混入。"""
    total = conn.execute(
        "SELECT COALESCE(SUM(elapsed_seconds), 0) FROM cure_timers "
        "WHERE job_id = ? AND path = ?",
        (job_id, PATH_FORMAL),
    ).fetchone()[0]
    return int(total)


# ---------------------------------------------------------------------------
# 门禁与传感器写入
# ---------------------------------------------------------------------------


def gate_blockers(bay: dict[str, Any]) -> list[str]:
    """返回房位当前阻断正式起表的原因（中文，可直接展示/落拒条）。"""
    blockers: list[str] = []
    if not int(bay.get("probe_ok", 1)):
        blockers.append("温控探头断线、目标温度无读数，禁止开固化计时")
    if not int(bay.get("door_closed", 1)):
        blockers.append("房门磁吸未闭合，禁止开固化计时")
    if bay.get("status") != "空闲" or bay.get("current_job_id"):
        blockers.append(f"固化房位 {bay.get('bay_code', bay.get('id'))} 已被占用")
    return blockers


def record_door_event(
    conn: sqlite3.Connection,
    bay_id: int,
    closed: bool,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    """写一条房门磁吸日志并同步房位当前门态。"""
    bay = bay_detail(conn, bay_id)
    state = "closed" if closed else "open"
    detail = note or ("房门磁吸闭合" if closed else "房门磁吸开启")
    conn.execute(
        """
        INSERT INTO bay_sensor_log
            (bay_id, sensor, state, reading_c, detail, recorded_at, operator)
        VALUES (?, 'door_magnetic', ?, NULL, ?, ?, ?)
        """,
        (bay_id, state, detail, utc_now(), operator or ""),
    )
    conn.execute(
        "UPDATE cure_bays SET door_closed = ? WHERE id = ?",
        (1 if closed else 0, bay_id),
    )
    conn.commit()
    return bay_detail(conn, bay_id)


def record_probe_state(
    conn: sqlite3.Connection,
    bay_id: int,
    ok: bool,
    operator: str,
    note: str = "",
    live_c: float | None = None,
) -> dict[str, Any]:
    """登记探头复位/断线状态（维修动作）；只有 ok=1 且有读数时闸才放行。"""
    bay_detail(conn, bay_id)
    state = "ok" if ok else "broken"
    detail = note or ("温控探头恢复、温度读数回显" if ok else "温控探头断线、读数无效")
    conn.execute(
        """
        INSERT INTO bay_sensor_log
            (bay_id, sensor, state, reading_c, detail, recorded_at, operator)
        VALUES (?, 'temperature_probe', ?, ?, ?, ?, ?)
        """,
        (bay_id, state, live_c, detail, utc_now(), operator or ""),
    )
    conn.execute(
        "UPDATE cure_bays SET probe_ok = ? WHERE id = ?",
        (1 if ok else 0, bay_id),
    )
    conn.commit()
    return bay_detail(conn, bay_id)


def _record_rejection(
    conn: sqlite3.Connection,
    *,
    bay_id: int,
    job_id: int | None,
    path: str,
    reason: str,
    operator: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO cure_start_rejections
            (bay_id, job_id, path, reason, recorded_at, operator)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (bay_id, job_id, path, reason, utc_now(), operator or ""),
    )
    conn.commit()
    return int(cur.lastrowid)


def _claim_bay_atomic(conn: sqlite3.Connection, bay_id: int, job_id: int) -> int:
    """条件 UPDATE 原子抢占：必须空闲、无绑定、探头好、门闭合。返回影响行数。"""
    cur = conn.execute(
        """
        UPDATE cure_bays
           SET status = '固化中', current_job_id = ?, heating_on = 1
         WHERE id = ?
           AND status = '空闲'
           AND current_job_id IS NULL
           AND probe_ok = 1
           AND door_closed = 1
        """,
        (job_id, bay_id),
    )
    return int(cur.rowcount or 0)


def _insert_timer(
    conn: sqlite3.Connection,
    *,
    bay_id: int,
    job_id: int,
    path: str,
    now: str,
    operator: str,
    note: str,
    promoted_from_id: int | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO cure_timers
            (bay_id, job_id, path, state, started_at, last_tick_at, ended_at,
             elapsed_seconds, promoted_from_id, operator, note)
        VALUES (?, ?, ?, ?, ?, ?, '', 0, ?, ?, ?)
        """,
        (
            bay_id,
            job_id,
            path,
            TIMER_RUNNING,
            now,
            now,
            promoted_from_id,
            operator or "",
            note,
        ),
    )
    return int(cur.lastrowid)


# ---------------------------------------------------------------------------
# 甲路径：正式原子起表
# ---------------------------------------------------------------------------


def start_formal_cure(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    bay_id: int,
    operator: str,
    lane: str = "A",
) -> dict[str, Any]:
    """甲写法：起表与探头/磁吸完好同一事务；不过闸则整段退回、正式行零改。"""
    bay = bay_detail(conn, bay_id)
    job = job_svc.get_job(conn, job_id)

    # 幂等/重复起表优先：同工单已有活动正式行时，同房直接返回（双击/重试不造第二行），
    # 异房则拒绝。放在状态闸之前——升正后的工单已是「固化中」，重复按起表应幂等。
    own_formal = conn.execute(
        """
        SELECT * FROM cure_timers
         WHERE job_id = ? AND path = ? AND state = ?
         ORDER BY id DESC LIMIT 1
        """,
        (job_id, PATH_FORMAL, TIMER_RUNNING),
    ).fetchone()
    if own_formal is not None:
        if int(own_formal["bay_id"]) == bay_id:
            return {
                "ok": True,
                "timer": timer_view(conn, int(own_formal["id"])),
                "bay": bay_detail(conn, bay_id),
                "job": job_svc.get_job(conn, job_id),
                "idempotent": True,
            }
        raise RuleError("同工单已在另一固化房位正式计时")

    if job["status"] != JOB_STATUS_POURING:
        raise RuleError(f"须先完成浇注段才能开固化计时（工单当前：{job['status']}）")
    if float(job.get("pour_weight_g") or 0) <= 0:
        raise RuleError("缺少浇注重量，不能开固化计时")

    active_shadow = conn.execute(
        """
        SELECT id FROM cure_timers
         WHERE job_id = ? AND path = ? AND state = ?
        """,
        (job_id, PATH_SHADOW, TIMER_RUNNING),
    ).fetchone()
    if active_shadow is not None:
        raise RuleError(
            "该工单存在未升正的断线影子计时：请先恢复探头与房门磁吸并执行影子升正，"
            "两条写路径不得混用"
        )

    blockers = gate_blockers(bay)
    if blockers:
        reason = "；".join(blockers)
        _record_rejection(
            conn, bay_id=bay_id, job_id=job_id, path=PATH_FORMAL,
            reason=reason, operator=operator,
        )
        raise RuleError(reason)

    now = utc_now()
    try:
        if _claim_bay_atomic(conn, bay_id, job_id) != 1:
            conn.rollback()
            reason = (
                f"固化房位 {bay['bay_code']} 刚被其他工单占用或门禁条件失效，"
                "起表被原子闸拒绝"
            )
            _record_rejection(
                conn, bay_id=bay_id, job_id=job_id, path=PATH_FORMAL,
                reason=reason, operator=operator,
            )
            raise RuleError("固化房位已被其他工单占用或门禁失效，起表被拒绝")

        timer_id = _insert_timer(
            conn,
            bay_id=bay_id,
            job_id=job_id,
            path=PATH_FORMAL,
            now=now,
            operator=operator,
            note=f"甲路径正式起表：{bay['bay_code']} 车道 {lane}，探头有读数、磁吸闭合",
        )
        conn.execute(
            "UPDATE casting_jobs SET status = ?, bay_id = ?, updated_at = ?, operator = ? "
            "WHERE id = ?",
            (JOB_STATUS_CURING, bay_id, now, operator or "", job_id),
        )
        job_svc.append_timeline(
            conn,
            job_id,
            "固化",
            f"正式起表：房位 {bay['bay_code']} 车道 {lane}，正式计时行 #{timer_id} 从零开始"
            "（温控探头有读数、房门磁吸闭合）",
        )
        conn.execute(
            """
            INSERT INTO pour_events (job_id, event_type, detail, recorded_at, operator)
            VALUES (?, '固化入房', ?, ?, ?)
            """,
            (
                job_id,
                f"房位 {bay['bay_code']} 车道 {lane} 正式计时 #{timer_id}",
                now,
                operator or "",
            ),
        )
        conn.commit()
    except RuleError:
        raise
    except Exception:
        conn.rollback()
        raise

    return {
        "ok": True,
        "timer": timer_view(conn, timer_id),
        "bay": bay_detail(conn, bay_id),
        "job": job_svc.get_job(conn, job_id),
    }


def assign_job_to_bay(
    conn: sqlite3.Connection,
    *,
    bay_id: int,
    job_id: int,
    operator: str,
    lane: str = "A",
) -> dict[str, Any]:
    """兼容旧调用面的房位分配：统一委托给甲路径原子起表。"""
    result = start_formal_cure(
        conn, bay_id=bay_id, job_id=job_id, operator=operator, lane=lane
    )
    return result["bay"]


# ---------------------------------------------------------------------------
# 乙路径：影子计时条与原子升正
# ---------------------------------------------------------------------------


def start_shadow_timer(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    bay_id: int,
    operator: str,
    reason: str = "",
) -> dict[str, Any]:
    """乙写法：断线期间只留影子计时条；不升固化、不占房、不通加热。"""
    bay = bay_detail(conn, bay_id)
    job = job_svc.get_job(conn, job_id)
    if job["status"] != JOB_STATUS_POURING:
        raise RuleError("仅在浇注工单可登记影子计时")
    if float(job.get("pour_weight_g") or 0) <= 0:
        raise RuleError("缺少浇注重量，不能登记计时")

    active_formal = conn.execute(
        """
        SELECT id FROM cure_timers
         WHERE job_id = ? AND path = ? AND state = ?
        """,
        (job_id, PATH_FORMAL, TIMER_RUNNING),
    ).fetchone()
    if active_formal is not None:
        raise RuleError("工单已有正式固化计时，不能再开影子计时（两条写路径互斥）")

    existing_shadow = conn.execute(
        """
        SELECT * FROM cure_timers
         WHERE job_id = ? AND path = ? AND state = ?
         ORDER BY id DESC LIMIT 1
        """,
        (job_id, PATH_SHADOW, TIMER_RUNNING),
    ).fetchone()
    if existing_shadow is not None:
        return {
            "ok": True,
            "timer": timer_view(conn, int(existing_shadow["id"])),
            "bay": bay_detail(conn, bay_id),
            "job": job_svc.get_job(conn, job_id),
            "idempotent": True,
        }

    if bay["status"] == "固化中" or bay.get("current_job_id"):
        raise RuleError("固化房位已正式占用，影子计时不得挂入")

    now = utc_now()
    note = reason or "探头/磁吸异常期间的影子计时，秒数不抬入正式计时"
    timer_id = _insert_timer(
        conn,
        bay_id=bay_id,
        job_id=job_id,
        path=PATH_SHADOW,
        now=now,
        operator=operator,
        note=note,
    )
    job_svc.append_timeline(
        conn,
        job_id,
        "影子计时",
        f"房位 {bay['bay_code']}：{note}；影子计时行 #{timer_id} 已登记，"
        "升正前正式计时栏停在 0 秒",
    )
    conn.execute(
        """
        INSERT INTO pour_events (job_id, event_type, detail, recorded_at, operator)
        VALUES (?, '影子计时', ?, ?, ?)
        """,
        (job_id, f"房位 {bay['bay_code']} 影子计时 #{timer_id}：{note}", now, operator or ""),
    )
    conn.commit()
    return {
        "ok": True,
        "timer": timer_view(conn, timer_id),
        "bay": bay_detail(conn, bay_id),
        "job": job_svc.get_job(conn, job_id),
    }


def promote_shadow_timer(
    conn: sqlite3.Connection, timer_id: int, *, operator: str
) -> dict[str, Any]:
    """探头恢复且磁吸闭合后，把影子行原子升正为从 0 起的正式行。"""
    shadow_row = conn.execute(
        "SELECT * FROM cure_timers WHERE id = ?", (timer_id,)
    ).fetchone()
    if shadow_row is None:
        raise RuleError("影子计时行不存在")
    shadow = row_to_dict(shadow_row)
    if shadow["path"] != PATH_SHADOW:
        raise RuleError("只能升正 path='shadow' 的影子计时行")
    if shadow["state"] != TIMER_RUNNING:
        raise RuleError("影子计时行已结束，不能重复升正")

    bay_id = int(shadow["bay_id"])
    job_id = int(shadow["job_id"])
    bay = bay_detail(conn, bay_id)
    job = job_svc.get_job(conn, job_id)

    blockers = gate_blockers(bay)
    if blockers:
        raise RuleError("影子计时升正被拒：" + "；".join(blockers))
    if job["status"] != JOB_STATUS_POURING:
        raise RuleError(f"工单状态已为 {job['status']}，不能升正影子计时")
    existing_formal = conn.execute(
        """
        SELECT id FROM cure_timers
         WHERE job_id = ? AND path = ? AND state = ?
        """,
        (job_id, PATH_FORMAL, TIMER_RUNNING),
    ).fetchone()
    if existing_formal is not None:
        raise RuleError("工单已有正式计时行，无需重复升正")

    now = utc_now()
    shadow_seconds = int(shadow.get("elapsed_seconds") or 0)
    try:
        conn.execute(
            "UPDATE cure_timers SET state = ?, ended_at = ? WHERE id = ?",
            (TIMER_PROMOTED, now, timer_id),
        )
        if _claim_bay_atomic(conn, bay_id, job_id) != 1:
            conn.rollback()
            raise RuleError("升正失败：固化房位原子抢占未成功（可能已被占用）")

        formal_id = _insert_timer(
            conn,
            bay_id=bay_id,
            job_id=job_id,
            path=PATH_FORMAL,
            now=now,
            operator=operator,
            note=(
                f"乙路径影子 #{timer_id} 升正；断线影子 {shadow_seconds}s 仅作审计，"
                "正式秒数从 0 起"
            ),
            promoted_from_id=timer_id,
        )
        conn.execute(
            "UPDATE casting_jobs SET status = ?, bay_id = ?, updated_at = ?, operator = ? "
            "WHERE id = ?",
            (JOB_STATUS_CURING, bay_id, now, operator or "", job_id),
        )
        job_svc.append_timeline(
            conn,
            job_id,
            "固化",
            f"影子计时 #{timer_id}（断线影子 {shadow_seconds} 秒，不抬入正式）"
            f"原子升正为正式计时行 #{formal_id}，正式计时从 0 秒开始；"
            f"房位 {bay['bay_code']} 探头读数与房门磁吸均已恢复",
        )
        conn.execute(
            """
            INSERT INTO pour_events (job_id, event_type, detail, recorded_at, operator)
            VALUES (?, '固化入房', ?, ?, ?)
            """,
            (job_id, f"影子 #{timer_id} 升正 → 正式计时 #{formal_id}，房位 {bay['bay_code']}",
             now, operator or ""),
        )
        conn.commit()
    except RuleError:
        raise
    except Exception:
        conn.rollback()
        raise

    return {
        "ok": True,
        "shadow": timer_view(conn, timer_id),
        "timer": timer_view(conn, formal_id),
        "bay": bay_detail(conn, bay_id),
        "job": job_svc.get_job(conn, job_id),
    }


def advance_timer(conn: sqlite3.Connection, timer_id: int, seconds: int) -> dict[str, Any]:
    """测试/现场拨表：给运行中的计时行累计整数秒（影子与正式各算各的）。"""
    seconds = int(seconds)
    if seconds <= 0:
        raise RuleError("计时增量须为正秒数")
    row = conn.execute("SELECT id, state FROM cure_timers WHERE id = ?", (timer_id,)).fetchone()
    if row is None:
        raise RuleError("计时行不存在")
    if row["state"] != TIMER_RUNNING:
        raise RuleError("已结束的计时行不能继续走秒")
    conn.execute(
        "UPDATE cure_timers SET elapsed_seconds = elapsed_seconds + ? WHERE id = ?",
        (seconds, timer_id),
    )
    conn.commit()
    return timer_view(conn, timer_id)


# ---------------------------------------------------------------------------
# 释放与房位视图模型（固化页/指标台/报表共用）
# ---------------------------------------------------------------------------


def release_bay(conn: sqlite3.Connection, bay_id: int, operator: str) -> dict[str, Any]:
    bay = bay_detail(conn, bay_id)
    now = utc_now()
    conn.execute(
        "UPDATE cure_bays SET status = '空闲', current_job_id = NULL, heating_on = 0 "
        "WHERE id = ?",
        (bay_id,),
    )
    # 房位释放时结算其活动正式计时（影子行不随释放变动）。
    conn.execute(
        """
        UPDATE cure_timers SET state = ?, ended_at = ?
         WHERE bay_id = ? AND path = ? AND state = ?
        """,
        (TIMER_STOPPED, now, bay_id, PATH_FORMAL, TIMER_RUNNING),
    )
    if bay.get("current_job_id"):
        conn.execute(
            """
            INSERT INTO pour_events (job_id, event_type, detail, recorded_at, operator)
            VALUES (?, '固化出房', ?, ?, ?)
            """,
            (bay["current_job_id"], f"释放房位 {bay['bay_code']}", now, operator),
        )
    conn.commit()
    return bay_detail(conn, bay_id)


def list_bay_views(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """固化页/指标台的房位聚合视图：灯态、空白温度、正式/影子计时、最近拒条。"""
    from backend.cure import telemetry as cure_telemetry

    views: list[dict[str, Any]] = []
    for bay in list_bays(conn):
        blockers = gate_blockers(bay)
        probe_ok = int(bay.get("probe_ok", 1)) == 1
        door_closed = int(bay.get("door_closed", 1)) == 1
        if not probe_ok or not door_closed:
            lamp_code, lamp_text = LAMP_FAULT_YELLOW, "黄灯·故障"
        elif bay.get("status") == "固化中" or bay.get("current_job_id"):
            lamp_code, lamp_text = LAMP_RUN_GREEN, "绿灯·固化运行"
        else:
            lamp_code, lamp_text = LAMP_IDLE_OFF, "熄灯·空闲"

        live_c: float | None = None
        try:
            live = cure_telemetry.reading_for_bay(conn, int(bay["id"]))
            live_c = live.get("live_c")
        except RuleError:
            live_c = None

        formal_row = conn.execute(
            """
            SELECT * FROM cure_timers
             WHERE bay_id = ? AND path = ? AND state = ?
             ORDER BY id DESC LIMIT 1
            """,
            (bay["id"], PATH_FORMAL, TIMER_RUNNING),
        ).fetchone()
        shadow_row = conn.execute(
            """
            SELECT * FROM cure_timers
             WHERE bay_id = ? AND path = ? AND state = ?
             ORDER BY id DESC LIMIT 1
            """,
            (bay["id"], PATH_SHADOW, TIMER_RUNNING),
        ).fetchone()
        last_rej = conn.execute(
            "SELECT * FROM cure_start_rejections WHERE bay_id = ? ORDER BY id DESC LIMIT 1",
            (bay["id"],),
        ).fetchone()
        recent = conn.execute(
            "SELECT * FROM cure_start_rejections WHERE bay_id = ? ORDER BY id DESC LIMIT 5",
            (bay["id"],),
        ).fetchall()

        view = dict(bay)
        view.update(
            {
                "lamp_code": lamp_code,
                "lamp_text": lamp_text,
                "gate_blockers": blockers,
                "live_c": live_c,
                "formal_timer": row_to_dict(formal_row),
                "shadow_timer": row_to_dict(shadow_row),
                "formal_elapsed_seconds": int(formal_row["elapsed_seconds"]) if formal_row else 0,
                "shadow_elapsed_seconds": int(shadow_row["elapsed_seconds"]) if shadow_row else 0,
                "last_rejection": row_to_dict(last_rej),
                "recent_rejections": [row_to_dict(r) for r in recent],
            }
        )
        views.append(view)
    return views


def fault_bays(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """指标台故障房位告警：探头断或磁吸开（且没有正式固化在跑）。"""
    out: list[dict[str, Any]] = []
    for v in list_bay_views(conn):
        if v["lamp_code"] == LAMP_FAULT_YELLOW:
            out.append(
                {
                    "bay_id": v["id"],
                    "bay_code": v["bay_code"],
                    "zone": v["zone"],
                    "probe_ok": int(v["probe_ok"]),
                    "door_closed": int(v["door_closed"]),
                    "target_c": v["target_c"],
                    "live_c": v["live_c"],
                    "lamp_text": v["lamp_text"],
                    "reasons": v["gate_blockers"],
                    "last_rejection": v["last_rejection"],
                }
            )
    return out
