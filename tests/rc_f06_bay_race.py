"""resincast-06 · 争用失败测：两名固化工对南排断线房 BAY-S1 同时起表。

题面锚点（旧实现的假绿）：两个请求都在房位探头闸上抛错、HTTP 都回 400，
但旧 `actions_svc.enter_curing` 在过闸「之前」就已把各自工单 commit 成
「固化中」并写入「固化开始」时间线——于是两名工人对同一间断线房
「无锁双双成功」（以正式落账效果论）。

本文件的断言不看接口返回的成败，而看并发结束后的数据库正式效果：
- 断线房：两次起表都必须被拒，cure_timers 正式行 0、两工单仍在浇注、
  房位空闲且加热断电、拒条恰好两条、料桶不动；
- 健康房（另建 BAY-RACE-N，40℃）：双路争抢必须原子地只允许一个赢家，
  输家被房位占用闸拒绝，不得出现两条正式计时行。
- 另含 TestClient 双线程 HTTP 决斗，与 scripts/race_rc_f06_probe_duel.py 同构。
"""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import actions_svc
from backend.casting import jobs as job_svc
from backend.cure import bays as bay_svc
from backend.db import bootstrap
from backend.inventory import pails as pail_svc
from backend.rules import RuleError

BAY_S1 = 3


