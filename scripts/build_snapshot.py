#!/usr/bin/env python3
"""주식 매매 타이밍 스냅샷 생성기.

Yahoo Finance 공개 차트 API에서 시세를 받아 지표, 매수·매도 조건, 가격 레벨,
4관점 스코어카드, 매크로 방어 프레임, 공포탐욕 지수를 계산해
site/data/snapshot.json 으로 저장한다. 표준 라이브러리만 쓴다.

테스트용: RAW_DIR 환경변수에 '{심볼}_{interval}.json' 파일을 두면 네트워크 대신 그 파일을 읽는다.
"""
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "site", "data", "snapshot.json")
RAW_DIR = os.environ.get("RAW_DIR")
KST = timezone(timedelta(hours=9))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

# 차트 주기: (interval, range)
FRAMES = {"d": ("1d", "2y"), "w": ("1wk", "5y"), "m": ("1mo", "10y"), "i": ("30m", "1mo")}

# 매수·매도 4조건 (교과서적 과매도·과매수 기준)
BUY = {"pctb": 5, "stoch": 20, "cci": -100, "rsi": 30}
SELL = {"pctb": 95, "stoch": 80, "cci": 100, "rsi": 70}


# ---------------------------------------------------------------- 데이터 받기
def fetch_chart(symbol, interval, rng):
    if RAW_DIR:
        path = os.path.join(RAW_DIR, f"{symbol}_{interval}.json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    else:
        q = urllib.parse.quote(symbol)
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{q}?range={rng}&interval={interval}&includePrePost=false"
        raw = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as r:
                    raw = json.load(r)
                break
            except Exception as e:  # noqa: BLE001
                print(f"  ! {symbol} {interval} 시도 {attempt + 1}: {e}", file=sys.stderr)
                time.sleep(2 + attempt * 3)
        if raw is None:
            return None
    try:
        res = raw["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        ts = res.get("timestamp") or []
    except (KeyError, IndexError, TypeError):
        return None
    meta = res.get("meta", {})
    bars = []
    for i, t in enumerate(ts):
        o, h, l, c, v = (q.get(k, [None] * len(ts))[i] for k in ("open", "high", "low", "close", "volume"))
        if None in (o, h, l, c):
            continue
        bars.append((t, o, h, l, c, v or 0))
    if not bars:
        return None
    return {"meta": meta, "bars": bars}


# ---------------------------------------------------------------- 지표
def sma(xs, n):
    out, s = [None] * len(xs), 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def stdev(xs, n, ma):
    out = [None] * len(xs)
    for i in range(n - 1, len(xs)):
        m = ma[i]
        out[i] = math.sqrt(sum((x - m) ** 2 for x in xs[i - n + 1:i + 1]) / n)
    return out


def rsi(cl, n=14):
    out = [None] * len(cl)
    if len(cl) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = cl[i] - cl[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    out[n] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(cl)):
        d = cl[i] - cl[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def stoch_slow(hi, lo, cl, n=14, k=3):
    fast = [None] * len(cl)
    for i in range(n - 1, len(cl)):
        hh, ll = max(hi[i - n + 1:i + 1]), min(lo[i - n + 1:i + 1])
        fast[i] = 50 if hh == ll else (cl[i] - ll) / (hh - ll) * 100
    out = [None] * len(cl)
    for i in range(len(cl)):
        w = fast[max(0, i - k + 1):i + 1]
        if len(w) == k and None not in w:
            out[i] = sum(w) / k
    return out


def cci(hi, lo, cl, n=20):
    tp = [(h + l + c) / 3 for h, l, c in zip(hi, lo, cl)]
    ma = sma(tp, n)
    out = [None] * len(cl)
    for i in range(n - 1, len(cl)):
        md = sum(abs(x - ma[i]) for x in tp[i - n + 1:i + 1]) / n
        out[i] = 0 if md == 0 else (tp[i] - ma[i]) / (0.015 * md)
    return out


def atr(hi, lo, cl, n=14):
    tr = [hi[0] - lo[0]] + [max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1])) for i in range(1, len(cl))]
    out = [None] * len(cl)
    if len(cl) < n:
        return out
    a = sum(tr[:n]) / n
    out[n - 1] = a
    for i in range(n, len(cl)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def pct_rank(xs, i, n):
    """xs[i]가 직전 n개 안에서 몇 백분위인지 (0~100)."""
    w = [x for x in xs[max(0, i - n + 1):i + 1] if x is not None]
    if len(w) < 20 or xs[i] is None:
        return None
    below = sum(1 for x in w if x < xs[i])
    eq = sum(1 for x in w if x == xs[i])
    return (below + 0.5 * eq) / len(w) * 100


def clamp(x, a=0.0, b=100.0):
    return max(a, min(b, x))


def r(x, nd=2):
    return None if x is None else round(x, nd)


def indicators(bars):
    hi = [b[2] for b in bars]
    lo = [b[3] for b in bars]
    cl = [b[4] for b in bars]
    vol = [b[5] for b in bars]
    ma20 = sma(cl, 20)
    sd20 = stdev(cl, 20, ma20)
    up = [None if m is None else m + 2 * s for m, s in zip(ma20, sd20)]
    dn = [None if m is None else m - 2 * s for m, s in zip(ma20, sd20)]
    pctb = [None if u is None or u == d else (c - d) / (u - d) * 100 for c, u, d in zip(cl, up, dn)]
    return {
        "hi": hi, "lo": lo, "cl": cl, "vol": vol,
        "ma5": sma(cl, 5), "ma20": ma20, "ma60": sma(cl, 60), "ma100": sma(cl, 100), "ma200": sma(cl, 200),
        "bb_up": up, "bb_dn": dn, "pctb": pctb,
        "rsi": rsi(cl), "stoch": stoch_slow(hi, lo, cl), "cci": cci(hi, lo, cl), "atr": atr(hi, lo, cl),
        "vma5": sma(vol, 5), "vma20": sma(vol, 20),
    }


def cond_hits(ind, i):
    v = {k: ind[k][i] for k in ("pctb", "stoch", "cci", "rsi")}
    if None in v.values():
        return v, [], []
    buy = [k for k in BUY if v[k] <= BUY[k]]
    sell = [k for k in SELL if v[k] >= SELL[k]]
    return v, buy, sell


# ---------------------------------------------------------------- 시장 환경
def index_state(bars):
    ind = indicators(bars)
    i = len(bars) - 1
    c, prev = ind["cl"][i], ind["cl"][i - 1]
    return ind, {
        "close": r(c), "prev": r(prev), "chg": r(c - prev), "chg_pct": r((c / prev - 1) * 100),
        "ma20": r(ind["ma20"][i]), "ma100": r(ind["ma100"][i]),
        "above_ma20": ind["ma20"][i] is not None and c > ind["ma20"][i],
        "above_ma100": ind["ma100"][i] is not None and c > ind["ma100"][i],
        "date": datetime.fromtimestamp(bars[i][0], KST).strftime("%Y-%m-%d"),
    }


def fear_greed(bars):
    """지수 일봉 6요소로 공포탐욕(0 공포 ~ 100 탐욕)을 산출하고 일별 이력도 만든다."""
    ind = indicators(bars)
    cl = ind["cl"]
    n = len(cl)
    ma125 = sma(cl, 125)
    ma50 = sma(cl, 50)
    mom = [None if m is None else c / m - 1 for c, m in zip(cl, ma125)]
    st = [None if m is None else c / m - 1 for c, m in zip(cl, ind["ma20"])]
    lt = [None if a is None or b is None else a / b - 1 for a, b in zip(ma50, ind["ma200"])]
    rets = [0.0] + [cl[i] / cl[i - 1] - 1 for i in range(1, n)]
    dvol = [None] * n
    for i in range(20, n):
        neg = [x for x in rets[i - 19:i + 1] if x < 0]
        dvol[i] = math.sqrt(sum(x * x for x in neg) / 20)
    hist = []
    for i in range(n):
        lo52, hi52 = min(cl[max(0, i - 251):i + 1]), max(cl[max(0, i - 251):i + 1])
        f = {
            "momentum": pct_rank(mom, i, 250),
            "volatility": None if pct_rank(dvol, i, 250) is None else 100 - pct_rank(dvol, i, 250),
            "rsi": ind["rsi"][i],
            "high52": None if hi52 == lo52 or i < 60 else (cl[i] - lo52) / (hi52 - lo52) * 100,
            "short": pct_rank(st, i, 250),
            "long": pct_rank(lt, i, 250),
        }
        if None in f.values():
            continue
        hist.append((bars[i][0], sum(f.values()) / 6, f))
    if not hist:
        return None
    t, score, f = hist[-1]
    scores = [h[1] for h in hist]

    def ago(k):
        return r(scores[-1 - k], 0) if len(scores) > k else None

    last30 = scores[-30:]
    return {
        "score": r(score, 0), "label": fng_label(score),
        "date": datetime.fromtimestamp(t, KST).strftime("%Y-%m-%d"),
        "prev": ago(1), "week": ago(5), "month": ago(21), "year": ago(250),
        "factors": {k: r(v, 0) for k, v in f.items()},
        "min30": r(min(last30), 0), "avg30": r(sum(last30) / len(last30), 1), "max30": r(max(last30), 0),
        "spark": [r(s, 0) for s in scores[-90:]],
    }


def fng_label(s):
    if s < 25:
        return "극도의 공포"
    if s < 45:
        return "공포"
    if s <= 55:
        return "중립"
    if s <= 75:
        return "탐욕"
    return "극도의 탐욕"


def cnn_fng():
    if RAW_DIR:
        return None
    try:
        req = urllib.request.Request(
            "https://production.dataviz.cnn.io/index/fearandgreed/graphdata",
            headers={"User-Agent": UA, "Referer": "https://edition.cnn.com/", "Origin": "https://edition.cnn.com"},
        )
        with urllib.request.urlopen(req, timeout=15) as res:
            j = json.load(res)
        fg = j["fear_and_greed"]
        return {"score": round(fg["score"]), "rating": fg["rating"], "as_of": fg["timestamp"][:10]}
    except Exception as e:  # noqa: BLE001
        print(f"  ! CNN 공포탐욕 실패: {e}", file=sys.stderr)
        return None


def build_macro():
    get = lambda s: fetch_chart(s, "1d", "2y")  # noqa: E731
    out = {"indices": [], "fng": {}}
    for sym, name, mk in (("^KS11", "코스피", "KR"), ("^KQ11", "코스닥", "KR"), ("^IXIC", "나스닥 종합", "US"), ("^GSPC", "S&P 500", "US")):
        d = get(sym)
        if d:
            _, st = index_state(d["bars"])
            out["indices"].append({"symbol": sym, "name": name, "market": mk, **st})

    def last(sym):
        d = get(sym)
        if not d:
            return None, None
        ind, st = index_state(d["bars"])
        return ind, st

    _, vix = last("^VIX")
    _, dxy = last("DX-Y.NYB")
    _, tnx = last("^TNX")
    btc_ind, btc = last("BTC-USD")
    _, qqq = last("QQQ")
    _, krw = last("KRW=X")
    _, kospi = last("^KS11")

    warns = []
    if vix and vix["close"] >= 22:
        warns.append(f"VIX {vix['close']}≥22")
    if dxy and dxy["close"] >= 106:
        warns.append(f"달러인덱스 {dxy['close']}≥106")
    if tnx and tnx["close"] >= 4.5:
        warns.append(f"미 10년물 {tnx['close']}%≥4.5%")
    if qqq and not qqq["above_ma100"]:
        warns.append("QQQ 100일선 하회")
    escape = len(warns)
    rec = [qqq and qqq["above_ma20"], qqq and qqq["above_ma100"], vix and vix["close"] < 18]
    recovery = sum(1 for x in rec if x)

    # 환경 점수: 경고 하나당 감점, 회복 신호당 가점
    env = clamp(70 - escape * 15 + recovery * 10 - (10 if vix and vix["close"] >= 30 else 0))
    if escape >= 3:
        badge, desc = "강력 방어", "현금 50% 이상 · 신규 비중 30% 이하"
    elif escape == 2:
        badge, desc = "방어", "현금 30% 이상 · 분할로만 진입"
    elif escape == 1:
        badge, desc = "주의", "비중 유지 · 손절선 엄수"
    else:
        badge, desc = "정상", "계획대로 운용"

    def tag(x, rules):
        if not x:
            return None
        for th, lab, tone in rules:
            if x["close"] >= th:
                return {**x, "label": lab, "tone": tone}
        return None

    defense = {
        "badge": badge, "env_score": round(env), "escape_stage": escape, "escape_reasons": warns, "escape_desc": desc,
        "recovery_stage": recovery,
        "recovery_desc": "반등 확인" if recovery >= 2 else "반등 확인 전까지 대기",
        "vix": tag(vix, [(30, "공포 구간", "bad"), (22, "경계", "bad"), (18, "보통", "mid"), (0, "안정", "good")]),
        "dxy": tag(dxy, [(106, "달러 강세 압박", "bad"), (103, "보통", "mid"), (0, "달러 약세", "good")]),
        "tnx": tag(tnx, [(5, "긴축 압박", "bad"), (4.5, "성장주 부담", "bad"), (4, "보통", "mid"), (0, "완화", "good")]),
        "btc": None,
        "qqq": qqq, "krw": krw, "kospi": kospi,
    }
    if btc:
        ok = btc_ind["ma20"][-1] is not None and btc["close"] > btc_ind["ma20"][-1]
        defense["btc"] = {**btc, "label": "위험선호 양호" if ok else "위험선호 약화", "tone": "good" if ok else "bad",
                          "krw": r(btc["close"] * krw["close"], 0) if krw else None}
    out["defense"] = defense

    for key, sym in (("KOSPI", "^KS11"), ("KOSDAQ", "^KQ11"), ("NASDAQ", "^IXIC"), ("DOW", "^DJI"), ("CRYPTO", "BTC-USD")):
        d = get(sym)
        if d:
            fg = fear_greed(d["bars"])
            if fg:
                out["fng"][key] = fg
    out["cnn_fng"] = cnn_fng()
    return out


def market_risk(macro, market):
    """매크로·리스크 관점 점수 (0~100, 높을수록 우호적)."""
    dfn = macro.get("defense", {})
    s = dfn.get("env_score", 50)
    if market == "KR":
        k, krw = dfn.get("kospi"), dfn.get("krw")
        if k:
            s += 10 if k["above_ma100"] else -10
            s += 5 if k["above_ma20"] else -5
        if krw and krw.get("ma20"):
            s += -5 if krw["close"] > krw["ma20"] else 5  # 원화 약세는 외국인 수급에 부담
    return round(clamp(s))


# ---------------------------------------------------------------- 종목 분석
def analyze(item, macro):
    sym = item["symbol"]
    d = fetch_chart(sym, "1d", "2y")
    if not d or len(d["bars"]) < 120:
        print(f"  ! {sym}: 일봉 부족", file=sys.stderr)
        return None
    bars, meta = d["bars"], d["meta"]
    ind = indicators(bars)
    i = len(bars) - 1
    c = ind["cl"][i]
    prev = ind["cl"][i - 1]
    a = ind["atr"][i]
    ma20, ma60, ma100 = ind["ma20"][i], ind["ma60"][i], ind["ma100"][i]
    v, buy, sell = cond_hits(ind, i)

    # 가격 레벨
    lo20, lo60 = min(ind["lo"][i - 19:i + 1]), min(ind["lo"][i - 59:i + 1])
    hi120 = max(ind["hi"][i - 119:i + 1])
    entry1 = min(c, max(ind["bb_dn"][i], lo20))
    floor2 = lo60
    stop = min(floor2, entry1) - a
    target1 = ind["bb_up"][i]
    breakout = max(hi120, target1 * 1.01)
    rr_plan = (target1 - entry1) / (entry1 - stop) if entry1 > stop else None
    rr_now = (target1 - c) / (c - stop) if stop < c < target1 else None
    stop_pct = (c - stop) / c * 100
    weight = clamp(100 / stop_pct if stop_pct > 0 else 0, 0, 25)  # 계좌 1% 위험 기준

    # 추세
    slope60 = ma60 is not None and ind["ma60"][i - 10] is not None and ma60 > ind["ma60"][i - 10]
    if ma100 and c > ma100 and ma20 > ma60:
        trend, trend_desc = "up", "상승 추세 — 눌림 매수"
    elif ma100 and c < ma100 and ma20 < ma60:
        trend, trend_desc = "down", "하락 추세 — 과매도 반등만"
    else:
        trend, trend_desc = "side", "횡보 — 박스 하단 매수·상단 매도"

    # 4관점 스코어
    trend_score = sum(20 for ok in (c > ma20, c > ma60, ma100 and c > ma100, ma20 > ma60, slope60) if ok)
    osc = [v["pctb"], v["stoch"], v["rsi"], clamp((v["cci"] + 200) / 4)]
    mean_rev = round(clamp(100 - sum(clamp(x) for x in osc) / 4))
    obv, obvs = 0.0, []
    for k in range(1, len(bars)):
        obv += ind["vol"][k] if ind["cl"][k] > ind["cl"][k - 1] else -ind["vol"][k] if ind["cl"][k] < ind["cl"][k - 1] else 0
        obvs.append(obv)
    obv_slope = obvs[-1] - obvs[-21] if len(obvs) > 21 else 0
    hi20 = max(ind["hi"][i - 19:i + 1])
    pos20 = (c - lo20) / (hi20 - lo20) * 100 if hi20 > lo20 else 50
    vratio = ind["vma5"][i] / ind["vma20"][i] if ind["vma20"][i] else 1
    flow = clamp(50 + (20 if obv_slope > 0 else -20) + (pos20 - 50) * 0.4 + (10 if vratio > 1.2 and c > prev else -10 if vratio > 1.2 else 0))
    macro_score = market_risk(macro, item["market"])
    views = [
        {"key": "trend", "name": "추세 추종", "score": round(trend_score)},
        {"key": "revert", "name": "평균 회귀·역발상", "score": mean_rev},
        {"key": "flow", "name": "수급·가격행동", "score": round(flow)},
        {"key": "macro", "name": "매크로·리스크", "score": macro_score},
    ]
    for vw in views:
        vw["stance"] = "매수" if vw["score"] >= 65 else "회피" if vw["score"] < 38 else "대기"
    total = round(sum(vw["score"] for vw in views) / 4)
    stances = [vw["stance"] for vw in views]
    counts = sorted(((stances.count(x), x) for x in set(stances)), reverse=True)
    major = counts[0][1] if len(counts) == 1 or counts[0][0] > counts[1][0] else "엇갈림"
    consensus = round(counts[0][0] / 4 * 100)

    escape = macro.get("defense", {}).get("escape_stage", 0)
    if len(buy) == 4 or (len(buy) >= 3 and total >= 50):
        verdict, tone = "분할 매수 구간", "buy"
    elif len(sell) >= 3:
        verdict, tone = "분할 익절 구간", "sell"
    elif total >= 65 and trend == "up":
        verdict, tone = "보유 · 눌림 대기", "buy"
    elif escape >= 3 or total < 38:
        verdict, tone = "관망 · 현금 비중 유지", "hold"
    else:
        verdict, tone = "관망", "hold"
    if c >= target1:
        caution = "1차 목표가 위 · 추격 금지 · 분할 익절 고려"
    elif trend == "down" and c < ma100:
        caution = "100일선 아래 · 물타기 금지"
    elif rr_now is not None and rr_now < 1:
        caution = f"지금 사면 손익비 1:{rr_now:.1f} · 추격 금지"
    else:
        caution = "손절가 지키기"

    # 맞는 전략
    playbooks = [
        {"name": "추세 추종형", "fit": trend_score, "when": "가격이 20·60·100일선 위, 정배열",
         "entry": f"20일선({fmt(ma20)}) 눌림", "stop": fmt(max(stop, ma60 - a) if ma60 else stop), "target": f"{fmt(breakout)} 돌파 시 홀딩"},
        {"name": "역발상 분할형", "fit": mean_rev, "when": "과매도 지표가 몰릴 때",
         "entry": f"{fmt(entry1)} · {fmt(floor2)} 두 번 나눠" if floor2 < entry1 * 0.99 else f"{fmt(entry1)} 근처 2~3회 나눠", "stop": fmt(stop), "target": f"{fmt(target1)}에서 절반 익절"},
        {"name": "보수적 방어형", "fit": round(clamp(100 - macro_score + escape * 5)), "when": "VIX·달러·금리 경고가 겹칠 때",
         "entry": f"현금 50% 이상 유지, {fmt(floor2)} 근처 소액만", "stop": fmt(stop), "target": f"{fmt(ma20)} 회복 시 청산"},
    ]
    best = max(playbooks, key=lambda p: p["fit"])

    def fmt_l(x):
        return r(x, 2 if meta.get("currency") == "USD" else 0)

    # 최근 신호 (일봉)
    signals = []
    for k in range(len(bars) - 1, 120, -1):
        _, b, s = cond_hits(ind, k)
        _, pb, ps = cond_hits(ind, k - 1)
        day = datetime.fromtimestamp(bars[k][0], KST).strftime("%Y-%m-%d")
        if len(b) >= 3 and len(pb) < 3:
            signals.append({"date": day, "type": "buy", "price": fmt_l(ind["cl"][k]), "hits": len(b)})
        elif len(s) >= 3 and len(ps) < 3:
            signals.append({"date": day, "type": "sell", "price": fmt_l(ind["cl"][k]), "hits": len(s)})
        if len(signals) >= 6:
            break

    charts = {"d": pack(bars)}
    for key in ("w", "m", "i"):
        iv, rg = FRAMES[key]
        cd = fetch_chart(sym, iv, rg)
        if cd:
            charts[key] = pack(cd["bars"], intraday=key == "i")

    return {
        "symbol": sym, "name": item["name"], "market": item["market"],
        "exchange": meta.get("fullExchangeName") or meta.get("exchangeName", ""),
        "currency": meta.get("currency", "KRW" if item["market"] == "KR" else "USD"),
        "quote": {
            "price": fmt_l(c), "prev": fmt_l(prev), "chg": fmt_l(c - prev), "chg_pct": r((c / prev - 1) * 100),
            "open": fmt_l(bars[i][1]), "high": fmt_l(bars[i][2]), "low": fmt_l(bars[i][3]), "volume": int(bars[i][5]),
            "date": datetime.fromtimestamp(bars[i][0], KST).strftime("%Y-%m-%d"),
        },
        "verdict": {"label": verdict, "tone": tone, "caution": caution, "score": total, "trend": trend, "trend_desc": trend_desc},
        "levels": {
            "entry1": fmt_l(entry1), "floor2": fmt_l(floor2), "stop": fmt_l(stop), "target1": fmt_l(target1),
            "breakout": fmt_l(breakout), "rr_plan": r(rr_plan, 1), "rr_now": r(rr_now, 1),
            "weight": round(weight), "atr_pct": r(a / c * 100, 1), "stop_pct": r(stop_pct, 1),
            "ma20": fmt_l(ma20), "ma60": fmt_l(ma60), "ma100": fmt_l(ma100),
        },
        "conditions": {
            "values": {k: r(x, 1) for k, x in v.items()}, "buy_hits": buy, "sell_hits": sell,
            "buy_rule": BUY, "sell_rule": SELL,
        },
        "scorecard": {"views": views, "total": total, "consensus": consensus, "major": major, "playbooks": playbooks, "best": best["name"],
                      "avg60": fmt_l(sum(ind["cl"][i - 59:i + 1]) / 60)},
        "signals": signals,
        "chart": charts,
    }


def fmt(x):
    if x is None:
        return "-"
    return f"{x:,.2f}" if x < 1000 else f"{x:,.0f}"


def pack(bars, intraday=False):
    def num(x):
        return round(x, 4) if abs(x) < 100 else round(x, 2)

    return {
        "t": [b[0] for b in bars],
        "o": [num(b[1]) for b in bars], "h": [num(b[2]) for b in bars],
        "l": [num(b[3]) for b in bars], "c": [num(b[4]) for b in bars],
        "v": [int(b[5]) for b in bars], "intraday": intraday,
    }


def main():
    with open(os.path.join(ROOT, "watchlist.json"), encoding="utf-8") as f:
        watch = json.load(f)
    print("매크로·공포탐욕 계산…")
    macro = build_macro()
    stocks = {}
    for item in watch:
        print(f"{item['symbol']} {item['name']}…")
        try:
            s = analyze(item, macro)
        except Exception as e:  # noqa: BLE001
            print(f"  ! {item['symbol']} 분석 실패: {e}", file=sys.stderr)
            s = None
        if s:
            stocks[item["symbol"]] = s
        time.sleep(0.3)
    if not stocks:
        sys.exit("시세를 하나도 받지 못했습니다.")
    snap = {
        "updated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "watchlist": [w for w in watch if w["symbol"] in stocks],
        "macro": macro, "stocks": stocks,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, separators=(",", ":"))
    print(f"저장: {OUT} ({os.path.getsize(OUT) // 1024} KB, {len(stocks)}종목)")


if __name__ == "__main__":
    main()
