"""Бумажный трекер «лонг после каскада вниз» (вариант №19 исследования «Ликвидации», зафиксирован 2026-12-10).
ТОЛЬКО СТАТИСТИКА: никаких ордеров. Не связан с пампами: свои файлы cascade_state.json / cascade_journal.csv,
в state.json / journal.csv сканера пампов ничего не пишет. Демо-исполнитель M8 читает только state.json → сюда не смотрит.

Правило = h1.py, вариант H1_W1h_OI5_T12h, только лонговая сторона:
  на закрытии 5m-бара i (окно W = 12 баров = 1ч):
  z = ln(c_i / c_{i-12}) / (σ · √12), σ = стд. (ddof=1) 5m лог-доходностей за 2016 баров (7 сут), заканчивающихся на баре i-12;
  каскад вниз: z ≤ −4  И  OI_i (в контрактах) ≤ 0.95 · max(OI_{i-12..i})  И  Σqv(12 баров) ≥ 3 · медиана таких же 12-бар. сумм
  за 7 сут до окна (окна, заканчивающиеся на i-12-2015..i-12).  Кулдаун 12ч на символ после события в ЛЮБУЮ сторону.
  вход: open следующего 5m-бара; стоп: min(low) за 12 баров × 0.999; если стоп не ниже входа или дальше <0.3% → вход×0.997;
  стоп >10% → пропуск. Выход: стоп (исполнение min(стоп, open бара)), иначе по времени через 12ч (close).
  R_net = R_gross − 0.002/sd − Σфандинг(лонг платит +rate)/sd.
Форвард: σ/объём — свечи BingX 5m, OI — OpenMarket (Binance USDT-M, 5m, контракты), ведение по 1m BingX, фандинг BingX.
Секреты (env): TG_TOKEN, TG_CHAT, OPENMARKET_KEY. CASCADE_DRY=1 — не слать в TG и не писать файлы.
"""
import os, json, time, csv, math, statistics, datetime as dt
import urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor

BX = "https://open-api.bingx.com"
OM = "https://api.openmarket.xyz/v1/points"
STATE, JOURNAL = "cascade_state.json", "cascade_journal.csv"
DRY = os.getenv("CASCADE_DRY") == "1"
TAG = "🧪 Каскад (бумага, лонг)"

# ---- правило (зафиксировано 2026-12-10, см. liquidations/FORWARD.md) ----
W = 12                   # баров 5m = 1ч
Z_MIN = 4.0
OI_DROP = 0.05           # OI в контрактах ниже максимума окна на ≥5%
VOL_X = 3.0
SIG_N, SIG_MIN = 2016, 1500
COOLDOWN = 12 * 3600
STOP_PAD, MIN_SD, MAX_SD = 0.001, 0.003, 0.10
HOLD = 12 * 3600
COST = 0.002             # 0.2% от номинала туда-обратно
# ---- форвард-исполнение ----
MIN_VOL = 3_000_000      # вселенная как у scan.py: USDT-перпы BingX с оборотом 24ч ≥ 3M$
EXCLUDE = ("NCSK", "NCFX", "NCCO", "NCSI")
PREFILTER = 0.008        # без кэша σ: |ln-доходность за 1ч| ≥ 0.8% → считаем точно
PRE_Z = 3.0              # с кэшем σ (≤24ч): |доходность| ≥ 3σ√12 → считаем точно (правило проверяется на 4σ по свежим данным)
BUDGET = int(os.getenv("CASCADE_BUDGET", "170"))            # сек на запуск (workflow убивает через 200)
T_START = time.time()
MAX_LAG = 30 * 60        # сигнальный бар закрылся не раньше 30 мин назад, иначе «пропущен»
BT18 = {"BTC","ETH","SOL","XRP","DOGE","BNB","ADA","AVAX","LINK","LTC","DOT","BCH","NEAR","SUI","ARB","OP","MATIC","POL","FTM"}

