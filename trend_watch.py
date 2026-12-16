"""Trend (per symbol: BTC-USDT, GRAMTON-USDT = GRAM/ex-TON)-change watcher. Prints JSON list of NEW events (each level fires once).
L1 'weakening': last closed 4h close > max high of previous 20 4h candles (Donchian B short exit).
L2 'up': S06 30d return (last closed 1d close vs 30 days earlier) > 0, OR 4h close > EMA200(4h) and > previous 40-candle high.
"""
import json, os, sys, requests, pandas as pd
SYM = sys.argv[1] if len(sys.argv) > 1 else "BTC-USDT"
ST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trend_watch_state.json")
def kl(iv, lim):
    r = requests.get("https://open-api.bingx.com/openApi/swap/v3/quote/klines", params=dict(symbol=SYM, interval=iv, limit=lim), timeout=20).json()["data"]
    d = pd.DataFrame(r).astype(float).sort_values("time"); d["t"] = pd.to_datetime(d.time, unit="ms"); return d.set_index("t").iloc[:-1]  # drop open candle
h = kl("4h", 400); d = kl("1d", 45)
h["hi20"] = h.high.rolling(20).max().shift(); h["hi40"] = h.high.rolling(40).max().shift(); h["e200"] = h.close.ewm(span=200, adjust=False).mean()
x = h.iloc[-1]; ret30 = d.close.iloc[-1] / d.close.iloc[-31] - 1
S = json.load(open(ST)) if os.path.exists(ST) else {}
if "L1" in S or "L2" in S: S = {"BTC-USDT": S}
s = S.setdefault(SYM, {})
ev = []
info = dict(sym=SYM, candle=str(h.index[-1]), close=x.close, hi20=float(f"{x.hi20:.5g}"), hi40=float(f"{x.hi40:.5g}"), ema200=float(f"{x.e200:.5g}"), ret30_pct=round(ret30 * 100, 2), ref30=d.close.iloc[-31])
if not s.get("L1") and x.close > x.hi20:
    s["L1"] = info["candle"]; ev.append(dict(level="L1_weakening", **info))
if not s.get("L2") and (ret30 > 0 or (x.close > x.e200 and x.close > x.hi40)):
    s["L2"] = info["candle"]; ev.append(dict(level="L2_up", why=("30d>0" if ret30 > 0 else "") + (" ema200+hi40" if (x.close > x.e200 and x.close > x.hi40) else ""), **info))
json.dump(S, open(ST, "w"))
print(json.dumps(ev if "--status" not in sys.argv else info, default=float))
