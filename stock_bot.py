import os
import json
import time
import io
import requests
import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime, timezone, timedelta

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597 ")
STATE_FILE = "stock_500_state.json"

MIN_CONFLUENCE_SCORE = 8
RISK_PERCENT_PER_TRADE = 1.5
COOLDOWN_MINUTES = 120
MAX_STOCKS_PER_RUN = 100
IST = timezone(timedelta(hours=5, minutes=30))

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {"last_alerts": {}, "scan_offset": 0}

def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

def send_telegram(message: str):
    if "YOUR_TELEGRAM" in TELEGRAM_BOT_TOKEN:
        print(message)
        return
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                      json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"}, timeout=15)
    except Exception as e:
        print(f"Telegram Error: {e}")

def get_nifty500_symbols():
    try:
        r = requests.get("https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        if r.status_code == 200:
            df = pd.read_csv(io.StringIO(r.text))
            return [f"{s.strip()}.NS" for s in df["Symbol"].dropna().tolist()]
    except Exception:
        pass
    return ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS", "SBIN.NS", "AXISBANK.NS", "TATAMOTORS.NS"]

def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c, h, l, o, v = df["Close"], df["High"], df["Low"], df["Open"], df["Volume"]
    for span in [9, 11, 15, 21, 50]:
        df[f"ema{span}"] = c.ewm(span=span, adjust=False).mean()
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    df["rsi"] = 100 - (100 / (1 + (gain / loss.replace(0, np.nan))))
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()
    df["bb_mid"] = c.rolling(20).mean()
    bb_std = c.rolling(20).std()
    df["bb_up"] = df["bb_mid"] + 2 * bb_std
    df["bb_low"] = df["bb_mid"] - 2 * bb_std
    tp = (h + l + c) / 3
    df["vwap"] = (tp * v).rolling(25).sum() / v.rolling(25).sum().replace(0, np.nan)
    df["vol_ma"] = v.rolling(20).mean()
    df["body"] = (c - o).abs()
    df["range"] = (h - l).replace(0, np.nan)
    df["upper_wick"] = h - df[["Open", "Close"]].max(axis=1)
    df["lower_wick"] = df[["Open", "Close"]].min(axis=1) - l
    df["is_bull"] = c > o
    df["is_bear"] = c < o
    return df

def analyze_stock(df_15m: pd.DataFrame, df_1d: pd.DataFrame):
    df = compute_indicators(df_15m)
    if len(df) < 55 or len(df_1d) < 25 or df["atr"].isna().iloc[-1]:
        return None
    last, prev, p2 = df.iloc[-2], df.iloc[-3], df.iloc[-4]
    curr_price, atr = float(df.iloc[-1]["Close"]), float(last["atr"])
    rb, rr, sb, sr = [], [], 0, 0

    d_ema9 = df_1d["Close"].ewm(span=9).mean().iloc[-1]
    d_ema21 = df_1d["Close"].ewm(span=21).mean().iloc[-1]
    if d_ema9 > d_ema21: sb += 1; rb.append("Daily Uptrend")
    elif d_ema9 < d_ema21: sr += 1; rr.append("Daily Downtrend")

    if last["ema9"] > last["ema15"] and last["Close"] > last["ema50"]: sb += 1; rb.append("EMA 9>15>50")
    elif last["ema9"] < last["ema15"] and last["Close"] < last["ema50"]: sr += 1; rr.append("EMA 9<15<50")

    if not np.isnan(last["vwap"]):
        if last["Close"] > last["vwap"] and last["Low"] <= last["vwap"] * 1.003: sb += 1; rb.append("VWAP Bounce")
        elif last["Close"] < last["vwap"] and last["High"] >= last["vwap"] * 0.997: sr += 1; rr.append("VWAP Reject")

    sh, sl_zone = df["High"].iloc[-25:-4].max(), df["Low"].iloc[-25:-4].min()
    if last["Close"] > sh: sb += 2; rb.append("BOS Bullish")
    elif last["Close"] < sl_zone: sr += 2; rr.append("BOS Bearish")
    if last["Low"] < sl_zone and last["Close"] > sl_zone and last["lower_wick"] > 1.4 * last["body"]: sb += 2; rb.append("SSL Sweep")
    if last["High"] > sh and last["Close"] < sh and last["upper_wick"] > 1.4 * last["body"]: sr += 2; rr.append("BSL Sweep")
    if p2["High"] < last["Low"] and (last["Low"] - p2["High"]) > 0.1 * atr: sb += 1; rb.append("Bullish FVG")
    if p2["Low"] > last["High"] and (p2["Low"] - last["High"]) > 0.1 * atr: sr += 1; rr.append("Bearish FVG")

    # All Candlestick Patterns
    if last["lower_wick"] >= 2.0 * last["body"] and last["upper_wick"] <= 0.6 * last["body"]:
        if last["is_bull"]: sb += 1; rb.append("Hammer/Pin Bar")
        else: sr += 1; rr.append("Hanging Man")
    if last["upper_wick"] >= 2.0 * last["body"] and last["lower_wick"] <= 0.6 * last["body"]:
        if last["is_bear"]: sr += 1; rr.append("Shooting Star")
        else: sb += 1; rb.append("Inverted Hammer")
    if prev["is_bear"] and last["is_bull"] and last["Close"] > prev["Open"]: sb += 2; rb.append("Bullish Engulfing")
    if prev["is_bull"] and last["is_bear"] and last["Close"] < prev["Open"]: sr += 2; rr.append("Bearish Engulfing")
    if last["High"] < prev["High"] and last["Low"] > prev["Low"]:
        if prev["is_bear"] and last["is_bull"]: sb += 1; rb.append("Bullish Harami/Inside Bar")
        elif prev["is_bull"] and last["is_bear"]: sr += 1; rr.append("Bearish Harami/Inside Bar")
    if p2["is_bear"] and prev["body"] < 0.4 * prev["range"] and last["is_bull"] and last["Close"] > (p2["Open"] + p2["Close"]) / 2:
        sb += 2; rb.append("Morning Star")
    if p2["is_bull"] and prev["body"] < 0.4 * prev["range"] and last["is_bear"] and last["Close"] < (p2["Open"] + p2["Close"]) / 2:
        sr += 2; rr.append("Evening Star")
    if abs(last["Low"] - prev["Low"]) <= 0.15 * atr and prev["is_bear"] and last["is_bull"]: sb += 1; rb.append("Tweezer Bottom")
    if abs(last["High"] - prev["High"]) <= 0.15 * atr and prev["is_bull"] and last["is_bear"]: sr += 1; rr.append("Tweezer Top")
    if last["body"] > 0.8 * last["range"]:
        if last["is_bull"]: sb += 1; rb.append("Bullish Marubozu")
        else: sr += 1; rr.append("Bearish Marubozu")

    # Double Top/Bottom & Triangles
    l30, h30 = df["Low"].iloc[-30:-2], df["High"].iloc[-30:-2]
    if abs(l30.nsmallest(2).iloc[0] - l30.nsmallest(2).iloc[1]) / curr_price < 0.008 and last["Close"] > sh * 0.995:
        sb += 2; rb.append("Double Bottom (W)")
    if abs(h30.nlargest(2).iloc[0] - h30.nlargest(2).iloc[1]) / curr_price < 0.008 and last["Close"] < sl_zone * 1.005:
        sr += 2; rr.append("Double Top (M)")

    if last["rsi"] > 50 and prev["rsi"] <= 50: sb += 1; rb.append("RSI 50 Bull Cross")
    elif last["rsi"] < 50 and prev["rsi"] >= 50: sr += 1; rr.append("RSI 50 Bear Cross")
    if last["Low"] <= last["bb_low"] and last["is_bull"]: sb += 1; rb.append("BB Lower Reversal")
    if last["High"] >= last["bb_up"] and last["is_bear"]: sr += 1; rr.append("BB Upper Rejection")
    if last["Volume"] > 1.2 * last["vol_ma"]:
        if last["is_bull"]: sb += 1; rb.append("High Vol Breakout")
        else: sr += 1; rr.append("High Vol Breakdown")

    if sb >= MIN_CONFLUENCE_SCORE and sb > sr:
        sl = min(float(last["Low"]), float(prev["Low"])) - 0.5 * atr
        risk = max(curr_price - sl, 0.5 * atr)
        return {"side": "BUY / LONG", "score": sb, "entry": curr_price, "sl": sl,
                "tp1": curr_price + 1.5 * risk, "tp2": curr_price + 2.5 * risk, "tp3": curr_price + 3.5 * risk,
                "rsi": float(last["rsi"]), "reasons": rb}
    elif sr >= MIN_CONFLUENCE_SCORE and sr > sb:
        sl = max(float(last["High"]), float(prev["High"])) + 0.5 * atr
        risk = max(sl - curr_price, 0.5 * atr)
        return {"side": "SELL / SHORT", "score": sr, "entry": curr_price, "sl": sl,
                "tp1": curr_price - 1.5 * risk, "tp2": curr_price - 2.5 * risk, "tp3": curr_price - 3.5 * risk,
                "rsi": float(last["rsi"]), "reasons": rr}
    return None

def main():
    state = load_state()
    symbols = get_nifty500_symbols()
    offset = state.get("scan_offset", 0)
    batch = symbols[offset : offset + MAX_STOCKS_PER_RUN] or symbols[:MAX_STOCKS_PER_RUN]
    state["scan_offset"] = (offset + MAX_STOCKS_PER_RUN) % max(len(symbols), 1)
    now_ts, sent = time.time(), 0

    for sym in batch:
        if now_ts - state["last_alerts"].get(sym, 0) < COOLDOWN_MINUTES * 60:
            continue
        try:
            d15 = yf.download(sym, period="10d", interval="15m", progress=False)
            d1d = yf.download(sym, period="3mo", interval="1d", progress=False)
            if d15.empty or d1d.empty: continue
            if isinstance(d15.columns, pd.MultiIndex): d15.columns = d15.columns.get_level_values(0)
            if isinstance(d1d.columns, pd.MultiIndex): d1d.columns = d1d.columns.get_level_values(0)
            sig = analyze_stock(d15, d1d)
            if sig:
                now_ist = datetime.now(IST).strftime("%d-%b %I:%M %p IST")
                msg = (
                    f"📈 <b>NIFTY 500 A-TO-Z SIGNAL</b>\n"
                    f"🏢 <b>Stock:</b> {sym.replace('.NS','')} | <b>{sig['side']}</b>\n"
                    f"⭐ <b>Score:</b> {sig['score']} (209-Photo Engine)\n"
                    f"⏰ <b>Time:</b> {now_ist}\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🎯 <b>Entry:</b> ₹<code>{sig['entry']:.2f}</code>\n"
                    f"🛑 <b>SL:</b> ₹<code>{sig['sl']:.2f}</code>\n"
                    f"✅ <b>TP1 (1.5R):</b> ₹<code>{sig['tp1']:.2f}</code>\n"
                    f"✅ <b>TP2 (2.5R):</b> ₹<code>{sig['tp2']:.2f}</code>\n"
                    f"✅ <b>TP3 (3.5R):</b> ₹<code>{sig['tp3']:.2f}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"📊 <b>RSI(14):</b> {sig['rsi']:.1f}\n"
                    f"🧠 <b>Matched Rules:</b>\n• " + "\n• ".join(sig["reasons"]) + "\n"
                    f"⚠️ <i>Risk {RISK_PERCENT_PER_TRADE}% | Shift SL to Entry at TP1</i>"
                )
                send_telegram(msg)
                state["last_alerts"][sym] = now_ts
                sent += 1
        except Exception:
            continue

    save_state(state)
    print(f"Stock done. Scanned: {len(batch)}, Sent: {sent}")

if __name__ == "__main__":
    main()
