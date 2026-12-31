#!/usr/bin/env python3
"""
fix27 검증 백테스트 — ④ 트레일링 익절 · ① 테마 순환 배지 · ③ 실적형/테마형 · ⑥ 전년 주도

기준값은 결과를 보기 전에 고정 (2026-12-30 대표님 승인):
  ④ 본전 상향 +15% · 익절 고점 대비 -10% · 20일선 이탈은 +15% 도달 뒤에만 · 익절·손절 매도는 다음 날 시가
     보유 연장: 10거래일째 종가가 20일선 위 + 테마가 지도 '주도'(시장 대비 60일·20일 모두 위)면 5거래일씩, 최대 40거래일
  ① 순위 상승폭 = 60일 순위 − 20일 순위 · 배지 = 상승폭 상위 10% + 20일 수익률 상위 30%
  ③ 실적형 = 최근 공시 분기 영업이익 전년 동기 대비 2배 이상(또는 적자→흑자) 또는 최근 1년 공급계약 '매출액 대비 %' 합계 ≥ 30%
  ⑥ 전년 주도 = 2025년 1년 테마 수익률 상위 10%
공통: 묶음 = 시장 필터(테마 평균 60일·20일 모두 +) · 20일 상위 3테마 · 테마별 거래대금 상위 5종목(20일선 +10% 이내)
      다음날 시가 매수 · 동시 묶음 2개 · 왕복 비용 BT_COST%
결과: scan/bt_fix27.json · Actions 로그에 표
※ 지금 상장된 종목만 대상(생존 편향) · 과거 성과는 미래 수익을 보장하지 않음
"""
import io
import json
import os
import re
import statistics as st
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, date

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import volume_scan as vs  # noqa: E402
import theme_flow as tf  # noqa: E402

BT_DAYS = int(os.environ.get("BT_DAYS", 780))
COST = float(os.environ.get("BT_COST", 0.35))
GAP_MAX = float(getattr(tf, "GAP_MAX", 10))
HOLD, K = 10, 2
UP, TRAIL, MAXD, EXT = 0.15, 0.10, 40, 5          # 고정 기준값
CUTOFF = (datetime.now() - timedelta(days=int(BT_DAYS * 1.45))).strftime("%Y-%m-%d")
OUT = os.path.join(HERE, "bt_fix27.json")
DART = "https://opendart.fss.or.kr/api"
DKEY = os.environ.get("DART_KEY", "").strip()
Y26 = "2026-01-01"
CASES = {"036930": "주성엔지니어링", "009150": "삼성전기", "000500": "가온전선"}
CLAIMS = {"000500": "가온전선", "010170": "대한광통신", "053800": "안랩", "036930": "주성엔지니어링", "009150": "삼성전기",
          "064350": "현대로템", "042660": "한화오션"}
CASE_THEME = "보안주(정보)"


def log(*a):
    print(*a, flush=True)


# ───────── 시세 ─────────
def load_all():
    vs.init_kis()
    universe = [s for s in vs.get_universe() if not vs.is_excluded(s["name"], s["code"])]
    log(f"[대상] {len(universe)}종목 · {BT_DAYS}거래일")

    def load(s):
        rows = vs.fetch_daily(s["code"], BT_DAYS)
        if len(rows) < 200 and vs.kis:
            try:
                rows = vs.kis.daily(s["code"], BT_DAYS)
            except Exception:
                pass
        rows = [x for x in rows if min(x["o"], x["h"], x["l"], x["c"]) > 0 and x["d"] >= CUTOFF]
        return s, rows
    keep, names, fails = {}, {}, 0
    with ThreadPoolExecutor(max_workers=vs.WORKERS) as ex:
        for f in as_completed([ex.submit(load, s) for s in universe]):
            s, rows = f.result()
            if len(rows) < 120:
                fails += 1
                continue
            keep[s["code"]] = [{"d": x["d"], "o": x["o"], "c": x["c"], "a": x.get("a") or x["c"] * x["v"]} for x in rows]
            names[s["code"]] = s["name"]
    log(f"[시세] 성공 {len(keep)} · 실패 {fails}")
    return keep, names


