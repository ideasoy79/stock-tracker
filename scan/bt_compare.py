#!/usr/bin/env python3
"""
묶음 종목 수 비교 백테스트 — "모든 종목을 다 살 수 없으니, 몇 종목만 사면 어떻게 되나?"

지금 규칙(12/4~)을 그대로 두고 '묶음 안에서 몇 종목을 사느냐'만 바꿔서 3년을 다시 계산한다.
- 공통: 시장 필터(테마 평균 60일·20일 모두 +) · 20일 수익률 상위 테마 · 20일선 +10% 이내 종목만
        다음날 시가 매수 → 10거래일째 종가 정리 · 동시 묶음 최대 2개 · 왕복 비용 BT_COST%
- 바꾸는 것: 테마 수(3/1) × 테마당 종목 수(5/3/2/1), 그리고 현행 묶음에서 무작위로 3·5종목만 고른 경우(운의 폭)
결과: scan/bt_compare.json  · Actions 로그에도 표로 출력
※ 지금 상장된 종목만 대상(생존 편향) · 과거 성과는 미래 수익을 보장하지 않음
"""
import json
import os
import random
import statistics as st
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import volume_scan as vs  # noqa: E402
import theme_flow as tf  # noqa: E402

BT_DAYS = int(os.environ.get("BT_DAYS", 760))
COST = float(os.environ.get("BT_COST", 0.35))
GAP_MAX = float(getattr(tf, "GAP_MAX", 10))
HOLD, K = 10, 2
SEEDS = int(os.environ.get("BT_SEEDS", 40))
CUTOFF = (datetime.now() - timedelta(days=int(BT_DAYS * 1.45))).strftime("%Y-%m-%d")
OUT = os.path.join(HERE, "bt_compare.json")

VARIANTS = [  # (이름, 테마 수, 테마당 종목 수)
    ("현행: 3테마 × 5종목 (최대 15)", 3, 5),
    ("3테마 × 3종목 (최대 9)", 3, 3),
    ("3테마 × 2종목 (최대 6)", 3, 2),
    ("3테마 × 1종목 (3종목)", 3, 1),
    ("1위 테마 × 5종목", 1, 5),
    ("1위 테마 × 3종목", 1, 3),
    ("1위 테마 × 1종목 (1종목)", 1, 1),
]
RANDOM = [3, 5]   # 현행 묶음에서 무작위로 n종목만 산 경우


def load_all():
    vs.init_kis()
    universe = [s for s in vs.get_universe() if not vs.is_excluded(s["name"], s["code"])]
    print(f"[대상] {len(universe)}종목 · {BT_DAYS}거래일", flush=True)

    def load(s):
        rows = vs.fetch_daily(s["code"], BT_DAYS)
        if len(rows) < 200 and vs.kis:
            try:
                rows = vs.kis.daily(s["code"], BT_DAYS)
            except Exception:
                pass
        rows = [x for x in rows if min(x["o"], x["h"], x["l"], x["c"]) > 0 and x["d"] >= CUTOFF]
        return s, rows
    keep, fails = {}, 0
    with ThreadPoolExecutor(max_workers=vs.WORKERS) as ex:
        futs = [ex.submit(load, s) for s in universe]
        for k, f in enumerate(as_completed(futs), 1):
            s, rows = f.result()
            if len(rows) < 260:
                fails += 1
                continue
            keep[s["code"]] = [{"d": x["d"], "o": x["o"], "c": x["c"], "a": x.get("a") or x["c"] * x["v"]} for x in rows]
            if k % 500 == 0:
                print(f"  … {k}/{len(universe)}", flush=True)
    print(f"[시세] 성공 {len(keep)} · 실패 {fails}", flush=True)
    return keep


def prepare(keep):
    dates, idx, dret = tf.build(keep, tf.load_themes())
    T = len(dates)
    pos = {d: i for i, d in enumerate(dates)}
    close, gap, cliq = {}, {}, {}
    for c, rows in keep.items():
        cl, g, a = [None] * T, [None] * T, [0.0] * T
        prev = None
        for r in rows:
            i = pos[r["d"]]
            cl[i] = r["c"]
            a[i] = float(r["a"] or 0)
            if prev and prev > 0 and r.get("o"):
                x = r["o"] / prev - 1
                if abs(x) < 0.35:
                    g[i] = x
            prev = r["c"]
        pre = [0.0]
        for v in a:
            pre.append(pre[-1] + v)
        close[c], gap[c], cliq[c] = cl, g, pre
    return dates, idx, dret, close, gap, cliq


