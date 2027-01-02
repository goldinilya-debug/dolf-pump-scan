"""Бумажная тень WS «широкий стоп W без фильтра» рядом с контролем M3 (с 28.12.2026, «да» Ильи 28.12 09:18 IST).
ТОЛЬКО СТАТИСТИКА: ордеров нет, TG нет. Свои файлы ws_state.json / ws_journal.csv; state.json / journal.csv сканера не меняет.
Демо-исполнитель M8 читает только state.json → сюда не смотрит.

Сигналы: все сделки state.json сканера (кроме rejected), P = первая заявка / 1.01. Без oi_drop/фандинг-фильтров, без дневного лимита.
Книги (одна модель издержек, = prot.walk / wide.walk раунда Капиталиста 2026-12-28-pump-wide-stop, сверено 1e-9):
  WS : лимитки +1/+3/+5% от P (30/30/40), стоп P×1.25, одна цель avg−0.5R от факт. средней, без БУ, удержание 72ч.
  M3 : та же сетка, стоп E3×1.03 (=P×1.0815), цель avg−0.75R, удержание 168ч (контроль = живая M3).
  M3W: как M3, веса сетки 45/35/20 вместо 30/30/40 (с 02.01.2027, идея Kimi; 1R = стоп − плановая средняя своей сетки).
  Сетка ждёт 24ч до первой заливки, после неё доливается до выхода. Касание уровня = high ≥ уровень×1.0005 (цель: low ≤ цель×0.9995).
  В 5m-баре: заливки → стоп (по max(стоп, open)) → цель → время. Разрыв 5m >15 мин после заливки → выход по close.
  Издержки: лимитка 0.02% на заливку, выход 0.10% (тейкер+проскальзывание), фандинг BingX после первой заливки (шорт получает при ставке>0).
  1R = стоп − плановая средняя (фиксирован); $ при риске 10 $ = R×10.
"""
import os, json, time, csv, datetime as dt, urllib.request, urllib.parse

BX = "https://open-api.bingx.com"
STATE, JOURNAL = "ws_state.json", "ws_journal.csv"
GRID = [(1.01, .3), (1.03, .3), (1.05, .4)]
MAKER, TT, EXIT, TTL = 0.0002, 0.0005, 0.0010, 24 * 3600
BOOKS = {"WS": dict(k=1.25, q=0.5, hold=72 * 3600), "M3": dict(k=1.05 * 1.03, q=0.75, hold=168 * 3600),
         # M3W: как M3, но веса сетки 45/35/20 (предложение независимого специалиста Kimi, 02.01.2027; тень, не торговля)
         "M3W": dict(k=1.05 * 1.03, q=0.75, hold=168 * 3600, grid=[(1.01, .45), (1.03, .35), (1.05, .20)])}
SIG_START = 1794614400  # 2026-11-14 00:00 UTC
MAX_PER_RUN = int(os.getenv("WS_MAX", "15"))

def get(path, p, tries=5):
    url = BX + path + "?" + urllib.parse.urlencode(p)
    for i in range(tries):
        try:
            d = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ws"}), timeout=20).read())
            if d.get("code", 0) == 0 and "data" in d: return d["data"]
        except Exception as e: d = {"msg": repr(e)}
        time.sleep(2 + 3 * i)
    raise RuntimeError(f"BingX {path}: {d.get('msg')}")

def klines5(sym, t_from, t_to, now):
    res, s = {}, t_from
    while s < t_to:
        e = min(s + 900 * 300, t_to)
        for k in get("/openApi/swap/v3/quote/klines", dict(symbol=sym, interval="5m", startTime=s * 1000, endTime=e * 1000 - 1, limit=1000)):
            t = int(k["time"]) // 1000
            if t_from <= t < t_to and t + 300 <= now: res[t] = (t, float(k["open"]), float(k["high"]), float(k["low"]), float(k["close"]))
        s = e; time.sleep(0.15)
    return [res[t] for t in sorted(res)]

