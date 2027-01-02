"""Ежедневное сообщение «итог и решение» (с 02.01.2027, «да» Ильи). Раз в сутки после 07:00 UTC (09:00 IST).
Только читает state.json и ws_journal.csv; пишет лишь своё поле day в report_state.json. На сделки, R и журналы не влияет.
REPORT_DRY=1 — напечатать текст, не слать в TG и не помечать день. REPORT_FORCE=1 — собрать сейчас, даже если уже было.
"""
import os, json, csv, time, datetime as dt, urllib.request, urllib.parse

RSTATE = "report_state.json"
HOUR_UTC = 7
RISK_USD = 10.0
OL_DECIDE = (60, 70)          # решение об увеличении лимита дня при 60–70 закрытых «вне лимита»
WS_START, WS_N = "2026-12-28", 40     # WS против M3: сигналы с 28.12.2026, точка решения — 40 закрытых WS
M3W_START, M3W_N = "2027-01-02", 40   # M3W против M3: сигналы с 02.01.2027, точка решения — 40 закрытых M3W
DRY = os.getenv("REPORT_DRY") == "1"
FORCE = os.getenv("REPORT_FORCE") == "1"

def tg(text):
    tok, chat = os.getenv("TG_TOKEN"), os.getenv("TG_CHAT")
    if DRY or not tok or not chat: print("TG:", text); return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try: urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=20)
    except Exception as e: print("tg error", e)

def net(t): return t["R_real"] - t["fee_R"] + t["fund_R"]
def usd(r): return f"{r * RISK_USD:+.0f} $"
def lean(rs):
    if not rs: return "пока нет данных"
    m = sum(rs) / len(rs)
    return f"клонится в плюс ({m:+.2f}R на сделку)" if m > 0 else f"клонится в минус ({m:+.2f}R на сделку)"

def build():
    S = json.load(open("state.json"))
    closed = [t for t in S["trades"] if t["state"] == "closed"]
    v1 = [net(t) for t in sorted(closed, key=lambda t: t.get("tclose", 0)) if not t.get("ol")]
    ol = [net(t) for t in closed if t.get("ol")]
    opened = sum(t["state"] in ("pending", "open") for t in S["trades"])

    rows = list(csv.DictReader(open("ws_journal.csv"))) if os.path.exists("ws_journal.csv") else []
    def book(b, start):
        x = [r for r in rows if r["book"] == b and r["t_signal"][:10] >= start]
        return [float(r["R_net"]) for r in x if r["status"] == "closed"], sum(r["status"] in ("open", "pending") for r in x)
    ws, ws_open = book("WS", WS_START); m3, _ = book("M3", WS_START)
    m3w, m3w_open = book("M3W", M3W_START); m3b, _ = book("M3", M3W_START)

    def vs(a, b, na, nb):
        if not a or not b: return "сравнивать пока рано"
        ma, mb = sum(a) / len(a), sum(b) / len(b)
        return f"впереди {na if ma > mb else nb} ({na} {ma:+.2f}R на сделку, {nb} {mb:+.2f}R)"

    left_ol = max(0, OL_DECIDE[0] - len(ol)); left_ws = max(0, WS_N - len(ws)); left_m3w = max(0, M3W_N - len(m3w))
    # вывод одной строкой: что ближе всего к решению и куда клонится
    soon = min([(left_ol, f"«вне лимита» — через {left_ol} сделок решение о лимите, {lean(ol).split(' (')[0]}"),
                (left_ws, f"WS против M3 — через {left_ws} сделок, {vs(ws, m3, 'WS', 'M3').split(' (')[0]}"),
                (left_m3w, f"M3W против M3 — через {left_m3w} сделок, {vs(m3w, m3b, 'M3W', 'M3').split(' (')[0]}")])[1]
    ready = [n for n, l in (("«вне лимита»", left_ol), ("WS/M3", left_ws), ("M3W/M3", left_m3w)) if l == 0]
    head = ("✅ Пора решать: " + ", ".join(ready)) if ready else ("Решать пока рано. Ближе всего: " + soon)

    day = dt.datetime.now(dt.timezone.utc).strftime("%d.%m.%Y")
    L = [f"📋 Итог и решение, {day} (бумага, ордеров нет)", head, ""]
    L.append(f"1) Серия 2, в лимите: закрыто {len(v1)}, {sum(v1):+.2f}R ({usd(sum(v1))} при риске 10 $), "
             f"баланс {S['bal']:.2f} $ от 300 $. Последние 20: {sum(v1[-20:]):+.2f}R. Точки решения не задано, это база. Открыто/ждут: {opened}.")
    L.append(f"2) Вне лимита: закрыто {len(ol)}, {sum(ol):+.2f}R ({usd(sum(ol))}). "
             + (f"До решения об увеличении лимита {left_ol}–{max(0, OL_DECIDE[1] - len(ol))} сделок" if left_ol else "Точка решения достигнута (60–70)")
             + f", {lean(ol)}.")
    L.append(f"3) WS против M3 (сигналы с 28.12): WS закрыто {len(ws)}, {sum(ws):+.2f}R ({usd(sum(ws))}), ещё открыто {ws_open}; "
             f"M3 закрыто {len(m3)}, {sum(m3):+.2f}R ({usd(sum(m3))}). "
             + (f"До решения {left_ws} закрытых WS" if left_ws else "Точка решения достигнута (40 WS)") + f", {vs(ws, m3, 'WS', 'M3')}.")
    L.append(f"4) M3W против M3 (сигналы с 02.01): M3W закрыто {len(m3w)}, {sum(m3w):+.2f}R ({usd(sum(m3w))}), ещё открыто {m3w_open}; "
             f"M3 на тех же сигналах {len(m3b)}, {sum(m3b):+.2f}R. "
             + (f"До решения {left_m3w} закрытых M3W" if left_m3w else "Точка решения достигнута (40 M3W)") + f", {vs(m3w, m3b, 'M3W', 'M3')}.")
    L.append("\nДо точки решения выводы не делаем: мало сделок, результат может развернуться.")
    return "\n".join(L)

def main():
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    R = json.load(open(RSTATE)) if os.path.exists(RSTATE) else {"day": ""}
    if not FORCE and (dt.datetime.now(dt.timezone.utc).hour < HOUR_UTC or R.get("day") == today):
        print("report: не время или уже отправлено", R.get("day")); return
    tg(build())
    if not DRY:
        R["day"] = today
        with open(RSTATE + ".tmp", "w") as f: json.dump(R, f)
        os.replace(RSTATE + ".tmp", RSTATE)

if __name__ == "__main__":
    main()
