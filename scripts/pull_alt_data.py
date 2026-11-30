# -*- coding: utf-8 -*-
"""补 P1 类外部数据（免费源）：龙虎榜 / 机构调研 / 股息率。

产物：
  data/cache/lhb_full.db    表 lhb_detail   龙虎榜明细（东财 datacenter）
  data/cache/jgdy_full.db   表 jgdy         机构调研（东财 datacenter）
  finance.db.valuation.dv_ttm               股息率（%），由东财分红方案 + 最新收盘价计算

用法：
    python scripts/pull_alt_data.py --what lhb --months 12
    python scripts/pull_alt_data.py --what jgdy --days 90
    python scripts/pull_alt_data.py --what dividend
    python scripts/pull_alt_data.py --what all
"""
import argparse
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
try:
    import dsh_env  # noqa: F401
except ModuleNotFoundError:
    import sys as _sys, pathlib as _pl
    _root = next((p for p in _pl.Path(__file__).resolve().parents if (p / "dsh_env.py").exists()), None)
    if _root and str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    import dsh_env  # noqa: F401

CACHE = BASE / "data" / "cache"
LHB = CACHE / "lhb_full.db"
JGDY = CACHE / "jgdy_full.db"
FIN = CACHE / "finance.db"
BARS = CACHE / "bars.db"


