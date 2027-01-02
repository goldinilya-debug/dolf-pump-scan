"""DOLF серия 2 — бумажные шорты пампов на BingX. Запуск каждые 15 мин (GitHub Actions).
Только бумага: никаких ордеров. Состояние: state.json, журнал: journal.csv.
Секреты (env): TG_TOKEN, TG_CHAT, OPENMARKET_KEY.
"""
import os, json, time, csv, math, datetime as dt
import urllib.request, urllib.parse

BX = "https://open-api.bingx.com"
OM = "https://api.openmarket.xyz/v1/points"
STATE, JOURNAL = "state.json", "journal.csv"

# ---- правила (серия 2) ----
MIN_VOL = 3_000_000      # 24ч оборот USDT
MIN_PUMP = 15.0          # цена за 24ч, %
OI_DROP = 0.05           # OI ниже максимума 12ч на ≥5%
BTC4H_MAX = 1.0          # BTC за 4ч не выше +1% (плоский/слабый)
GRID = [(1.01, 0.3), (1.03, 0.3), (1.05, 0.4)]  # E1..E3: цена×k, доля
STOP_PAD = 1.03          # стоп = E3×1.03 (над верхней заявкой)
MIN_STOP_PCT = 1.5       # стоп от средней не ближе 1.5%
TGT_R = [(1.5, 0.4), (2.0, 0.3), (3.0, 0.3)]
ORDER_TTL_H, HOLD_MAX_H = 24, 48
MAX_NEW_PER_DAY, DAY_LIMIT_R = 2, -2.0
MAKER, TAKER = 0.0002, 0.0005
START_BAL, RISK = 300.0, 0.01
WATCH_PCT = 8.0          # копим свой OI BingX для монет с ростом ≥8%
X8_MIN_VOL = 30_000_000  # метка X8 (Пампы v2, 10.12.2026): оборот ≥30M$ и фандинг ≥0 — только метка, на сделки не влияет
# Правка X8 (13.12.2026): порог 30M$ и фандинг выведены в бэктесте v2 на данных Binance USDT-M (оборот 24ч Binance,
# последняя НАЧИСЛЕННАЯ ставка Binance). Сканер сравнивал с оборотом BingX (в 10–50 раз меньше) и прогнозной ставкой
# BingX → метка почти всегда 0. Теперь метка считается по Binance; нет данных/монеты на Binance → "" (неизвестно), не "0".
BN_HOSTS = ("https://www.binance.com", "https://fapi.binance.com")

def bn_x8_inputs(sym):
    """(оборот 24ч Binance USDT, последняя начисленная ставка фандинга Binance) или (None, None)."""
    b = sym.replace("-", "")
    for h in BN_HOSTS:
        try:
            v = float(get(h + "/fapi/v1/ticker/24hr", {"symbol": b})["quoteVolume"])
            f = get(h + "/fapi/v1/fundingRate", {"symbol": b, "limit": 1})
            return v, (float(f[-1]["fundingRate"]) if f else None)
        except Exception as e:
            print("x8 binance", h, b, repr(e)[:80])
    return None, None
EMPTY_K, EMPTY_N = 0.5, 20   # метка «пустая свеча» (orderflow F4, 12.12.2026): объём последнего закрытого 15m бара < 0.5× среднего 20 предыдущих — только метка
EXCLUDE = ("NCSK", "NCFX", "NCCO", "NCSI")   # акции/форекс/сырьё BingX

def get(url, params=None, headers=None, tries=3):
    if params: url += "?" + urllib.parse.urlencode(params)
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=headers or {"User-Agent": "pumpbot"})
            with urllib.request.urlopen(req, timeout=20) as r: return json.loads(r.read())
        except Exception as e:
            if i == tries - 1: raise
            time.sleep(2)

def tg(text):
    tok, chat = os.getenv("TG_TOKEN"), os.getenv("TG_CHAT")
    if not tok or not chat: print("TG:", text); return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try: urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=20)
    except Exception as e: print("tg error", e)

def now(): return int(time.time())
def iso(t): return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d %H:%M")

