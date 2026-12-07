#!/usr/bin/env python3
"""resincast-06 · 南排断线房 BAY-S1 并发双请求决斗脚本。

两名固化工同时对「探头断线 + 房门磁吸开着」的南排 BAY-S1 按起表，
验证主链路规则「温控探头断禁开固化计时」在并发下仍然成立：

  * 两个起表请求都必须被拒绝（HTTP 400 / RuleError）；
  * cure_timers 不得出现 BAY-S1 的正式计时行；
  * 两张工单都必须停在「在浇注」，时间线不得多出固化开始；
  * BAY-S1 保持空闲、heating_on=0；拒条恰好两条且可审计；
  * 料桶余量不被这场没有热量的假起表扣减。

两种模式：
  http   对已启动的 uvicorn 服务发真实并发双请求（默认
         http://127.0.0.1:13711），结束后直开 sqlite 库复核落账。
  inproc 不走网络：bootstrap 一个库，用两条独立连接 + 屏障并发调用
         backend.actions_svc.enter_curing（等价于 pytest 争用测）。

用法：
  python scripts/race_rc_f06_probe_duel.py --mode http
  python scripts/race_rc_f06_probe_duel.py --mode inproc --db /tmp/duel.db
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BAY_S1 = 3
BAY_CODE = "BAY-S1"


def _line(char: str = "=", n: int = 72) -> str:
    return char * n


def _verify_db(db_path: Path, jid_a: int, jid_b: int, pails_before: dict[int, float] | None = None) -> list[str]:
    """直开数据库复核正式落账，返回违规清单（空清单 = 通过）。"""
    problems: list[str] = []
    if not db_path.exists():
        return [f"数据库文件不存在：{db_path}"]
    c = sqlite3.connect(str(db_path), timeout=15.0)
    c.row_factory = sqlite3.Row
    try:
        tables = {
            r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "cure_timers" not in tables:
            return ["cure_timers 表不存在：起表写口尚未落地正式计时行模型（旧代码）"]
        n_timer = c.execute(
            "SELECT COUNT(*) FROM cure_timers WHERE bay_id=?", (BAY_S1,)
        ).fetchone()[0]
        if n_timer != 0:
            problems.append(f"BAY-S1 存在 {n_timer} 条计时行（断线房必须零正式/影子? 正式行口径为零）")
        for jid in (jid_a, jid_b):
            row = c.execute("SELECT status, bay_id FROM casting_jobs WHERE id=?", (jid,)).fetchone()
            if row is None:
                problems.append(f"工单 {jid} 不存在")
                continue
            if row["status"] != "在浇注":
                problems.append(f"工单 {jid} 被改成 {row['status']}（必须停在在浇注）")
            if row["bay_id"] is not None:
                problems.append(f"工单 {jid} 被绑到房位 {row['bay_id']}")
            n_tl = c.execute(
                "SELECT COUNT(*) FROM job_timeline WHERE job_id=? AND phase='固化'", (jid,)
            ).fetchone()[0]
            if n_tl:
                problems.append(f"工单 {jid} 时间线多出 {n_tl} 条固化开始")
        bay = c.execute("SELECT * FROM cure_bays WHERE id=?", (BAY_S1,)).fetchone()
        if bay is not None:
            if bay["status"] != "空闲" or bay["current_job_id"] is not None:
                problems.append(
                    f"BAY-S1 房位状态异常：status={bay['status']} job={bay['current_job_id']}"
                )
            if "heating_on" in bay.keys() and int(bay["heating_on"]) != 0:
                problems.append("BAY-S1 加热排被通电")
        if "cure_start_rejections" in tables:
            n_rej = c.execute(
                "SELECT COUNT(*) FROM cure_start_rejections WHERE bay_id=?", (BAY_S1,)
            ).fetchone()[0]
            if n_rej < 2:
                problems.append(f"BAY-S1 拒条只有 {n_rej} 条（两名工人各一条）")
        if pails_before:
            for pid, before in pails_before.items():
                row = c.execute("SELECT remain_kg FROM resin_pails WHERE id=?", (pid,)).fetchone()
                if row is not None and abs(float(row["remain_kg"]) - before) > 1e-6:
                    problems.append(f"料桶 {pid} 余量 {before} -> {row['remain_kg']}（假起表扣减）")
    finally:
        c.close()
    return problems


# ---------------------------------------------------------------------------
# HTTP 模式
# ---------------------------------------------------------------------------


def _http_prepare_db(db_path: Path) -> None:
    """HTTP 决斗的环境准备（脚本与服务共用同一 sqlite 文件时才生效）。

    种子里 MOLD-B-02 的上一张工单处于「待脱模未点检」，会触发另一条规则
    「脱模未点检禁开下一模」；决斗只验证探头争用，这里补齐点检并清理
    1/2 号模上一次决斗残留的活动占用，保证装配链路可重复。
    """
    if not db_path.exists():
        print(f"[prepare] 未找到服务数据库 {db_path}，跳过库内准备（装配若被其他门禁拦截请用 inproc 模式）")
        return
    try:
        c = sqlite3.connect(str(db_path), timeout=15.0)
        try:
            tables = {
                r[0] for r in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "casting_jobs" in tables:
                c.execute("UPDATE casting_jobs SET demold_checked = 1 WHERE id = 2")
            if "mold_claims" in tables:
                c.execute("DELETE FROM mold_claims WHERE mold_id IN (1, 2) AND active = 1")
            c.commit()
            print(f"[prepare] 已在 {db_path} 补齐脱模点检并清理 1/2 号模残留占用")
        finally:
            c.close()
    except Exception as e:  # noqa: BLE001
        print(f"[prepare-warn] 库内准备失败（不影响决斗本身）：{type(e).__name__}: {e}")


def run_http(args: argparse.Namespace) -> int:
    import httpx

    base = args.base_url.rstrip("/")
    db_path = Path(args.db) if args.db else Path(
        os.environ.get("RESINCAST_DB", str(ROOT / "data" / "resincast.sqlite3"))
    )
    _http_prepare_db(db_path)
    print(_line())
    print(f"[race-f06] HTTP 决斗目标 {base} 房位 {BAY_CODE}(id={BAY_S1})")
    print(_line())
    with httpx.Client(base_url=base, timeout=20.0) as cli:
        r = cli.post("/api/login", json={"username": args.user, "password": args.password})
        if r.status_code != 200:
            print(f"[FAIL] 登录失败 {r.status_code}: {r.text}")
            return 2
        headers = {"X-Token": r.json()["token"]}

        def ready_job(code: str, mold: int, recipe: int, pail: int, weight: float) -> int:
            d = cli.post("/api/jobs/draft", headers=headers, json={
                "job_code": code, "mold_id": mold, "recipe_id": recipe, "pail_id": pail,
            })
            d.raise_for_status()
            jid = d.json()["job"]["id"]
            cli.post("/api/actions/claim-mold", headers=headers,
                     json={"mold_id": mold, "job_id": jid, "lane": "A"}).raise_for_status()
            cli.post("/api/actions/pour", headers=headers,
                     json={"job_id": jid, "vacuum_kpa": 92, "clamp_ok": True}).raise_for_status()
            pw = cli.post("/api/actions/pour-weight", headers=headers,
                          json={"job_id": jid, "pour_weight_g": weight, "return_weight_g": 10})
            if pw.status_code != 200:
                print(f"[WARN] 记重量失败 {pw.status_code}: {pw.text}（继续决斗）")
            return jid

        ts = int(time.time())
        jid_a = ready_job(f"RC-DUEL-F06-{ts}-A", 1, 1, 1, 800.0)
        jid_b = ready_job(f"RC-DUEL-F06-{ts}-B", 2, 2, 2, 1200.0)
        print(f"[setup]  duel jobs: A={jid_a} (MOLD-A-01/PAIL-A01), B={jid_b} (MOLD-B-02/PAIL-B02)")

        barrier = threading.Barrier(2)

        def fire(jid: int, worker: str) -> tuple[str, int, str]:
            barrier.wait(timeout=15)
            t0 = time.monotonic()
            resp = cli.post(
                "/api/actions/enter-cure", headers=headers,
                json={"job_id": jid, "bay_id": BAY_S1},
            )
            dt = (time.monotonic() - t0) * 1000
            err = ""
            try:
                err = resp.json().get("error", "")
            except Exception:  # noqa: BLE001
                err = resp.text[:200]
            print(f"[fire] {worker} job={jid} -> HTTP {resp.status_code} {dt: .1f}ms error={err}")
            return worker, resp.status_code, err

        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(fire, jid_a, "worker-a"), pool.submit(fire, jid_b, "worker-b")]
            outcomes = [f.result(timeout=40) for f in futs]

    # HTTP 模式下料桶基线取种子值（真实浇注已扣：A 桶 132.5-0.8，B 桶 48.2-1.2）
    pails_before = {1: 132.5 - 0.8, 2: 48.2 - 1.2}
    problems = _verify_db(db_path, jid_a, jid_b, pails_before)

    http_ok = all(code == 400 and ("探头" in err or "磁吸" in err or "房门" in err)
                  for _, code, err in outcomes)
    return _verdict(http_ok, problems, db_path)


# ---------------------------------------------------------------------------
# inproc 模式
# ---------------------------------------------------------------------------


def run_inproc(args: argparse.Namespace) -> int:
    from backend import actions_svc
    from backend.casting import jobs as job_svc
    from backend.db import bootstrap
    from backend.inventory import pails as pail_svc
    from backend.rules import RuleError

    db_path = Path(args.db) if args.db else Path(ROOT / "data" / "race_duel_inproc.db")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    print(_line())
    print(f"[race-f06] INPROC 决斗  db={db_path}  房位 {BAY_CODE}(id={BAY_S1})")
    print(_line())

    conn = bootstrap(db_path)
    try:
        def ready(code: str, mold: int, recipe: int, pail: int, weight: float) -> int:
            jid = job_svc.create_draft_job(
                conn, job_code=code, mold_id=mold, recipe_id=recipe, pail_id=pail,
                is_trial=False, operator="duel-setup",
            )["id"]
            actions_svc.claim_mold(conn, mold_id=mold, job_id=jid, lane="A", operator="duel-setup")
            actions_svc.start_pour(conn, job_id=jid, vacuum_kpa=92, clamp_ok=True, operator="duel-setup")
            try:
                actions_svc.record_pour_weight(
                    conn, job_id=jid, pour_weight_g=weight, return_weight_g=10, operator="duel-setup"
                )
            except Exception as e:  # noqa: BLE001 - 旧代码料桶事件 FK 缺陷时的装配兜底
                print(f"[setup-warn] 记重量服务异常 {type(e).__name__}: {e}；改用直写重量装配")
                conn.rollback()
                conn.execute(
                    "UPDATE casting_jobs SET pour_weight_g=?, return_weight_g=? WHERE id=?",
                    (weight, 10.0, jid),
                )
                conn.commit()
            return int(jid)

        ts = int(time.time())
        jid_a = ready(f"RC-DUEL-F06-{ts}-A", 1, 1, 1, 800.0)
        jid_b = ready(f"RC-DUEL-F06-{ts}-B", 2, 2, 2, 1200.0)
        pails_before = {
            1: float(pail_svc.get_pail(conn, 1)["remain_kg"]),
            2: float(pail_svc.get_pail(conn, 2)["remain_kg"]),
        }
        print(f"[setup] duel jobs A={jid_a} B={jid_b} pails={pails_before}")
    finally:
        conn.close()

    results: list[tuple[str, str, str]] = []
    barrier = threading.Barrier(2)

    def worker(name: str, jid: int) -> None:
        c = sqlite3.connect(str(db_path), timeout=15.0)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=15000")
        try:
            barrier.wait(timeout=15)
            try:
                actions_svc.enter_curing(c, jid, BAY_S1, name)
                results.append((name, "ok", "未抛错——断线房起表竟成功"))
            except RuleError as e:
                results.append((name, "rule", str(e)))
            except Exception as e:  # noqa: BLE001
                results.append((name, "error", f"{type(e).__name__}: {e}"))
        finally:
            c.close()

    t1 = threading.Thread(target=worker, args=("worker-a", jid_a))
    t2 = threading.Thread(target=worker, args=("worker-b", jid_b))
    t1.start(); t2.start(); t1.join(40); t2.join(40)
    for name, kind, detail in results:
        print(f"[fire] {name} -> {kind}: {detail}")

    rule_ok = len(results) == 2 and all(
        kind == "rule" and ("探头" in d or "磁吸" in d or "房门" in d)
        for _, kind, d in results
    )
    problems = _verify_db(db_path, jid_a, jid_b, pails_before)
    return _verdict(rule_ok, problems, db_path)


def _verdict(requests_ok: bool, problems: list[str], db_path: Path) -> int:
    print(_line())
    if requests_ok and not problems:
        print("[PASS] 决斗被正确拒绝：断线房零正式计时行、工单未升固化、加热未通电、料桶未减。")
        print(f"[PASS] 复核数据库：{db_path}")
        return 0
    print("[FAIL] 决斗暴露 resincast-06 缺陷（假绿/双双成功）：")
    if not requests_ok:
        print("  - 并发起表未全部被业务闸拒绝")
    for p in problems:
        print(f"  - {p}")
    print(_line())
    print("结论：秒表走了不算固化；BAY-S1 在探头接上、磁吸闭合之前必须保持空闲。")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="resincast-06 BAY-S1 并发双请求决斗")
    ap.add_argument("--mode", choices=["http", "inproc"], default="http")
    ap.add_argument("--base-url", default="http://127.0.0.1:13711")
    ap.add_argument("--db", default="", help="复核用 sqlite 路径（http 模式默认取 RESINCAST_DB）")
    ap.add_argument("--user", default="cast01")
    ap.add_argument("--password", default="cast01")
    args = ap.parse_args()
    if args.mode == "http":
        return run_http(args)
    return run_inproc(args)


if __name__ == "__main__":
    raise SystemExit(main())
