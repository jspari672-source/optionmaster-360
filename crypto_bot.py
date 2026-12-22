import os
import json
import time
import requests
import pandas as pd
import numpy as np
import ccxt
from datetime import datetime, timezone, timedelta

# ==============================================================================
# CONFIG & SECRETS
# ==============================================================================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597")
STATE_FILE = "crypto_master_state.json"

MIN_CONFLUENCE_SCORE = 8        # Strong confirmed signal filter
RISK_PERCENT_PER_TRADE = 1.5    # 1-2% Risk rule
COOLDOWN_MINUTES = 60
MAX_COINS_PER_RUN = 120
IST = timezone(timedelta(hours=5, minutes=30))

# Priority Coins (Hamesha sabse pehle scan honge)
PRIORITY_COINS = [
    "UNI/USDT", "NEO/USDT", "SAND/USDT", "LTC/USDT", "TRUMP/USDT", "MINA/USDT",
    "BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT"
]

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
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=15)
    except Exception as e:
        print(f"Telegram Exception: {e}")

def get_coindcx_usdt_pairs():
    try:
        url = "https://api.coindcx.com/exchange/v1/markets_details"
        res = requests.get(url, timeout=15).json()
        pairs = set()
        for m in res:
            if m.get("base_currency_short_name") == "USDT" and m.get("status") == "active":
                target = m.get("target_currency_short_name")
                if target:
                    pairs.add(f"{target}/USDT")
        rest = sorted([p for p in pairs if p not in PRIORITY_COINS])
        return PRIORITY_COINS + rest
    except Exception:
        return PRIORITY_COINS

# ==============================================================================
# INDICATORS & VOLUME PROFILE
# ==============================================================================
def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c, h, l, o, v = df["close"], df["high"], df["low"], df["open"], df["volume"]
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
    df["vwap"] = (tp * v).rolling(48).sum() / v.rolling(48).sum().replace(0, np.nan)
    df["vol_ma"] = v.rolling(20).mean()
    df["body"] = (c - o).abs()
    df["range"] = (h - l).replace(0, np.nan)
    df["upper_wick"] = h - df[["open", "close"]].max(axis=1)
    df["lower_wick"] = df[["open", "close"]].min(axis=1) - l
    df["is_bull"] = c > o
    df["is_bear"] = c < o
    return df

def calc_poc(df: pd.DataFrame, bins: int = 24):
    recent = df.tail(60)
    lo, hi = recent["low"].min(), recent["high"].max()
    if hi <= lo:
        return None
    edges = np.linspace(lo, hi, bins + 1)
    vol_bins = np.zeros(bins)
    for _, row in recent.iterrows():
        idx = int(min(bins - 1, max(0, ((row["close"] - lo) / (hi - lo)) * bins)))
        vol_bins[idx] += row["volume"]
    p = int(np.argmax(vol_bins))
    return (edges[p] + edges[p + 1]) / 2

