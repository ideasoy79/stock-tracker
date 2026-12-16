/**
 * 생각콩 × AI 주식 트래커 — 시세 중계 서버 (Cloudflare Worker)
 *
 * 트래커(브라우저)는 증권사 키를 가질 수 없으므로, 이 Worker가 대신 시세를 받아 넘겨줍니다.
 * 키는 Worker의 비밀 변수에만 저장되고 트래커 HTML에는 절대 들어가지 않습니다.
 *
 *   GET /ohlc?code=005930&count=140  → 일봉   { code, src, rows:[{d,o,h,l,c,v,a}] }   (a = 실제 거래대금, KIS일 때)
 *   GET /investor?code=005930        → 수급   { code, rows:[{d,frgn,orgn,prsn}] }     (KIS 전용, 최근 30거래일 순매수 수량)
 *   GET /status?code=005930          → 상태   { code, stat, halt }                    (KIS 전용, 51관리 52위험 53경고 54주의 58정지 59과열)
 *   GET /health                      → { ok, kis, scan }
 *   POST /scan                       → GitHub 스캔(volume-scan) 지금 실행  (GH_TOKEN 필요 · 10분에 한 번)
 *   POST /morning                    → 아침 알림(morning) 지금 보내기 (시험용 · 10분에 한 번)
 *
 * 예약 실행 (GitHub 예약 실행이 밀리거나 빠지는 문제 대비):
 *   Worker → Settings → Trigger events → Cron Triggers 에 아래 4개 (UTC 기준 · 요일은 영어 이름으로 — Cloudflare는 숫자가 GitHub과 달라요)
 *     50 11 * * MON-FRI  (KST 평일 20:50)  ·  20 13 * * MON-FRI  (KST 22:20)  ·  0 21 * * SUN-THU  (KST 평일 새벽 06:00)
 *       → 저녁 스캔: scan/latest.json 기준일이 직전 영업일 종가가 아니면 그때만 실행
 *     40 22 * * SUN-THU  (KST 평일 아침 07:40)
 *       → 아침 알림: morning 워크플로 실행 (텔레그램 · 받는 사람은 앱 설정의 텔레그램 ID)
 * GitHub 토큰: Settings → Variables and Secrets → Add → GH_TOKEN (Type: Secret)
 *   (github.com → Settings → Developer settings → Fine-grained tokens → 저장소 stock-tracker 하나만 · Actions: Read and write)
 *
 * 배포: Cloudflare → Workers & Pages → Create → Worker → 이 코드 붙여넣기 → Deploy
 * 한국투자증권 키 등록: Worker → Settings → Variables and Secrets → Add
 *   KIS_APPKEY    (Type: Secret)
 *   KIS_APPSECRET (Type: Secret)
 * 키가 없거나 KIS 호출이 실패하면 /ohlc 는 네이버 시세로 자동 대체됩니다.
 */
const ALLOW_ORIGIN = "*"; // 트래커 주소만 허용하려면 "https://ideasoy79.github.io" 처럼 바꾸세요
const KIS_BASE = "https://openapi.koreainvestment.com:9443";

const cors = {
  "Access-Control-Allow-Origin": ALLOW_ORIGIN,
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};
const json = (data, status = 200, extra = {}) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json; charset=utf-8", ...cors, ...extra } });
const ymd = (d) => d.toISOString().slice(0, 10).replace(/-/g, "");
const dash = (s) => `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`;
const kstToday = () => new Date(Date.now() + 9 * 3600e3);

