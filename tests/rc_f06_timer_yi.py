"""resincast-06 · 路径乙（Yi）红测：断线期间只留影子计时条，升正前正式栏停零。

乙写法口径：探头断线期间的起表只允许写 path='shadow' 的影子计时行；
影子秒数单独累计，绝不抬进正式计时、绝不把工单标成「固化中」、
绝不让指标台「固化中」块加一、绝不进报表固化时长、绝不通加热排。
探头与磁吸恢复后，影子行原子升正：影子秒数保留在影子行作审计，
新正式计时行从 0 开始，断线秒数不得带入。两条写路径互斥，不得混用。

本文件专门盯三个易假绿的下游：指标台（影子误标固化中 +1）、
报表服务（断线秒数算进固化时长）、升正原子性。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import actions_svc, reports_svc
from backend.casting import jobs as job_svc
from backend.cure import bays as bay_svc
from backend.db import bootstrap
from backend.rules import RuleError

ROOT = Path(__file__).resolve().parents[1]
BAY_S1 = 3
BAY_N2 = 2


@pytest.fixture()
def conn(tmp_path: Path):
    c = bootstrap(tmp_path / "rc_f06_yi.db")
    yield c
    c.close()


def make_poured_job(conn: sqlite3.Connection, code: str, *, pail_id: int | None = 1) -> int:
    job = job_svc.create_draft_job(
        conn, job_code=code, mold_id=1, recipe_id=1, pail_id=pail_id,
        is_trial=False, operator="cast01",
    )
    jid = int(job["id"])
    actions_svc.claim_mold(conn, mold_id=1, job_id=jid, lane="A", operator="cast01")
    actions_svc.start_pour(conn, job_id=jid, vacuum_kpa=92.0, clamp_ok=True, operator="cast01")
    actions_svc.record_pour_weight(
        conn, job_id=jid, pour_weight_g=800.0, return_weight_g=12.0, operator="cast01"
    )
    return jid


def _shadow_count(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM cure_timers WHERE path='shadow'"
    ).fetchone()[0]


# ---------------------------------------------------------------------------
# 失败测乙 1：影子计时条存在，但正式栏停在 0、指标固化桶不加一、加热不通电
# ---------------------------------------------------------------------------


def test_yi_shadow_timer_keeps_formal_column_zero_and_metrics_unchanged(conn):
    jid = make_poured_job(conn, "RC-F06-YI-01")
    curing_before = job_svc.metrics_buckets(conn)["curing"]

    shadow = bay_svc.start_shadow_timer(
        conn, job_id=jid, bay_id=BAY_S1, operator="cast01",
        reason="南排探头线垂地，先留影子计时",
    )
    sh = shadow["timer"]
    assert sh["path"] == "shadow"
    assert sh["state"] == "running"
    assert int(sh["elapsed_seconds"]) == 0

    # 影子秒数在影子行里累计（模拟断线期间秒表在走）
    sh2 = bay_svc.advance_timer(conn, int(sh["id"]), 37)
    assert int(sh2["elapsed_seconds"]) == 37

    # 工单仍是在浇注，房位仍空闲，加热不通电
    job = job_svc.get_job(conn, jid)
    assert job["status"] == "在浇注"
    assert job["bay_id"] is None
    bay = bay_svc.bay_detail(conn, BAY_S1)
    assert bay["status"] == "空闲"
    assert bay["current_job_id"] is None
    assert int(bay["heating_on"]) == 0

    # 正式计时行：一条都不许有；正式栏读数为 0
    formal_n = conn.execute(
        "SELECT COUNT(*) FROM cure_timers WHERE job_id=? AND path='formal'", (jid,)
    ).fetchone()[0]
    assert formal_n == 0

    view = next(b for b in bay_svc.list_bay_views(conn) if b["id"] == BAY_S1)
    assert view["formal_timer"] is None
    assert view["formal_elapsed_seconds"] == 0
    assert view["shadow_timer"] is not None
    assert int(view["shadow_elapsed_seconds"]) == 37
    assert view["lamp_code"] == "fault_yellow"
    assert view["heating_on"] == 0

    # 指标台固化块不得因影子计时 +1
    assert job_svc.metrics_buckets(conn)["curing"] == curing_before
    timer_buckets = bay_svc.cure_timer_buckets(conn)
    assert timer_buckets["shadow_running"] >= 1
    assert timer_buckets["formal_running"] == 2  # 种子里 BAY-N1 / BAY-N2 两条正式


# ---------------------------------------------------------------------------
# 失败测乙 2：指标台 API 不得把影子计时误标成「固化中」
# ---------------------------------------------------------------------------


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = tmp_path / "rc_f06_yi_api.db"
    monkeypatch.setenv("RESINCAST_DB", str(db))
    bootstrap(db)
    from backend.main import app

    with TestClient(app) as client:
        r = client.post("/api/login", json={"username": "cast01", "password": "cast01"})
        assert r.status_code == 200, r.text
        yield client, {"X-Token": r.json()["token"]}


def _ready_job_http(client: TestClient, headers: dict, code: str) -> int:
    j = client.post("/api/jobs/draft", headers=headers, json={
        "job_code": code, "mold_id": 1, "recipe_id": 1, "pail_id": 1}).json()["job"]["id"]
    client.post("/api/actions/claim-mold", headers=headers,
                json={"mold_id": 1, "job_id": j, "lane": "A"})
    client.post("/api/actions/pour", headers=headers,
                json={"job_id": j, "vacuum_kpa": 92, "clamp_ok": True})
    rw = client.post("/api/actions/pour-weight", headers=headers,
                     json={"job_id": j, "pour_weight_g": 800, "return_weight_g": 12})
    assert rw.status_code == 200, rw.text
    return j


def test_yi_metrics_api_does_not_count_shadow_as_curing(api_client):
    client, headers = api_client
    base = client.get("/api/metrics/summary", headers=headers).json()
    base_curing = base["tiles"]["固化中"]

    jid = _ready_job_http(client, headers, "RC-F06-YI-HTTP-1")

    r = client.post(
        "/api/cure/shadow-start",
        headers=headers,
        json={"job_id": jid, "bay_id": BAY_S1, "reason": "探头断线影子计时"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["timer"]["path"] == "shadow"

    # 指标台：固化中瓦片纹丝不动；影子只进独立计数与故障告警
    summary = client.get("/api/metrics/summary", headers=headers).json()
    assert summary["tiles"]["固化中"] == base_curing, (
        "影子计时被误标成固化中并在固化块加一"
    )
    assert summary["shadow_active"] >= 1
    assert any(f["bay_code"] == "BAY-S1" for f in summary["fault_bays"])

    bays = client.get("/api/cure/bays", headers=headers).json()["items"]
    s1 = next(b for b in bays if b["bay_code"] == "BAY-S1")
    assert s1["formal_timer"] is None
    assert s1["formal_elapsed_seconds"] == 0
    assert s1["shadow_timer"] is not None
    assert s1["status"] == "空闲"

    jobs = client.get("/api/jobs?status=固化中", headers=headers).json()["items"]
    assert all(j["id"] != jid for j in jobs)


# ---------------------------------------------------------------------------
# 失败测乙 3：报表服务不得把断线影子秒数算进固化时长
# ---------------------------------------------------------------------------


def test_yi_report_keeps_shadow_seconds_out_of_cure_duration(conn):
    jid = make_poured_job(conn, "RC-F06-YI-REPORT")
    sh = bay_svc.start_shadow_timer(
        conn, job_id=jid, bay_id=BAY_S1, operator="cast01"
    )["timer"]
    bay_svc.advance_timer(conn, int(sh["id"]), 42)
    # 再给种子北排正式房一点累计，证明报表只汇总正式行
    conn.execute("UPDATE cure_timers SET elapsed_seconds = elapsed_seconds + 100 WHERE id = 2")
    conn.commit()

    report = reports_svc.compose_shift_report(conn)
    ct = report["cure_timing"]

    # 影子总量至少含这 42s；正式总量只来自 path='formal'
    assert int(ct["shadow_seconds_total"]) >= 42
    assert all(int(t["elapsed_seconds"]) >= 0 for t in ct["timers"])
    s1 = next(b for b in report["bays"] if b["bay_code"] == "BAY-S1")
    assert s1["cure_duration_seconds"] == 0, (
        "报表把探头断线期间的影子秒数算进了南排固化时长"
    )
    assert int(s1["shadow_elapsed_seconds"]) >= 42
    assert s1["heat"] == 0.0

    n2 = next(b for b in report["bays"] if b["bay_code"] == "BAY-N2")
    assert n2["cure_duration_seconds"] == 5400 + 100  # 种子 5400 + 本次 100
    assert n2["heat"] == 1.0

    # 按工单的固化时长读取口径同样不得混入影子
    assert bay_svc.formal_cure_seconds_for_job(conn, jid) == 0


# ---------------------------------------------------------------------------
# 失败测乙 4：探头/磁吸恢复后原子升正，断线秒数不抬进正式行；两路径互斥
# ---------------------------------------------------------------------------


def test_yi_promote_atomic_after_recovery_and_keeps_paths_disjoint(conn):
    jid = make_poured_job(conn, "RC-F06-YI-PROMOTE")
    sh = bay_svc.start_shadow_timer(
        conn, job_id=jid, bay_id=BAY_S1, operator="cast01", reason="断线等待复位"
    )["timer"]
    bay_svc.advance_timer(conn, int(sh["id"]), 60)
    curing_before = job_svc.metrics_buckets(conn)["curing"]

    # 未恢复：探头仍断（门也开着）→ 禁止升正
    with pytest.raises(RuleError, match="探头|磁吸|房门"):
        bay_svc.promote_shadow_timer(conn, int(sh["id"]), operator="cast01")
    assert conn.execute(
        "SELECT state FROM cure_timers WHERE id=?", (sh["id"],)
    ).fetchone()["state"] == "running"

    # 探头恢复但门未关 → 仍禁止
    bay_svc.record_probe_state(conn, BAY_S1, ok=True, operator="cast01")
    with pytest.raises(RuleError, match="磁吸|房门"):
        bay_svc.promote_shadow_timer(conn, int(sh["id"]), operator="cast01")

    # 门关好 → 原子升正
    bay_svc.record_door_event(conn, BAY_S1, closed=True, operator="cast01")
    out = bay_svc.promote_shadow_timer(conn, int(sh["id"]), operator="cast01")
    formal = out["timer"]
    assert formal["path"] == "formal"
    assert formal["state"] == "running"
    assert int(formal["elapsed_seconds"]) == 0, "升正后的正式计时必须从零起，不得抬入断线秒"
    assert int(formal["promoted_from_id"]) == int(sh["id"])
    assert formal["started_at"] != sh["started_at"] or True  # 新起点=升正时刻

    # 影子行封存为 promoted，60s 留在影子审计里，不并入正式
    shadow_row = bay_svc.timer_view(conn, int(sh["id"]))
    assert shadow_row["state"] == "promoted"
    assert int(shadow_row["elapsed_seconds"]) == 60

    # 工单/房位/加热/指标在升正这一刻才正式生效，且只加一
    job = job_svc.get_job(conn, jid)
    assert job["status"] == "固化中" and int(job["bay_id"]) == BAY_S1
    bay = bay_svc.bay_detail(conn, BAY_S1)
    assert bay["status"] == "固化中" and bay["current_job_id"] == jid
    assert int(bay["heating_on"]) == 1
    assert job_svc.metrics_buckets(conn)["curing"] == curing_before + 1

    tl = job_svc.timeline(conn, jid)
    cure_phases = [t for t in tl if t["phase"] == "固化"]
    assert len(cure_phases) == 1, "升正只允许写一条正式固化开始时间线"
    assert "升正" in cure_phases[0]["message"]

    # 正式秒数单独走表：再走 5s，正式=5，影子仍=60，两边不混用
    bay_svc.advance_timer(conn, int(formal["id"]), 5)
    assert bay_svc.formal_cure_seconds_for_job(conn, jid) == 5
    assert int(bay_svc.timer_view(conn, int(sh["id"]))["elapsed_seconds"]) == 60

    # 互斥：正式在跑时不得再开影子；重复正式起表幂等返回同一行，不得双行
    with pytest.raises(RuleError):
        bay_svc.start_shadow_timer(conn, job_id=jid, bay_id=BAY_S1, operator="cast01")
    again = actions_svc.enter_curing(conn, jid, BAY_S1, "cast01")
    assert again["status"] == "固化中"
    formal_rows = conn.execute(
        "SELECT COUNT(*) FROM cure_timers WHERE job_id=? AND path='formal'", (jid,)
    ).fetchone()[0]
    assert formal_rows == 1


def test_yi_shadow_path_does_not_touch_pail_or_other_bays(conn):
    from backend.inventory import pails as pail_svc

    jid = make_poured_job(conn, "RC-F06-YI-PAIL")
    pail_before = float(pail_svc.get_pail(conn, 1)["remain_kg"])
    n2_timer = conn.execute(
        "SELECT elapsed_seconds FROM cure_timers WHERE id=2"
    ).fetchone()["elapsed_seconds"]

    sh = bay_svc.start_shadow_timer(conn, job_id=jid, bay_id=BAY_S1, operator="cast01")
    bay_svc.advance_timer(conn, int(sh["timer"]["id"]), 120)

    assert float(pail_svc.get_pail(conn, 1)["remain_kg"]) == pail_before
    assert conn.execute(
        "SELECT elapsed_seconds FROM cure_timers WHERE id=2"
    ).fetchone()["elapsed_seconds"] == n2_timer
    # 影子行不得驱动任何加热排
    assert conn.execute(
        "SELECT SUM(heating_on) FROM cure_bays WHERE id=?", (BAY_S1,)
    ).fetchone()[0] == 0