# ---------------------------------------------------------------- 龙虎榜
def pull_lhb(months: int) -> int:
    import akshare as ak

    con = sqlite3.connect(str(LHB), timeout=30)
    con.execute("""CREATE TABLE IF NOT EXISTS lhb_detail (
        date TEXT, code TEXT, name TEXT, close REAL, pct_chg REAL,
        net_buy REAL, buy_amt REAL, sell_amt REAL, amount REAL,
        net_ratio REAL, amt_ratio REAL, turnover REAL, circ_mv REAL,
        reason TEXT, PRIMARY KEY (date, code, reason))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_lhb_date ON lhb_detail(date)")
    con.commit()

    end = date.today()
    total = 0
    for i in range(months):
        e = (end.replace(day=1) - timedelta(days=1 + 30 * i)).replace(day=1) if i else end
        s = (e.replace(day=1) - timedelta(days=1)).replace(day=1)
        if i == 0:
            s = end - timedelta(days=30)
        for attempt in range(2):
            try:
                df = ak.stock_lhb_detail_em(start_date=s.strftime("%Y%m%d"),
                                            end_date=e.strftime("%Y%m%d"))
                break
            except Exception as ex:
                df = None
                time.sleep(1.5)
        if df is None or df.empty:
            print(f"  {s}~{e}: 空/失败")
            continue
        rows = []
        for _, r in df.iterrows():
            code6 = str(r.get("代码", "")).strip().zfill(6)
            mkt = "SH" if code6.startswith(("6", "9")) else ("BJ" if code6.startswith(("4", "8")) else "SZ")
            rows.append((
                str(r.get("上榜日"))[:10], f"{code6}.{mkt}", str(r.get("名称", ""))[:20],
                _f(r.get("收盘价")), _f(r.get("涨跌幅")), _f(r.get("龙虎榜净买额")),
                _f(r.get("龙虎榜买入额")), _f(r.get("龙虎榜卖出额")), _f(r.get("龙虎榜成交额")),
                _f(r.get("净买额占总成交比")), _f(r.get("成交额占总成交比")),
                _f(r.get("换手率")), _f(r.get("流通市值")), str(r.get("上榜原因", ""))[:120],
            ))
        con.executemany("INSERT OR REPLACE INTO lhb_detail VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        con.commit()
        total += len(rows)
        print(f"  {s}~{e}: {len(rows)} 行")
    n = con.execute("SELECT COUNT(*) FROM lhb_detail").fetchone()[0]
    rng = con.execute("SELECT MIN(date), MAX(date) FROM lhb_detail").fetchone()
    con.close()
    print(f"龙虎榜：本次 {total} 行，库内 {n} 行，覆盖 {rng[0]} ~ {rng[1]}")
    return total


def _f(v):
    try:
        return float(v)
    except Exception:
        return None


# ---------------------------------------------------------------- 机构调研
def trading_dates(n: int):
    con = sqlite3.connect(f"{BARS.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    ds = [r[0] for r in con.execute(
        "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date DESC LIMIT ?", (n,))]
    con.close()
    return sorted(ds)


def pull_jgdy(days: int) -> int:
    import akshare as ak

    con = sqlite3.connect(str(JGDY), timeout=30)
    con.execute("""CREATE TABLE IF NOT EXISTS jgdy (
        ann_date TEXT, code TEXT, name TEXT, n_inst INTEGER, way TEXT,
        recv_date TEXT, persons TEXT, place TEXT, PRIMARY KEY (ann_date, code, recv_date))""")
    con.commit()
    total = 0
    for d in trading_dates(days):
        d8 = d.replace("-", "")
        try:
            df = ak.stock_jgdy_tj_em(date=d8)
        except Exception:
            continue
        if df is None or df.empty:
            continue
        rows = []
        for _, r in df.iterrows():
            code6 = str(r.get("代码", "")).strip().zfill(6)
            mkt = "SH" if code6.startswith(("6", "9")) else ("BJ" if code6.startswith(("4", "8")) else "SZ")
            rows.append((
                str(r.get("公告日期"))[:10], f"{code6}.{mkt}", str(r.get("名称", ""))[:20],
                int(_f(r.get("接待机构数量")) or 0), str(r.get("接待方式", ""))[:20],
                str(r.get("接待日期"))[:10], str(r.get("接待人员", ""))[:60], str(r.get("接待地点", ""))[:40],
            ))
        con.executemany("INSERT OR REPLACE INTO jgdy VALUES (?,?,?,?,?,?,?,?)", rows)
        con.commit()
        total += len(rows)
    n = con.execute("SELECT COUNT(*) FROM jgdy").fetchone()[0]
    rng = con.execute("SELECT MIN(ann_date), MAX(ann_date) FROM jgdy").fetchone()
    con.close()
    print(f"机构调研：本次 {total} 行，库内 {n} 行，覆盖 {rng[0]} ~ {rng[1]}")
    return total


# ---------------------------------------------------------------- 股息率
def pull_dividend() -> int:
    """近 2 年分红（东财按报告期批量）→ 每股现金分红 / 最新收盘 = 股息率(%)"""
    import akshare as ak

    periods = []
    today = date.today()
    y = today.year
    for yy in (y, y - 1):
        for md in ("1231", "0630"):
            periods.append(f"{yy}{md}")

    div = {}          # code6 -> 每股现金分红（元）
    for p in periods:
        try:
            df = ak.stock_fhps_em(date=p)
        except Exception as e:
            print(f"  {p}: 失败 {str(e)[:60]}")
            continue
        if df is None or df.empty:
            continue
        c_code = next((c for c in df.columns if "代码" in c), None)
        c_cash = next((c for c in df.columns if "现金分红" in c and "比例" in c), None)
        if not c_code or not c_cash:
            print(f"  {p}: 列名不符 {list(df.columns)[:8]}")
            continue
        for _, r in df.iterrows():
            code6 = str(r[c_code]).strip().zfill(6)
            cash10 = _f(r[c_cash])            # 每 10 股派息（元）
            if cash10 is None:
                continue
            div[code6] = div.get(code6, 0.0) + cash10 / 10.0
        print(f"  {p}: {len(df)} 行，累计 {len(div)} 只")

    if not div:
        print("未取到分红数据")
        return 0

    # 最新收盘价
    con = sqlite3.connect(f"{BARS.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    last = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
    px = {r[0]: r[1] for r in con.execute(
        "SELECT code, close FROM daily_bar WHERE adjust='qfq' AND date=?", (last,))}
    con.close()

    con = sqlite3.connect(str(FIN), timeout=30)
    n = 0
    for code6, dps in div.items():
        code = next((k for k in px if k.split(".")[0] == code6), None)
        if not code or not px[code]:
            continue
        dv = dps / px[code] * 100.0
        cur = con.execute(
            "UPDATE valuation SET dv_ttm=? WHERE code=? AND trade_date=(SELECT MAX(trade_date) FROM valuation)",
            (round(dv, 3), code))
        n += cur.rowcount
    con.commit()
    con.close()
    print(f"股息率：更新 {n} 只（分红 {len(div)} 只，收盘日 {last}）")
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--what", default="all", choices=["all", "lhb", "jgdy", "dividend"])
    ap.add_argument("--months", type=int, default=12)
    ap.add_argument("--days", type=int, default=90)
    args = ap.parse_args()

    t0 = time.time()
    if args.what in ("all", "lhb"):
        pull_lhb(args.months)
    if args.what in ("all", "jgdy"):
        pull_jgdy(args.days)
    if args.what in ("all", "dividend"):
        pull_dividend()
    print(f"耗时 {(time.time()-t0)/60:.1f} 分钟")
    return 0


if __name__ == "__main__":
    sys.exit(main())