def prepare(keep):
    dates, idx, dret = tf.build(keep, tf.load_themes())
    T = len(dates)
    pos = {d: i for i, d in enumerate(dates)}
    close, opn, gap, cliq = {}, {}, {}, {}
    for c, rows in keep.items():
        cl, op, g, a = [None] * T, [None] * T, [None] * T, [0.0] * T
        prev = None
        for r in rows:
            i = pos[r["d"]]
            cl[i], op[i] = r["c"], r.get("o")
            a[i] = float(r["a"] or 0)
            if prev and prev > 0 and r.get("o"):
                x = r["o"] / prev - 1
                if abs(x) < 0.35:
                    g[i] = x
            prev = r["c"]
        pre = [0.0]
        for v in a:
            pre.append(pre[-1] + v)
        close[c], opn[c], gap[c], cliq[c] = cl, op, g, pre
    return dates, idx, dret, close, opn, gap, cliq


def main():
    t0 = time.time()
    keep, names = load_all()
    if not keep:
        sys.exit("시세를 받지 못했어요")
    dates, idx, dret, close, opn, gap, cliq = prepare(keep)
    names_th = list(idx)
    T = len(dates)
    i26 = next((i for i, d in enumerate(dates) if d >= Y26), T)
    log(f"[테마] {len(names_th)}개 · {dates[0]} ~ {dates[-1]} · 2026 시작 {dates[i26] if i26 < T else '-'}")
    P = {}
    for n in names_th:
        x, arr = 1.0, []
        for v in idx[n]["ret"]:
            x *= 1 + v
            arr.append(x)
        P[n] = arr
    mk = {}

    def m(t, k):
        if (t, k) not in mk:
            mk[(t, k)] = st.mean(P[n][t] / P[n][t - k] - 1 for n in names_th)
        return mk[(t, k)]

    def ok(t):
        return m(t, 60) > 0 and m(t, 20) > 0

    lead_c = {}

    def lead(n, t):        # 지도 '주도' 칸: 시장(테마 평균) 대비 60일·20일 모두 위
        if (n, t) not in lead_c:
            lead_c[(n, t)] = n in P and t >= 60 and P[n][t] / P[n][t - 60] - 1 > m(t, 60) and P[n][t] / P[n][t - 20] - 1 > m(t, 20)
        return lead_c[(n, t)]

    ma_c = {}

    def ma20(c, t):
        if (c, t) not in ma_c:
            cl = [v for v in close[c][max(0, t - 45):t + 1] if v]
            ma_c[(c, t)] = sum(cl[-20:]) / 20 if len(cl) >= 20 else None
        return ma_c[(c, t)]

    def gap_ok(c, t):
        a_ = ma20(c, t)
        return close[c][t] is not None and a_ is not None and close[c][t] <= a_ * (1 + GAP_MAX / 100)

    pk = {}

    def pick(t):            # [(code, theme)] — 현행 규칙 그대로
        if t not in pk:
            th = sorted(names_th, key=lambda n: -(P[n][t] / P[n][t - 20]))[:3]
            out, seen = [], set()
            for n in th:
                mem = [c for c in idx[n]["members"] if dret[c][t] is not None]
                mem.sort(key=lambda c: -(cliq[c][t + 1] - cliq[c][max(0, t - 19)]))
                for c in [c for c in mem if gap_ok(c, t)][:5]:
                    if c not in seen:
                        seen.add(c)
                        out.append((c, n))
            pk[t] = out
        return pk[t]

    # ───────── ④ 묶음 시뮬레이션 ─────────
    def run(var, a, b):
        B_, C_, D_ = var in "BCD", var in "CD", var == "D"
        cash, coh, eq, trades = 1.0, [], [], []
        for t in range(a, b):
            for co in coh:
                for p_ in co["pos"]:
                    if p_["out"]:
                        continue
                    c = p_["c"]
                    if p_.get("pend"):                      # 어제 종가에 신호 → 오늘 시가 매도
                        g = gap[c][t]
                        if g is not None:
                            p_["v"] *= 1 + g
                        v = p_["v"] * (1 - COST / 100)
                        cash += v
                        p_["out"] = True
                        trades.append({"ret": v / p_["inv"] - 1, "days": t - co["buy"], "why": p_["pend"], "c": c, "d": dates[co["buy"]]})
                        continue
                    r = dret[c][t]
                    if t == co["buy"]:
                        g = gap[c][t]
                        p_["entry"] = opn[c][t] or (close[c][t - 1] if close[c][t - 1] else close[c][t])
                        if g is not None and r is not None:
                            p_["v"] *= (1 + r) / (1 + g)
                    elif r is not None:
                        p_["v"] *= 1 + r
                    px = close[c][t]
                    if px and p_.get("entry"):
                        p_["maxc"] = max(p_.get("maxc") or px, px)
                        if px / p_["entry"] - 1 >= UP:
                            p_["hit"] = True
            for co in coh:
                for p_ in co["pos"]:
                    if p_["out"] or p_.get("pend"):
                        continue
                    c, px = p_["c"], close[p_["c"]][t]
                    if t >= p_["end"]:                      # 정리일(10거래일째 · 연장 끝) 종가
                        held = t - co["buy"] + 1
                        a20 = ma20(c, t)
                        if D_ and px and a20 and px > a20 and lead(p_["th"], t) and held + EXT <= MAXD:
                            p_["end"] = t + EXT
                            p_["ext"] = p_.get("ext", 0) + 1
                            continue
                        v = p_["v"] * (1 - COST / 100)
                        cash += v
                        p_["out"] = True
                        trades.append({"ret": v / p_["inv"] - 1, "days": held, "why": "연장 끝" if p_.get("ext") else "10일 정리", "c": c,
                                       "d": dates[co["buy"]]})
                        continue
                    if not px or not p_.get("hit"):
                        continue
                    if B_ and px < p_["entry"]:
                        p_["pend"] = "본전 손절"
                    elif C_ and (px < p_["maxc"] * (1 - TRAIL) or (ma20(c, t) and px < ma20(c, t))):
                        p_["pend"] = "익절"
            coh = [co for co in coh if not all(p_["out"] for p_ in co["pos"])]
            tot = cash + sum(p_["v"] for co in coh for p_ in co["pos"] if not p_["out"])
            eq.append(tot)
            if t + HOLD >= b or len(coh) >= K or t < 70 or not ok(t):
                continue
            cs = pick(t)
            if not cs:
                continue
            money = min(cash, tot / K)
            cash -= money
            coh.append({"buy": t + 1, "pos": [{"c": c, "th": n, "v": money / len(cs), "inv": money / len(cs), "end": t + HOLD, "out": False}
                                              for c, n in cs]})
        if not eq:
            return None
        pk_, mdd = eq[0], 0.0
        for v in eq:
            pk_ = max(pk_, v)
            mdd = min(mdd, v / pk_ - 1)
        yrs = len(eq) / 245
        rs = [x["ret"] for x in trades]
        win = [x for x in rs if x > 0]
        why = {}
        for x in trades:
            why[x["why"]] = why.get(x["why"], 0) + 1
        return {"cagr": round((eq[-1] ** (1 / yrs) - 1) * 100, 1) if eq[-1] > 0 else -100.0, "total": round((eq[-1] - 1) * 100, 1),
                "mdd": round(mdd * 100, 1), "trades": len(trades), "bundles": len({x["d"] for x in trades}),
                "days": round(st.mean(x["days"] for x in trades), 1) if trades else None,
                "win": round(len(win) / len(rs) * 100, 1) if rs else None,
                "avgWin": round(st.mean(win) * 100, 1) if win else None,
                "avgLoss": round(st.mean([x for x in rs if x <= 0]) * 100, 1) if len(win) < len(rs) else None,
                "best": round(max(rs) * 100, 1) if rs else None, "why": why}

    mid = 70 + (T - 70) // 2
    VAR = {"A": "지금 규칙 (10거래일째 종가 정리)", "B": "A + +15% 뒤 본전 손절", "C": "B + 익절 신호(고점 -10% · 20일선 이탈)",
           "D": "C + 보유 연장(최대 40거래일)"}
    res4 = []
    for v, lab in VAR.items():
        r = {"var": v, "name": lab, "all": run(v, 70, T), "first": run(v, 70, mid), "second": run(v, mid, T),
             "y2026": run(v, i26, T) if i26 < T - 30 else None}
        res4.append(r)
        a = r["all"]
        log(f"  ④{v} {lab:<34} 연 {a['cagr']:+6.1f}% 낙폭 {a['mdd']:6.1f}% 거래 {a['trades']} 묶음 {a['bundles']} 보유 {a['days']}일 "
            f"승 {a['win']}% 이긴평균 {a['avgWin']}% · 전반 {r['first']['cagr']:+.1f}/{r['first']['mdd']} 후반 {r['second']['cagr']:+.1f}/{r['second']['mdd']}"
            + (f" · 2026 {r['y2026']['cagr']:+.1f}/{r['y2026']['mdd']} 거래 {r['y2026']['trades']}" if r["y2026"] else "") + f" {a['why']}")

    # 사례: 2026년에 규칙이 처음 고른 날부터 한 종목만 A vs D
    def single(c, n, t, var):
        b0 = t + 1
        e = opn[c][b0] or close[c][t]
        mx, hit, end, ext = None, False, t + HOLD, 0
        for s in range(b0, T):
            px = close[c][s]
            if not px:
                continue
            mx = max(mx or px, px)
            if px / e - 1 >= UP:
                hit = True
            held = s - b0 + 1
            if s >= end:
                a20 = ma20(c, s)
                if var == "D" and a20 and px > a20 and lead(n, s) and held + EXT <= MAXD:
                    end, ext = s + EXT, ext + 1
                else:
                    return {"exit": dates[s], "px": px, "ret": round((px / e - 1) * 100, 1), "days": held, "why": "연장 끝" if ext else "10일 정리"}
            if var == "D" and hit:
                a20 = ma20(c, s)
                if px < e or px < mx * (1 - TRAIL) or (a20 and px < a20):
                    s2 = min(s + 1, T - 1)
                    xp = opn[c][s2] or px
                    return {"exit": dates[s2], "px": xp, "ret": round((xp / e - 1) * 100, 1), "days": s2 - b0 + 1,
                            "why": "본전 손절" if px < e else "익절"}
        return {"exit": dates[-1], "px": close[c][-1], "ret": round((close[c][-1] / e - 1) * 100, 1), "days": T - b0, "why": "보유 중"}

    def year_stats(c):
        cl = close.get(c)
        if not cl:
            return None
        base_i = max((i for i in range(i26) if cl[i]), default=None)
        if base_i is None:
            return None
        b = cl[base_i]
        seg = [(i, cl[i]) for i in range(i26, T) if cl[i]]
        if not seg:
            return None
        pi, pv = max(seg, key=lambda x: x[1])
        last = seg[-1][1]
        return {"base": dates[base_i], "ytd": round((last / b - 1) * 100, 1), "peak": round((pv / b - 1) * 100, 1), "peakD": dates[pi],
                "give": round((1 - last / pv) * 100, 1)}

    cases = []
    for c, nm in CASES.items():
        ys = year_stats(c)
        first = next(((t, n) for t in range(max(i26 - 1, 70), T - 1) if ok(t) for cc, n in pick(t) if cc == c), None)
        row = {"code": c, "name": nm, "year": ys}
        if first:
            t, n = first
            row.update({"picked": dates[t], "theme": n, "entry": opn[c][t + 1] or close[c][t], "A": single(c, n, t, "A"), "D": single(c, n, t, "D")})
        cases.append(row)
        log(f"  ④사례 {nm}: 2026 {ys} · 처음 제안 {row.get('picked', '없음')} {row.get('theme', '')} · A {row.get('A')} · D {row.get('D')}")
    claims = {nm: year_stats(c) for c, nm in CLAIMS.items()}
    log(f"  [확인] {claims}")

    # ───────── ① 순위 급상승 배지 ─────────
    def ranks(t, k):
        o = sorted(names_th, key=lambda n: -(P[n][t] / P[n][t - k]))
        return {n: i + 1 for i, n in enumerate(o)}

    def badge(t):
        r60, r20 = ranks(t, 60), ranks(t, 20)
        up = {n: r60[n] - r20[n] for n in names_th}
        cut = sorted(up.values())[int(len(up) * 0.9)]
        N = len(names_th)
        return [n for n in names_th if up[n] >= cut and r20[n] <= N * 0.3], up, r20

    def fwd(n, t, h):
        return P[n][t + h] / P[n][t] - 1 - st.mean(P[x][t + h] / P[x][t] - 1 for x in names_th)

    ev = {"badge": [], "top3": [], "top30": []}
    for t in range(70, T - 20, 5):
        bs, up, r20 = badge(t)
        top3 = sorted(names_th, key=lambda n: r20[n])[:3]
        top30 = [n for n in names_th if r20[n] <= len(names_th) * 0.3]
        for key, lst in (("badge", bs), ("top3", top3), ("top30", top30)):
            for n in lst:
                ev[key].append({"t": t, "d": dates[t], "n": n, "f10": fwd(n, t, 10), "f20": fwd(n, t, 20)})

    def summ(rows):
        if not rows:
            return None
        f10, f20 = [x["f10"] for x in rows], [x["f20"] for x in rows]
        return {"n": len(rows), "ex10": round(st.mean(f10) * 100, 2), "ex20": round(st.mean(f20) * 100, 2),
                "med20": round(st.median(f20) * 100, 2), "pos20": round(sum(1 for x in f20 if x > 0) / len(f20) * 100, 1)}
    res1 = {}
    for key, rows in ev.items():
        res1[key] = {"all": summ(rows), "first": summ([x for x in rows if x["t"] < mid]), "second": summ([x for x in rows if x["t"] >= mid]),
                     "y2026": summ([x for x in rows if x["d"] >= Y26])}
        log(f"  ①{key}: {res1[key]}")
    case1 = None
    if CASE_THEME in P:
        s0 = next((i for i, d in enumerate(dates) if d >= "2026-06-01"), T)
        fb = next((t for t in range(s0, T) if CASE_THEME in badge(t)[0]), None)
        ft = next((t for t in range(s0, T) if CASE_THEME in sorted(names_th, key=lambda n: -(P[n][t] / P[n][t - 20]))[:3]), None)
        pkv = max(range(s0, T), key=lambda i: P[CASE_THEME][i])
        case1 = {"badge": dates[fb] if fb else None, "top3": dates[ft] if ft else None, "peak": dates[pkv],
                 "badge_to_top3": round((P[CASE_THEME][ft] / P[CASE_THEME][fb] - 1) * 100, 1) if fb and ft and ft > fb else None,
                 "badge_to_peak": round((P[CASE_THEME][pkv] / P[CASE_THEME][fb] - 1) * 100, 1) if fb and pkv > fb else None,
                 "top3_to_peak": round((P[CASE_THEME][pkv] / P[CASE_THEME][ft] - 1) * 100, 1) if ft and pkv > ft else None}
        log(f"  ①사례 {CASE_THEME}: {case1}")

    # ───────── ⑥ 전년 주도 ─────────
    res6 = None
    i25 = next((i for i, d in enumerate(dates) if d >= "2025-01-01"), None)
    if i25 and i26 < T and i25 > 0:
        e24, e25 = i25 - 1, i26 - 1
        r25 = {n: P[n][e25] / P[n][e24] - 1 for n in names_th}
        r26 = {n: P[n][T - 1] / P[n][e25] - 1 for n in names_th}
        top = sorted(names_th, key=lambda n: -r25[n])[:max(1, len(names_th) // 10)]
        g = lambda L: {"n": len(L), "med26": round(st.median(r26[n] for n in L) * 100, 1), "avg26": round(st.mean(r26[n] for n in L) * 100, 1),
                       "neg": round(sum(1 for n in L if r26[n] < 0) / len(L) * 100, 1)}
        res6 = {"prevLead": g(top), "all": g(names_th), "themes": [{"n": n, "r25": round(r25[n] * 100, 1), "r26": round(r26[n] * 100, 1)} for n in top]}
        log(f"  ⑥ 전년 주도 {res6['prevLead']} vs 전체 {res6['all']}")

    # ───────── ③ 실적형 vs 테마형 (2026 상승률 상위) ─────────
    res3 = None
    try:
        res3 = earnings_check(close, dates, i26, T, names, year_stats)
    except Exception as e:
        log(f"  ③ 실패: {e}")

    out = {"kind": "sv4-bt-fix27", "version": 1, "generatedAt": datetime.now(vs.KST).isoformat(timespec="seconds"),
           "period": {"from": dates[70], "to": dates[-1], "cut": dates[mid], "y2026": dates[i26] if i26 < T else None},
           "universe": len(keep), "themes": len(names_th),
           "fixed": {"up": UP, "trail": TRAIL, "maxDays": MAXD, "ext": EXT, "hold": HOLD, "K": K, "cost": COST,
                     "exitPrice": "익절·본전 손절은 신호 다음 날 시가 · 10일 정리·연장 끝은 그날 종가", "ma20": "+15% 도달 뒤에만"},
           "trail": res4, "cases": cases, "claims": claims, "rotation": res1, "rotationCase": case1, "prevLead": res6, "earnings": res3,
           "caveats": ["지금 상장된 종목만 대상(상장폐지 제외) → 실제보다 좋게 나올 수 있음", "과거 성과는 미래 수익을 보장하지 않음"]}
    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, indent=1)
    log(f"[완료] {time.time() - t0:.0f}초 → {OUT}")


# ───────── DART ─────────
AVAIL = [("2025", "11014", "2025-11-14", "2025 3분기"), ("2025", "11011", "2026-03-31", "2025 사업보고서"),
         ("2026", "11013", "2026-05-15", "2026 1분기"), ("2026", "11012", "2026-08-14", "2026 반기"), ("2026", "11014", "2026-11-16", "2026 3분기")]


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except Exception:
        return None


def dget(path, **p):
    for _ in range(3):
        try:
            r = requests.get(f"{DART}/{path}", params=dict(p, crtfc_key=DKEY), timeout=20)
            time.sleep(0.12)
            return r
        except Exception:
            time.sleep(1)
    return None


def corp_map():
    r = dget("corpCode.xml")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    x = z.read(z.namelist()[0]).decode("utf-8", "ignore")
    out = {}
    for blk in re.findall(r"<list>(.*?)</list>", x, re.S):
        sc = re.search(r"<stock_code>\s*(\d{6})\s*</stock_code>", blk)
        cc = re.search(r"<corp_code>(\d+)</corp_code>", blk)
        if sc and cc:
            out[sc.group(1)] = cc.group(1)
    return out


_sample = []


def op_yoy(corp, yr, code):
    r = dget("fnlttSinglAcnt.json", corp_code=corp, bsns_year=yr, reprt_code=code)
    js = r.json() if r is not None else {}
    if js.get("status") != "000":
        return None
    rows = js.get("list") or []
    for div in ("CFS", "OFS"):
        for x in rows:
            if x.get("fs_div") != div:
                continue
            nm = (x.get("account_nm") or "").replace(" ", "")
            if nm in ("영업이익", "영업이익(손실)"):
                if len(_sample) < 3:
                    _sample.append({k: x.get(k) for k in x if "amount" in k or "nm" in k})
                o1 = _num(x.get("thstrm_amount"))
                o0 = _num(x.get("frmtrm_q_amount")) if code != "11011" and x.get("frmtrm_q_amount") else _num(x.get("frmtrm_amount"))
                if o1 is None or o0 is None:
                    return None
                return {"op": o1, "op0": o0}
    return None


def orders(corp, end):
    """공급계약 공시의 '매출액 대비 %' 합계 (end 이전 365일, 정정 공시 제외)"""
    bgn = (date.fromisoformat(end) - timedelta(days=365)).strftime("%Y%m%d")
    r = dget("list.json", corp_code=corp, bgn_de=bgn, end_de=end.replace("-", ""), pblntf_ty="I", page_count=100)
    js = r.json() if r is not None else {}
    tot, n = 0.0, 0
    for x in js.get("list") or []:
        nm = x.get("report_nm") or ""
        if "공급계약" not in nm or "해지" in nm or "정정" in nm:
            continue
        d = dget("document.xml", rcept_no=x["rcept_no"])
        try:
            z = zipfile.ZipFile(io.BytesIO(d.content))
            txt = " ".join(re.sub(r"<[^>]+>", " ", z.read(f).decode("utf-8", "ignore")) for f in z.namelist())
        except Exception:
            continue
        mm = re.search(r"매출액\s*대비\s*\(?\s*%\s*\)?\s*([0-9]+(?:\.[0-9]+)?)", txt)
        if mm:
            tot += float(mm.group(1))
            n += 1
    return round(tot, 1), n


def earnings_check(close, dates, i26, T, names, year_stats):
    if not DKEY:
        log("  ③ DART_KEY 없음 → 건너뜀")
        return {"skipped": "DART_KEY 없음"}
    ys = {c: year_stats(c) for c in close}
    ys = {c: v for c, v in ys.items() if v and v["base"] < "2026-01-01"}
    top = sorted(ys, key=lambda c: -ys[c]["ytd"])[:100]
    cm = corp_map()
    log(f"  ③ 상위 100종목 · DART 회사코드 {len(cm)}개")
    rows = []
    for k, c in enumerate(top, 1):
        y = ys[c]
        corp = cm.get(c)
        row = {"code": c, "name": names.get(c, c), "rank": k, **y}
        if not corp:
            row["type"] = "판단 불가"
            rows.append(row)
            continue
        rep = None
        for yr, code, av, lab in AVAIL:
            if av <= y["peakD"]:
                rep = (yr, code, lab)
        try:
            fin = op_yoy(corp, rep[0], rep[1]) if rep else None
        except Exception as e:
            fin = None
            log(f"    {c} 재무 오류 {e}")
        try:
            ordp, ordn = orders(corp, y["peakD"])
        except Exception as e:
            ordp, ordn = 0.0, 0
            log(f"    {c} 공시 오류 {e}")
        good = bool(fin and fin["op"] > 0 and (fin["op0"] <= 0 or fin["op"] >= 2 * fin["op0"]))
        row.update({"report": rep[2] if rep else None, "op": round(fin["op"] / 1e8) if fin else None, "op0": round(fin["op0"] / 1e8) if fin else None,
                    "ordPct": ordp, "ordN": ordn, "earn": good, "ord": ordp >= 30})
        row["type"] = "실적형" if (good or ordp >= 30) else ("판단 불가" if not fin and not ordn else "테마형")
        rows.append(row)
        if k % 20 == 0:
            log(f"    … {k}/100")
    log(f"  ③ 영업이익 원자료 예시: {_sample}")

    def g(L):
        if not L:
            return None
        return {"n": len(L), "giveMed": round(st.median(x["give"] for x in L), 1), "giveAvg": round(st.mean(x["give"] for x in L), 1),
                "peakMed": round(st.median(x["peak"] for x in L), 1), "ytdMed": round(st.median(x["ytd"] for x in L), 1)}
    summ = {}
    for lab, L in (("top20", rows[:20]), ("top100", rows)):
        summ[lab] = {t: g([x for x in L if x["type"] == t]) for t in ("실적형", "테마형", "판단 불가")}
        log(f"  ③ {lab}: {summ[lab]}")
    return {"summary": summ, "rows": rows}


if __name__ == "__main__":
    main()