def main():
    t0 = time.time()
    keep = load_all()
    if not keep:
        sys.exit("시세를 받지 못했어요")
    dates, idx, dret, close, gap, cliq = prepare(keep)
    names = list(idx)
    T = len(dates)
    print(f"[테마] {len(names)}개 · {dates[70]} ~ {dates[-1]}", flush=True)
    P = {}
    for n in names:
        x, arr = 1.0, []
        for v in idx[n]["ret"]:
            x *= 1 + v
            arr.append(x)
        P[n] = arr
    mk = {}

    def m(t, k):
        if (t, k) not in mk:
            mk[(t, k)] = st.mean(P[n][t] / P[n][t - k] - 1 for n in names)
        return mk[(t, k)]

    def ok(t):
        return m(t, 60) > 0 and m(t, 20) > 0

    def gap_ok(c, t):
        cl = [v for v in close[c][max(0, t - 40):t + 1] if v]
        if close[c][t] is None or len(cl) < 20:
            return False
        return close[c][t] <= sum(cl[-20:]) / 20 * (1 + GAP_MAX / 100)

    pk = {}

    def ranked(t):   # [테마1 종목 순서, 테마2 …] (거래대금 순 · 20일선 +10% 이내만)
        if t not in pk:
            th = sorted(names, key=lambda n: -(P[n][t] / P[n][t - 20]))[:3]
            out = []
            for n in th:
                mem = [c for c in idx[n]["members"] if dret[c][t] is not None]
                mem.sort(key=lambda c: -(cliq[c][t + 1] - cliq[c][max(0, t - 19)]))
                out.append([c for c in mem if gap_ok(c, t)][:5])
            pk[t] = out
        return pk[t]

    def pick_fixed(nth, per):
        def f(t, rng=None):
            out = []
            for lst in ranked(t)[:nth]:
                for c in lst[:per]:
                    if c not in out:
                        out.append(c)
            return out
        return f

    def pick_random(n):
        base = pick_fixed(3, 5)

        def f(t, rng):
            cs = base(t)
            return rng.sample(cs, n) if len(cs) > n else cs
        return f

    def run(pick, a, b, seed=None):
        rng = random.Random(seed)
        cash, coh, eq, rets, sizes = 1.0, [], [], [], []
        for t in range(a, b):
            for co in coh:
                for p_ in co["pos"]:
                    r = dret[p_["c"]][t]
                    if t == co["buy"]:
                        g = gap[p_["c"]][t]
                        if g is not None and r is not None:
                            p_["v"] *= (1 + r) / (1 + g)
                    elif r is not None:
                        p_["v"] *= 1 + r
            keep_ = []
            for co in coh:
                if t >= co["sell"]:
                    v = sum(p_["v"] for p_ in co["pos"]) * (1 - COST / 100)
                    cash += v
                    rets.append(v / co["inv"] - 1)
                else:
                    keep_.append(co)
            coh = keep_
            tot = cash + sum(p_["v"] for co in coh for p_ in co["pos"])
            eq.append(tot)
            if t + HOLD >= b or len(coh) >= K or t < 70 or not ok(t):
                continue
            cs = pick(t, rng)
            if not cs:
                continue
            money = min(cash, tot / K)
            cash -= money
            sizes.append(len(cs))
            coh.append({"buy": t + 1, "sell": t + HOLD, "inv": money, "pos": [{"c": c, "v": money / len(cs)} for c in cs]})
        pk_, mdd = eq[0], 0.0
        for v in eq:
            pk_ = max(pk_, v)
            mdd = min(mdd, v / pk_ - 1)
        yrs = len(eq) / 245
        return {"cagr": round((eq[-1] ** (1 / yrs) - 1) * 100, 1) if eq[-1] > 0 else -100.0,
                "total": round((eq[-1] - 1) * 100, 1), "mdd": round(mdd * 100, 1), "n": len(rets),
                "avgN": round(st.mean(sizes), 1) if sizes else 0,
                "win": round(sum(1 for x in rets if x > 0) / len(rets) * 100, 1) if rets else None,
                "worst": round(min(rets) * 100, 1) if rets else None, "best": round(max(rets) * 100, 1) if rets else None}

    mid = 70 + (T - 70) // 2
    res = []
    for name, nth, per in VARIANTS:
        f = pick_fixed(nth, per)
        r = {"name": name, "themes": nth, "per": per, "all": run(f, 70, T), "first": run(f, 70, mid), "second": run(f, mid, T)}
        res.append(r)
        a = r["all"]
        print(f"  {name:<26} 연 {a['cagr']:+6.1f}% · 낙폭 {a['mdd']:6.1f}% · 묶음 {a['n']} · 평균 {a['avgN']}종목 · "
              f"최악 묶음 {a['worst']}% · 전반 {r['first']['cagr']:+.1f} / 후반 {r['second']['cagr']:+.1f}", flush=True)
    rnd = []
    for n in RANDOM:
        runs = [run(pick_random(n), 70, T, seed=s) for s in range(SEEDS)]
        cg = sorted(x["cagr"] for x in runs)
        md = sorted(x["mdd"] for x in runs)
        q = lambda arr, p: arr[min(len(arr) - 1, int(len(arr) * p))]
        r = {"name": f"현행 묶음에서 무작위 {n}종목", "n": n, "seeds": SEEDS,
             "cagr": {"p10": q(cg, .1), "mid": q(cg, .5), "p90": q(cg, .9), "min": cg[0], "max": cg[-1]},
             "mdd": {"p10": q(md, .1), "mid": q(md, .5), "p90": q(md, .9), "worst": md[0]}}
        rnd.append(r)
        print(f"  {r['name']:<26} 연 {r['cagr']['p10']:+.1f} ~ {r['cagr']['p90']:+.1f}% (가운데 {r['cagr']['mid']:+.1f}) · "
              f"낙폭 가운데 {r['mdd']['mid']}% · 최악 {r['mdd']['worst']}%", flush=True)
    out = {"kind": "sv4-bt-compare", "version": 1, "generatedAt": datetime.now(vs.KST).isoformat(timespec="seconds"),
           "period": {"from": dates[70], "to": dates[-1], "cut": dates[mid]}, "universe": len(keep), "themes": len(names),
           "rule": {"hold": HOLD, "K": K, "gapMax": GAP_MAX, "filter": "테마 평균 60일·20일 모두 +", "cost": COST,
                    "entry": "제안 다음날 시가", "exit": "10거래일째 종가"},
           "variants": res, "random": rnd,
           "caveats": ["지금 상장된 종목만 대상(상장폐지 제외) → 실제보다 좋게 나올 수 있음", "과거 성과는 미래 수익을 보장하지 않음"]}
    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, indent=1)
    print(f"[완료] {time.time() - t0:.0f}초 → {OUT}", flush=True)


if __name__ == "__main__":
    main()
