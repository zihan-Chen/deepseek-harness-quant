# -*- coding: utf-8 -*-
"""校正 finance_report.ann_date 为"可用的 PIT 公告日上界"。

背景：东财业绩报表（`stock_yjbb_em`）里的"最新公告日期"其实是**该股最新一期的公告日**，
并不是该报告期的公告日（实测 2022Q3 的众数是 2023-10-28）→ 直接拿来用会得到错误的 PIT 时序。

处理（保守 + 可解释）：
  1) 若库里的 ann_date 落在该报告期的**合理披露窗口**内（报告期结束次日起 ~ 法定截止日），
     视为真实公告日，保留；
  2) 否则（缺失 / 明显是后改率公告的日期）替换为**法定披露截止日**（上界代理）：
     一季报 4-30、半年报 8-31、三季报 10-31、年报次年 4-30。
  上界代理只会**推迟**信息可见时间，不会泄露未来数据（宁慢勿假）。

用法：python scripts/fix_ann_date.py [--dry-run]
"""
import argparse
import calendar
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FIN = BASE / "data" / "cache" / "finance.db"


def deadline(period: str) -> str:
    y, m, _ = period.split("-")
    y = int(y)
    if m == "03":
        return f"{y}-04-30"
    if m == "06":
        return f"{y}-08-31"
    if m == "09":
        return f"{y}-10-31"
    return f"{y + 1}-04-30"          # 年报：次年 4-30


def period_end(period: str) -> date:
    y, m, d = (int(x) for x in period.split("-"))
    return date(y, m, calendar.monthrange(y, m)[1])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    con = sqlite3.connect(str(FIN), timeout=60)
    rows = con.execute(
        "SELECT rowid, code, period, ann_date FROM finance_report").fetchall()
    keep = proxy = fixed = 0
    updates = []
    for rowid, code, period, ann in rows:
        dl = deadline(period)
        lo = (period_end(period) + timedelta(days=1)).isoformat()
        if ann and lo <= ann <= dl:
            keep += 1
            continue
        if ann is None:
            proxy += 1
        else:
            fixed += 1
        updates.append((dl, rowid))
        if len(updates) >= 5000:
            if not args.dry_run:
                con.executemany("UPDATE finance_report SET ann_date=? WHERE rowid=?", updates)
                con.commit()
            updates = []
    if updates and not args.dry_run:
        con.executemany("UPDATE finance_report SET ann_date=? WHERE rowid=?", updates)
        con.commit()

    n_null = con.execute("SELECT COUNT(*) FROM finance_report WHERE ann_date IS NULL").fetchone()[0]
    con.close()
    print(f"总行 {len(rows)}｜保留真实公告日 {keep}｜空值→截止日代理 {proxy}｜"
          f"错误日期→截止日代理 {fixed}｜剩余空 {n_null}")
    if args.dry_run:
        print("（dry-run，未写库）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