/* ── KIS 토큰: 하루 1회 발급, Cache에 20시간 보관 (자주 발급하면 KIS가 제한함) ── */
async function kisToken(env, ctx) {
  const cache = caches.default;
  const key = new Request("https://cache.local/kis-token");
  const hit = await cache.match(key);
  if (hit) return (await hit.json()).token;
  const r = await fetch(`${KIS_BASE}/oauth2/tokenP`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ grant_type: "client_credentials", appkey: env.KIS_APPKEY, appsecret: env.KIS_APPSECRET }),
  });
  const js = await r.json();
  if (!js.access_token) throw new Error("KIS 토큰 실패: " + (js.error_description || js.msg1 || r.status));
  ctx.waitUntil(cache.put(key, new Response(JSON.stringify({ token: js.access_token }), { headers: { "Cache-Control": "max-age=72000" } })));
  return js.access_token;
}
async function kisGet(env, ctx, path, trId, params) {
  const token = await kisToken(env, ctx);
  const r = await fetch(`${KIS_BASE}${path}?${new URLSearchParams(params)}`, {
    headers: {
      "content-type": "application/json; charset=utf-8",
      authorization: `Bearer ${token}`,
      appkey: env.KIS_APPKEY, appsecret: env.KIS_APPSECRET,
      tr_id: trId, custtype: "P",
    },
  });
  const js = await r.json();
  if (js.rt_cd !== "0") throw new Error("KIS " + (js.msg_cd || "") + " " + (js.msg1 || r.status));
  return js;
}
async function kisDaily(env, ctx, code, count) {
  const rows = new Map();
  let end = kstToday();
  for (let i = 0; i < 2; i++) {
    const start = new Date(end.getTime() - 170 * 864e5);
    const js = await kisGet(env, ctx, "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100", {
      FID_COND_MRKT_DIV_CODE: "J", FID_INPUT_ISCD: code, FID_INPUT_DATE_1: ymd(start), FID_INPUT_DATE_2: ymd(end),
      FID_PERIOD_DIV_CODE: "D", FID_ORG_ADJ_PRC: "0",
    });
    const out = (js.output2 || []).filter((x) => x && x.stck_bsop_date);
    for (const x of out) {
      const c = +x.stck_clpr;
      if (!(c > 0) || !(+x.stck_oprc > 0) || !(+x.stck_lwpr > 0) || !(+x.stck_hgpr > 0)) continue;
      rows.set(x.stck_bsop_date, { d: dash(x.stck_bsop_date), o: +x.stck_oprc, h: +x.stck_hgpr, l: +x.stck_lwpr, c, v: +x.acml_vol, a: +(x.acml_tr_pbmn || 0) });
    }
    if (rows.size >= count || out.length < 100) break;
    const oldest = out.map((x) => x.stck_bsop_date).sort()[0];
    end = new Date(Date.UTC(+oldest.slice(0, 4), +oldest.slice(4, 6) - 1, +oldest.slice(6, 8)) - 864e5);
  }
  return [...rows.keys()].sort().map((k) => rows.get(k)).slice(-count);
}

/* ── 네이버 대체 경로 (비공식 주소) ── */
async function naverDaily(code, count) {
  const res = await fetch(`https://fchart.stock.naver.com/sise.nhn?symbol=${code}&timeframe=day&count=${count}&requestType=0`, { headers: { "User-Agent": "Mozilla/5.0" } });
  if (!res.ok) throw new Error("naver " + res.status);
  const buf = await res.arrayBuffer();
  let text;
  try { text = new TextDecoder("euc-kr").decode(buf); } catch { text = new TextDecoder().decode(buf); }
  const rows = [];
  const re = /data="(\d{8})\|([\d.]+)\|([\d.]+)\|([\d.]+)\|([\d.]+)\|(\d+)"/g;
  let m;
  while ((m = re.exec(text))) {
    if (+m[2] > 0 && +m[3] > 0 && +m[4] > 0 && +m[5] > 0) rows.push({ d: dash(m[1]), o: +m[2], h: +m[3], l: +m[4], c: +m[5], v: +m[6] });
  }
  return rows;
}

async function cached(keyStr, maxAge, ctx, make) {
  const cache = caches.default;
  const key = new Request("https://cache.local/" + keyStr);
  const hit = await cache.match(key);
  if (hit) return hit;
  const data = await make();
  const resp = json(data, 200, { "Cache-Control": `public, max-age=${maxAge}` });
  ctx.waitUntil(cache.put(key, resp.clone()));
  return resp;
}

/* ── 스캔 실행 (GitHub Actions workflow_dispatch) ── */
const GH_REPO = "ideasoy79/stock-tracker";
async function dispatchScan(env, wf = "volume-scan.yml") {
  const repo = env.GH_REPO || GH_REPO;
  const r = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${wf}/dispatches`, {
    method: "POST",
    headers: { Authorization: `Bearer ${env.GH_TOKEN}`, Accept: "application/vnd.github+json", "User-Agent": "stock-tracker-worker", "X-GitHub-Api-Version": "2022-11-28" },
    body: JSON.stringify({ ref: "main" }),
  });
  if (r.status !== 204) throw new Error("GitHub " + r.status + " " + (await r.text()).slice(0, 200));
  return true;
}
// 지금 있어야 할 '직전 영업일 종가' 날짜 (KST 21:10 이후면 오늘) — 주말만 고려
function expectedBase() {
  const k = kstToday();
  const d = new Date(Date.UTC(k.getUTCFullYear(), k.getUTCMonth(), k.getUTCDate()));
  const wd = d.getUTCDay(), min = k.getUTCHours() * 60 + k.getUTCMinutes();
  if (!(wd >= 1 && wd <= 5 && min >= 21 * 60 + 10)) d.setUTCDate(d.getUTCDate() - 1);
  while (d.getUTCDay() === 0 || d.getUTCDay() === 6) d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}
async function scanBase(env) {
  const repo = env.GH_REPO || GH_REPO;
  const r = await fetch(`https://raw.githubusercontent.com/${repo}/main/scan/latest.json?t=${Date.now()}`, { cf: { cacheTtl: 0 } });
  if (!r.ok) return null;
  const head = (await r.text()).slice(0, 400);
  const m = head.match(/"baseDate"\s*:\s*"(\d{4}-\d{2}-\d{2})"/);
  return m ? m[1] : null;
}
async function scanLock(ctx, sec, name = "scan") {           // 10분 안에 다시 누르면 막음
  const cache = caches.default, key = new Request("https://cache.local/" + name + "-lock");
  if (await cache.match(key)) return false;
  ctx.waitUntil(cache.put(key, new Response("1", { headers: { "Cache-Control": `public, max-age=${sec}` } })));
  return true;
}

