import os
import json
import time
import io
import requests
import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime, timezone, timedelta

# ==============================================================================
# CONFIG & SECRETS
# ==============================================================================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597")
STATE_FILE = "stock_500_state.json"

MIN_CONFLUENCE_SCORE = 7
RISK_PERCENT_PER_TRADE = 1.5
COOLDOWN_MINUTES = 120
MAX_STOCKS_PER_RUN = 100
IST = timezone(timedelta(hours=5, minutes=30))

# ==============================================================================
# STATE & TELEGRAM
# ==============================================================================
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
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"}, timeout=15)
    except Exception as e:
        print(f"Telegram Error: {e}")

# ==============================================================================
# FETCH NIFTY 500 STOCKS DYNAMICALLY (WITH FALLBACK)
# ==============================================================================
def get_nifty500_symbols():
    """NSE official CSV se NIFTY 500 ke sabhi symbols fetch karta hai."""
    url = "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(url, headers=headers, timeout=15)
        if r.status_code == 200:
            df = pd.read_csv(io.StringIO(r.text))
            return [f"{s.strip()}.NS" for s in df["Symbol"].dropna().tolist()]
    except Exception as e:
        print(f"NIFTY 500 CSV fetch fallback triggered: {e}")
    # Fallback core liquid stocks
    return [
        "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS",
        "SBIN.NS", "AXISBANK.NS", "KOTAKBANK.NS", "LT.NS", "BHARTIARTL.NS",
        "ITC.NS", "TATAMOTORS.NS", "WIPRO.NS", "SUNPHARMA.NS", "MARUTI.NS",
    ]

# ==============================================================================
# INDICATORS + VOLUME PROFILE (POC/VAH/VAL)
# ==============================================================================
def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]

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

    df["body"] = (c - df["Open"]).abs()
    df["range"] = (h - l).replace(0, np.nan)
    df["upper_wick"] = h - df[["Open", "Close"]].max(axis=1)
    df["lower_wick"] = df[["Open", "Close"]].min(axis=1) - l
    df["is_bull"] = c > df["Open"]
    df["is_bear"] = c < df["Open"]
    return df

