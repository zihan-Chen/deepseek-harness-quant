# -*- coding: utf-8 -*-
"""本地构建"因子池"产物（补上开源包缺失的外部工程输出）。

页面 `/factors` 的 `/api/live/factor_dash` 读的是作者「因子池」工程产物：
    factor_manifest_*.json / health/health_*.csv / daily_scores/daily_*.csv / crowding_*.json
这些文件不在开源仓库，也没有生成脚本 → 页面原本全空。

本脚本用**本仓库自己的数据**（bars + 龙虎榜）计算一批与下游契约同名的因子：

| 因子 | 本地定义 | 方向（+1 高好 / -1 低好） |
|---|---|---|
| lowvol | 60 日日收益波动率 | -1 |
| near_high_250 | 收盘 / 250 日最高收盘 | +1 |
| mom_20 / mom_120 | 20/120 日涨幅 | -1 |
| reversal20 | **-20 日涨幅**（超跌为正） | +1 |
| turnover | 20 日均换手率 | -1 |
| turn_mid_prox | 1-|turn20-换手中位|/换手中位（越接近中位越好） | +1 |
| sentiment | 5 日涨停×2 + 连板高度 + 量比(5/20) | +1 |
| max_ret20 | 20 日最大单日涨幅 | -1 |
| skew20 | 20 日日收益偏度 | -1 |
| amihud | 20 日均 |收益|/成交额 | -1 |
| std20 | 20 日日收益标准差 | -1 |
| open_prem_20 | 近 20 日平均高开幅度 | -1 |
| limit_up_cnt_5d | 近 5 日涨停次数（按价格判定） | +1 |
| consec_limit_up | 当前连板高度 | +1 |
| limit_up_turn | 最近一次涨停日的换手率（封得死=低） | -1 |
| limup_ex_ret_20 | 最近一次涨停至今的收益（20 日内） | +1 |
| lhb_jg_cnt_20 | 近 20 日龙虎榜上榜次数（lhb_full.db） | +1 |

产物与下游契约：
  · `daily_scores/daily_<date>.csv`：`code` + 因子原值 + `<factor>_rank`（**方向统一后**的分位，越大越好）
    供 `scan.load_external_signals()`（pv_consensus 量价共识）与 `load_strong_hits()`（express 直通）消费；
  · `factor_manifest_<date>.json`：清单（code/name_cn/category/direction/icir_60/status）
  · `health/health_<date>.csv`：ICIR20/60/120 + **t120 / ic_win_rate / crowding**（factor_risk 的强因子门槛要这三列）
  · `crowding_<date>.json`：市场拥挤度

用法：
    python scripts/build_factorpool.py --days 320
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd

OUT = BASE / "data" / "factorpool" / "output"
BARS = BASE / "data" / "cache" / "bars.db"
LHB = BASE / "data" / "cache" / "lhb_full.db"

# code → (中文名, 分类, 方向)
META = {
    "lowvol": ("低波60日", "低波动", -1),
    "near_high_250": ("接近52周高点", "动量", 1),
    "mom_20": ("20日涨幅", "动量", -1),
    "mom_120": ("120日涨幅", "动量", -1),
    "reversal20": ("20日反转(超跌)", "反转", 1),
    "turnover": ("20日均换手", "流动性", -1),
    "turn_mid_prox": ("换手中位接近度", "流动性", 1),
    "sentiment": ("情绪强度", "情绪", 1),
    "max_ret20": ("20日最大单日涨幅", "风险", -1),
    "skew20": ("20日收益偏度", "风险", -1),
    "amihud": ("20日非流动性", "流动性", -1),
    "std20": ("20日波动", "低波动", -1),
    "open_prem_20": ("20日平均高开", "微观结构", -1),
    "limit_up_cnt_5d": ("5日涨停次数", "事件", 1),
    "consec_limit_up": ("连板高度", "事件", 1),
    "limit_up_turn": ("涨停日换手", "事件", -1),
    "limup_ex_ret_20": ("涨停后20日收益", "事件", 1),
    "lhb_jg_cnt_20": ("20日龙虎榜次数", "事件", 1),
}
FORWARD_DAYS = 5


def load_panel(days: int):
    con = sqlite3.connect(f"{BARS.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=10)
    dates = [r[0] for r in con.execute(
        "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date DESC LIMIT ?",
        (days + 130,))]
    dates = sorted(dates)[-days:]
    q = ("SELECT code, date, open, high, low, close, volume, amount, turn FROM daily_bar "
         f"WHERE adjust='qfq' AND date IN ({','.join('?' * len(dates))})")
    df = pd.read_sql_query(q, con, params=dates)
    con.close()
    if df.empty:
        raise SystemExit("bars.db 无数据")
    out = {}
    for col in ("open", "high", "low", "close", "volume", "amount", "turn"):
        out[col] = df.pivot(index="date", columns="code", values=col).sort_index().astype(float)
    return out, dates


def limit_up_flags(px: dict) -> pd.DataFrame:
    """按价格判定涨停（收盘 ≥ round(前收×(1+幅度),2)），主板 10% / 创业科创 20%。"""
    close, pre = px["close"], px["close"].shift(1)
    codes = list(close.columns)
    board = pd.Series([0.20 if c[:3] in ("300", "301") or c.startswith("688") else 0.10
                       for c in codes], index=codes)
    limit_px = (pre * (1 + board)).round(2)
    return (close >= limit_px - 0.0049).fillna(False)


def build_factors(px: dict) -> dict:
    close, vol, amt, turn = px["close"], px["volume"], px["amount"], px["turn"]
    ret = close.pct_change()
    lu = limit_up_flags(px)
    f = {}
    f["lowvol"] = ret.rolling(60, min_periods=40).std()
    f["std20"] = ret.rolling(20, min_periods=10).std()
    f["near_high_250"] = close / close.rolling(250, min_periods=60).max()
    f["mom_20"] = close / close.shift(20) - 1
    f["mom_120"] = close / close.shift(120) - 1
    f["reversal20"] = -(f["mom_20"])
    f["turnover"] = turn.rolling(20, min_periods=10).mean()
    med = turn.rolling(60, min_periods=20).median()
    f["turn_mid_prox"] = 1.0 - (turn - med).abs() / med.replace(0, np.nan)
    vol_ratio = vol.rolling(5, min_periods=3).mean() / vol.rolling(20, min_periods=10).mean()
    consec = lu.astype(int).rolling(10, min_periods=1).apply(
        lambda s: next((i for i, v in enumerate(reversed(s)) if v == 0), len(s)), raw=True)
    f["sentiment"] = lu.rolling(5, min_periods=1).sum() * 2 + consec + (vol_ratio - 1).clip(-1, 3)
    f["max_ret20"] = ret.rolling(20, min_periods=10).max()
    f["skew20"] = ret.rolling(20, min_periods=10).skew()
    f["amihud"] = (ret.abs() / amt.replace(0, np.nan)).rolling(20, min_periods=10).mean()
    f["open_prem_20"] = (px["open"] / close.shift(1) - 1).rolling(20, min_periods=10).mean()
    f["limit_up_cnt_5d"] = lu.rolling(5, min_periods=1).sum()
    f["consec_limit_up"] = consec
    # 最近一次涨停日的换手（近 20 日窗口内）
    lu20 = lu.rolling(20, min_periods=1).max() > 0
    lu_turn = turn.where(lu).ffill(limit=20)
    f["limit_up_turn"] = lu_turn.where(lu20)
    # 最近一次涨停至今的收益
    lu_close = close.where(lu).ffill(limit=20)
    f["limup_ex_ret_20"] = (close / lu_close - 1).where(lu20)
    return f


def lhb_counts(dates, codes) -> pd.Series:
    """近 20 日龙虎榜上榜次数（按代码）。"""
    if not LHB.exists():
        return pd.Series(0.0, index=codes)
    try:
        con = sqlite3.connect(f"{LHB.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=5)
        start = str(dates[-20]) if len(dates) >= 20 else str(dates[0])
        rows = con.execute(
            "SELECT code, COUNT(*) FROM lhb_detail WHERE date>=? GROUP BY code", (start,)).fetchall()
        con.close()
    except Exception:
        rows = []
    s = pd.Series(dict(rows), dtype=float)
    return s.reindex(codes).fillna(0.0)


def rank_ic(fpanel: pd.DataFrame, fwd: pd.DataFrame) -> pd.Series:
    return fpanel.rank(axis=1).corrwith(fwd.rank(axis=1), axis=1)


def ic_stats(ic: pd.Series) -> dict:
    ic = ic.dropna()
    n = len(ic)
    if n < 30:
        return {"n": n}
    def _icir(w):
        r = ic.rolling(w, min_periods=max(8, w // 3))
        m, s = r.mean().iloc[-1], r.std().iloc[-1]
        return round(float(m / s), 3) if s and np.isfinite(s) and s != 0 else None
    tail120 = ic.tail(120)
    mean120 = float(tail120.mean())
    std120 = float(tail120.std())
    t120 = round(mean120 / std120 * np.sqrt(len(tail120)), 2) if std120 else None
    win = round(float((tail120 > 0).mean()), 3) if len(tail120) else None
    crowd = None
    if len(ic) >= 120:
        a = ic.abs().tail(60).mean()
        hist = ic.abs().rolling(60, min_periods=40).mean().dropna()
        if len(hist) > 20 and hist.max() > 0:
            crowd = round(float((hist <= a).mean() * 100), 1)
    return {"n": n, "ic_mean60": round(float(ic.tail(60).mean()), 4),
            "icir20": _icir(20), "icir60": _icir(60), "icir120": _icir(120),
            "t120": t120, "ic_win_rate": win, "crowding": crowd}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=320)
    args = ap.parse_args()

    px, dates = load_panel(args.days)
    date = str(px["close"].index[-1])
    date8 = date.replace("-", "")
    codes = list(px["close"].columns)

    fpanels = build_factors(px)
    fpanels["lhb_jg_cnt_20"] = pd.DataFrame(
        np.tile(lhb_counts(dates, codes).values, (len(dates), 1)),
        index=px["close"].index, columns=codes)

    fwd = px["close"].shift(-FORWARD_DAYS) / px["close"] - 1.0
    health_rows, manifest = [], []
    # ★方向校正（2026-11-29）：先按 META 的先验方向算 IC，再用 IC 符号校正方向。
    #   理由：作者因子池的 EXT_SIGN_REVERSED 也承认涨停族"符号反"（限售新规/情绪反转），
    #   我们本地若沿用"涨停越多越好"的先验，rank 会整体反向、pv_consensus 反而选出最差的票。
    #   ⚠️ 这是**样本内**定方向，正式启用前应做样本外验证（见文档）。
    directions = {}
    for code, (cn, cat, prior) in META.items():
        directions[code] = prior
    for code, (cn, cat, prior) in META.items():
        if code not in fpanels:
            continue
        fp = fpanels[code]
        st_raw = ic_stats(rank_ic(fp * prior, fwd))
        ic60 = st_raw.get("icir60")
        # 方向校正：若按先验方向 IC 为负，则翻转（样本内校正）
        eff = prior
        if ic60 is not None and ic60 < 0:
            eff = -prior
        st = ic_stats(rank_ic(fp * eff, fwd))
        ic60 = st.get("icir60")
        directions[code] = eff
        status = "数据不足"
        if ic60 is not None and st["n"] >= 60:
            if abs(ic60) >= 0.5:
                status = "有效"
            elif abs(ic60) >= 0.3:
                status = "弱有效"
            else:
                status = "衰减"
        health_rows.append({
            "test_date": date, "factor": code, "name_cn": cn, "n_days": st["n"],
            "ic_mean60": st.get("ic_mean60"),
            "icir20": st.get("icir20"), "icir60": ic60, "icir120": st.get("icir120"),
            "t120": st.get("t120"), "ic_win_rate": st.get("ic_win_rate"),
            "crowding": st.get("crowding"), "status": status,
        })
        manifest.append({"code": code, "name_cn": cn, "category": cat,
                         "direction": eff, "icir_60": ic60, "status": status,
                         "direction_basis": ("prior" if eff == prior else "ic60_flip")})

    # 拥挤度（全市场换手中位数 252 日分位）
    mkt = px["turn"].median(axis=1).dropna()
    pctile = float((mkt.tail(252) <= mkt.iloc[-1]).mean()) if len(mkt) >= 60 else None
    last_turn = px["turn"].iloc[-1].dropna()
    n_crowded = int((last_turn > last_turn.quantile(0.8)).sum()) if len(last_turn) else 0
    zone = ("过热" if (pctile or 0) > 0.8 else "偏热" if (pctile or 0) > 0.6
            else "正常" if (pctile or 0) > 0.3 else "冷清")

    # daily_scores：最新截面（原值 + 方向统一后的分位 rank，越大越好）
    latest = pd.DataFrame({c: fpanels[c].iloc[-1] for c in META if c in fpanels})
    latest.index.name = "code"
    _icir60 = {r["factor"]: r["icir60"] for r in health_rows}
    for c in META:
        if c not in latest.columns:
            continue
        d = directions.get(c, META[c][2])
        v = latest[c] * (1 if d > 0 else -1)
        rk = v.rank(pct=True)
        # 弱因子不参与下游共识（宁可少，不可错）
        if _icir60.get(c) is None or abs(_icir60[c]) < 0.25:
            rk = pd.Series(np.nan, index=rk.index)
        latest[f"{c}_rank"] = rk
    latest["date"] = date

    (OUT / "health").mkdir(parents=True, exist_ok=True)
    (OUT / "daily_scores").mkdir(parents=True, exist_ok=True)
    pd.DataFrame(health_rows).to_csv(OUT / "health" / f"health_{date8}.csv", index=False, encoding="utf-8")
    (OUT / f"factor_manifest_{date8}.json").write_text(json.dumps(
        {"date": date, "health_date": date, "factors": manifest,
         "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
        ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / f"crowding_{date8}.json").write_text(json.dumps({
        "date": date, "crowding_mkt": round(float(mkt.iloc[-1]), 2) if len(mkt) else None,
        "crowding_pctile_252": round(pctile, 4) if pctile is not None else None,
        "zone": zone, "n_crowded_stocks": n_crowded,
        "definition": "全市场换手中位数的 252 日分位；n_crowded=当日换手处于截面 80 分位以上的个股数",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    latest.reset_index().to_csv(OUT / "daily_scores" / f"daily_{date8}.csv", index=False, encoding="utf-8")

    print(f"日期 {date}｜因子 {len(latest.columns) - 2} 个｜拥挤度 {pctile}（{zone}）｜拥挤股 {n_crowded}")
    for r in health_rows:
        print(f"  {r['factor']:<16} ICIR20={r['icir20']} ICIR60={r['icir60']} ICIR120={r['icir120']} "
              f"t120={r['t120']} 胜率={r['ic_win_rate']} → {r['status']}")
    print(f"输出: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
