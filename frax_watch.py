#!/usr/bin/env python3
"""FRAX-USDT (BingX perp) reversal watch, 16-19.12.2026. 5 signs; TG alert once when >=3. Env TG_TOKEN, TG_CHAT."""
import json, urllib.request, urllib.parse, time, os, sys
EXPIRE_MS=1797669900000  # 2026-12-19 12:45 IST
B="https://open-api.bingx.com/openApi/swap"
S="FRAX-USDT"; ST=os.path.join(os.path.dirname(os.path.abspath(__file__)),"frax_state.json")
def g(p):
    with urllib.request.urlopen(B+p,timeout=20) as r: return json.load(r)["data"]
def kl(iv,n):
    d=g(f"/v3/quote/klines?symbol={S}&interval={iv}&limit={n}")
    d=sorted(d,key=lambda x:x["time"])
    return [dict(t=x["time"],o=float(x["open"]),h=float(x["high"]),l=float(x["low"]),c=float(x["close"]),v=float(x["volume"])) for x in d]
now=time.time()*1000
if now>EXPIRE_MS: sys.exit(0)
_st0=json.load(open(ST)) if os.path.exists(ST) else {}
if _st0.get("alerted"): sys.exit(0)
k15=kl("15m",40); k1=kl("1h",30)
c15=[x for x in k15 if x["t"]+15*60e3<=now]; c1=[x for x in k1 if x["t"]+3600e3<=now]
fund=float(g(f"/v2/quote/premiumIndex?symbol={S}")["lastFundingRate"])
oi=float(g(f"/v2/quote/openInterest?symbol={S}")["openInterest"])
price=k15[-1]["c"]
st=json.load(open(ST)) if os.path.exists(ST) else {"oi":[], "max_high":0, "max_t":0}
st["oi"]=[x for x in st["oi"] if now-x[0]<6*3600e3]+[[now,oi,price]]
hi=max(x["h"] for x in k1[-24:]); 
if hi>st["max_high"]: st["max_high"]=hi; st["max_t"]=[x["t"] for x in k1 if x["h"]==hi][0]
mh=st["max_high"]
signs={}
# 1 funding near zero or positive (per 4h interval)
signs["1_funding"]=fund>=-0.0003
# 2 OI down >=10% from 6h max while price within 5% of 1h ago
oimax=max(x[1] for x in st["oi"]); p1h=[x[2] for x in st["oi"] if now-x[0]>=50*60e3]
signs["2_oi_down_price_flat"]=oi<=0.9*oimax and (abs(price/p1h[-1]-1)<=0.05 if p1h else False)
# 3 lower high: max set >=1h ago, last 4 closed 15m high < 97% of max
signs["3_lower_high"]=(now-st["max_t"]>=3600e3) and max(x["h"] for x in c15[-4:])<0.97*mh
# 4 volume: last 8 closed 15m, down-candle volume > up-candle volume
up=sum(x["v"] for x in c15[-8:] if x["c"]>=x["o"]); dn=sum(x["v"] for x in c15[-8:] if x["c"]<x["o"])
signs["4_volume_fade"]=dn>up
# 5 last closed 1h closes below min low of previous 3 closed 1h
ref=min(x["l"] for x in c1[-4:-1])
signs["5_break_1h_low"]=c1[-1]["c"]<ref
json.dump(st,open(ST,"w"))
print(json.dumps(dict(price=price,funding=fund,oi=oi,oi_max_6h=oimax,spike_high=mh,ref_1h_low=ref,up_vol=round(up),down_vol=round(dn),signs=signs,count=sum(signs.values())),ensure_ascii=False))

cnt=sum(signs.values())
if cnt>=3 and not st.get("alerted"):
    names={"1_funding":"фандинг ≥ около 0","2_oi_down_price_flat":"OI падает, цена стоит","3_lower_high":"нижний максимум 15m","4_volume_fade":"объём падения > роста","5_break_1h_low":"закрытие часа ниже 3 лоу"}
    txt=(f"FRAX: совпало {cnt} из 5\n"+", ".join(names[k] for k,v in signs.items() if v)+
         f"\nЦена {price}, фандинг {fund*100:.3f}%/4ч, хай спайка {mh}\nСтоп за хай спайка, вход после признака, не лимиткой.")
    tok,chat=os.getenv("TG_TOKEN"),os.getenv("TG_CHAT")
    if tok and chat:
        urllib.request.urlopen("https://api.telegram.org/bot"+tok+"/sendMessage",data=urllib.parse.urlencode({"chat_id":chat,"text":txt}).encode(),timeout=20)
        st["alerted"]=now; json.dump(st,open(ST,"w"))