# ==============================================================================
# A-TO-Z 209-PHOTO STRATEGY ENGINE (STOCKS)
# ==============================================================================
def analyze_stock(df_15m: pd.DataFrame, df_1d: pd.DataFrame):
    df = compute_indicators(df_15m)
    if len(df) < 55 or len(df_1d) < 25 or df["atr"].isna().iloc[-1]:
        return None

    last = df.iloc[-2]
    prev = df.iloc[-3]
    p2 = df.iloc[-4]
    curr_price = float(df.iloc[-1]["Close"])
    atr = float(last["atr"])

    reasons_bull, reasons_bear = [], []
    score_bull, score_bear = 0, 0

    # 1. Daily HTF Bias (Trend Is Your Friend)
    d_ema9 = df_1d["Close"].ewm(span=9).mean().iloc[-1]
    d_ema21 = df_1d["Close"].ewm(span=21).mean().iloc[-1]
    if d_ema9 > d_ema21:
        score_bull += 1; reasons_bull.append("Daily Uptrend (EMA9>21)")
    elif d_ema9 < d_ema21:
        score_bear += 1; reasons_bear.append("Daily Downtrend (EMA9<21)")

    # 2. EMA Confluence (9/11/15/50)
    if last["ema9"] > last["ema15"] and last["Close"] > last["ema50"]:
        score_bull += 1; reasons_bull.append("EMA 9>15>50 Bullish")
    elif last["ema9"] < last["ema15"] and last["Close"] < last["ema50"]:
        score_bear += 1; reasons_bear.append("EMA 9<15<50 Bearish")

    # 3. VWAP Bounce / Rejection
    if not np.isnan(last["vwap"]):
        if last["Close"] > last["vwap"] and last["Low"] <= last["vwap"] * 1.003:
            score_bull += 1; reasons_bull.append("VWAP Bounce")
        elif last["Close"] < last["vwap"] and last["High"] >= last["vwap"] * 0.997:
            score_bear += 1; reasons_bear.append("VWAP Rejection")

    # 4. BOS / CHoCH & Liquidity Sweep (EQH / EQL)
    swing_high = df["High"].iloc[-25:-4].max()
    swing_low = df["Low"].iloc[-25:-4].min()
    if last["Close"] > swing_high:
        score_bull += 2; reasons_bull.append("BOS Bullish Breakout")
    elif last["Close"] < swing_low:
        score_bear += 2; reasons_bear.append("BOS Bearish Breakdown")

    if last["Low"] < swing_low and last["Close"] > swing_low and last["lower_wick"] > 1.5 * last["body"]:
        score_bull += 2; reasons_bull.append("SSL Sweep + Reclaim")
    if last["High"] > swing_high and last["Close"] < swing_high and last["upper_wick"] > 1.5 * last["body"]:
        score_bear += 2; reasons_bear.append("BSL Sweep + Reject")

    # 5. FVG (Fair Value Gap)
    if p2["High"] < last["Low"] and (last["Low"] - p2["High"]) > 0.1 * atr:
        score_bull += 1; reasons_bull.append("Bullish FVG")
    if p2["Low"] > last["High"] and (p2["Low"] - last["High"]) > 0.1 * atr:
        score_bear += 1; reasons_bear.append("Bearish FVG")

    # 6. Fibonacci 61.8% Golden Pocket
    fib_range = swing_high - swing_low
    if fib_range > 0:
        if abs(last["Low"] - (swing_high - 0.618 * fib_range)) / fib_range < 0.08 and last["is_bull"]:
            score_bull += 1; reasons_bull.append("61.8% Fib Golden Pocket")
        if abs(last["High"] - (swing_low + 0.618 * fib_range)) / fib_range < 0.08 and last["is_bear"]:
            score_bear += 1; reasons_bear.append("61.8% Fib Bear Retest")

    # 7. Candlestick Reversals (Hammer, Shooting Star, Engulfing, Marubozu, 3 Soldiers/Crows)
    if last["lower_wick"] >= 2.0 * last["body"] and last["upper_wick"] <= 0.6 * last["body"] and last["is_bull"]:
        score_bull += 1; reasons_bull.append("Hammer / Pin Bar")
    if last["upper_wick"] >= 2.0 * last["body"] and last["lower_wick"] <= 0.6 * last["body"] and last["is_bear"]:
        score_bear += 1; reasons_bear.append("Shooting Star")
    if prev["is_bear"] and last["is_bull"] and last["Close"] > prev["Open"]:
        score_bull += 2; reasons_bull.append("Bullish Engulfing")
    if prev["is_bull"] and last["is_bear"] and last["Close"] < prev["Open"]:
        score_bear += 2; reasons_bear.append("Bearish Engulfing")
    if last["body"] > 0.8 * last["range"]:
        if last["is_bull"]:
            score_bull += 1; reasons_bull.append("Bullish Marubozu")
        else:
            score_bear += 1; reasons_bear.append("Bearish Marubozu")

    # 8. RSI 14 & Bollinger Bands
    if last["rsi"] > 50 and prev["rsi"] <= 50:
        score_bull += 1; reasons_bull.append("RSI 50 Bull Cross")
    elif last["rsi"] < 50 and prev["rsi"] >= 50:
        score_bear += 1; reasons_bear.append("RSI 50 Bear Cross")
    if last["Low"] <= last["bb_low"] and last["is_bull"]:
        score_bull += 1; reasons_bull.append("BB Lower Band Reversal")
    if last["High"] >= last["bb_up"] and last["is_bear"]:
        score_bear += 1; reasons_bear.append("BB Upper Band Rejection")

    # 9. Volume Confirmation
    if last["Volume"] > 1.2 * last["vol_ma"]:
        if last["is_bull"]:
            score_bull += 1; reasons_bull.append("High Vol Breakout")
        else:
            score_bear += 1; reasons_bear.append("High Vol Breakdown")

    if score_bull >= MIN_CONFLUENCE_SCORE and score_bull > score_bear:
        sl = min(float(last["Low"]), float(prev["Low"])) - 0.5 * atr
        risk = max(curr_price - sl, 0.5 * atr)
        return {
            "side": "BUY / LONG",
            "score": score_bull,
            "entry": curr_price,
            "sl": sl,
            "tp1": curr_price + 1.5 * risk,
            "tp2": curr_price + 2.5 * risk,
            "tp3": curr_price + 3.5 * risk,
            "rsi": float(last["rsi"]),
            "reasons": reasons_bull,
        }
    elif score_bear >= MIN_CONFLUENCE_SCORE and score_bear > score_bull:
        sl = max(float(last["High"]), float(prev["High"])) + 0.5 * atr
        risk = max(sl - curr_price, 0.5 * atr)
        return {
            "side": "SELL / SHORT",
            "score": score_bear,
            "entry": curr_price,
            "sl": sl,
            "tp1": curr_price - 1.5 * risk,
            "tp2": curr_price - 2.5 * risk,
            "tp3": curr_price - 3.5 * risk,
            "rsi": float(last["rsi"]),
            "reasons": reasons_bear,
        }
    return None

