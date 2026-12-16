"""Run trend_watch.py BTC-USDT; send each new event to TG (ru). L2 -> writes trend_done flag (workflow stops)."""
import json, os, subprocess, urllib.request, urllib.parse, datetime as dt
ev = json.loads(subprocess.check_output(["python", "trend_watch.py", "BTC-USDT"]).decode().strip().splitlines()[-1])
def il(c):  # candle open UTC -> close time Israel
    t = dt.datetime.fromisoformat(c) + dt.timedelta(hours=6)
    return t.strftime("%d.%m %H:%M")
for e in ev:
    if e["level"] == "L1_weakening":
        txt = (f"BTC: первый признак — падение выдыхается.\nЗакрытие 4h {e['close']} выше макс. 20 свечей {e['hi20']} (свеча закрылась {il(e['candle'])} IST).\n"
               f"Подтверждение смены — когда 30-дневная доходность станет плюсовой (сейчас {e['ret30_pct']}%) или цена закрепится выше EMA200 ({e['ema200']}).\nСигнал по правилам бота, не рекомендация.")
    else:
        txt = (f"BTC: тренд сменился вверх ({e.get('why','').strip()}).\nЗакрытие 4h {e['close']}, ret30 {e['ret30_pct']}%, EMA200 {e['ema200']}, hi40 {e['hi40']} (свеча закрылась {il(e['candle'])} IST).\nСигнал по правилам бота, не рекомендация.")
        open("trend_done", "w").write(e["candle"])
    tok, chat = os.getenv("TG_TOKEN"), os.getenv("TG_CHAT")
    if tok and chat:
        urllib.request.urlopen("https://api.telegram.org/bot" + tok + "/sendMessage", data=urllib.parse.urlencode({"chat_id": chat, "text": txt}).encode(), timeout=20)
print(json.dumps(ev, default=float))
