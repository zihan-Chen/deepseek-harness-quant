# -*- coding: utf-8 -*-
"""补退市股日线（2019 年后退市，241 只）——消除回测幸存者偏差（P0）。

数据源：新浪 `stock_zh_a_hist_sina`（腾讯对退市股返回空；baostock 本机易挂起）。
口径说明（重要）：
  · 新浪退市股只有**不复权**价格，且 turnover/outstanding_share 为空；
  · 本项目日线主库是前复权（qfq），这里为让扫描/回测能看到这些股票，仍以 adjust='qfq'
    写入，但 source='sina_delisted' 标记来源，便于事后识别；
  · turn 写 NULL（不伪造换手率）；preclose/pct_chg 由收盘价序列推算。

用法：python scripts/pull_delisted_sina.py [--limit N]
"""
import argparse
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import pandas as pd

from data.cache import DailyCache

START = "2019-01-01"


def universe(limit=None):
    con = sqlite3.connect(f"{(BASE / 'data' / 'cache' / 'stock_basic.db').resolve().as_uri()}?mode=ro",
                          uri=True)
    rows = con.execute(
        "SELECT code, name, out_date FROM stock_basic "
        "WHERE status='0' AND out_date >= ? ORDER BY out_date DESC", (START,)).fetchall()
    con.close()
    return rows[:limit] if limit else rows


def fetch_one(code: str):
    import akshare as ak
    num, mkt = code.split(".")
    sym = ("sh" if mkt == "SH" else "sz") + num
    df = ak.stock_zh_a_hist_sina(symbol=sym)
    if df is None or df.empty:
        return None
    df = df.copy()
    df["date"] = df["date"].astype(str)
    df = df[df["date"] >= START].sort_values("date").reset_index(drop=True)
    if df.empty:
        return None
    for c in ("open", "high", "low", "close", "volume", "amount"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        else:
            df[c] = None
    df["preclose"] = df["close"].shift(1)
    df["pct_chg"] = df["close"] / df["preclose"] - 1.0
    df["turn"] = None
    df["is_st"] = 0
    df["code"] = code.upper()
    return df[["date", "code", "open", "high", "low", "close", "preclose",
               "volume", "amount", "turn", "pct_chg", "is_st"]]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    cache = DailyCache()
    rows = universe(args.limit or None)
    print(f"2019 后退市股 {len(rows)} 只，开始补日线（新浪源）…")
    ok = rows_w = 0
    empty, failed = [], []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one, r[0]): r for r in rows}
        for i, fut in enumerate(as_completed(futs), 1):
            code, name, out_date = futs[fut]
            try:
                df = fut.result()
            except Exception as e:
                failed.append((code, f"{type(e).__name__}: {str(e)[:80]}"))
                df = None
            if df is None or df.empty:
                empty.append(code)
            else:
                cache.put_daily(code, df, adjust="qfq", source="sina_delisted")
                ok += 1
                rows_w += len(df)
            if i % 50 == 0 or i == len(rows):
                el = time.time() - t0
                print(f"  进度 {i}/{len(rows)} | 成功 {ok} 空 {len(empty)} 失败 {len(failed)} | {i/el:.1f} 只/s")
    print(f"完成：成功 {ok} 只 / {rows_w} 行，空 {len(empty)}，失败 {len(failed)}，"
          f"耗时 {(time.time()-t0)/60:.1f} 分钟")
    if failed:
        print("失败样本:", failed[:5])
    return 0


if __name__ == "__main__":
    sys.exit(main())