def _open_worker_conn(db: Path) -> sqlite3.Connection:
    c = sqlite3.connect(str(db), check_same_thread=False, timeout=15.0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=15000")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _setup_two_jobs(db: Path) -> tuple[int, int, dict[int, float]]:
    """在主连接里装好两张可进固化的工单（分别占 MOLD-A-01 / MOLD-B-02）。"""
    conn = bootstrap(db)
    try:
        jid_a = job_svc.create_draft_job(
            conn, job_code="RC-F06-RACE-A", mold_id=1, recipe_id=1,
            pail_id=1, is_trial=False, operator="worker-a",
        )["id"]
        actions_svc.claim_mold(conn, mold_id=1, job_id=jid_a, lane="A", operator="worker-a")
        actions_svc.start_pour(conn, job_id=jid_a, vacuum_kpa=92.0, clamp_ok=True, operator="worker-a")
        actions_svc.record_pour_weight(
            conn, job_id=jid_a, pour_weight_g=800.0, return_weight_g=10.0, operator="worker-a"
        )

        jid_b = job_svc.create_draft_job(
            conn, job_code="RC-F06-RACE-B", mold_id=2, recipe_id=2,
            pail_id=2, is_trial=False, operator="worker-b",
        )["id"]
        actions_svc.claim_mold(conn, mold_id=2, job_id=jid_b, lane="B", operator="worker-b")
        actions_svc.start_pour(conn, job_id=jid_b, vacuum_kpa=90.0, clamp_ok=True, operator="worker-b")
        actions_svc.record_pour_weight(
            conn, job_id=jid_b, pour_weight_g=1200.0, return_weight_g=20.0, operator="worker-b"
        )
        pails_before = {
            1: float(pail_svc.get_pail(conn, 1)["remain_kg"]),
            2: float(pail_svc.get_pail(conn, 2)["remain_kg"]),
        }
        return int(jid_a), int(jid_b), pails_before
    finally:
        conn.close()


def _duel_broken_s1(db: Path, jid_a: int, jid_b: int):
    """两条独立连接 + 屏障并发对 BAY-S1 起表，返回 [(worker, outcome, detail)]。"""
    results: list[tuple[str, str, str]] = []
    barrier = threading.Barrier(2)

    def worker(name: str, jid: int) -> None:
        c = _open_worker_conn(db)
        try:
            barrier.wait(timeout=10)
            try:
                actions_svc.enter_curing(c, jid, BAY_S1, name)
                results.append((name, "ok", "未抛错"))
            except RuleError as e:
                results.append((name, "rule", str(e)))
            except Exception as e:  # noqa: BLE001 - 争用期任何异常都要留证
                results.append((name, "error", f"{type(e).__name__}: {e}"))
        finally:
            c.close()

    t1 = threading.Thread(target=worker, args=("worker-a", jid_a))
    t2 = threading.Thread(target=worker, args=("worker-b", jid_b))
    t1.start(); t2.start()
    t1.join(timeout=30); t2.join(timeout=30)
    assert not t1.is_alive() and not t2.is_alive(), "并发起表线程超时未结束"
    return results


def test_race_two_workers_duel_broken_south_bay_all_rejected_no_double_effect(tmp_path: Path):
    db = tmp_path / "rc_f06_race.db"
    jid_a, jid_b, pails_before = _setup_two_jobs(db)

    results = _duel_broken_s1(db, jid_a, jid_b)
    print("\n[race S1 duel results]", results)

    # 两名工人的起表都必须被业务闸拒绝（而不是一个成功一个失败）
    assert len(results) == 2
    for name, kind, detail in results:
        assert kind == "rule", f"{name} 对断线房起表必须被 RuleError 拒绝，实际 {kind}: {detail}"
        assert "探头" in detail or "磁吸" in detail or "房门" in detail, detail

    c = _open_worker_conn(db)
    try:
        # 正式计时行：断线房零行（旧实现无表时这里直接红）
        assert c.execute(
            "SELECT COUNT(*) FROM cure_timers WHERE bay_id=?", (BAY_S1,)
        ).fetchone()[0] == 0
        # 两张工单都必须仍在浇注、未绑房
        for jid in (jid_a, jid_b):
            row = c.execute(
                "SELECT status, bay_id FROM casting_jobs WHERE id=?", (jid,)
            ).fetchone()
            assert row["status"] == "在浇注", f"工单 {jid} 被并发假起表改成 {row['status']}"
            assert row["bay_id"] is None
            tl = c.execute(
                "SELECT phase FROM job_timeline WHERE job_id=? AND phase='固化'", (jid,)
            ).fetchall()
            assert len(tl) == 0, f"工单 {jid} 时间线出现固化开始"
            ev = c.execute(
                "SELECT COUNT(*) FROM pour_events WHERE job_id=? AND event_type='固化入房'",
                (jid,),
            ).fetchone()[0]
            assert ev == 0
        # 房位保持空闲、探头断、门开、加热断
        bay = c.execute("SELECT * FROM cure_bays WHERE id=?", (BAY_S1,)).fetchone()
        assert bay["status"] == "空闲"
        assert bay["current_job_id"] is None
        assert int(bay["probe_ok"]) == 0
        assert int(bay["door_closed"]) == 0
        assert int(bay["heating_on"]) == 0
        # 两条拒条各归各的工人（拒条可见且可审计）
        rejs = c.execute(
            "SELECT operator, reason FROM cure_start_rejections WHERE bay_id=? ORDER BY id",
            (BAY_S1,),
        ).fetchall()
        assert len(rejs) == 2, [tuple(r) for r in rejs]
        assert {r["operator"] for r in rejs} == {"worker-a", "worker-b"}
        # 料桶余量不因决斗变化
        for pid, before in pails_before.items():
            after = float(
                c.execute("SELECT remain_kg FROM resin_pails WHERE id=?", (pid,)).fetchone()[
                    "remain_kg"
                ]
            )
            assert abs(after - before) < 1e-6, f"料桶 {pid} 余量被并发假起表改动"
    finally:
        c.close()


def test_race_healthy_bay_concurrent_claim_has_single_winner(tmp_path: Path):
    """健康房双路争抢：原子条件更新保证恰好一个正式赢家。"""
    db = tmp_path / "rc_f06_race_healthy.db"
    conn = bootstrap(db)
    try:
        cur = conn.execute(
            """
            INSERT INTO cure_bays (bay_code, zone, probe_ok, target_c, status,
                                    current_job_id, door_closed, heating_on)
            VALUES ('BAY-RACE-N', '北排', 1, 40.0, '空闲', NULL, 1, 0)
            """
        )
        race_bay_id = int(cur.lastrowid)
        jid_a = job_svc.create_draft_job(
            conn, job_code="RC-F06-RACE-HA", mold_id=1, recipe_id=1, pail_id=1,
            is_trial=False, operator="wa",
        )["id"]
        actions_svc.claim_mold(conn, mold_id=1, job_id=jid_a, lane="A", operator="wa")
        actions_svc.start_pour(conn, job_id=jid_a, vacuum_kpa=92, clamp_ok=True, operator="wa")
        actions_svc.record_pour_weight(
            conn, job_id=jid_a, pour_weight_g=700, return_weight_g=8, operator="wa"
        )
        jid_b = job_svc.create_draft_job(
            conn, job_code="RC-F06-RACE-HB", mold_id=2, recipe_id=2, pail_id=2,
            is_trial=False, operator="wb",
        )["id"]
        actions_svc.claim_mold(conn, mold_id=2, job_id=jid_b, lane="B", operator="wb")
        actions_svc.start_pour(conn, job_id=jid_b, vacuum_kpa=90, clamp_ok=True, operator="wb")
        actions_svc.record_pour_weight(
            conn, job_id=jid_b, pour_weight_g=900, return_weight_g=10, operator="wb"
        )
        conn.commit()
    finally:
        conn.close()

    outcomes: list[tuple[str, str]] = []
    barrier = threading.Barrier(2)

    def worker(name: str, jid: int) -> None:
        c = _open_worker_conn(db)
        try:
            barrier.wait(timeout=10)
            try:
                bay_svc.start_formal_cure(c, job_id=int(jid), bay_id=race_bay_id, operator=name)
                outcomes.append((name, "ok"))
            except RuleError as e:
                outcomes.append((name, f"rule:{e}"))
            except Exception as e:  # noqa: BLE001
                outcomes.append((name, f"error:{type(e).__name__}:{e}"))
        finally:
            c.close()

    t1 = threading.Thread(target=worker, args=("wa", jid_a))
    t2 = threading.Thread(target=worker, args=("wb", jid_b))
    t1.start(); t2.start(); t1.join(30); t2.join(30)

    oks = [n for n, k in outcomes if k == "ok"]
    rejects = [(n, k) for n, k in outcomes if k != "ok"]
    print("\n[race healthy results]", outcomes)
    assert len(oks) == 1, f"健康房双路争抢必须恰好一个赢家，结果 {outcomes}"
    assert len(rejects) == 1
    assert "占用" in rejects[0][1] or "状态" in rejects[0][1]

    c = _open_worker_conn(db)
    try:
        bay = c.execute(
            "SELECT status, current_job_id, heating_on FROM cure_bays WHERE id=?",
            (race_bay_id,),
        ).fetchone()
        assert bay["status"] == "固化中"
        assert int(bay["heating_on"]) == 1
        winner_job = bay["current_job_id"]
        assert winner_job in (int(jid_a), int(jid_b))
        formal_rows = c.execute(
            "SELECT job_id, COUNT(*) n FROM cure_timers WHERE bay_id=? AND path='formal' "
            "GROUP BY job_id",
            (race_bay_id,),
        ).fetchall()
        assert len(formal_rows) == 1 and formal_rows[0]["n"] == 1
        winner_status = c.execute(
            "SELECT status FROM casting_jobs WHERE id=?", (winner_job,)
        ).fetchone()["status"]
        assert winner_status == "固化中"
        loser = int(jid_b) if winner_job == int(jid_a) else int(jid_a)
        loser_row = c.execute(
            "SELECT status, bay_id FROM casting_jobs WHERE id=?", (loser,)
        ).fetchone()
        assert loser_row["status"] == "在浇注" and loser_row["bay_id"] is None
    finally:
        c.close()


def test_race_http_duel_against_broken_s1_via_testclient(tmp_path: Path, monkeypatch):
    """HTTP 层双请求决斗（与 scripts/race_rc_f06_probe_duel.py 同构）。"""
    db = tmp_path / "rc_f06_race_http.db"
    monkeypatch.setenv("RESINCAST_DB", str(db))
    _seed_conn = bootstrap(db)
    # 种子里 MOLD-B-02(last_job_id=2) 上一张工单待脱模且未点检，
    # 会触发「脱模未点检禁开下一模」闸；本决斗只验证探头争用，先补齐点检。
    _seed_conn.execute("UPDATE casting_jobs SET demold_checked = 1 WHERE id = 2")
    _seed_conn.commit()
    _seed_conn.close()
    from backend.main import app

    with TestClient(app) as client:
        token = client.post(
            "/api/login", json={"username": "cast01", "password": "cast01"}
        ).json()["token"]
        h = {"X-Token": token}

        def ready(code: str, mold: int, recipe: int, pail: int, weight: float) -> int:
            jid = client.post("/api/jobs/draft", headers=h, json={
                "job_code": code, "mold_id": mold, "recipe_id": recipe, "pail_id": pail,
            }).json()["job"]["id"]
            assert client.post("/api/actions/claim-mold", headers=h,
                               json={"mold_id": mold, "job_id": jid, "lane": "A"}).status_code == 200
            assert client.post("/api/actions/pour", headers=h,
                               json={"job_id": jid, "vacuum_kpa": 92, "clamp_ok": True}).status_code == 200
            rw = client.post("/api/actions/pour-weight", headers=h,
                             json={"job_id": jid, "pour_weight_g": weight, "return_weight_g": 10})
            assert rw.status_code == 200, rw.text
            return jid

        jid_a = ready("RC-F06-RACE-HTTP-A", 1, 1, 1, 800)
        jid_b = ready("RC-F06-RACE-HTTP-B", 2, 2, 2, 1200)
        barrier = threading.Barrier(2)

        def fire(jid: int) -> tuple[int, str]:
            barrier.wait(timeout=10)
            r = client.post(
                "/api/actions/enter-cure", headers=h, json={"job_id": jid, "bay_id": BAY_S1}
            )
            return r.status_code, r.json().get("error", "")

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(fire, jid_a)
            fut_b = pool.submit(fire, jid_b)
            ra = fut_a.result(timeout=30)
            rb = fut_b.result(timeout=30)

        print("\n[race http duel]", ra, rb)
        assert ra[0] == 400 and "探头" in ra[1]
        assert rb[0] == 400 and "探头" in rb[1]

        c = sqlite3.connect(str(db))
        c.row_factory = sqlite3.Row
        try:
            assert c.execute(
                "SELECT COUNT(*) FROM cure_timers WHERE bay_id=?", (BAY_S1,)
            ).fetchone()[0] == 0
            for jid in (jid_a, jid_b):
                assert c.execute(
                    "SELECT status FROM casting_jobs WHERE id=?", (jid,)
                ).fetchone()["status"] == "在浇注"
            assert c.execute(
                "SELECT heating_on FROM cure_bays WHERE id=?", (BAY_S1,)
            ).fetchone()["heating_on"] == 0
        finally:
            c.close()