export default {
  async scheduled(event, env, ctx) {
    if (!env.GH_TOKEN) return;
    if (/^40 22 /.test(event.cron || "")) {     // 아침 알림 (KST 07:40)
      if (await scanLock(ctx, 600, "morning")) await dispatchScan(env, "morning.yml");
      return;
    }
    const base = await scanBase(env), want = expectedBase();
    if (base && base >= want) return;          // 이미 최신이면 아무것도 안 함
    if (!(await scanLock(ctx, 600))) return;
    await dispatchScan(env);
  },
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") return new Response(null, { headers: cors });
    const url = new URL(request.url);
    const hasKis = !!(env.KIS_APPKEY && env.KIS_APPSECRET);
    const code = (url.searchParams.get("code") || "").toUpperCase();
    const needCode = () => (/^[0-9A-Z]{6}$/.test(code) ? null : json({ error: "code는 6자리 종목코드" }, 400));

    try {
      if (url.pathname === "/health") return json({ ok: true, kis: hasKis, scan: !!env.GH_TOKEN });

      if (url.pathname === "/scan") {
        if (request.method !== "POST") return json({ error: "POST로 보내 주세요" }, 405);
        if (!env.GH_TOKEN) return json({ error: "GH_TOKEN이 등록되지 않았어요", setup: true }, 501);
        if (!(await scanLock(ctx, 600))) return json({ error: "10분 안에 이미 실행했어요. 조금 뒤 다시 눌러 주세요", busy: true }, 429);
        await dispatchScan(env);
        return json({ ok: true, want: expectedBase() });
      }

      if (url.pathname === "/morning") {
        if (request.method !== "POST") return json({ error: "POST로 보내 주세요" }, 405);
        if (!env.GH_TOKEN) return json({ error: "GH_TOKEN이 등록되지 않았어요", setup: true }, 501);
        if (!(await scanLock(ctx, 600, "morning"))) return json({ error: "10분 안에 이미 보냈어요", busy: true }, 429);
        await dispatchScan(env, "morning.yml");
        return json({ ok: true, morning: true });
      }

      if (url.pathname === "/ohlc") {
        const bad = needCode(); if (bad) return bad;
        const count = Math.min(Math.max(parseInt(url.searchParams.get("count") || "60", 10) || 60, 5), 200);
        return await cached(`ohlc/${code}/${count}`, 600, ctx, async () => {
          let kisErr = null;
          if (hasKis) {
            try {
              const rows = await kisDaily(env, ctx, code, count);
              if (rows.length) return { code, src: "kis", rows };
            } catch (e) { kisErr = String(e.message || e); }
          }
          const rows = await naverDaily(code, count);
          return { code, src: "naver", kisErr, rows };
        });
      }

      if (url.pathname === "/investor") {
        const bad = needCode(); if (bad) return bad;
        if (!hasKis) return json({ error: "KIS 키가 등록되지 않았어요", code }, 501);
        return await cached(`inv/${code}`, 1800, ctx, async () => {
          const js = await kisGet(env, ctx, "/uapi/domestic-stock/v1/quotations/inquire-investor", "FHKST01010900", { FID_COND_MRKT_DIV_CODE: "J", FID_INPUT_ISCD: code });
          const rows = (js.output || []).filter((x) => x && x.stck_bsop_date).map((x) => ({
            d: dash(x.stck_bsop_date), frgn: +(x.frgn_ntby_qty || 0), orgn: +(x.orgn_ntby_qty || 0), prsn: +(x.prsn_ntby_qty || 0),
          }));
          return { code, rows };
        });
      }

      if (url.pathname === "/status") {
        const bad = needCode(); if (bad) return bad;
        if (!hasKis) return json({ error: "KIS 키가 등록되지 않았어요", code }, 501);
        return await cached(`stat/${code}`, 3600, ctx, async () => {
          const js = await kisGet(env, ctx, "/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100", { FID_COND_MRKT_DIV_CODE: "J", FID_INPUT_ISCD: code });
          const o = js.output || {};
          return { code, stat: o.iscd_stat_cls_code || "", halt: o.temp_stop_yn || "", name: o.hts_kor_isnm || "" };
        });
      }
    } catch (e) {
      return json({ error: String(e.message || e), code }, 502);
    }
    return json({ error: "not found", usage: ["/ohlc?code=005930", "/investor?code=005930", "/status?code=005930", "/health", "POST /scan", "POST /morning"] }, 404);
  },
};
