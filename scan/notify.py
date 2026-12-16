#!/usr/bin/env python3
"""
텔레그램 알림 — python scan/notify.py evening | intraday | test

evening  : 저녁 스캔 직후 3~6줄 요약 (시장 상태 · 테마 묶음 · 할 일 · 손절 근접 · 새 개선 알림)
morning  : 평일 아침 07:40 (Worker 예약 → morning 워크플로) 오늘 판정 · 5종목 구성 · 내 묶음 정리일 · 감시 조건 · 일정
intraday : 장중 30분마다 보유 종목 손절선 이탈 점검 + 테마 묶음 정리일 아침 알림 (같은 건 하루 1번만)
test     : 연결 확인 메시지

필요한 GitHub Secrets
  TELEGRAM_BOT_TOKEN  (필수) BotFather 에서 받은 봇 토큰
  FIREBASE_SA         (선택) Firebase 서비스 계정 JSON 전체. 있으면 앱 설정에 텔레그램 ID를 넣은 사람 모두에게 보내고,
                      보유 종목 손절 점검도 합니다. 없으면 TELEGRAM_CHAT_ID 한 명에게 저녁 요약만 보냅니다.
  TELEGRAM_CHAT_ID    (선택) FIREBASE_SA 없이 쓸 때 받을 사람
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
KST = timezone(timedelta(hours=9))
APP_URL = "https://ideasoy79.github.io/stock-tracker/"
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CODE_RE = re.compile(r"\b(\d{6})\b")


def send(chat, text):
    if not TOKEN or not chat:
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", timeout=15,
                          json={"chat_id": chat, "text": text, "disable_web_page_preview": True})
        ok = r.ok and r.json().get("ok")
        if not ok:
            print(f"  전송 실패 {chat}: {r.text[:120]}", flush=True)
        return ok
    except Exception as e:
        print(f"  전송 오류 {chat}: {e}", flush=True)
        return False


def latest():
    try:
        with open(os.path.join(HERE, "latest.json"), encoding="utf-8") as fp:
            return json.load(fp)
    except Exception:
        return {}


def price_now(code):
    """네이버 일봉 마지막 봉 (장중이면 현재가). (날짜, 가격) 또는 (None, None)"""
    try:
        r = requests.get(f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count=2&requestType=0",
                         timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        m = re.findall(r'data="(\d{8})\|[\d.]+\|[\d.]+\|[\d.]+\|([\d.]+)\|\d+"', r.text)
        if m:
            d, c = m[-1]
            return f"{d[:4]}-{d[4:6]}-{d[6:]}", float(c)
    except Exception:
        pass
    return None, None


# ───────── 받는 사람 ─────────
db = None


def users():
    global db
    sa = os.environ.get("FIREBASE_SA", "").strip()
    if sa:
        try:
            import firebase_admin
            from firebase_admin import credentials, firestore
            if not firebase_admin._apps:
                firebase_admin.initialize_app(credentials.Certificate(json.loads(sa)))
            db = firestore.client()
            out = []
            for doc in db.collection("users").stream():
                d = doc.to_dict() or {}
                nt = ((d.get("app") or {}).get("notify") or {})
                if nt.get("chatId") and nt.get("on", True):
                    out.append({"uid": doc.id, "chat": str(nt["chatId"]).strip(), "records": d.get("records") or [],
                                "name": d.get("userName") or "", "app": d.get("app") or {}})
            print(f"[알림] 받는 사람 {len(out)}명 (Firebase)", flush=True)
            return out
        except Exception as e:
            print(f"[알림] Firebase 읽기 실패: {e}", flush=True)
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    return [{"uid": "owner", "chat": chat, "records": [], "name": "", "app": {}}] if chat else []


def state_get(uid):
    if db is None:
        return {}
    try:
        s = db.collection("notify_state").document(uid).get()
        return s.to_dict() or {} if s.exists else {}
    except Exception:
        return {}


def state_set(uid, st):
    if db is None:
        return
    try:
        db.collection("notify_state").document(uid).set(st)
    except Exception as e:
        print(f"  상태 저장 실패: {e}", flush=True)


def active(records):
    out = []
    for r in records:
        if r.get("status") not in ("buy", "hold"):
            continue
        m = CODE_RE.search(str(r.get("stock", "")))
        if m:
            out.append((r, m.group(1)))
    return out


# ───────── 테마 묶음: 매일 제안 + 각자 산 묶음(산 날부터 10거래일) ─────────
KRX_HOLI = {"2026-10-09", "2026-12-25", "2026-12-31", "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01", "2027-05-05",
            "2027-05-13", "2027-08-16", "2027-09-14", "2027-09-15", "2027-09-16", "2027-10-04", "2027-10-11", "2027-12-27", "2027-12-31"}


def td_between(a, b):
    """a 다음 날부터 b까지 거래일 수"""
    from datetime import date as _d
    if not a or not b or b <= a:
        return 0
    x = _d.fromisoformat(a)
    end = _d.fromisoformat(b)
    k = 0
    while x < end:
        x += timedelta(days=1)
        if x.weekday() < 5 and x.isoformat() not in KRX_HOLI:
            k += 1
    return k


def proposal_lines(js):
    pk = ((js.get("themes") or {}).get("picks")) or {}
    as_of = pk.get("asOf") or js.get("baseDate") or ""
    hold = pk.get("hold", 10)
    lines = []
    if pk.get("mkt60") is not None:
        lines.append(("쉬는 구간" if pk.get("rest") else "공격 구간") + f" · 테마 평균 60일 {pk['mkt60']:+.1f}%"
                     + (f" · 20일 {pk['mkt20']:+.1f}%" if pk.get("mkt20") is not None else ""))
    if not pk.get("rest") and pk.get("today"):
        th = " · ".join(re.sub(r"\s*\(.*\)\s*$", "", x["theme"]) for x in pk["today"])
        n = len({m["code"] for x in pk["today"] for m in x.get("top", [])})
        lines.append(f"오늘의 묶음 제안: {th} ({n}종목) → 앱에서 [묶음 사기] 또는 [패스]")
    elif pk.get("rest"):
        lines.append(f"오늘은 제안 없음 ({pk.get('restWhy') or '시장 약세'})")
    dt = ((js.get("dart") or {}).get("items")) or {}
    if not pk.get("rest") and pk.get("today") and dt:
        warn = []
        for x in pk["today"]:
            for m in x.get("top", []) + x.get("lag", []):
                rk = [z for z in dt.get(m["code"], []) if z["k"] == "risk"]
                nm = (js.get("names") or {}).get(m["code"], m["code"])
                if rk and nm + " " + rk[0]["lab"] not in warn:
                    warn.append(nm + " " + rk[0]["lab"])
        if warn:
            lines.append("제안 종목 공시 경고: " + ", ".join(warn[:6]) + " → 앱에서 원문 확인")
    fm = ((js.get("flows") or {}).get("market") or [])[-1:]
    if fm:
        m = fm[0]
        e = lambda v: f"{v:+,.0f}억"
        lines.append(f"대형주 {js['flows'].get('mktN', 40)}종목 순매수 · 외국인 {e(m['frgn'])} · 기관 {e(m['orgn'])} · 개인 {e(m['prsn'])}")
    vi = (pk.get("summary") or {}).get("vsIdx")
    if vi:
        lines.append(f"검증 {vi['n']}/20: 제안 평균 {vi['cur']:+.1f}% vs 지수 {vi['idx']:+.1f}% (이긴 비율 {vi['beat']}%)")
    nw = js.get("news") or {}
    for x in [t for t in nw.get("themes") or [] if t.get("top") or t.get("pick")][:3]:
        it = (x.get("items") or [])[:1]
        if it:
            nm = (js.get("names") or {})
            st = ", ".join(nm.get(c, c) for c, _ in (x.get("stocks") or [])[:3])
            lines.append(f"뉴스 · {re.sub(r'[(].*$', '', x['theme']).strip()}: {it[0]['t'][:50]}" + (f" → {st}" if st else ""))
    us = js.get("us") or []
    if us:
        lines.append("어젯밤 미국: " + " · ".join(f"{u['name']} {u['chg']:+.1f}%" for u in us[:3]) + " (참고)")
    return lines, as_of, hold


def my_baskets(records, as_of, hold):
    out = {}
    for r, code in active(records):
        b = r.get("basket")
        if b:
            out.setdefault(b, 0)
            out[b] += 1
    return [(b, n, td_between(b, as_of)) for b, n in sorted(out.items())]


def evening(js):
    head = f"[생각콩 트래커] {js.get('baseDate', '')} 종가 기준" + (" (장중 실행)" if js.get("intraday") else "")
    pl, as_of, hold = proposal_lines(js)
    news = [x for x in js.get("reviews") or [] if x.get("new")]
    for u in users():
        lines = [head] + pl
        for b, n, d in my_baskets(u["records"], as_of, hold):
            if d >= hold:
                lines.append(f"정리일 지남: {b[5:].replace('-', '/')} 묶음 {n}종목 → 다음 거래일 매도")
            elif d == hold - 1:
                lines.append(f"내일 정리: {b[5:].replace('-', '/')} 묶음 {n}종목 (장 마감 전 예약 매도)")
        near, broke = [], []
        for r, code in active(u["records"])[:30]:
            stop = float(r.get("stoploss") or 0)
            if stop <= 0:
                continue
            _, px = price_now(code)
            if not px:
                continue
            nm = str(r.get("stock", "")).split(" ")[0]
            if px < stop:
                broke.append(f"{nm} {px:,.0f}원(손절 {stop:,.0f})")
            elif (px - stop) / px < 0.02:
                near.append(nm)
        dt = ((js.get("dart") or {}).get("items")) or {}
        if dt:
            dw = []
            for r, code in active(u["records"])[:40]:
                for z in dt.get(code, [])[:2]:
                    if z["k"] in ("risk", "info") and z["d"] >= (as_of or "")[:10]:
                        nm = str(r.get("stock", "")).split(" ")[0]
                        tag = f"{nm} {z['lab']}" + (" ⚠" if z["k"] == "risk" else "")
                        if tag not in dw:
                            dw.append(tag)
            if dw:
                lines.append("내 종목 오늘 공시: " + ", ".join(dw[:6]))
        if broke:
            lines.append("손절선 이탈: " + ", ".join(broke))
        if near:
            lines.append("손절선 2% 이내: " + ", ".join(near))
        for x in news:
            lines.append(f"개선 알림 {x['code']}: {x['title']}")
        lines.append(APP_URL)
        send(u["chat"], "\n".join(lines))


def intraday(js):
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    pk = ((js.get("themes") or {}).get("picks")) or {}
    hold = pk.get("hold", 10)
    for u in users():
        st = state_get(u["uid"])
        sent = st.get("stop") or {}
        sent = {k: v for k, v in sent.items() if v == today}
        msgs = []
        if st.get("basketDay") != today and now.hour < 12 and now.weekday() < 5 and today not in KRX_HOLI:
            due = [b for b, n, d in my_baskets(u["records"], today, hold) if d >= hold]
            if due:
                msgs.append("[오늘 묶음 정리일] " + ", ".join(b[5:].replace("-", "/") + " 묶음" for b in due) + " — 장 마감 전에 정리하세요.")
                st["basketDay"] = today
        for r, code in active(u["records"])[:30]:
            stop = float(r.get("stoploss") or 0)
            rid = str(r.get("id"))
            if stop <= 0 or rid in sent:
                continue
            d, px = price_now(code)
            if d != today or not px:          # 오늘 장이 안 열렸으면 건너뜀
                continue
            if px < stop:
                entry = float(r.get("entry") or 0)
                nm = str(r.get("stock", "")).split(" ")[0]
                msgs.append(f"[손절선 이탈] {nm} 현재 {px:,.0f}원 · 손절 {stop:,.0f}원"
                            + (f" · 진입 대비 {(px / entry - 1) * 100:+.1f}%" if entry else ""))
                sent[rid] = today
        if msgs:
            send(u["chat"], "\n".join(msgs + [APP_URL]))
        st["stop"] = sent
        state_set(u["uid"], st)


# ───────── 아침 알림 (평일 07:40 · Worker 예약 실행 → morning 워크플로) ─────────
WD = "월화수목금토일"
EV_PRESET = [{"d": "2027-01-06", "e": "2027-01-09", "t": "CES 2027"},
             {"d": "2027-01-29", "e": "2027-02-23", "t": "롯데손해보험 감자 거래정지 (보유 종목)"}]
MIX_N = 5          # 묶음 백테스트(12/16): 현행 15종목 중 5종목만 사도 연 +18%·낙폭 -28% ≈ 전부(+18%·-27%), 3종목 이하는 운의 폭이 커짐


def prev_td(day):
    """day(ISO) 직전 거래일"""
    from datetime import date as _d
    x = _d.fromisoformat(day) - timedelta(days=1)
    while x.weekday() >= 5 or x.isoformat() in KRX_HOLI:
        x -= timedelta(days=1)
    return x.isoformat()


def short(t):
    return re.sub(r"\s*\(.*\)\s*$", "", t or "").strip()


def won(v):
    return f"{v:,.0f}원" if v else "?"


def mix5(js, n=MIX_N):
    """오늘 묶음에서 테마를 섞어 n종목: 테마마다 거래대금 순서대로 한 종목씩 돌아가며 · 위험 공시 종목은 빼고 따로 표시"""
    pk = ((js.get("themes") or {}).get("picks")) or {}
    dt = ((js.get("dart") or {}).get("items")) or {}
    risk = {}
    lists = []
    for x in pk.get("today") or []:
        lst = []
        for m in x.get("top") or []:
            rk = [z for z in dt.get(m["code"], []) if z.get("k") == "risk"]
            if rk:
                risk[m["code"]] = rk[0]["lab"]
            else:
                lst.append(dict(m, theme=short(x["theme"]), hot=(x.get("ret5") or 0) > 20))
        lists.append(lst)
    out, i = [], 0
    while len(out) < n and any(i < len(l) for l in lists):
        for l in lists:
            if i < len(l) and len(out) < n and l[i]["code"] not in {o["code"] for o in out}:
                out.append(l[i])
        i += 1
    total = len({m["code"] for x in pk.get("today") or [] for m in x.get("top") or []})
    return out, risk, total


def cond_lines(app, js):
    st = js.get("stocks") or {}
    out, inv = [], []
    for c in app.get("cond") or []:
        nm = c.get("name") or (st.get(c.get("code")) or [c.get("code")])[0]
        if c.get("inv"):
            inv.append(nm)
            continue
        if c.get("fail") or not c.get("stop"):
            continue
        px = (st.get(c.get("code")) or [None, None])[1]
        if not px:
            out.append(f"· {nm} 진입 {won(c.get('entry'))} / 목표 {won(c.get('target'))} / 손절 {won(c.get('stop'))}")
            continue
        e, hi, t, s_ = c.get("entry"), c.get("entryHi"), c.get("target"), c.get("stop")
        tag = ""
        if px < s_:
            tag = " ⚠ 손절선 아래 마감"
        elif e and (e * 0.97 <= px <= (hi or e) * 1.03):
            tag = " ← 진입가 근처"
        elif t and px >= t:
            tag = " ← 목표가 도달"
        out.append(f"· {nm} 종가 {won(px)} · 진입 {won(e)}{'~' + format(hi, ',') if hi else ''} · 목표 {won(t)} · 손절 {won(s_)}{tag}")
    if inv:
        out.append("· 무효(손절선 이탈 · 새 값 필요): " + ", ".join(inv))
    return out


def event_lines(app, today):
    from datetime import date as _d
    end = (_d.fromisoformat(today) + timedelta(days=7)).isoformat()
    evs = EV_PRESET + [x for x in (app.get("events") or []) if x.get("d")]
    out = []
    for x in sorted(evs, key=lambda x: x["d"]):
        e = x.get("e") or x["d"]
        if x["d"] <= end and e >= today:
            out.append(f"· {x['d'][5:].replace('-', '/')}" + (f"~{e[5:].replace('-', '/')}" if e != x["d"] else "") + f" {x.get('t', '')}")
    return out[:5]


def morning(js):
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    if now.weekday() >= 5 or today in KRX_HOLI:
        print("[아침] 오늘은 장이 쉬는 날 → 건너뜀", flush=True)
        return
    want, base = prev_td(today), js.get("baseDate") or ""
    pk = ((js.get("themes") or {}).get("picks")) or {}
    hold = pk.get("hold", 10)
    head = f"[생각콩 트래커 · 아침] {today[5:].replace('-', '/')}({WD[now.weekday()]})"
    body = []
    if base < want:
        body.append(f"▶ 판정 보류 — 데이터가 {base[5:].replace('-', '/')} 종가예요(직전 거래일 {want[5:].replace('-', '/')}). "
                    "오늘은 새로 사지 않고, 앱에서 '지금 다시 계산'을 눌러 주세요.")
        picks = []
    elif pk.get("rest"):
        body.append(f"▶ 쉬기 — 시장 필터를 통과하지 못했어요({pk.get('restWhy') or '약세'} · 테마 평균 60일 {pk.get('mkt60', 0):+.1f}% · 20일 {pk.get('mkt20', 0):+.1f}%). 새로 사지 않아요.")
        picks = []
    else:
        picks, risk, total = mix5(js)
        th = " · ".join(short(x["theme"]) for x in pk.get("today") or [])
        if picks:
            body.append(f"▶ 묶음 제안 — {th} (전체 {total}종목)")
            body.append(f"▶ 자금이 적으면 이 {len(picks)}종목 (테마를 섞어서 · 5종목이면 전체를 산 것과 3년 성적이 비슷했어요)")
            for k, m in enumerate(picks, 1):
                body.append(f" {k}. {(js.get('names') or {}).get(m['code']) or (js.get('stocks') or {}).get(m['code'], [m['code']])[0]} "
                            f"{won(m.get('close'))} · {m['theme']} · 5일 {m.get('ret5', 0):+.1f}%"
                            + (f" · {m['state']}" if m.get("state") else "") + (" · 추격 금지" if m.get("hot") else ""))
            if risk:
                nm = js.get("names") or {}
                body.append("  위험 공시로 뺀 종목: " + ", ".join(f"{nm.get(c, c)}({l})" for c, l in risk.items()) + " → 원문 확인")
            body.append("  다음 날 시가에 사고, 산 날부터 10거래일째 정리 · 자리(동시 묶음 수)·멈춤선은 앱에서 확인")
        else:
            body.append(f"▶ 묶음 제안은 있지만 살 수 있는 종목이 없어요 ({th} · 20일선 +10% 넘거나 위험 공시)")
    us = js.get("us") or []
    for u in users():
        st = state_get(u["uid"])
        if st.get("morningDay") == today:
            continue
        lines = [head, f"{base[5:].replace('-', '/')} 종가 기준", ""] + body
        for b, n, d in my_baskets(u["records"], today, hold):
            if d >= hold:
                lines.append(f"▶ 오늘 정리일: {b[5:].replace('-', '/')} 묶음 {n}종목 → 장 마감 전에 정리")
            elif d == hold - 1:
                lines.append(f"▶ 내일 정리: {b[5:].replace('-', '/')} 묶음 {n}종목")
        cl = cond_lines(u.get("app") or {}, js)
        if cl:
            lines += ["", "▶ 감시 조건 (15:20에 앱에서 체크)"] + cl
        ev = event_lines(u.get("app") or {}, today)
        if ev:
            lines += ["", "▶ 7일 안 일정"] + ev
        if us:
            lines += ["", "미국(" + (us[0].get("date") or "") + "): " + " · ".join(f"{x['name']} {x['chg']:+.1f}%" for x in us[:3]) + " (참고)"]
        lines += ["", "규칙 계산값이에요. 사고팔기는 직접 판단하고, 손절선은 꼭 지켜 주세요.", APP_URL]
        if send(u["chat"], "\n".join(lines)):
            st["morningDay"] = today
            state_set(u["uid"], st)
    print(f"[아침] 판정 {'보류' if base < want else '쉬기' if pk.get('rest') else '제안'} · 5종목 {len(picks)}개", flush=True)


def test():
    us = users()
    for u in us:
        send(u["chat"], "[생각콩 트래커] 텔레그램 연결 확인 — 저녁 요약과 손절 알림이 여기로 와요.\n" + APP_URL)
    print(f"[알림] 테스트 {len(us)}명", flush=True)


if __name__ == "__main__":
    mode = (sys.argv[1] if len(sys.argv) > 1 else "evening").strip()
    if not TOKEN:
        print("[알림] TELEGRAM_BOT_TOKEN 없음 → 건너뜀")
        sys.exit(0)
    js = latest()
    {"evening": lambda: evening(js), "intraday": lambda: intraday(js), "morning": lambda: morning(js), "test": test}.get(mode, lambda: evening(js))()