# ==============================================================================
# FULL 209-PHOTO PATTERN & SMC/ICT ENGINE
# ==============================================================================
def analyze_setup(df_15m: pd.DataFrame, df_1h: pd.DataFrame, df_4h: pd.DataFrame):
    df = compute_indicators(df_15m)
    if len(df) < 60 or df["atr"].isna().iloc[-1]:
        return None

    last, prev, p2 = df.iloc[-2], df.iloc[-3], df.iloc[-4]
    curr_price = float(df.iloc[-1]["close"])
    atr = float(last["atr"])
    rb, rr = [], []
    sb, sr = 0, 0

    # --- 1. HTF BIAS & 4H CRT + TBS ---
    h1_ema9 = df_1h["close"].ewm(span=9).mean().iloc[-2]
    h1_ema21 = df_1h["close"].ewm(span=21).mean().iloc[-2]
    if h1_ema9 > h1_ema21:
        sb += 1; rb.append("1H Uptrend (EMA9>21)")
    elif h1_ema9 < h1_ema21:
        sr += 1; rr.append("1H Downtrend (EMA9<21)")

    crt_h, crt_l = df_4h["high"].iloc[-3], df_4h["low"].iloc[-3]
    if df_4h["low"].iloc[-2] < crt_l and df_4h["close"].iloc[-2] > crt_l:
        sb += 2; rb.append("4H CRT/TBS SSL Wick Sweep")
    if df_4h["high"].iloc[-2] > crt_h and df_4h["close"].iloc[-2] < crt_h:
        sr += 2; rr.append("4H CRT/TBS BSL Wick Sweep")

    # --- 2. EMA CROSSOVERS (9/11/15/21/50) ---
    if last["ema9"] > last["ema15"] and last["close"] > last["ema50"]:
        sb += 1; rb.append("EMA 9>15>50 Bullish")
    elif last["ema9"] < last["ema15"] and last["close"] < last["ema50"]:
        sr += 1; rr.append("EMA 9<15<50 Bearish")
    if prev["ema9"] <= prev["ema11"] and last["ema9"] > last["ema11"]:
        sb += 1; rb.append("9/11 EMA Bull Cross")
    if prev["ema9"] >= prev["ema11"] and last["ema9"] < last["ema11"]:
        sr += 1; rr.append("9/11 EMA Bear Cross")

    # --- 3. VWAP & POC ---
    poc = calc_poc(df)
    if not np.isnan(last["vwap"]):
        if last["close"] > last["vwap"] and last["low"] <= last["vwap"] * 1.004:
            sb += 1; rb.append("VWAP Bounce")
        elif last["close"] < last["vwap"] and last["high"] >= last["vwap"] * 0.996:
            sr += 1; rr.append("VWAP Reject")
    if poc and abs(last["close"] - poc) / poc < 0.008:
        rb.append(f"POC Zone ({poc:.4g})"); rr.append(f"POC Zone ({poc:.4g})")

    # --- 4. BOS/CHoCH, LIQUIDITY SWEEP, ORDER BLOCK & FVG/IFVG ---
    sh = df["high"].iloc[-25:-4].max()
    sl_zone = df["low"].iloc[-25:-4].min()
    if last["close"] > sh:
        sb += 2; rb.append("BOS/MSS Bullish")
    elif last["close"] < sl_zone:
        sr += 2; rr.append("BOS/MSS Bearish")

    if last["low"] < sl_zone and last["close"] > sl_zone and last["lower_wick"] > last["body"] * 1.4:
        sb += 2; rb.append("SSL Liquidity Sweep")
    if last["high"] > sh and last["close"] < sh and last["upper_wick"] > last["body"] * 1.4:
        sr += 2; rr.append("BSL Liquidity Sweep")

    if p2["high"] < last["low"] and (last["low"] - p2["high"]) > 0.1 * atr:
        sb += 1; rb.append("Bullish FVG")
    if p2["low"] > last["high"] and (p2["low"] - last["high"]) > 0.1 * atr:
        sr += 1; rr.append("Bearish FVG")

    # Bullish/Bearish Order Block retest
    ob_bull = df[(df["is_bear"]) & (df["close"].shift(-1) > df["high"])].tail(1)
    if not ob_bull.empty and ob_bull["low"].iloc[0] <= last["low"] <= ob_bull["high"].iloc[0] and last["is_bull"]:
        sb += 2; rb.append("Bullish OB Retest")
    ob_bear = df[(df["is_bull"]) & (df["close"].shift(-1) < df["low"])].tail(1)
    if not ob_bear.empty and ob_bear["low"].iloc[0] <= last["high"] <= ob_bear["high"].iloc[0] and last["is_bear"]:
        sr += 2; rr.append("Bearish OB Retest")

    # --- 5. FIBONACCI 61.8% GOLDEN POCKET ---
    rng = sh - sl_zone
    if rng > 0:
        if abs(last["low"] - (sh - 0.618 * rng)) / rng < 0.08 and last["is_bull"]:
            sb += 1; rb.append("61.8% Fib Golden Pocket")
        if abs(last["high"] - (sl_zone + 0.618 * rng)) / rng < 0.08 and last["is_bear"]:
            sr += 1; rr.append("61.8% Fib Bear Retest")

    # --- 6. ALL 20+ CANDLESTICK PATTERNS ---
    # Hammer / Pin Bar / Dragonfly Doji
    if last["lower_wick"] >= 2.0 * last["body"] and last["upper_wick"] <= 0.6 * last["body"]:
        if last["is_bull"]: sb += 1; rb.append("Hammer/Pin Bar/Dragonfly")
        else: sr += 1; rr.append("Hanging Man")
    # Shooting Star / Inverted Hammer / Gravestone Doji
    if last["upper_wick"] >= 2.0 * last["body"] and last["lower_wick"] <= 0.6 * last["body"]:
        if last["is_bear"]: sr += 1; rr.append("Shooting Star/Gravestone")
        else: sb += 1; rb.append("Inverted Hammer")
    # Engulfing (Full Open Close rule)
    if prev["is_bear"] and last["is_bull"] and last["close"] > prev["open"] and last["open"] <= prev["close"]:
        sb += 2; rb.append("Bullish Engulfing")
    if prev["is_bull"] and last["is_bear"] and last["close"] < prev["open"] and last["open"] >= prev["close"]:
        sr += 2; rr.append("Bearish Engulfing")
    # Harami / Inside Bar
    if last["high"] < prev["high"] and last["low"] > prev["low"]:
        if prev["is_bear"] and last["is_bull"]: sb += 1; rb.append("Bullish Harami/Inside Bar")
        elif prev["is_bull"] and last["is_bear"]: sr += 1; rr.append("Bearish Harami/Inside Bar")
    # Piercing Line / Dark Cloud Cover
    mid_prev = (prev["open"] + prev["close"]) / 2
    if prev["is_bear"] and last["is_bull"] and last["open"] < prev["close"] and last["close"] > mid_prev:
        sb += 1; rb.append("Piercing Line")
    if prev["is_bull"] and last["is_bear"] and last["open"] > prev["close"] and last["close"] < mid_prev:
        sr += 1; rr.append("Dark Cloud Cover")
    # Morning Star / Evening Star (3-candle)
    if p2["is_bear"] and prev["body"] < 0.4 * prev["range"] and last["is_bull"] and last["close"] > (p2["open"] + p2["close"]) / 2:
        sb += 2; rb.append("Morning Star")
    if p2["is_bull"] and prev["body"] < 0.4 * prev["range"] and last["is_bear"] and last["close"] < (p2["open"] + p2["close"]) / 2:
        sr += 2; rr.append("Evening Star")
    # Three Inside Up / Down
    if p2["is_bear"] and prev["is_bull"] and prev["high"] < p2["high"] and prev["low"] > p2["low"] and last["close"] > p2["high"]:
        sb += 2; rb.append("Three Inside Up")
    if p2["is_bull"] and prev["is_bear"] and prev["high"] < p2["high"] and prev["low"] > p2["low"] and last["close"] < p2["low"]:
        sr += 2; rr.append("Three Inside Down")
    # Tweezer Top / Bottom
    if abs(last["low"] - prev["low"]) <= 0.15 * atr and prev["is_bear"] and last["is_bull"]:
        sb += 1; rb.append("Tweezer Bottom")
    if abs(last["high"] - prev["high"]) <= 0.15 * atr and prev["is_bull"] and last["is_bear"]:
        sr += 1; rr.append("Tweezer Top")
    # Marubozu
    if last["body"] > 0.8 * last["range"]:
        if last["is_bull"]: sb += 1; rb.append("Bullish Marubozu")
        else: sr += 1; rr.append("Bearish Marubozu")
    # Three White Soldiers / Three Black Crows
    if p2["is_bull"] and prev["is_bull"] and last["is_bull"] and last["close"] > prev["close"] > p2["close"]:
        sb += 1; rb.append("Three White Soldiers")
    if p2["is_bear"] and prev["is_bear"] and last["is_bear"] and last["close"] < prev["close"] < p2["close"]:
        sr += 1; rr.append("Three Black Crows")

    # --- 7. CHART PATTERNS (Double Top/Bottom, Wedges, Flags, Triangles) ---
    lows_30 = df["low"].iloc[-30:-2]
    highs_30 = df["high"].iloc[-30:-2]
    # Double Bottom / Double Top
    if abs(lows_30.nsmallest(2).iloc[0] - lows_30.nsmallest(2).iloc[1]) / curr_price < 0.008 and last["close"] > sh * 0.995 and last["is_bull"]:
        sb += 2; rb.append("Double Bottom (W)")
    if abs(highs_30.nlargest(2).iloc[0] - highs_30.nlargest(2).iloc[1]) / curr_price < 0.008 and last["close"] < sl_zone * 1.005 and last["is_bear"]:
        sr += 2; rr.append("Double Top (M)")
    # Ascending / Descending Triangle & Wedges (compression check)
    recent_h_slope = df["high"].iloc[-12:-2].iloc[-1] - df["high"].iloc[-12:-2].iloc[0]
    recent_l_slope = df["low"].iloc[-12:-2].iloc[-1] - df["low"].iloc[-12:-2].iloc[0]
    if abs(recent_h_slope) < 0.5 * atr and recent_l_slope > 0 and last["close"] > df["high"].iloc[-12:-2].max():
        sb += 2; rb.append("Ascending Triangle Breakout")
    if abs(recent_l_slope) < 0.5 * atr and recent_h_slope < 0 and last["close"] < df["low"].iloc[-12:-2].min():
        sr += 2; rr.append("Descending Triangle Breakdown")
    if recent_h_slope < 0 and recent_l_slope < 0 and recent_l_slope > recent_h_slope and last["is_bull"]:
        sb += 1; rb.append("Falling Wedge Bullish")
    if recent_h_slope > 0 and recent_l_slope > 0 and recent_h_slope < recent_l_slope and last["is_bear"]:
        sr += 1; rr.append("Rising Wedge Bearish")

    # --- 8. RSI 14, BOLLINGER BANDS & VOLUME ---
    if last["rsi"] > 50 and prev["rsi"] <= 50: sb += 1; rb.append("RSI 50 Bull Cross")
    elif last["rsi"] < 50 and prev["rsi"] >= 50: sr += 1; rr.append("RSI 50 Bear Cross")
    if last["low"] <= last["bb_low"] and last["is_bull"]: sb += 1; rb.append("BB Lower Reversal")
    if last["high"] >= last["bb_up"] and last["is_bear"]: sr += 1; rr.append("BB Upper Rejection")
    if last["volume"] > 1.2 * last["vol_ma"]:
        if last["is_bull"]: sb += 1; rb.append("High Vol Confirm")
        else: sr += 1; rr.append("High Vol Sell Confirm")

    # --- 9. FINAL SIGNAL ---
    if sb >= MIN_CONFLUENCE_SCORE and sb > sr:
        sl = min(last["low"], prev["low"]) - 0.5 * atr
        risk = max(curr_price - sl, 0.5 * atr)
        return {"side": "BUY / LONG", "score": sb, "entry": curr_price, "sl": sl,
                "tp1": curr_price + 1.5 * risk, "tp2": curr_price + 2.5 * risk, "tp3": curr_price + 3.5 * risk,
                "rsi": last["rsi"], "reasons": rb}
    elif sr >= MIN_CONFLUENCE_SCORE and sr > sb:
        sl = max(last["high"], prev["high"]) + 0.5 * atr
        risk = max(sl - curr_price, 0.5 * atr)
        return {"side": "SELL / SHORT", "score": sr, "entry": curr_price, "sl": sl,
                "tp1": curr_price - 1.5 * risk, "tp2": curr_price - 2.5 * risk, "tp3": curr_price - 3.5 * risk,
                "rsi": last["rsi"], "reasons": rr}
    return None

