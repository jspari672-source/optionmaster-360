import os
import json
import time
import math
import requests
import pandas as pd
import numpy as np
import ccxt
from datetime import datetime, timezone, timedelta

# ==============================================================================
# CONFIG & SECRETS (GitHub Actions Secrets ya Environment Variables se load honge)
# ==============================================================================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597")
STATE_FILE = "crypto_master_state.json"

MIN_CONFLUENCE_SCORE = 7        # Confirm signal ke liye minimum score (out of 12+)
RISK_PERCENT_PER_TRADE = 1.5    # 1-2% Risk Management rule (Batch 17/19/22)
COOLDOWN_MINUTES = 60           # Same coin par dobara alert na bhejne ka cooldown
MAX_COINS_PER_RUN = 120         # GitHub Actions timeout se bachne ke liye batch limit
IST = timezone(timedelta(hours=5, minutes=30))

# ==============================================================================
# STATE MANAGEMENT (Avoid Duplicate Alerts & Track Open Trades)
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

# ==============================================================================
# TELEGRAM ALERT SENDER
# ==============================================================================
def send_telegram(message: str):
    if "YOUR_TELEGRAM" in TELEGRAM_BOT_TOKEN:
        print(message)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        if r.status_code != 200:
            print(f"Telegram Error: {r.text}")
    except Exception as e:
        print(f"Telegram Exception: {e}")

# ==============================================================================
# FETCH ALL COINDCX / COINSWITCH USDT PAIRS
# ==============================================================================
def get_coindcx_usdt_pairs():
    """CoinDCX public API se sabhi active USDT pairs fetch karta hai (CoinSwitch overlap included)."""
    try:
        url = "https://api.coindcx.com/exchange/v1/markets_details"
        res = requests.get(url, timeout=15).json()
        pairs = set()
        for m in res:
            if m.get("base_currency_short_name") == "USDT" and m.get("status") == "active":
                target = m.get("target_currency_short_name")
                if target:
                    pairs.add(f"{target}/USDT")
        return sorted(list(pairs))
    except Exception as e:
        print(f"CoinDCX API error: {e}")
        return ["BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "ADA/USDT", "UNI/USDT", "LTC/USDT", "SAND/USDT", "NEAR/USDT", "DOGE/USDT"]

# ==============================================================================
# TECHNICAL INDICATORS (EMA 9/11/15/21/50, RSI 14, VWAP, BB, ATR, POC)
# ==============================================================================
def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]

    # EMAs from all uploaded strategies
    for span in [9, 11, 15, 21, 50]:
        df[f"ema{span}"] = c.ewm(span=span, adjust=False).mean()

    # RSI 14
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # ATR 14
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()

    # Bollinger Bands (20, 2)
    df["bb_mid"] = c.rolling(20).mean()
    bb_std = c.rolling(20).std()
    df["bb_up"] = df["bb_mid"] + 2 * bb_std
    df["bb_low"] = df["bb_mid"] - 2 * bb_std

    # Session/Rolling VWAP
    tp = (h + l + c) / 3
    df["vwap"] = (tp * v).rolling(48).sum() / v.rolling(48).sum().replace(0, np.nan)

    # Volume MA & Candle Metrics
    df["vol_ma"] = v.rolling(20).mean()
    df["body"] = (c - df["open"]).abs()
    df["range"] = (h - l).replace(0, np.nan)
    df["upper_wick"] = h - df[["open", "close"]].max(axis=1)
    df["lower_wick"] = df[["open", "close"]].min(axis=1) - l
    df["is_bull"] = c > df["open"]
    df["is_bear"] = c < df["open"]
    return df

def calc_volume_profile_poc(df: pd.DataFrame, bins: int = 24):
    """POC, VAH, VAL approximation (Volume Profile Basics)."""
    recent = df.tail(60)
    low_min, high_max = recent["low"].min(), recent["high"].max()
    if high_max <= low_min:
        return None, None, None
    edges = np.linspace(low_min, high_max, bins + 1)
    vol_bins = np.zeros(bins)
    for _, row in recent.iterrows():
        idx = int(min(bins - 1, max(0, ((row["close"] - low_min) / (high_max - low_min)) * bins)))
        vol_bins[idx] += row["volume"]
    poc_idx = int(np.argmax(vol_bins))
    poc = (edges[poc_idx] + edges[poc_idx + 1]) / 2
    val = edges[max(0, poc_idx - 3)]
    vah = edges[min(bins, poc_idx + 4)]
    return poc, vah, val