def get(url, params=None, headers=None, tries=5):
    if params: url += "?" + urllib.parse.urlencode(params)
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=headers or {"User-Agent": "pumpbot"})
            with urllib.request.urlopen(req, timeout=20) as r: d = json.loads(r.read())
            if url.startswith(BX) and "data" not in d:   # BingX 100410 «повторите позже» (лимит запросов)
                raise RuntimeError(f"bingx {d.get('code')} {d.get('msg')}")
            return d
        except Exception:
            if i == tries - 1: raise
            time.sleep(1.5 * (i + 1))

def tg(text):
    tok, chat = os.getenv("TG_TOKEN"), os.getenv("TG_CHAT")
    if DRY or not tok or not chat: print("TG:", text); return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try: urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=20)
    except Exception as e: print("tg error", e)

def now(): return int(time.time())
def iso(t): return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d %H:%M")

def kl(sym, interval, limit, end_ms=None):
    p = dict(symbol=sym, interval=interval, limit=limit)
    if end_ms: p["endTime"] = end_ms
    d = get(BX + "/openApi/swap/v3/quote/klines", p)["data"]
    # (t_sec, o, h, l, c, quote_vol≈base_vol·close)
    return sorted([(int(k["time"]) // 1000, float(k["open"]), float(k["high"]), float(k["low"]), float(k["close"]),
                    float(k["volume"]) * float(k["close"])) for k in d])

def kl5_hist(sym, n=2100):
    out, end = {}, None
    for _ in range(4):
        if len(out) >= n: break
        b = kl(sym, "5m", 1000, end)
        n0 = len(out)
        for x in b: out[x[0]] = x
        if not b or len(out) == n0 or len(b) < 1000: break
        end = b[0][0] * 1000 - 1
    return [out[k] for k in sorted(out)]

def om_oi5(coin, t_from, t_to):
    """OI Binance USDT-M в контрактах, 5m: {open_time_sec: close}. Пробует COINUSDT и 1000COINUSDT."""
    key = os.getenv("OPENMARKET_KEY")
    h = {"User-Agent": "pumpbot"}
    if key: h["X-OpenMarket-Key"] = key
    for raw in (coin + "USDT", "1000" + coin + "USDT"):
        try:
            r = get(OM, {"type": "OPEN_INTEREST_AGG", "exchange": "BINANCE_FUTURES", "rawSymbol": raw,
                         "interval": "FIVE_MINUTES", "from": t_from, "period": t_to - t_from}, h)
            pts = {p["Point"]["timestamp"]["s"]: p["Point"]["close"] for s in r.get("series", []) for p in s["points"]}
            if pts: return pts, raw
        except Exception as e:
            print("om", raw, e)
    return None, None

def load():
    if os.path.exists(STATE): return json.load(open(STATE))
    return {"positions": [], "cool": {}, "last_bar": 0, "summary_day": "", "missed": 0, "no_oi": {}, "started": now()}

def journal(p):
    new = not os.path.exists(JOURNAL)
    with open(JOURNAL, "a", newline="") as f:
        w = csv.writer(f)
        if new: w.writerow(["id","coin","bt18","signal_bar_utc","opened_utc","closed_utc","delay_min","z","oi_drop_pct","vol_x",
                            "entry","stop","sd_pct","exit","how","R_gross","cost_R","fund_R","R_net",
                            "entry_bt","stop_bt","R_net_bt","oi_src"])
        L, B = p["live"], p["bt"]
        w.writerow([p["id"], p["coin"], int(p["bt18"]), iso(p["bar"]), iso(L["t0"]), iso(L["tclose"]), round((L["t0"] - p["bar"] - 300) / 60, 1),
                    round(p["z"], 2), round(p["oidrop"] * 100, 2), round(p["volx"], 2),
                    L["e"], L["stop"], round(L["sd"] * 100, 3), L["x"], L["how"], round(L["g"], 3), round(COST / L["sd"], 3),
                    round(-L["fund"] / L["sd"], 3), round(rnet(L), 3), B["e"], B["stop"], round(rnet(B), 3) if B.get("done") and not B.get("skip") else "", p["oi_src"]])

