"""resincast-06 · 路径甲（Jia）红测：温控探头断 / 房门磁吸开 → 正式起表整段事务退回。

事故锚点：南排 BAY-S1（probe_ok=0，target_c=38，温度无读数，房门磁吸开着，
黄灯亮）探头线垂在地上，秒表却从零走秒，黄灯被当成已起固化。

甲写法口径：固化起表与探头完好（含房门磁吸闭合）放进同一数据库事务；
门禁不过则整段退回——工单不得改成「固化中」、正式计时行零改、房位不得转
「固化中」、加热排不得通电、工单时间线不得多出「固化开始」、料桶余量不得变。
拒绝原因必须落库成「拒条」并能从固化页数据面读出，而不是只在接口里回一句。

本文件同时盯住：房门磁吸日志、北排 BAY-N2（40℃ 正常房）不受南排连带、
须知口诀不能替代探头读数、固化页/工单页/指标台的前端契约。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import actions_svc, ref_catalog
from backend.casting import jobs as job_svc
from backend.cure import bays as bay_svc
from backend.cure import telemetry as cure_telemetry
from backend.db import bootstrap
from backend.inventory import pails as pail_svc
from backend.rules import RuleError

ROOT = Path(__file__).resolve().parents[1]
BAY_S1 = 3  # fixtures/seed.json：南排，target 38，probe_ok=0，door_closed=0
BAY_N2 = 2  # 北排，target 40，正常房


# ---------------------------------------------------------------------------
# 夹具与场景装配
# ---------------------------------------------------------------------------


@pytest.fixture()
def conn(tmp_path: Path):
    db = tmp_path / "rc_f06_jia.db"
    c = bootstrap(db)
    yield c
    c.close()


def make_poured_job(
    conn: sqlite3.Connection,
    code: str,
    *,
    mold_id: int = 1,
    recipe_id: int = 1,
    pail_id: int | None = 1,
    weight_g: float = 800.0,
) -> int:
    """建档 → 占模 → 开浇注 → 记重量，回到「可进固化」的在浇注工单。"""
    job = job_svc.create_draft_job(
        conn,
        job_code=code,
        mold_id=mold_id,
        recipe_id=recipe_id,
        pail_id=pail_id,
        is_trial=False,
        operator="cast01",
    )
    jid = int(job["id"])
    actions_svc.claim_mold(
        conn, mold_id=mold_id, job_id=jid, lane="A", operator="cast01"
    )
    actions_svc.start_pour(
        conn, job_id=jid, vacuum_kpa=92.0, clamp_ok=True, operator="cast01"
    )
    actions_svc.record_pour_weight(
        conn,
        job_id=jid,
        pour_weight_g=weight_g,
        return_weight_g=12.0,
        operator="cast01",
    )
    return jid


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }


# ---------------------------------------------------------------------------
# 失败测甲 1：BAY-S1 探头无效仍起表 —— 盯固化房位服务/动作写口的正式计时行
# ---------------------------------------------------------------------------


def test_jia_bay_s1_dead_probe_formal_start_writes_zero_formal_effect(conn):
    jid = make_poured_job(conn, "RC-F06-JIA-01")
    pail_before = float(pail_svc.get_pail(conn, 1)["remain_kg"])
    curing_before = job_svc.metrics_buckets(conn)["curing"]

    bay_before = bay_svc.bay_detail(conn, BAY_S1)
    assert int(bay_before["probe_ok"]) == 0
    assert int(bay_before.get("door_closed", 1)) == 0  # 房门磁吸仍开着
    assert bay_before["target_c"] == 38.0

    # 房门磁吸日志必须能通读：S1 最近一条是 open
    door_rows = bay_svc.door_log(conn, BAY_S1)
    assert any(r["state"] == "open" for r in door_rows), "缺少南排房门磁吸开启日志"

    # 动作写口服务的起表函数：甲路径必须在同一事务内被探头/磁吸闸拦下
    with pytest.raises(RuleError) as exc:
        actions_svc.enter_curing(conn, jid, BAY_S1, "cast01")
    reason = str(exc.value)
    assert "探头" in reason, f"拒绝原因必须点明探头，实际：{reason}"
    assert "磁吸" in reason or "房门" in reason, f"门开着也必须写进拒绝原因：{reason}"

    # —— 甲口径：整段退回，正式计时行零改 ——
    job_after = job_svc.get_job(conn, jid)
    assert job_after["status"] == "在浇注", (
        f"探头断线起表不得把工单改成固化中，实际 {job_after['status']}"
    )
    assert job_after["bay_id"] is None, "被拒起表不得回写工单房位"

    bay_after = bay_svc.bay_detail(conn, BAY_S1)
    assert bay_after["status"] == "空闲"
    assert bay_after["current_job_id"] is None
    assert int(bay_after.get("heating_on", 0)) == 0, "探头断线不得给加热排通电"

    assert "cure_timers" in _table_names(conn), "缺少正式/影子计时行表 cure_timers"
    timer_rows = conn.execute(
        "SELECT * FROM cure_timers WHERE bay_id = ? OR job_id = ?",
        (BAY_S1, jid),
    ).fetchall()
    assert len(timer_rows) == 0, f"断线房不得写下任何计时行，实际 {len(timer_rows)} 行"

    tl_phases = [(t["phase"], t["message"]) for t in job_svc.timeline(conn, jid)]
    assert not any(phase == "固化" for phase, _ in tl_phases), (
        f"时间线不得多出正式固化开始行：{tl_phases}"
    )
    assert not any("固化开始" in msg or "进入固化计时" in msg for _, msg in tl_phases)

    room_events = conn.execute(
        "SELECT COUNT(*) FROM pour_events WHERE job_id = ? AND event_type = '固化入房'",
        (jid,),
    ).fetchone()[0]
    assert room_events == 0, "被拒起表不得写固化入房事件"

    # 料桶不得为这次没热量的停留减树脂
    pail_after = float(pail_svc.get_pail(conn, 1)["remain_kg"])
    assert pail_after == pail_before, (
        f"假起表不得扣减料桶余量：{pail_before} -> {pail_after}"
    )

    # 指标台固化桶不得加一
    assert job_svc.metrics_buckets(conn)["curing"] == curing_before

    # 拒条必须落库（固化页据此展示，而不是只靠接口报错）
    assert "cure_start_rejections" in _table_names(conn)
    rej = conn.execute(
        "SELECT * FROM cure_start_rejections WHERE bay_id = ? ORDER BY id",
        (BAY_S1,),
    ).fetchall()
    assert len(rej) >= 1
    rej_reason = rej[-1]["reason"]
    assert "探头" in rej_reason
    assert "磁吸" in rej_reason or "房门" in rej_reason


def test_jia_probe_reading_is_blank_and_yellow_is_fault(conn):
    """黄灯亮 + 目标 38 度但温度无读数：遥测旁路必须给出空读数与故障态。"""
    live = cure_telemetry.all_live(conn)
    s1 = next(b for b in live if b["bay_id"] == BAY_S1)
    assert s1["probe_ok"] is False
    assert s1["live_c"] is None, "探头断线时实时温度必须为空白，不得编造读数"
    with pytest.raises(RuleError, match="探头"):
        cure_telemetry.reading_for_bay(conn, BAY_S1)

    view = next(b for b in bay_svc.list_bay_views(conn) if b["id"] == BAY_S1)
    assert view["lamp_code"] == "fault_yellow"
    assert "黄" in view["lamp_text"] and "故障" in view["lamp_text"]
    assert view["live_c"] is None
    assert view["formal_elapsed_seconds"] == 0
    assert view["heating_on"] == 0


# ---------------------------------------------------------------------------
# 失败测甲 2：磁吸 / 探头双闸分别生效，恢复后才允许正式起表
# ---------------------------------------------------------------------------


def test_jia_door_and_probe_gates_each_block_and_recover(conn):
    jid = make_poured_job(conn, "RC-F06-JIA-02")

    # 初始：探头断 + 门开 → 拒绝（上面已覆盖），这里先把门关上，探头仍断
    bay_svc.record_door_event(conn, BAY_S1, closed=True, operator="cast01", note="关门")
    bay = bay_svc.bay_detail(conn, BAY_S1)
    assert int(bay["door_closed"]) == 1
    with pytest.raises(RuleError, match="探头"):
        actions_svc.enter_curing(conn, jid, BAY_S1, "cast01")
    assert job_svc.get_job(conn, jid)["status"] == "在浇注"

    # 探头接好但门重新打开 → 仍须拒绝，原因落在磁吸
    bay_svc.record_probe_state(conn, BAY_S1, ok=True, operator="cast01", note="重插探头")
    bay_svc.record_door_event(conn, BAY_S1, closed=False, operator="cast01", note="磁吸弹开")
    with pytest.raises(RuleError, match="磁吸|房门"):
        actions_svc.enter_curing(conn, jid, BAY_S1, "cast01")
    assert job_svc.get_job(conn, jid)["status"] == "在浇注"
    assert conn.execute(
        "SELECT COUNT(*) FROM cure_timers WHERE bay_id=?", (BAY_S1,)
    ).fetchone()[0] == 0

    # 两项都恢复 → 甲路径成功，正式计时行从零开始，加热通电
    bay_svc.record_door_event(conn, BAY_S1, closed=True, operator="cast01", note="关门落锁")
    result = actions_svc.enter_curing(conn, jid, BAY_S1, "cast01")
    assert result["status"] == "固化中"
    view = next(b for b in bay_svc.list_bay_views(conn) if b["id"] == BAY_S1)
    assert view["status"] == "固化中"
    assert int(view["heating_on"]) == 1
    assert view["lamp_code"] == "run_green"
    assert view["formal_timer"] is not None
    assert view["formal_timer"]["path"] == "formal"
    assert int(view["formal_timer"]["elapsed_seconds"]) == 0


# ---------------------------------------------------------------------------
# 失败测甲 3：北排 BAY-N2 40℃ 正常房不得被南排假起表带乱
# ---------------------------------------------------------------------------


def test_jia_north_bay_n2_running_40c_is_isolated_from_south_failure(conn):
    n2_before = bay_svc.bay_detail(conn, BAY_N2)
    assert n2_before["target_c"] == 40.0
    assert int(n2_before["probe_ok"]) == 1
    assert n2_before["status"] == "固化中"  # 种子里北排 40℃ 正常房在跑
    n2_timer = conn.execute(
        "SELECT * FROM cure_timers WHERE bay_id=? AND path='formal' AND state='running'",
        (BAY_N2,),
    ).fetchone()
    assert n2_timer is not None
    elapsed_before = int(n2_timer["elapsed_seconds"])
    started_before = n2_timer["started_at"]

    # 南排发起一次被拒的起表
    jid = make_poured_job(conn, "RC-F06-JIA-NORTH")
    with pytest.raises(RuleError):
        actions_svc.enter_curing(conn, jid, BAY_S1, "cast01")

    # 北排计时行原样：id / 起点 / 累计秒数都不被南排事件改动
    n2_timer_after = conn.execute(
        "SELECT * FROM cure_timers WHERE id=?", (n2_timer["id"],)
    ).fetchone()
    assert n2_timer_after["started_at"] == started_before
    assert int(n2_timer_after["elapsed_seconds"]) == elapsed_before
    n2_after = bay_svc.bay_detail(conn, BAY_N2)
    assert n2_after["status"] == "固化中"
    assert int(n2_after["heating_on"]) == 1

    live_n2 = cure_telemetry.reading_for_bay(conn, BAY_N2)
    assert live_n2["probe_ok"] is True
    assert abs(live_n2["live_c"] - 40.3) < 0.01  # 40 + 0.8 偏移 - 0.5

    from backend import reports_svc

    report = reports_svc.compose_shift_report(conn)
    n2_heat = next(b for b in report["bays"] if b["bay_code"] == "BAY-N2")
    assert n2_heat["heat"] == 1.0
    assert n2_heat["cure_duration_seconds"] == elapsed_before
    s1_heat = next(b for b in report["bays"] if b["bay_code"] == "BAY-S1")
    assert s1_heat["heat"] == 0.0
    assert s1_heat["cure_duration_seconds"] == 0


# ---------------------------------------------------------------------------
# 失败测甲 4：须知只有复位口诀，不能代替探头有读数
# ---------------------------------------------------------------------------


def test_jia_handbook_mantra_does_not_substitute_for_probe_reading(conn):
    sections = ref_catalog.handbook_sections()
    mantra = [
        s for s in sections
        if "复位口诀" in (s["title"] + s["body"]) and "探头" in (s["title"] + s["body"])
    ]
    assert mantra, "须知页必须提供探头复位口诀"
    text = mantra[0]["title"] + mantra[0]["body"]
    assert "读数" in text, "口诀必须落到「以温度读数回显为准」"

    # 即便班组把口诀背熟/读完须知，BAY-S1 探头状态与读数仍无效，闸仍关闭
    assert int(bay_svc.bay_detail(conn, BAY_S1)["probe_ok"]) == 0
    blockers = bay_svc.gate_blockers(bay_svc.bay_detail(conn, BAY_S1))
    assert any("探头" in b for b in blockers)
    with pytest.raises(RuleError):
        actions_svc.enter_curing(
            conn, make_poured_job(conn, "RC-F06-JIA-BOOK"), BAY_S1, "cast01"
        )


# ---------------------------------------------------------------------------
# 失败测甲 5：HTTP 全链路 —— 黄灯/空白温度/工单仍在浇注/拒条可读，三处同抓
# ---------------------------------------------------------------------------


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = tmp_path / "rc_f06_jia_api.db"
    monkeypatch.setenv("RESINCAST_DB", str(db))
    bootstrap(db)
    from backend.main import app

    with TestClient(app) as client:
        r = client.post(
            "/api/login", json={"username": "cast01", "password": "cast01"}
        )
        assert r.status_code == 200, r.text
        headers = {"X-Token": r.json()["token"]}
        yield client, headers, db


def _api_ready_job(client: TestClient, headers: dict, code: str) -> int:
    r = client.post(
        "/api/jobs/draft",
        headers=headers,
        json={
            "job_code": code,
            "mold_id": 1,
            "recipe_id": 1,
            "pail_id": 1,
            "is_trial": False,
        },
    )
    assert r.status_code == 200, r.text
    jid = r.json()["job"]["id"]
    assert client.post(
        "/api/actions/claim-mold",
        headers=headers,
        json={"mold_id": 1, "job_id": jid, "lane": "A"},
    ).status_code == 200
    assert client.post(
        "/api/actions/pour",
        headers=headers,
        json={"job_id": jid, "vacuum_kpa": 92, "clamp_ok": True},
    ).status_code == 200
    rw = client.post(
        "/api/actions/pour-weight",
        headers=headers,
        json={"job_id": jid, "pour_weight_g": 800.0, "return_weight_g": 12.0},
    )
    assert rw.status_code == 200, rw.text
    return jid


def test_jia_http_three_signals_caught_together(api_client):
    client, headers, db = api_client
    base_curing = client.get("/api/metrics/summary", headers=headers).json()["tiles"][
        "固化中"
    ]

    jid = _api_ready_job(client, headers, "RC-F06-JIA-HTTP-1")

    # 按起表：接口必须 400 且原因点明探头/磁吸（不是 200 假成功）
    r = client.post(
        "/api/actions/enter-cure", headers=headers, json={"job_id": jid, "bay_id": BAY_S1}
    )
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert "探头" in err and ("磁吸" in err or "房门" in err)

    # 信号一：固化页房位视图 —— 黄灯故障 + 温度空白 + 正式计时 0 + 拒条
    bays = client.get("/api/cure/bays", headers=headers).json()["items"]
    s1 = next(b for b in bays if b["bay_code"] == "BAY-S1")
    assert not s1["probe_ok"]  # JSON 中为 0
    assert not s1["door_closed"]
    assert s1["live_c"] is None, "固化页温度必须空白"
    assert s1["lamp_code"] == "fault_yellow"
    assert s1["formal_elapsed_seconds"] == 0
    assert s1["heating_on"] == 0
    assert s1["last_rejection"] is not None
    assert "探头" in s1["last_rejection"]["reason"]

    rej = client.get(
        f"/api/cure/rejections?bay_id={BAY_S1}", headers=headers
    ).json()["items"]
    assert len(rej) >= 1 and "探头" in rej[0]["reason"]
    door = client.get(
        f"/api/cure/door-log?bay_id={BAY_S1}", headers=headers
    ).json()["items"]
    assert any(d["state"] == "open" for d in door)

    # 信号二：工单页 —— 该工单仍在浇注，绝不能显示固化中；时间线无固化开始
    jobs = client.get("/api/jobs?status=固化中", headers=headers).json()["items"]
    assert all(j["id"] != jid for j in jobs), "工单页不得把被拒工单列为固化中"
    detail = client.get(f"/api/jobs/{jid}", headers=headers).json()
    assert detail["job"]["status"] == "在浇注"
    assert not any(t["phase"] == "固化" for t in detail["timeline"])

    # 信号三：指标台 —— 固化中块不得加一；故障房位必须上告警条
    summary = client.get("/api/metrics/summary", headers=headers).json()
    assert summary["tiles"]["固化中"] == base_curing
    assert any(f["bay_code"] == "BAY-S1" for f in summary["fault_bays"])

    # 料桶页余量：真实浇注扣 0.8kg（132.5 -> 131.7），假起表不得再扣
    pails = client.get("/api/inventory/pails", headers=headers).json()["items"]
    pail1 = next(p for p in pails if p["pail_code"] == "PAIL-A01")
    assert abs(float(pail1["remain_kg"]) - 131.7) < 0.01

    # 直接开库复核服务端落账（防共享连接假象）
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    try:
        assert c.execute(
            "SELECT COUNT(*) FROM cure_timers WHERE bay_id=?", (BAY_S1,)
        ).fetchone()[0] == 0
        assert c.execute(
            "SELECT status FROM casting_jobs WHERE id=?", (jid,)
        ).fetchone()["status"] == "在浇注"
        assert c.execute(
            "SELECT heating_on FROM cure_bays WHERE id=?", (BAY_S1,)
        ).fetchone()["heating_on"] == 0
    finally:
        c.close()


# ---------------------------------------------------------------------------
# 前端五页契约（无浏览器环境下的源码契约 + node 语法检查由 CI/人工执行）
# ---------------------------------------------------------------------------


def test_jia_frontend_contract_for_cure_jobs_metrics_pages():
    cure_js = (ROOT / "frontend/js/views/cure_desk.js").read_text(encoding="utf-8")
    metric_js = (ROOT / "frontend/js/views/metric_dashboard.js").read_text(encoding="utf-8")
    jobs_js = (ROOT / "frontend/js/views/jobs_desk.js").read_text(encoding="utf-8")
    app_js = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
    api_js = (ROOT / "frontend/js/api.js").read_text(encoding="utf-8")

    # 固化页：拒条面板、黄灯故障、温度空白兜底、正式/影子计时列、起表动作
    for marker in ("拒条", "fault_yellow", "lamp_text", "live_c", "formal_elapsed",
                   "shadow_elapsed", "start-cure", "rejections"):
        assert marker in cure_js, f"cure_desk.js 缺少契约标记 {marker}"
    assert "—" in cure_js  # 温度/计时空白兜底

    # 指标台：故障房位告警条 + 影子不计入固化中
    for marker in ("faultBays", "故障", "shadow"):
        assert marker in metric_js, f"metric_dashboard.js 缺少 {marker}"

    # 工单页：房位列 + 时间线展开（两列对得上）
    assert "bay_code" in jobs_js
    assert "/api/jobs/" in jobs_js or "jobDetail" in api_js

    # 应用层与 API 层：新写口接线
    for marker in ("shadowStart", "promoteShadow", "setDoor", "setProbe",
                  "cureRejections", "submitCure"):
        assert marker in api_js + app_js, f"前端接线缺少 {marker}"
