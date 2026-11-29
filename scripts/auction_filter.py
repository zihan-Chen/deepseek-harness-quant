# -*- coding: utf-8 -*-
"""竞价执行过滤（只覆盖短线候选，次日 9:26 跑）——P1 落地。

背景：短线池当日选出 6–14 只候选，最大的执行风险是**次日高开诱多/承接不足**。
项目原有 `factors/opportunities/auction_strength.py` 依赖全市场分钟库（未交付），本脚本改为
**只对候选股**取新浪 1 分钟线（近 8 个交易日可用），成本极低。

信号定义（与 auction_strength.py 对齐，PIT：只用 9:35 前数据）：
    gap         = 09:30 开盘 / 昨收 - 1
    v30_ratio   = 09:30 首根量 ÷ (前 20 日日均量/240)
    first5_ratio= 09:31-09:35 累计量 ÷ (前 20 日日均量/240×5)
    strength    = 量能(0-4) + 方向(0-3) + 承接(0-3)，0-10

裁决：
    strength ≥ 6            → 过热·不执行（作者 T-3 裁决：竞价过热 5/20 日反转 -2.3~-2.4pp）
    gap > 5%                → 高开诱多·不执行（T+1 追入无肉）
    gap > 2% 且承接 < 0.6   → 承接不足·观察
    其余                    → 可执行

输出：
    logs/auction_filter_<YYYY-MM-DD>.json   当日裁决（页面/复盘用）
    logs/auction_signal.json                {date8: {code: {...}}}（scan 的竞价反信号可直接消费）

用法：
    python scripts/auction_filter.py                     # 今天，取最新短线池候选
    python scripts/auction_filter.py --date 2026-11-27
    python scripts/auction_filter.py --codes 000819.SZ,002077.SZ
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

try:
    import dsh_env  # noqa: F401
except ModuleNotFoundError:
    pass

BARS = BASE / "data" / "cache" / "bars.db"
LOGS = BASE / "logs"


def _to_sina(code: str) -> str:
    num, mkt = code.split(".")
    return ("sh" if mkt == "SH" else "sz") + num


def _prev_close(code: str, date: str):
    con = sqlite3.connect(f"{BARS.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        r = con.execute(
            "SELECT close FROM daily_bar WHERE code=? AND adjust='qfq' AND date<? "
            "ORDER BY date DESC LIMIT 1", (code, date)).fetchone()
        v = con.execute(
            "SELECT AVG(volume) FROM (SELECT volume FROM daily_bar WHERE code=? AND adjust='qfq' "
            "AND date<? ORDER BY date DESC LIMIT 20)", (code, date)).fetchone()
    finally:
        con.close()
    return (r[0] if r else None), (v[0] if v else None)


def _minute_bars(code: str):
    import akshare as ak
    df = ak.stock_zh_a_hist_min_sina(symbol=_to_sina(code), period="1")
    if df is None or df.empty:
        return None
    df = df.copy()
    df["day"] = df["day"].astype(str)
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    return df


def analyse(code: str, date: str, name: str = "") -> dict:
    bars = _minute_bars(code)
    if bars is None:
        return {"code": code, "name": name, "error": "无分钟数据"}
    day = bars[bars["day"].str[:10] == date]
    if day.empty:
        return {"code": code, "name": name, "error": f"{date} 无分钟数据（新浪仅近 8 日）"}
    day = day.sort_values("day")
    # ★实测：新浪 1 分钟线**没有 09:30 集合竞价 bar**，首根是 09:31（其成交量已含竞价撮合量）
    #   → 用 09:31 作为开盘量，承接取其后 4 分钟（09:32-09:35）
    first_bar = day.iloc[[0]]
    hold_bars = day.iloc[1:5]
    if first_bar.empty:
        return {"code": code, "name": name, "error": "缺开盘 bar"}
    pc, avg_vol = _prev_close(code, date)
    if not pc or not avg_vol:
        return {"code": code, "name": name, "error": "缺昨收/20日均量"}
    gap = float(first_bar["open"].iloc[0]) / float(pc) - 1.0
    v30 = float(first_bar["volume"].iloc[0])
    v5 = float(hold_bars["volume"].sum()) if not hold_bars.empty else 0.0
    # ★口径（本机无分钟历史，无法做"历史同分钟均值"）：用"占 20 日日均量比例"代替
    #   share20     = 开盘首根量 / 20 日均量（正常股 ~3%，热门股 20%+）
    #   hold_share  = 其后 4 分钟量 / 20 日均量
    #   两者都能在 9:26 用历史日线算出来（PIT），实盘/回测同口径。
    share20 = v30 / float(avg_vol) if avg_vol else 0.0
    hold_share = v5 / float(avg_vol) if avg_vol else 0.0
    per_min = float(avg_vol) / 240.0
    v30_ratio = v30 / per_min if per_min else 0.0
    first5_ratio = v5 / (per_min * max(1, len(hold_bars))) if per_min else 0.0

    vol_s = 4 if share20 >= 0.20 else 3 if share20 >= 0.12 else 2 if share20 >= 0.07 else 1 if share20 >= 0.04 else 0
    dir_s = 3 if gap >= 0.03 else 2 if gap >= 0.01 else 1 if gap >= 0 else 0
    hold_s = 3 if hold_share >= 0.30 else 2 if hold_share >= 0.20 else 1 if hold_share >= 0.10 else 0
    strength = vol_s + dir_s + hold_s

    # ★2026-11-29 用户裁决：四档分级（原来只有不执行/可执行，把强势误判成诱多）
    #   诱多   = 高开>5% 且承接<50%（放量不接 → 出货）
    #   减半仓 = 强度>=6 且承接>=50%（真强势，但 5-20 日有反转风险 → 降仓不放弃）
    #   等回踩 = 强度>=6 但承接一般，或 高开>2% 且承接<25%
    if gap > 0.05 and hold_share < 0.50:
        tier, advice = "不执行", "高开诱多，放弃"
        why = f"高开 {gap:.1%} 但承接仅 {hold_share:.0%}（放量不接 = 出货特征）"
    elif strength >= 6 and hold_share >= 0.50:
        tier, advice = "减半仓", "仓位减半，止损上移"
        why = f"竞价强度 {strength}/10 + 承接 {hold_share:.0%}（强势，但防 5-20 日反转）"
    elif strength >= 6:
        tier, advice = "等回踩", "不追高，回踩再进"
        why = f"竞价强度 {strength}/10，承接一般 {hold_share:.0%}"
    elif gap > 0.02 and hold_share < 0.25:
        tier, advice = "等回踩", "不追高，回踩再进"
        why = f"高开 {gap:.1%} 但承接仅 {hold_share:.0%}"
    else:
        tier, advice = "正常执行", "按计划执行"
        why = f"强度 {strength}/10 · 高开 {gap:+.1%} · 开盘占日均 {share20:.0%} · 承接 {hold_share:.0%}"
    verdict = tier

    return {
        "code": code, "name": name, "gap": round(gap, 4),
        "v30_ratio": round(v30_ratio, 2), "first5_ratio": round(first5_ratio, 2),
        "share20": round(share20, 4), "hold_share": round(hold_share, 4),
        "strength": strength, "tier": tier, "advice": advice,
        "verdict": verdict, "why": why,
    }


def load_candidates():
    files = sorted(LOGS.glob("tech_pitch_*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        return []
    d = json.loads(files[-1].read_text(encoding="utf-8"))
    return [(e["code"], e.get("name", "")) for e in d.get("entries", [])]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="交易日 YYYY-MM-DD（默认：bars 最新交易日）")
    ap.add_argument("--codes", default=None, help="逗号分隔，指定股票")
    args = ap.parse_args()

    # ★2026-11-29 实盘修正：默认用**今天**（系统日期），不是 bars 的最新日。
    #   原因：9:36 跑时当日日线还没入库，bars MAX(date) 会是昨天 → 会去分析昨天的竞价，
    #   得到的是过期裁决。历史复盘请显式传 --date。
    date = args.date or datetime.now().strftime("%Y-%m-%d")

    if args.codes:
        cands = [(c.strip(), "") for c in args.codes.split(",") if c.strip()]
    else:
        cands = load_candidates()
    if not cands:
        print("无候选（先跑 tech_pitch_v3 生成短线池）")
        return 1

    rows = [analyse(c, date, n) for c, n in cands]
    ok = [r for r in rows if "error" not in r]

    LOGS.mkdir(exist_ok=True)
    # ★2026-11-29：无有效行（非交易日 / 未到 9:31）→ 不写文件、不覆盖已有裁决
    if not ok:
        print(f"竞价过滤 {date}：无有效分钟数据（非交易日或未开盘），不写结果文件")
        for r in rows:
            print(f"  {r['code']} {r.get('name','')} 跳过：{r.get('error')}")
        return 0
    out = LOGS / f"auction_filter_{date}.json"
    out.write_text(json.dumps({
        "date": date, "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "n": len(rows), "rows": rows,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    # 合并进 scan 可消费的 auction_signal.json
    sig_path = LOGS / "auction_signal.json"
    sig = {}
    if sig_path.exists():
        try:
            sig = json.loads(sig_path.read_text(encoding="utf-8"))
        except Exception:
            sig = {}
    d8 = date.replace("-", "")
    sig.setdefault(d8, {})
    for r in ok:
        sig[d8][r["code"]] = {k: r[k] for k in ("gap", "v30_ratio", "first5_ratio", "share20", "hold_share", "strength")}
    sig_path.write_text(json.dumps(sig, ensure_ascii=False), encoding="utf-8")
    # ★scan 的 load_auction_signals 用 glob("auction_signal_*.json")，所以再落一份带日期的
    (LOGS / f"auction_signal_{d8}.json").write_text(
        json.dumps({d8: sig[d8]}, ensure_ascii=False), encoding="utf-8")

    print(f"竞价过滤 {date}（{len(rows)} 只）→ {out.name}")
    for r in rows:
        if "error" in r:
            print(f"  {r['code']} {r.get('name',''):<6} 跳过：{r['error']}")
        else:
            print(f"  {r['code']} {r.get('name',''):<6} {r['tier']:<6} {r.get('advice',''):<12} "
                  f"gap={r['gap']:+.1%} 开盘量占日均={r['share20']:.1%} 承接={r['hold_share']:.1%} strength={r['strength']}")
    from collections import Counter
    cnt = Counter(r["tier"] for r in ok)
    print("结论：" + " / ".join(f"{k} {v}" for k, v in cnt.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