def mkleg(e, t0, low_w):
    stop = low_w * (1 - STOP_PAD); sd = (e - stop) / e
    if e - stop <= 0 or sd < MIN_SD: stop = e * (1 - MIN_SD); sd = MIN_SD
    return {"e": e, "t0": t0, "stop": stop, "sd": sd, "checked": t0, "fund": 0.0, "done": False}

def rnet(L): return L["g"] - COST / L["sd"] - L["fund"] / L["sd"]

def step_leg(L, bars):
    """Ведение по 1m-барам BingX: стоп первым (min(стоп, open)), иначе выход по времени через 12ч по close."""
    t_end = L["t0"] + HOLD
    for ts, o, h, l, c, _ in bars:
        if ts < L["checked"] or L["done"]: continue
        if ts >= t_end: break
        if l <= L["stop"]:
            x = min(L["stop"], o) if ts > L["t0"] else L["stop"]
            L.update(x=x, how="sl", tclose=ts + 60, done=True); break
        L["checked"] = ts + 60
        if ts + 60 >= t_end:
            L.update(x=c, how="time", tclose=ts + 60, done=True); break
    if L["done"]: L["g"] = (L["x"] - L["e"]) / (L["e"] * L["sd"])

def funding(sym, t0, t1):
    try:
        d = get(BX + "/openApi/swap/v2/quote/fundingRate", {"symbol": sym, "startTime": t0 * 1000, "endTime": t1 * 1000, "limit": 100})["data"]
        return sum(float(x["fundingRate"]) for x in d if t0 * 1000 < int(x["fundingTime"]) <= t1 * 1000)
    except Exception as e:
        print("funding", sym, e); return 0.0

def manage(p):
    sym = p["sym"]
    legs = [L for L in (p["live"], p["bt"]) if not L["done"]]
    if not legs: return False
    since = min(L["checked"] for L in legs)
    bars = []; end = None
    for _ in range(3):   # 1m-свечи с момента последней проверки (до 12ч = 720 шт.)
        b = kl(sym, "1m", 1000, end)
        if not b: break
        bars = b + [x for x in bars if x[0] > b[-1][0]]
        if b[0][0] <= since or len(b) < 1000: break
        end = b[0][0] * 1000 - 1
    t_cur = now()
    bars = [x for x in bars if x[0] + 60 <= t_cur]   # только закрытые минуты
    for L in legs:
        step_leg(L, bars)
        if L["done"]: L["fund"] = funding(sym, L["t0"], L["tclose"])
    return p["live"]["done"] and p["bt"]["done"]