def main():
    state = load_state()
    exchange = ccxt.kucoin({"enableRateLimit": True})
    pairs = get_coindcx_usdt_pairs()
    offset = state.get("scan_offset", 0)
    batch = pairs[offset : offset + MAX_COINS_PER_RUN] or pairs[:MAX_COINS_PER_RUN]
    state["scan_offset"] = (offset + MAX_COINS_PER_RUN) % max(len(pairs), 1)
    now_ts = time.time()
    sent = 0

    for symbol in batch:
        if now_ts - state["last_alerts"].get(symbol, 0) < COOLDOWN_MINUTES * 60:
            continue
        try:
            cols = ["ts", "open", "high", "low", "close", "volume"]
            d15 = pd.DataFrame(exchange.fetch_ohlcv(symbol, "15m", limit=100), columns=cols)
            d1h = pd.DataFrame(exchange.fetch_ohlcv(symbol, "1h", limit=60), columns=cols)
            d4h = pd.DataFrame(exchange.fetch_ohlcv(symbol, "4h", limit=30), columns=cols)
            if len(d15) < 60 or len(d1h) < 30 or len(d4h) < 10:
                continue
            sig = analyze_setup(d15, d1h, d4h)
            if sig:
                now_ist = datetime.now(IST).strftime("%d-%b %I:%M %p IST")
                msg = (
                    f"🚀 <b>CRYPTO A-TO-Z CONFIRMED SIGNAL</b>\n"
                    f"🪙 <b>Coin:</b> {symbol} | <b>{sig['side']}</b>\n"
                    f"⭐ <b>Score:</b> {sig['score']} (209-Photo Engine)\n"
                    f"⏰ <b>Time:</b> {now_ist}\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🎯 <b>Entry:</b> <code>{sig['entry']:.6g}</code>\n"
                    f"🛑 <b>SL:</b> <code>{sig['sl']:.6g}</code>\n"
                    f"✅ <b>TP1 (1.5R):</b> <code>{sig['tp1']:.6g}</code>\n"
                    f"✅ <b>TP2 (2.5R):</b> <code>{sig['tp2']:.6g}</code>\n"
                    f"✅ <b>TP3 (3.5R):</b> <code>{sig['tp3']:.6g}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"📊 <b>RSI(14):</b> {sig['rsi']:.1f}\n"
                    f"🧠 <b>Matched Rules:</b>\n• " + "\n• ".join(sig["reasons"]) + "\n"
                    f"⚠️ <i>Risk {RISK_PERCENT_PER_TRADE}% | 2x-3x Isolated | SL→Entry at TP1</i>"
                )
                send_telegram(msg)
                state["last_alerts"][symbol] = now_ts
                sent += 1
        except Exception:
            continue

    save_state(state)
    print(f"Crypto done. Scanned: {len(batch)}, Sent: {sent}")

if __name__ == "__main__":
    main()