# ==============================================================================
# A-TO-Z 209-PHOTO STRATEGY ENGINE (SMC, ICT, CRT/TBS, PATTERNS, CANDLES)
# ==============================================================================
def analyze_setup(df_15m: pd.DataFrame, df_1h: pd.DataFrame, df_4h: pd.DataFrame):
    df = compute_indicators(df_15m)
    if len(df) < 60 or df["atr"].isna().iloc[-1]:
        return None

    last = df.iloc[-2]   # Closed confirmation candle (Never chase unclosed candle!)
    prev = df.iloc[-3]
    p2 = df.iloc[-4]
    curr_price = df.iloc[-1]["close"]
    atr = last["atr"]

    reasons_bull, reasons_bear = [], []
    score_bull, score_bear = 0, 0

    # 1. HTF BIAS (1H + 4H Trend / CRT Range)
    h1_ema9 = df_1h["close"].ewm(span=9).mean().iloc[-2]
    h1_ema21 = df_1h["close"].ewm(span=21).mean().iloc[-2]
    if h1_ema9 > h1_ema21:
        score_bull += 1; reasons_bull.append("1H Uptrend (EMA9>21)")
    elif h1_ema9 < h1_ema21:
        score_bear += 1; reasons_bear.append("1H Downtrend (EMA9<21)")

    # 4H CRT + TBS (Candle Range Theory & Turtle Body Soup)
    crt_h, crt_l = df_4h["high"].iloc[-3], df_4h["low"].iloc[-3]
    crt_mid = (crt_h + crt_l) / 2
    if df_4h["low"].iloc[-2] < crt_l and df_4h["close"].iloc[-2] > crt_l:
        score_bull += 2; reasons_bull.append("4H CRT/TBS SSL Wick Sweep")
    if df_4h["high"].iloc[-2] > crt_h and df_4h["close"].iloc[-2] < crt_h:
        score_bear += 2; reasons_bear.append("4H CRT/TBS BSL Wick Sweep")

    # 2. EMA CROSSOVERS & CONFLUENCE (9/11, 9/15, 10/21, 50)
    if last["ema9"] > last["ema15"] and last["close"] > last["ema50"]:
        score_bull += 1; reasons_bull.append("EMA 9>15>50 Bullish")
    elif last["ema9"] < last["ema15"] and last["close"] < last["ema50"]:
        score_bear += 1; reasons_bear.append("EMA 9<15<50 Bearish")

    if prev["ema9"] <= prev["ema11"] and last["ema9"] > last["ema11"]:
        score_bull += 1; reasons_bull.append("9/11 EMA Bull Cross")
    if prev["ema9"] >= prev["ema11"] and last["ema9"] < last["ema11"]:
        score_bear += 1; reasons_bear.append("9/11 EMA Bear Cross")

    # 3. VWAP & VOLUME PROFILE (POC/VAH/VAL)
    poc, vah, val = calc_volume_profile_poc(df)
    if not np.isnan(last["vwap"]):
        if last["close"] > last["vwap"] and last["low"] <= last["vwap"] * 1.004:
            score_bull += 1; reasons_bull.append("VWAP Bounce/Support")
        elif last["close"] < last["vwap"] and last["high"] >= last["vwap"] * 0.996:
            score_bear += 1; reasons_bear.append("VWAP Rejection/Resist")
    if poc and abs(last["close"] - poc) / poc < 0.008:
        reasons_bull.append(f"Near POC ({poc:.4g})")
        reasons_bear.append(f"Near POC ({poc:.4g})")

    # 4. MARKET STRUCTURE (BOS / CHoCH / MSS) & LIQUIDITY SWEEP (EQH / EQL)
    swing_high = df["high"].iloc[-25:-4].max()
    swing_low = df["low"].iloc[-25:-4].min()
    if last["close"] > swing_high:
        score_bull += 2; reasons_bull.append("BOS/MSS Bullish Breakout")
    elif last["close"] < swing_low:
        score_bear += 2; reasons_bear.append("BOS/MSS Bearish Breakdown")

    if last["low"] < swing_low and last["close"] > swing_low and last["lower_wick"] > last["body"] * 1.5:
        score_bull += 2; reasons_bull.append("SSL Liquidity Sweep + Reclaim")
    if last["high"] > swing_high and last["close"] < swing_high and last["upper_wick"] > last["body"] * 1.5:
        score_bear += 2; reasons_bear.append("BSL Liquidity Sweep + Reject")

    # 5. FAIR VALUE GAP (FVG) & IFVG CHECK
    bull_fvg = p2["high"] < last["low"]
    bear_fvg = p2["low"] > last["high"]
    if bull_fvg and (last["low"] - p2["high"]) > 0.1 * atr:
        score_bull += 1; reasons_bull.append("Strong Bullish FVG")
    if bear_fvg and (p2["low"] - last["high"]) > 0.1 * atr:
        score_bear += 1; reasons_bear.append("Strong Bearish FVG")

    # 6. FIBONACCI 61.8% GOLDEN POCKET
    fib_range = swing_high - swing_low
    if fib_range > 0:
        fib_618 = swing_high - 0.618 * fib_range
        if abs(last["low"] - fib_618) / fib_range < 0.08 and last["is_bull"]:
            score_bull += 1; reasons_bull.append("61.8% Fib Golden Pocket")
        fib_618_bear = swing_low + 0.618 * fib_range
        if abs(last["high"] - fib_618_bear) / fib_range < 0.08 and last["is_bear"]:
            score_bear += 1; reasons_bear.append("61.8% Fib Bear Retest")

    # 7. CANDLESTICK PATTERNS (All 20 Patterns from Uploaded Charts)
    # Hammer / Dragonfly Doji / Pin Bar
    if last["lower_wick"] >= 2.0 * last["body"] and last["upper_wick"] <= 0.6 * last["body"] and last["is_bull"]:
        score_bull += 1; reasons_bull.append("Hammer/Pin Bar/Dragonfly")
    # Shooting Star / Gravestone Doji
    if last["upper_wick"] >= 2.0 * last["body"] and last["lower_wick"] <= 0.6 * last["body"] and last["is_bear"]:
        score_bear += 1; reasons_bear.append("Shooting Star/Gravestone")
    # Bullish/Bearish Engulfing + Strong Confirmation (close above red open)
    if prev["is_bear"] and last["is_bull"] and last["close"] > prev["open"] and last["open"] <= prev["close"]:
        score_bull += 2; reasons_bull.append("Bullish Engulfing (Full Open Close)")
    if prev["is_bull"] and last["is_bear"] and last["close"] < prev["open"] and last["open"] >= prev["close"]:
        score_bear += 2; reasons_bear.append("Bearish Engulfing (Full Open Close)")
    # Marubozu
    if last["body"] > 0.8 * last["range"]:
        if last["is_bull"]:
            score_bull += 1; reasons_bull.append("Bullish Marubozu")
        else:
            score_bear += 1; reasons_bear.append("Bearish Marubozu")
    # Three White Soldiers / Three Black Crows
    if p2["is_bull"] and prev["is_bull"] and last["is_bull"] and last["close"] > prev["close"] > p2["close"]:
        score_bull += 1; reasons_bull.append("Three White Soldiers")
    if p2["is_bear"] and prev["is_bear"] and last["is_bear"] and last["close"] < prev["close"] < p2["close"]:
        score_bear += 1; reasons_bear.append("Three Black Crows")

    # 8. RSI 14 & BOLLINGER BANDS
    if last["rsi"] > 50 and prev["rsi"] <= 50:
        score_bull += 1; reasons_bull.append("RSI 50 Bull Cross")
    elif last["rsi"] < 50 and prev["rsi"] >= 50:
        score_bear += 1; reasons_bear.append("RSI 50 Bear Cross")
    if last["low"] <= last["bb_low"] and last["is_bull"]:
        score_bull += 1; reasons_bull.append("BB Lower Band Reversal")
    if last["high"] >= last["bb_up"] and last["is_bear"]:
        score_bear += 1; reasons_bear.append("BB Upper Band Rejection")

    # 9. VOLUME CONFIRMATION & FAKEOUT FILTER
    if last["volume"] > 1.2 * last["vol_ma"]:
        if last["is_bull"]:
            score_bull += 1; reasons_bull.append("High Vol Confirmation")
        else:
            score_bear += 1; reasons_bear.append("High Vol Sell Pressure")
    else:
        # Low volume fakeout protection
        score_bull -= 1 if last["close"] > swing_high else 0
        score_bear -= 1 if last["close"] < swing_low else 0

    # 10. FINAL DECISION (Wait / Trade Filter)
    if score_bull >= MIN_CONFLUENCE_SCORE and score_bull > score_bear:
        entry = curr_price
        sl = min(last["low"], prev["low"]) - 0.5 * atr
        risk = max(entry - sl, 0.5 * atr)
        return {
            "side": "BUY / LONG",
            "score": score_bull,
            "entry": entry,
            "sl": sl,
            "tp1": entry + 1.5 * risk,
            "tp2": entry + 2.5 * risk,
            "tp3": entry + 3.5 * risk,
            "rsi": last["rsi"],
            "reasons": reasons_bull,
        }
    elif score_bear >= MIN_CONFLUENCE_SCORE and score_bear > score_bull:
        entry = curr_price
        sl = max(last["high"], prev["high"]) + 0.5 * atr
        risk = max(sl - entry, 0.5 * atr)
        return {
            "side": "SELL / SHORT",
            "score": score_bear,
            "entry": entry,
            "sl": sl,
            "tp1": entry - 1.5 * risk,
            "tp2": entry - 2.5 * risk,
            "tp3": entry - 3.5 * risk,
            "rsi": last["rsi"],
            "reasons": reasons_bear,
        }
    return None