def detect(sym, coin, S, t_now, last_px):
    """Точное вычисление правила на новых закрытых 5m-барах. Возвращает (события, причина)."""
    k = kl5_hist(sym)
    k = [x for x in k if x[0] + 300 <= t_now]
    if len(k) < SIG_MIN + 2 * W + 2: return [], "мало истории"
    T = [x[0] for x in k]; C = [x[4] for x in k]; L_ = [x[3] for x in k]; Q = [x[5] for x in k]
    lr = [None] + [math.log(C[j] / C[j - 1]) for j in range(1, len(C))]
    S.setdefault("sig", {})[sym] = [statistics.stdev(lr[-SIG_N:]), t_now]   # кэш σ только для префильтра
    lo = max(S["last_bar"], t_now - MAX_LAG - 300)
    idx = [i for i in range(len(k)) if T[i] > lo and i >= W]
    if not idx: return [], None
    oi, raw = om_oi5(coin, T[idx[0] - W] - 60, t_now)
    out = []
    for i in idx:
        r = math.log(C[i] / C[i - W])
        win = [x for x in lr[max(1, i - W - SIG_N + 1): i - W + 1] if x is not None]
        if len(win) < SIG_MIN: continue
        sg = statistics.stdev(win); z = r / (sg * math.sqrt(W)) if sg > 0 else 0
        if abs(z) < Z_MIN: continue
        qW = sum(Q[i - W + 1: i + 1])
        qws = [sum(Q[j - W + 1: j + 1]) for j in range(max(W - 1, i - W - SIG_N + 1), i - W + 1)]
        if len(qws) < SIG_MIN: continue
        volx = qW / statistics.median(qws) if statistics.median(qws) > 0 else 0
        if volx < VOL_X: continue
        if not oi: S["no_oi"][coin] = S["no_oi"].get(coin, 0) + 1; return out, "нет OI"
        ov = [oi.get(T[j]) for j in range(i - W, i + 1)]
        # ffill как в бэктесте
        for j in range(1, len(ov)):
            if ov[j] is None: ov[j] = ov[j - 1]
        if ov[-1] is None or not any(v for v in ov if v): continue
        oidrop = ov[-1] / max(v for v in ov if v is not None) - 1
        if oidrop > -OI_DROP: continue
        out.append(dict(i=i, bar=T[i], z=z, oidrop=oidrop, volx=volx, low_w=min(L_[i - W + 1: i + 1]),
                        e_bt=k[i + 1][1] if i + 1 < len(k) else None, t_bt=T[i] + 300, oi_src="OpenMarket/" + raw))
    return out, None