def funding(sym, t_from, t_to):
    d = get("/openApi/swap/v2/quote/fundingRate", dict(symbol=sym, startTime=t_from * 1000, endTime=t_to * 1000, limit=1000))
    return sorted({int(x["fundingTime"]) // 1000: float(x["fundingRate"]) for x in d}.items())

def walk(bars, P, cfg, fund, t_sig):
    g = [[P * k, w, False] for k, w in cfg.get("grid", GRID)]
    avg_plan = sum(x[0] * x[1] for x in g); stop = P * cfg["k"]; dist = stop - avg_plan; q = cfg["q"]
    R = fee = fR = 0.0; t_fill = None; filled = 0.0; avg = None; fp = 0
    while fp < len(fund) and fund[fp][0] <= t_sig: fp += 1
    base = dict(P=P, stop=stop, avg_plan=avg_plan)
    prev = None
    for (bt, o, h, l, c) in bars:
        if prev is not None and t_fill is not None and bt - prev[0] > 900:
            px = prev[4]; R += filled * (avg - px) / dist; fee += filled * EXIT * px / dist
            return dict(base, status="closed", how="gap", avg=avg, filled=filled, t_fill=t_fill, t_close=prev[0], R=R - fee + fR)
        if t_fill is None and bt >= t_sig + TTL: return dict(base, status="expired", how="expired", R=0.0, filled=0.0)
        while fp < len(fund) and fund[fp][0] <= bt:
            if t_fill is not None and fund[fp][0] > t_fill: fR += fund[fp][1] * filled * avg / dist
            fp += 1
        new = False
        for x in g:
            if not x[2] and h >= x[0] * (1 + TT):
                x[2] = True; fee += x[1] * MAKER * x[0] / dist; new = True
                if t_fill is None: t_fill = bt
        if new:
            fl = [x for x in g if x[2]]; filled = sum(x[1] for x in fl); avg = sum(x[0] * x[1] for x in fl) / filled
        prev = (bt, o, h, l, c)
        if t_fill is None: continue
        if h >= stop:
            px = max(stop, o); R += filled * (avg - px) / dist; fee += filled * EXIT * px / dist
            return dict(base, status="closed", how="stop", avg=avg, filled=filled, t_fill=t_fill, t_close=bt, R=R - fee + fR)
        tp = avg - q * (stop - avg)
        if l <= tp * (1 - TT):
            R += filled * (avg - tp) / dist; fee += filled * EXIT * tp / dist
            return dict(base, status="closed", how="tp", avg=avg, filled=filled, t_fill=t_fill, t_close=bt, R=R - fee + fR)
        if bt + 300 > t_fill + cfg["hold"]:
            px = c; R += filled * (avg - px) / dist; fee += filled * EXIT * px / dist
            return dict(base, status="closed", how="time", avg=avg, filled=filled, t_fill=t_fill, t_close=bt, R=R - fee + fR)
    if t_fill is None: return dict(base, status="pending", how="pending", R=0.0, filled=0.0)
    px = bars[-1][4]
    return dict(base, status="open", how="open", avg=avg, filled=filled, t_fill=t_fill, R=R + filled * (avg - px) / dist - fee - filled * EXIT * px / dist + fR)

iso = lambda t: dt.datetime.fromtimestamp(int(t), dt.timezone.utc).strftime("%Y-%m-%d %H:%M") if t else ""

def main():
    now = int(time.time())
    S = json.load(open("state.json"))
    W = json.load(open(STATE)) if os.path.exists(STATE) else {}
    done = 0
    for t in S.get("trades", []):
        if t.get("state") == "rejected" or not t.get("grid") or int(t.get("t0", 0)) < SIG_START: continue
        k = str(t["id"]); rec = W.get(k)
        if rec and all(rec["books"].get(b, {}).get("status") in ("closed", "expired") for b in BOOKS): continue
        if done >= MAX_PER_RUN: break
        t0 = int(t["t0"]); P = float(t["grid"][0]["p"]) / 1.01; first = (t0 + 299) // 300 * 300
        try:
            bars = klines5(t["sym"], first, min(now, t0 + 192 * 3600), now)
            fund = funding(t["sym"], t0 - 86400, min(now, t0 + 192 * 3600))
        except Exception as e:
            print("ws", t["coin"], repr(e)); continue
        if not bars: continue
        W[k] = dict(id=t["id"], coin=t["coin"], sym=t["sym"], t0=t0, P=P, books={b: walk(bars, P, c, fund, t0) for b, c in BOOKS.items()}, upd=now)
        done += 1
    json.dump(W, open(STATE, "w"), indent=0, default=float)
    with open(JOURNAL, "w", newline="") as f:
        w = csv.writer(f); w.writerow(["id", "coin", "t_signal", "P", "book", "status", "how", "stop", "avg", "filled", "t_fill", "t_close", "R_net", "usd_at_risk10"])
        for k in sorted(W, key=lambda x: int(x)):
            r = W[k]
            for b in BOOKS:
                x = r["books"].get(b)
                if x is None: continue
                w.writerow([r["id"], r["coin"], iso(r["t0"]), f"{r['P']:.8g}", b, x["status"], x["how"], f"{x['stop']:.8g}", f"{x.get('avg') or 0:.8g}",
                            x["filled"], iso(x.get("t_fill")), iso(x.get("t_close")), f"{x['R']:+.4f}", f"{10*x['R']:+.2f}"])
    line = []
    for b in BOOKS:
        cl = [W[k]["books"][b]["R"] for k in W if W[k]["books"].get(b, {}).get("status") == "closed"]
        op = [W[k]["books"][b]["R"] for k in W if W[k]["books"].get(b, {}).get("status") == "open"]
        line.append(f"{b}: закрыто {len(cl)}, сумма {sum(cl):+.2f}R ({10*sum(cl):+.0f} $ при 10 $), win {sum(r>0 for r in cl)/max(1,len(cl)):.2f}, открыто {len(op)} ({sum(op):+.2f}R)")
    print("WS-тень", iso(now), "обновлено", done, "|", " | ".join(line))

if __name__ == "__main__":
    main()