# ==============================================================================
# MAIN RUNNER
# ==============================================================================
def main():
    state = load_state()
    exchange = ccxt.kucoin({"enableRateLimit": True})
    pairs = get_coindcx_usdt_pairs()
    print(f"Total CoinDCX/CoinSwitch USDT pairs found: {len(pairs)}")

    offset = state.get("scan_offset", 0)
    batch = pairs[offset : offset + MAX_COINS_PER_RUN]
    if not batch:
        offset = 0
        batch = pairs[:MAX_COINS_PER_RUN]
    state["scan_offset"] = (offset + MAX_COINS_PER_RUN) % max(len(pairs), 1)

    now_ts = time.time()
    signals_sent = 0

    for symbol in batch:
        last_ts = state["last_alerts"].get(symbol, 0)
        if now_ts - last_ts < COOLDOWN_MINUTES * 60:
            continue
        try:
            ohlcv_15m = exchange.fetch_ohlcv(symbol, "15m", limit=100)
            ohlcv_1h = exchange.fetch_ohlcv(symbol, "1h", limit=60)
            ohlcv_4h = exchange.fetch_ohlcv(symbol, "4h", limit=30)
            if len(ohlcv_15m) < 60 or len(ohlcv_1h) < 30 or len(ohlcv_4h) < 10:
                continue

            cols = ["ts", "open", "high", "low", "close", "volume"]
            df_15m = pd.DataFrame(ohlcv_15m, columns=cols)
            df_1h = pd.DataFrame(ohlcv_1h, columns=cols)
            df_4h = pd.DataFrame(ohlcv_4h, columns=cols)

            sig = analyze_setup(df_15m, df_1h, df_4h)
            if sig:
                now_ist = datetime.now(IST).strftime("%d-%b %I:%M %p IST")
                msg = (
                    f"🚀 <b>CRYPTO CONFIRMED SIGNAL</b>\n"
                    f"🪙 <b>Coin:</b> {symbol} | <b>{sig['side']}</b>\n"
                    f"⭐ <b>Confluence Score:</b> {sig['score']}/12+\n"
                    f"⏰ <b>Time:</b> {now_ist}\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"🎯 <b>Entry:</b> <code>{sig['entry']:.6g}</code>\n"
                    f"🛑 <b>Stop Loss:</b> <code>{sig['sl']:.6g}</code>\n"
                    f"✅ <b>TP1 (1.5R):</b> <code>{sig['tp1']:.6g}</code>\n"
                    f"✅ <b>TP2 (2.5R):</b> <code>{sig['tp2']:.6g}</code>\n"
                    f"✅ <b>TP3 (3.5R):</b> <code>{sig['tp3']:.6g}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"📊 <b>RSI(14):</b> {sig['rsi']:.1f}\n"
                    f"🧠 <b>Matched Rules:</b>\n• " + "\n• ".join(sig["reasons"]) + "\n"
                    f"⚠️ <i>Risk {RISK_PERCENT_PER_TRADE}% max | Shift SL to Entry at TP1</i>"
                )
                send_telegram(msg)
                state["last_alerts"][symbol] = now_ts
                signals_sent += 1
        except Exception:
            continue

    save_state(state)
    print(f"Scan complete. Batch scanned: {len(batch)}, Signals sent: {signals_sent}")

if __name__ == "__main__":
    main()