def main():
    first = not os.path.exists(STATE)
    S = load(); t_now = now(); today = iso(t_now)[:10]; msgs = []
    if first:
        msgs.append(f"{TAG}: трекер запущен. Правило: обвал ≥4σ за 1ч + OI −5% + объём ≥3×, лонг на 12ч, стоп за минимум. "
                    "Только статистика, ордеров нет, к пампам и демо-исполнителю не относится. Цель — 60 бумажных сделок.")
    tick = get(BX + "/openApi/swap/v2/quote/ticker")["data"]
    px = {x["symbol"]: float(x["lastPrice"]) for x in tick}
    # 1) ведение открытых
    for p in S["positions"]:
        if p["state"] != "open": continue
        try:
            if manage(p):
                p["state"] = "closed"; journal(p) if not DRY else None
                L = p["live"]
                msgs.append(f"{TAG}: {p['coin']} закрыт ({'стоп' if L['how']=='sl' else '12ч'}) {rnet(L):+.2f}R после издержек "
                            f"(брутто {L['g']:+.2f}R). Это не сигнал на реал.")
        except Exception as e: print("manage", p["coin"], e)
    # 2) поиск каскадов
    uni = [x for x in tick if x["symbol"].endswith("-USDT") and not x["symbol"].startswith(EXCLUDE) and float(x["quoteVolume"]) >= MIN_VOL]
    def pre(x):
        try:
            b = [y for y in kl(x["symbol"], "5m", 30) if y[0] + 300 <= t_now]
            lo = max(S["last_bar"], t_now - MAX_LAG - 300)
            sc = S.get("sig", {}).get(x["symbol"])
            thr = PRE_Z * sc[0] * math.sqrt(W) if sc and sc[1] > t_now - 24 * 3600 else PREFILTER
            return x if any(abs(math.log(b[j][4] / b[j - W][4])) >= thr for j in range(W, len(b)) if b[j][0] > lo) else None
        except Exception as e: print("pre", x["symbol"], e); return None
    with ThreadPoolExecutor(4) as ex: cands = [x for x in ex.map(pre, uni) if x]
    print(f"вселенная {len(uni)}, префильтр {len(cands)}")
    open_syms = {p["sym"] for p in S["positions"] if p["state"] == "open"}
    for x in cands:
        if time.time() > T_START + BUDGET: print("бюджет времени исчерпан, остальные кандидаты пропущены"); S["budget_skip"] = S.get("budget_skip", 0) + 1; break
        sym = x["symbol"]; coin = sym.split("-")[0]
        try: evs, why = detect(sym, coin, S, t_now, px.get(sym))
        except Exception as e: print("detect", sym, e); continue
        if why: print(sym, why)
        for ev in evs:
            if ev["bar"] < S["cool"].get(sym, 0) + COOLDOWN: continue   # кулдаун 12ч (события в любую сторону)
            S["cool"][sym] = ev["bar"]
            if ev["z"] > 0: continue                                    # каскад вверх → шорт не торгуем
            if sym in open_syms: continue
            e_live = px.get(sym)
            if ev["bar"] + 300 < t_now - MAX_LAG or not e_live: S["missed"] += 1; continue
            live = mkleg(e_live, t_now, ev["low_w"])
            bt = mkleg(ev["e_bt"] or e_live, ev["t_bt"], ev["low_w"])
            if live["sd"] > MAX_SD: print(sym, "стоп >10%, пропуск"); continue
            p = {"id": len(S["positions"]) + 1, "sym": sym, "coin": coin, "bt18": coin in BT18, "bar": ev["bar"],
                 "z": ev["z"], "oidrop": ev["oidrop"], "volx": ev["volx"], "oi_src": ev["oi_src"],
                 "state": "open", "live": live, "bt": bt}
            if bt["sd"] > MAX_SD: bt.update(done=True, skip=True)
            S["positions"].append(p); open_syms.add(sym)
            msgs.append(f"{TAG}: {coin} — обвал {ev['z']:.1f}σ за 1ч, OI {ev['oidrop']*100:.1f}%, объём ×{ev['volx']:.1f}.\n"
                        f"Бумажный вход {e_live:.6g}, стоп {live['stop']:.6g} (−{live['sd']*100:.2f}%), выход через 12ч.\n"
                        "Только статистика, ордеров нет. Это не сигнал на реал.")
    # обновление кэша σ (для префильтра) в остаток времени
    stale = sorted(uni, key=lambda x: S.get("sig", {}).get(x["symbol"], [0, 0])[1])
    for x in stale:
        if time.time() > T_START + BUDGET - 30 or S.get("sig", {}).get(x["symbol"], [0, 0])[1] > t_now - 12 * 3600: break
        try:
            k = [y for y in kl5_hist(x["symbol"], SIG_N + 1) if y[0] + 300 <= t_now]
            lr = [math.log(k[j][4] / k[j - 1][4]) for j in range(1, len(k))]
            if len(lr) >= SIG_MIN: S.setdefault("sig", {})[x["symbol"]] = [statistics.stdev(lr[-SIG_N:]), t_now]
        except Exception as e: print("sig", x["symbol"], e)
    # последний обработанный закрытый 5m-бар
    S["last_bar"] = max(S["last_bar"], (t_now // 300) * 300 - 300)
    # 3) сводка раз в день (после 18:00 UTC), только если есть сделки
    closed = [p for p in S["positions"] if p["state"] == "closed"]
    if dt.datetime.now(dt.timezone.utc).hour >= 18 and S["summary_day"] != today and S["positions"]:
        S["summary_day"] = today
        rs = [rnet(p["live"]) for p in closed]
        msgs.append(f"{TAG}, сводка: закрыто {len(rs)}/60, средний {statistics.mean(rs) if rs else 0:+.2f}R после издержек, "
                    f"открыто {sum(p['state']=='open' for p in S['positions'])}, пропущено по задержке {S['missed']}.")
    S["last_check"] = t_now
    if not DRY: json.dump(S, open(STATE, "w"), indent=1)
    for m in msgs: tg(m)
    print(f"cascade ok {iso(t_now)} open={sum(p['state']=='open' for p in S['positions'])} closed={len(closed)} msgs={len(msgs)}")

if __name__ == "__main__":
    main()