def klines(sym, interval, limit, tries=3):
    # BingX иногда отвечает без поля data (KeyError 'data', 11.12.2026) — повтор запроса
    for i in range(tries):
        r = get(BX + "/openApi/swap/v3/quote/klines", dict(symbol=sym, interval=interval, limit=limit))
        d = r.get("data") if isinstance(r, dict) else None
        if d: break
        print("klines без data", sym, interval, str(r)[:200])
        if i == tries - 1: raise RuntimeError(f"klines {sym} {interval}: нет data после {tries} попыток")
        time.sleep(3)
    return sorted([(int(k["time"]) // 1000, float(k["open"]), float(k["high"]), float(k["low"]), float(k["close"])) for k in d])

def empty_candle(sym):
    """'1'/'0' — последний ЗАКРЫТЫЙ 15m бар перед сигналом пустой/нет; '' если данных нет. Только метка, на сделки не влияет."""
    try:
        r = get(BX + "/openApi/swap/v3/quote/klines", dict(symbol=sym, interval="15m", limit=EMPTY_N + 2))
        ks = sorted((int(k["time"]) // 1000, float(k["volume"])) for k in (r.get("data") or []))
        ks = [k for k in ks if k[0] + 900 <= now()][-(EMPTY_N + 1):]   # текущий незакрытый бар отбрасываем
        if len(ks) < EMPTY_N + 1: return ""
        avg = sum(v for _, v in ks[:-1]) / EMPTY_N
        return "1" if ks[-1][1] < EMPTY_K * avg else "0"
    except Exception as e:
        print("empty_candle", sym, repr(e)); return ""

def om_oi(coin):
    key = os.getenv("OPENMARKET_KEY")
    if not key: return None
    t = now()
    try:
        r = get(OM, {"type": "OPEN_INTEREST_AGG", "exchange": "BINANCE_FUTURES", "rawSymbol": coin + "USDT",
                     "interval": "FIFTEEN_MINUTES", "from": t - 12 * 3600, "period": 12 * 3600},
                {"X-OpenMarket-Key": key, "User-Agent": "pumpbot"})
        c = [p["Point"]["close"] for s in r.get("series", []) for p in s["points"]]
        return c if len(c) >= 24 else None
    except Exception as e:
        print("om", coin, e); return None

def bx_oi(sym):
    try: return float(get(BX + "/openApi/swap/v2/quote/openInterest", {"symbol": sym})["data"]["openInterest"])
    except Exception: return None

def load():
    if os.path.exists(STATE): return json.load(open(STATE))
    return {"bal": START_BAL, "trades": [], "oi": {}, "last_check": now() - 900, "summary_day": ""}

JCOLS = ["id","coin","opened","closed","avg","stop","filled_share","R_paper","R_real","fee_R","funding_R","R_net","exits","oi_src","x8","empty_candle","night_utc","btc_roll4h_pct","skw"]

def journal(t):
    """Идемпотентно по id (12.12.2026): если scan.py убит таймаутом после записи журнала, но до сохранения state.json,
    следующий цикл закрывает сделку повторно — строка с тем же id второй раз не пишется."""
    rows = list(csv.reader(open(JOURNAL, newline=""))) if os.path.exists(JOURNAL) else []
    if rows and rows[0] != JCOLS:   # миграция заголовка (новые метки добавляются справа)
        rows[0] = JCOLS
        with open(JOURNAL + ".tmp", "w", newline="") as f: csv.writer(f, lineterminator="\n").writerows(rows)
        os.replace(JOURNAL + ".tmp", JOURNAL)
    if any(r and r[0] == str(t["id"]) for r in rows[1:]):
        print("journal: id", t["id"], "уже есть, пропуск"); return
    with open(JOURNAL, "a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if not rows: w.writerow(JCOLS)
        w.writerow([t["id"], t["coin"], iso(t["t0"]), iso(t.get("tclose", now())), t.get("avg"), t["stop"], round(t.get("filled", 0), 2),
                    round(t["R_paper"], 3), round(t["R_real"], 3), round(t["fee_R"], 3), round(t["fund_R"], 3),
                    round(t["R_real"] - t["fee_R"] + t["fund_R"], 3), ";".join(t["exits"]), t["oi_src"] + (" | вне лимита" if t.get("ol") else ""), t.get("x8", ""), t.get("empty", ""), night_utc(t["t0"]), t.get("btc_r4", ""), t.get("skw", "")])


# ---- ТЕНЕВЫЕ ВАРИАНТЫ ВЫХОДА (11.12.2026, «да» Ильи): только журнал shadow_journal.csv, на сделки/баланс/TG не влияют ----
# Те же сигналы, та же сетка и стоп. Предрегистрация: сравнить с основными правилами в R после 30 закрытых сделок.
#  tp2    — закрыть всё лимиткой на +2R
#  trail1 — после +1R стоп идёт за ценой на расстоянии 1R (сначала встаёт в БУ)
#  trail0 — стоп идёт за ценой на расстоянии 1R сразу после первого исполнения
SHADOW_JOURNAL = "shadow_journal.csv"
SHADOWS = ("tp2", "trail1", "trail0")

def shadow_step(t, ts, o, h, l, c):
    for name in SHADOWS:
        v = t.setdefault("sh", {}).setdefault(name, {"g": [False] * len(t["grid"]), "st": "pending", "R": 0.0, "fee": 0.0, "best": None, "ex": ""})
        if v["st"] == "closed": continue
        if ts > t["t0"] + ORDER_TTL_H * 3600 and not any(v["g"]): v["st"] = "closed"; v["ex"] = "expired"; v["noentry"] = True; continue
        ru = t["plan_avg_dist"]
        for i, e in enumerate(t["grid"]):
            if not v["g"][i] and h >= e["p"]:
                v["g"][i] = True; v["st"] = "open"; v["fee"] += e["w"] * MAKER * e["p"] / ru
                v.setdefault("t_fill", ts)
        fl = [e for i, e in enumerate(t["grid"]) if v["g"][i]]
        if not fl: continue
        w = sum(e["w"] for e in fl); avg = sum(e["p"] * e["w"] for e in fl) / w
        stop = t["stop"]
        if name != "tp2" and v["best"] is not None:
            stop = min(stop, v["best"] + ru)
        if h >= stop:
            px = o if o > stop else stop
            v["R"] += w * (avg - px) / ru; v["fee"] += w * TAKER * px / ru
            v["st"] = "closed"; v["ex"] = f"{iso(ts)}|{px:.6g}|стоп"; v["tc"] = ts; continue
        if name == "tp2":
            tp = avg - 2.0 * (t["stop"] - avg)
            if l <= tp:
                v["R"] += w * (avg - tp) / ru; v["fee"] += w * MAKER * tp / ru
                v["st"] = "closed"; v["ex"] = f"{iso(ts)}|{tp:.6g}|2R"; v["tc"] = ts; continue
        else:
            if name == "trail0" or v["best"] is not None or l <= avg - ru:  # trail1 включается на +1R
                v["best"] = l if v["best"] is None else min(v["best"], l)
                if name == "trail1": v["best"] = min(v["best"], avg - ru)
        if ts > v["t_fill"] + HOLD_MAX_H * 3600:
            v["R"] += w * (avg - c) / ru; v["fee"] += w * TAKER * c / ru
            v["st"] = "closed"; v["ex"] = f"{iso(ts)}|{c:.6g}|48ч"; v["tc"] = ts

SHADOW_START = 1796977800  # 2026-12-11 08:30 UTC: только новые сигналы

def shadow_manage(t):
    if t["t0"] < SHADOW_START or t["state"] in ("rejected",): return
    sh = t.get("sh", {})
    if sh and all(sh.get(n, {}).get("st") == "closed" for n in SHADOWS): return
    since = t.get("sh_checked", t["t0"])
    for ts, o, h, l, c in [k for k in klines(t["sym"], "1m", 1000) if k[0] >= since]:
        t["sh_checked"] = ts + 60
        shadow_step(t, ts, o, h, l, c)
    shadow_journal(t)

def shadow_journal(t):
    new = not os.path.exists(SHADOW_JOURNAL)
    done = set() if new else {(r[0], r[2]) for r in csv.reader(open(SHADOW_JOURNAL, newline="")) if len(r) > 2}
    with open(SHADOW_JOURNAL, "a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new: w.writerow(["id","coin","variant","closed","R_net","exit","main_R_net"])
        for name in SHADOWS:
            v = t.get("sh", {}).get(name)
            if not v or v.get("logged") or v.get("noentry") or v["st"] != "closed": continue
            if (str(t["id"]), name) in done: v["logged"] = True; continue   # идемпотентно по (id, вариант)
            main = round(t["R_real"] - t["fee_R"], 3) if t["state"] == "closed" else "открыта"
            w.writerow([t["id"], t["coin"], name, iso(v.get("tc", now())), round(v["R"] - v["fee"], 3), v["ex"], main]); v["logged"] = True

# ---- ТЕНЬ «НОЧНОЙ ФИЛЬТР» night_skip (12.12.2026, «да» Ильи; предрег pump_bot/leak/PREREG_shadow_night.md) ----
# Только метка и учёт «что было бы»: v1 без сигналов 00:00–07:59 UTC, свой лимит 2 сделки/сутки и −2R/день.
# На сделки, лимиты, баланс и TG сканера не влияет. Исход = R_net той же сделки v1.
SHADOW_NIGHT_START = 1797111900  # 2026-12-12 21:45 UTC: только новые сигналы

def night_utc(ts): return 1 if dt.datetime.fromtimestamp(ts, dt.timezone.utc).hour < 8 else 0

def shadow_night_log(t):
    if not t.get("ns_in") or t["state"] != "closed": return
    new = not os.path.exists(SHADOW_JOURNAL)
    if not new and any(len(r) > 2 and r[0] == str(t["id"]) and r[2] == "night_skip" for r in csv.reader(open(SHADOW_JOURNAL, newline=""))): return
    net = round(t["R_real"] - t["fee_R"] + t["fund_R"], 3)
    with open(SHADOW_JOURNAL, "a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new: w.writerow(["id","coin","variant","closed","R_net","exit","main_R_net"])
        w.writerow([t["id"], t["coin"], "night_skip", iso(t.get("tclose", now())), net, (t["exits"] or [""])[-1], "вне лимита v1" if t.get("ol") else net])

# ---- ведение открытых сделок по 1m-свечам ----
def manage(t, S):
    sym = t["sym"]; since = t["checked"]
    ks = [k for k in klines(sym, "1m", 1000) if k[0] >= since]
    for ts, o, h, l, c in ks:
        t["checked"] = ts + 60
        if t["state"] == "pending" and ts > t["t0"] + ORDER_TTL_H * 3600 and t["filled"] == 0:
            t["state"] = "expired"; return "expired"
        # исполнение лимиток (шорт: цена дошла вверх до E)
        if t["state"] in ("pending", "open") and not t.get("be"):
            for e in t["grid"]:
                if not e["f"] and h >= e["p"]:
                    e["f"] = True; t["state"] = "open"
                    t["fee_R"] += e["w"] * MAKER * e["p"] / t["plan_avg_dist"]  # комиссия входа (лимитка)
                    if not t.get("t_fill"): t["t_fill"] = ts
        filled = [e for e in t["grid"] if e["f"]]
        if not filled: continue
        t["filled"] = sum(e["w"] for e in filled)
        t["avg"] = sum(e["p"] * e["w"] for e in filled) / t["filled"]
        risk_unit = t["plan_avg_dist"]  # 1R = расстояние план-средняя → стоп (на всю сетку)
        stop = t["avg"] if t.get("be") else t["stop"]
        # стоп первым (консервативно)
        if h >= stop:
            gap = o if o > stop else stop
            worst = max(gap, c) if c > stop else gap
            rem = t["rem"]
            t["R_paper"] += rem * t["filled"] * (t["avg"] - stop) / risk_unit
            t["R_real"] += rem * t["filled"] * (t["avg"] - worst) / risk_unit
            t["fee_R"] += rem * t["filled"] * TAKER * worst / risk_unit
            t["exits"].append(f"{iso(ts)}|{worst:.6g}|{rem:.2f}|{'БУ' if t.get('be') else 'стоп'}")
            t["rem"] = 0; t["state"] = "closed"; t["tclose"] = ts; return "closed"
        for i, (r_mult, share) in enumerate(TGT_R):
            if i in t["hit"]: continue
            tp = t["avg"] - r_mult * (t["stop"] - t["avg"])
            if l <= tp:
                t["hit"].append(i); part = share
                t["R_paper"] += part * t["filled"] * (t["avg"] - tp) / risk_unit
                t["R_real"] += part * t["filled"] * (t["avg"] - tp) / risk_unit
                t["fee_R"] += part * t["filled"] * MAKER * tp / risk_unit
                t["rem"] -= part; t["exits"].append(f"{iso(ts)}|{tp:.6g}|{part:.2f}|T{i+1}")
                if i == 0:
                    t["be"] = True  # БУ, неисполненные снимаем
                if t["rem"] <= 1e-9:
                    t["state"] = "closed"; t["tclose"] = ts; return "closed"
        if t.get("t_fill") and ts > t["t_fill"] + HOLD_MAX_H * 3600:
            rem = t["rem"]
            t["R_paper"] += rem * t["filled"] * (t["avg"] - c) / risk_unit
            t["R_real"] += rem * t["filled"] * (t["avg"] - c) / risk_unit
            t["fee_R"] += rem * t["filled"] * TAKER * c / risk_unit
            t["exits"].append(f"{iso(ts)}|{c:.6g}|{rem:.2f}|48ч"); t["rem"] = 0
            t["state"] = "closed"; t["tclose"] = ts; return "closed"
    # фандинг: шорт получает при плюсе, платит при минусе
    if t["state"] == "open":
        try:
            pi = get(BX + "/openApi/swap/v2/quote/premiumIndex", {"symbol": sym})["data"]
            nft = int(pi["nextFundingTime"]) // 1000; iv = int(pi.get("fundingIntervalHours", 8)) * 3600
            last_settle = nft - iv
            if last_settle > t.get("fund_ts", t["t_fill"]) and last_settle >= t["t_fill"]:
                rate = float(pi["lastFundingRate"])
                t["fund_R"] += rate * t["rem"] * t["filled"] * t["avg"] / t["plan_avg_dist"]
                t["fund_ts"] = last_settle
        except Exception as e: print("funding", e)
    return None

def main():
    first = not os.path.exists(STATE)
    S = load(); t_now = now(); today = iso(t_now)[:10]
    if first: tg("✅ DOLF серия 2: бумажный сканер шортов пампов запущен (BingX, каждые 15 мин). Пишу только при сигнале, исполнении, закрытии и раз в день сводку.")
    tick = get(BX + "/openApi/swap/v2/quote/ticker")["data"]
    msgs = []
    # 1) ведение
    for t in S["trades"]:
        if t["state"] in ("pending", "open"):
            was = t["state"]
            try: ev = manage(t, S)
            except Exception as e:   # сбой данных по одной сделке не валит весь цикл; сделка доведётся в следующем
                print("manage", t.get("coin"), repr(e)); continue
            tag = " (вне лимита)" if t.get("ol") else ""
            # 02.01.2027 («да» Ильи): сообщение о бумажной заливке лимитки («🟡 … исполнена лимитка») больше не шлём; логика не менялась
            if ev == "closed":
                net = t["R_real"] - t["fee_R"] + t["fund_R"]
                if t.get("ol"):
                    S["ol_R"] = S.get("ol_R", 0.0) + net; journal(t)
                    msgs.append(f"⚪ {t['coin']}{tag} закрыт: бумага {t['R_paper']:+.2f}R, реально {net:+.2f}R (комиссии {t['fee_R']:.2f}R). В баланс не идёт, вне лимита всего {S['ol_R']:+.2f}R")
                else:
                    S["bal"] += net * t["risk_usd"]; journal(t)
                    msgs.append(f"⚪ {t['coin']} закрыт: бумага {t['R_paper']:+.2f}R, реально {net:+.2f}R (комиссии {t['fee_R']:.2f}R). Баланс {S['bal']:.2f}$")
            if ev == "closed":
                try: shadow_night_log(t)
                except Exception as e: print("shadow night", t.get("coin"), repr(e))
            elif ev == "expired":
                msgs.append(f"⏳ {t['coin']}{tag}: лимитки не исполнились за 24ч, снято")
    for t in S["trades"]:
        try: shadow_manage(t)
        except Exception as e: print("shadow", t.get("coin"), repr(e))
    # 2) свой OI BingX для растущих монет
    for x in tick:
        sym = x["symbol"]
        if not sym.endswith("-USDT") or sym.startswith(EXCLUDE): continue
        if float(x["priceChangePercent"]) >= WATCH_PCT and float(x["quoteVolume"]) >= MIN_VOL:
            v = bx_oi(sym)
            if v: S["oi"].setdefault(sym, []).append([t_now, v])
    for sym in list(S["oi"]):
        S["oi"][sym] = [p for p in S["oi"][sym] if p[0] > t_now - 13 * 3600]
        if not S["oi"][sym]: del S["oi"][sym]
    # 3) скан
    try:
        btc = klines("BTC-USDT", "4h", 2); btc4h = (btc[-1][4] / btc[-1][1] - 1) * 100
    except Exception as e:   # нет BTC — новых входов в этом цикле не открываем (консервативно)
        print("btc4h", repr(e)); btc4h = float("inf")
    try:   # метка 17.12.2026 («да» Ильи): BTC за 4 часа скользящим окном (1h close к close 4 ч назад), %, только журнал
        b1 = klines("BTC-USDT", "1h", 6); btc_r4 = round((b1[-1][4] / b1[-5][4] - 1) * 100, 2)
    except Exception as e:
        print("btc_r4", repr(e)); btc_r4 = ""
    day_trades = [t for t in S["trades"] if iso(t["t0"])[:10] == today and t["state"] != "rejected" and not t.get("ol")]
    day_R = sum(t["R_real"] - t["fee_R"] for t in S["trades"] if t["state"] == "closed" and not t.get("ol") and iso(t.get("tclose", 0))[:10] == today)
    active = {t["sym"] for t in S["trades"] if t["state"] in ("pending", "open")}
    ns_day = [t for t in S["trades"] if t.get("ns_in") and iso(t["t0"])[:10] == today]   # тень night_skip
    ns_R = sum(t["R_real"] - t["fee_R"] for t in S["trades"] if t.get("ns_in") and t["state"] == "closed" and iso(t.get("tclose", 0))[:10] == today)
    for x in tick:
        sym = x["symbol"]
        if not sym.endswith("-USDT") or sym.startswith(EXCLUDE) or sym in active: continue
        chg, vol = float(x["priceChangePercent"]), float(x["quoteVolume"])
        if chg < MIN_PUMP or vol < MIN_VOL: continue
        if any(t["sym"] == sym and t["t0"] > t_now - 24 * 3600 for t in S["trades"]): continue
        coin = sym.split("-")[0]
        series = om_oi(coin); src = "OpenMarket/Binance"
        if not series:
            own = [v for _, v in S["oi"].get(sym, [])]
            if len(own) >= 40: series, src = own, "BingX (свой)"
        if not series:
            print("нет OI", sym); continue
        drop = 1 - series[-1] / max(series)
        if drop < OI_DROP or btc4h > BTC4H_MAX: continue
        ol = len(day_trades) >= MAX_NEW_PER_DAY or day_R <= DAY_LIMIT_R   # лимит дня: сделку всё равно ведём, но отдельно (вне лимита)
        last, high = float(x["lastPrice"]), float(x["highPrice"])
        grid = [{"p": last * k, "w": w, "f": False} for k, w in GRID]
        stop = grid[-1]["p"] * STOP_PAD
        avg = sum(e["p"] * e["w"] for e in grid)
        if (stop / avg - 1) * 100 < MIN_STOP_PCT: continue
        risk_usd = S["bal"] * RISK
        try: fr = float(get(BX + "/openApi/swap/v2/quote/premiumIndex", {"symbol": sym})["data"]["lastFundingRate"])   # прогноз BingX, только для справки
        except Exception as e: fr = None; print("x8 funding", e)
        bn_vol, bn_fr = bn_x8_inputs(sym)
        x8 = "" if bn_vol is None or bn_fr is None else ("1" if bn_fr >= 0 and bn_vol >= X8_MIN_VOL else "0")
        empty = empty_candle(sym)
        # теневая метка W_SKW (r12, «да» Ильи 21.12.2026): был ли плюс по этой монете за 7 суток до сигнала. Только метка, сделку не меняет
        skw = "1" if any(p["coin"] == coin and p["state"] == "closed" and t_now - p.get("tclose", 0) <= 7 * 86400
                         and p["R_real"] - p["fee_R"] + p["fund_R"] > 0 for p in S["trades"]) else "0"
        t = {"id": len(S["trades"]) + 1, "sym": sym, "coin": coin, "t0": t_now, "checked": t_now, "state": "pending",
             "grid": grid, "stop": stop, "plan_avg_dist": stop - avg, "filled": 0, "rem": 1.0, "hit": [], "exits": [],
             "R_paper": 0.0, "R_real": 0.0, "fee_R": 0.0, "fund_R": 0.0, "risk_usd": risk_usd, "oi_src": src,
             "pump": chg, "oi_drop": round(drop * 100, 1), "btc4h": round(btc4h, 2), "ol": ol, "fund0": fr, "vol0": vol, "bn_vol0": bn_vol, "bn_fund0": bn_fr, "x8": x8, "empty": empty, "btc_r4": btc_r4, "skw": skw}
        t["night"] = night_utc(t_now)
        t["ns_in"] = t_now >= SHADOW_NIGHT_START and not t["night"] and len(ns_day) < MAX_NEW_PER_DAY and ns_R > DAY_LIMIT_R
        S["trades"].append(t)
        if not ol: day_trades.append(t)
        if t["ns_in"]: ns_day.append(t)
        tps = [avg - r * (stop - avg) for r, _ in TGT_R]
        msgs.append(f"🔴 БУМАГА шорт {coin}{' (вне лимита)' if ol else ''} (BingX): памп +{chg:.0f}%, OI −{drop*100:.1f}% от макс 12ч ({src}), BTC 4ч {btc4h:+.1f}%\n"
                    f"Сетка: {', '.join(f'{e['p']:.6g}' for e in grid)} (30/30/40)\nСтоп {stop:.6g} ({(stop/avg-1)*100:.1f}%)\n"
                    f"Цели {', '.join(f'{p:.6g}' for p in tps)} (40/30/30), БУ после T1\nРиск 1R = {risk_usd:.2f}$. Метка X8: {'да' if x8 == '1' else 'нет' if x8 == '0' else '?'} (Binance: фандинг {bn_fr if bn_fr is not None else '?'}, оборот {bn_vol/1e6 if bn_vol else 0:.0f}M$; BingX оборот {vol/1e6:.0f}M$). Это не сигнал на реал." + ("\n⚠️ Вне лимита дня: сделка ведётся для статистики, в баланс не идёт." if ol else ""))
    # 4) сводка раз в день (после 18:00 UTC)
    if dt.datetime.now(dt.timezone.utc).hour >= 18 and S["summary_day"] != today:
        S["summary_day"] = today
        closed = [t for t in S["trades"] if t["state"] == "closed" and not t.get("ol")]
        n_ol = sum(1 for t in S["trades"] if t["state"] == "closed" and t.get("ol"))
        net = sum(t["R_real"] - t["fee_R"] + t["fund_R"] for t in closed)
        # 02.01.2027: вечерняя сводка «📊 Серия 2» заменена утренним сообщением daily_report.py («итог и решение»); текст только в лог
        print(f"📊 Серия 2: закрыто {len(closed)}, реально {net:+.2f}R, бумага {sum(t['R_paper'] for t in closed):+.2f}R, баланс {S['bal']:.2f}$. Открыто/ждут: {len(active)}" + (f". Вне лимита: закрыто {n_ol}, {S.get('ol_R', 0.0):+.2f}R" if n_ol else ""))
    S["last_check"] = t_now
    with open(STATE + ".tmp", "w") as f: json.dump(S, f, indent=1)
    os.replace(STATE + ".tmp", STATE)   # атомарно: убийство таймаутом не оставит обрезанный state.json
    for m in msgs: tg(m)
    print(f"ok {iso(t_now)} msgs={len(msgs)} btc4h={btc4h:.2f}")

if __name__ == "__main__":
    main()
