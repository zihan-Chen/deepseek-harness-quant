# -*- coding: utf-8 -*-
"""补财报公告日 ann_date（Point-in-Time 必需，P0）。

现状：`finance.db.finance_report` 只有报告期 period，没有公告日 → 回测/因子只能按
"报告期"生效，等于提前用到了还没公告的财报（前视偏差）。
数据源：东财业绩报表 `stock_yjbb_em(date=报告期)`，返回全市场并含"最新公告日期"。
做法：按报告期批量拉取（2019Q1 ~ 2026Q3，约 31 次请求），给 finance_report 加 ann_date 列并回填。

用法：python scripts/pull_finance_ann_date.py
"""
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

FIN = BASE / "data" / "cache" / "finance.db"
PERIODS = []
for y in range(2019, 2027):
    for md in ("0331", "0630", "0930", "1231"):
        p = f"{y}{md}"
        if p <= "20260930":
            PERIODS.append(p)


def main() -> int:
    import akshare as ak

    con = sqlite3.connect(str(FIN), timeout=30)
    cols = [r[1] for r in con.execute("PRAGMA table_info(finance_report)")]
    if "ann_date" not in cols:
        con.execute("ALTER TABLE finance_report ADD COLUMN ann_date TEXT")
        con.commit()
        print("已新增列 finance_report.ann_date")

    total = 0
    t0 = time.time()
    for p in PERIODS:
        try:
            df = ak.stock_yjbb_em(date=p)
        except Exception as e:
            print(f"  {p}: 拉取失败 {type(e).__name__}: {str(e)[:70]}")
            continue
        if df is None or df.empty:
            print(f"  {p}: 空")
            continue
        # 列名兼容：股票代码 / 最新公告日期
        c_code = next((c for c in ("股票代码", "代码") if c in df.columns), None)
        c_ann = next((c for c in ("最新公告日期", "公告日期") if c in df.columns), None)
        if not c_code or not c_ann:
            print(f"  {p}: 列名不符 {list(df.columns)[:8]}")
            continue
        period = f"{p[:4]}-{p[4:6]}-{p[6:]}"
        rows = []
        for _, r in df.iterrows():
            code6 = str(r[c_code]).strip().zfill(6)
            ann = str(r[c_ann]).strip()[:10]
            if len(ann) == 10 and ann[4] == "-":
                rows.append((ann, code6, period))
        if rows:
            con.executemany(
                "UPDATE finance_report SET ann_date=? WHERE code=? AND period=?", rows)
            con.commit()
            total += len(rows)
        print(f"  {period}: 回填 {len(rows)} 行")

    n_null = con.execute("SELECT COUNT(*) FROM finance_report WHERE ann_date IS NULL").fetchone()[0]
    n_all = con.execute("SELECT COUNT(*) FROM finance_report").fetchone()[0]
    con.close()
    print(f"完成：回填 {total} 行（去重前），库内 {n_all} 行，仍缺 ann_date {n_null} 行，"
          f"耗时 {(time.time()-t0)/60:.1f} 分钟")
    return 0


if __name__ == "__main__":
    sys.exit(main())