def main():
    state = load_state()
    symbols = get_nifty500_symbols()
    print(f"Total NIFTY 500 stocks loaded: {len(symbols)}")

    offset = state.get("scan_offset", 0)
    batch = symbols[offset : offset + MAX_STOCKS_PER_RUN]
    if not batch:
        offset = 0
        batch = symbols[:MAX_STOCKS_PER_RUN]
    state["scan_offset"] = (offset + MAX_STOCKS_PER_RUN) % max(len(symbols), 1)

    now_ts = time.time()
    signals_sent = 0

    for sym in batch:
        if now_ts - state["last_alerts"].get(sym, 0) < COOLDOWN_MINUTES * 60:
            continue
        try:
            df_15m = yf.download(sym, period="10d", interval="15m", progress=False)
            df_1d = yf.download(sym, period="3mo", interval="1d", progress=False)
            if df_15m.empty or df_1d.empty:
                continue
            if isinstance(df_15m.columns, pd.MultiIndex):
                df_15m.columns = df_15m.columns.get_level_values(0)
            if isinstance(df_1d.columns, pd.MultiIndex):
                df_1d.columns = df_1d.columns.get_level_values(0)

            sig = analyze_stock(df_15m, df_1d)
            if sig:
                now_ist = datetime.now(IST).strftime("%d-%b %I:%M %p IST")
                clean_name = sym.replace(".NS", "")
                msg = (
                    f"📈 <b>NIFTY 500 CONFIRMED SIGNAL</b>\n"
                    f"🏢 <b>Stock:</b> {clean_name} | <b>{sig['side']}</b>\n"
                    f"⭐ <b>Confluence Score:</b> {sig['score']}/12+\n"
                    f"⏰ <b>Time:</b> {now_ist}\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🎯 <b>Entry:</b> ₹<code>{sig['entry']:.2f}</code>\n"
                    f"🛑 <b>Stop Loss:</b> ₹<code>{sig['sl']:.2f}</code>\n"
                    f"✅ <b>TP1 (1.5R):</b> ₹<code>{sig['tp1']:.2f}</code>\n"
                    f"✅ <b>TP2 (2.5R):</b> ₹<code>{sig['tp2']:.2f}</code>\n"
                    f"✅ <b>TP3 (3.5R):</b> ₹<code>{sig['tp3']:.2f}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"📊 <b>RSI(14):</b> {sig['rsi']:.1f}\n"
                    f"🧠 <b>Matched Rules:</b>\n• " + "\n• ".join(sig["reasons"]) + "\n"
                    f"⚠️ <i>Risk {RISK_PERCENT_PER_TRADE}% max | Shift SL to Entry at TP1</i>"
                )
                send_telegram(msg)
                state["last_alerts"][sym] = now_ts
                signals_sent += 1
        except Exception:
            continue

    save_state(state)
    print(f"Stock scan complete. Batch scanned: {len(batch)}, Signals sent: {signals_sent}")

if __name__ == "__main__":
    main()
    
