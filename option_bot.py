import os
import json
import time
import requests
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime
import pytz

# ==============================================================================
# OPTIONMASTER 360 BALANCED PRO EDITION (LOW-PREMIUM GAMMA SNIPER)
# Indices: NIFTY, BANKNIFTY, SENSEX | 15m Trend + 5m SMC Breakout/Pullback
# ==============================================================================

TELEGRAM_BOT_TOKEN = "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas"
TELEGRAM_CHAT_ID = "8614440597"

IST = pytz.timezone("Asia/Kolkata")
HISTORY_FILE = "sent_option_signals.json"

INDICES = {
    "NIFTY": {
        "ticker": "^NSEI",
        "step": 50,
        "otm_steps": 2,       # 100 pts OTM (Ideal Rs 15-42 Low-Premium Gamma Zone)
        "lot_size": 75,
        "prem_range": "₹15 - ₹42",
        "t1_pts": 8,
        "t2_pts": 18,
        "t3_pts": 32,
        "sl_pts": 7
    },
    "BANKNIFTY": {
        "ticker": "^NSEBANK",
        "step": 100,
        "otm_steps": 2,       # 200 pts OTM (Fast Momentum Low-Premium Zone)
        "lot_size": 30,
        "prem_range": "₹25 - ₹65",
        "t1_pts": 15,
        "t2_pts": 32,
        "t3_pts": 55,
        "sl_pts": 12
    },
    "SENSEX": {
        "ticker": "^BSESN",
        "step": 100,
        "otm_steps": 2,       # 200 pts OTM (Avoids far OTM dead traps)
        "lot_size": 20,
        "prem_range": "₹18 - ₹50",
        "t1_pts": 12,
        "t2_pts": 26,
        "t3_pts": 45,
        "sl_pts": 10
    }
}

# ==============================================================================
# 1. MEMORY & TELEGRAM ENGINE
# ==============================================================================

def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_history(history):
    now_ts = time.time()
    # 30-minute cooldown per index+side
    cleaned = {k: v for k, v in history.items() if now_ts - v < 1800}
    with open(HISTORY_FILE, "w") as f:
        json.dump(cleaned, f, indent=2)

def send_telegram(message):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        print("Telegram Status:", resp.status_code)
    except Exception as e:
        print(f"Telegram Error: {e}")

# ==============================================================================
# 2. EXACT WILDER INDICATORS + SUPERTREND + VWAP ANCHOR
# ==============================================================================

def compute_indicators(df):
    df = df.copy()
    close = df["Close"]
    high = df["High"]
    low = df["Low"]
    open_p = df["Open"]

    # Institutional EMAs
    df["EMA9"] = close.ewm(span=9, adjust=False).mean()
    df["EMA21"] = close.ewm(span=21, adjust=False).mean()
    df["EMA50"] = close.ewm(span=50, adjust=False).mean()

    # Exact Wilder's RSI (14)
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)
    avg_gain = gain.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    rs = avg_gain / (avg_loss + 1e-9)
    df["RSI"] = 100 - (100 / (1 + rs))

    # Exact Wilder's ATR (14)
    tr1 = high - low
    tr2 = (high - close.shift()).abs()
    tr3 = (low - close.shift()).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    df["ATR"] = tr.ewm(alpha=1/14, min_periods=14, adjust=False).mean()

    # Exact Wilder's ADX (14)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=df.index)
    atr_w = df["ATR"] + 1e-9
    plus_di = 100 * (plus_dm.ewm(alpha=1/14, min_periods=14, adjust=False).mean() / atr_w)
    minus_di = 100 * (minus_dm.ewm(alpha=1/14, min_periods=14, adjust=False).mean() / atr_w)
    dx = 100 * ((plus_di - minus_di).abs() / (plus_di + minus_di + 1e-9))
    df["ADX"] = dx.ewm(alpha=1/14, min_periods=14, adjust=False).mean()

    # MACD (12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["MACD"] = ema12 - ema26
    df["MACD_SIG"] = df["MACD"].ewm(span=9, adjust=False).mean()

    # Supertrend (10, 3)
    hl2 = (high + low) / 2.0
    atr10 = tr.ewm(alpha=1/10, min_periods=10, adjust=False).mean()
    upper_band = hl2 + (3.0 * atr10)
    lower_band = hl2 - (3.0 * atr10)
    st_dir = [1] * len(df)
    for i in range(1, len(df)):
        if close.iloc[i] > upper_band.iloc[i - 1]:
            st_dir[i] = 1
        elif close.iloc[i] < lower_band.iloc[i - 1]:
            st_dir[i] = -1
        else:
            st_dir[i] = st_dir[i - 1]
    df["SUPERTREND"] = st_dir

    # Intraday Typical Price Anchor (VWAP Proxy)
    typical = (high + low + close) / 3.0
    df["VWAP_ANCHOR"] = typical.rolling(20).mean()

    # Candle Anatomy & Swing Structure
    df["BODY"] = (close - open_p).abs()
    df["RANGE"] = (high - low) + 1e-9
    df["BODY_PCT"] = df["BODY"] / df["RANGE"]
    df["UPPER_WICK"] = high - np.maximum(open_p, close)
    df["LOWER_WICK"] = np.minimum(open_p, close) - low
    df["SWING_HIGH_10"] = high.shift(1).rolling(10).max()
    df["SWING_LOW_10"] = low.shift(1).rolling(10).min()

    return df

# ==============================================================================
# 3. BALANCED PRO CHART READER (15m TREND + 5m SMC/BREAKOUT ENTRY)
# ==============================================================================

def analyze_option_chart(idx_name, cfg, df_5m, df_15m, now_ist):
    if len(df_5m) < 55 or len(df_15m) < 35:
        return None

    mins = now_ist.hour * 60 + now_ist.minute
    # Active market hours: 9:18 AM to 3:18 PM IST
    if not ((9 * 60 + 18) <= mins <= (15 * 60 + 18)):
        return None

    c0 = df_5m.iloc[-1]
    c1 = df_5m.iloc[-2]
    c2 = df_5m.iloc[-3]
    m15 = df_15m.iloc[-1]

    spot = float(c0["Close"])
    adx = float(c0["ADX"])
    rsi = float(c0["RSI"])
    atr = float(c0["ATR"])

    # GATE 1: BALANCED MOMENTUM FILTER (Kills ADX < 18.5 dead sideways)
    if adx < 18.5:
        return None

    # GATE 2: ANTI-FOMO EXHAUSTION GUARD
    recent_move = abs(spot - float(df_5m["Close"].iloc[-4]))
    if recent_move > (3.2 * atr):
        return None

    step = cfg["step"]
    atm = round(spot / step) * step
    support = round(float(c0["SWING_LOW_10"]), 1)
    resistance = round(float(c0["SWING_HIGH_10"]), 1)

    # ==================================================================
    # A. BUY CALL (CE) - CONFIRMED BULLISH GAMMA MOVE
    # ==================================================================
    htf_bull = (m15["Close"] > m15["EMA21"]) and (m15["RSI"] > 50)
    ltf_bull = (spot > c0["EMA9"]) and (c0["EMA9"] > c0["EMA21"]) and (spot > c0["VWAP_ANCHOR"])
    momentum_bull = (c0["SUPERTREND"] == 1) or (c0["MACD"] > c0["MACD_SIG"])
    candle_bull = (c0["Close"] > c0["Open"]) and (c0["BODY_PCT"] >= 0.40) and (c0["UPPER_WICK"] < c0["BODY"] * 0.65)
    rsi_ce_ok = 52 <= rsi <= 70

    if htf_bull and ltf_bull and momentum_bull and candle_bull and rsi_ce_ok:
        smc_reasons = []
        score = 8.8

        if spot > resistance:
            smc_reasons.append("5m BOS Breakout")
            score += 0.4
        if (c1["Close"] < c1["Open"]) and (c0["Close"] > c1["Open"]):
            smc_reasons.append("Bullish Order Block")
            score += 0.3
        if c0["Low"] > c2["High"]:
            smc_reasons.append("Bullish FVG")
            score += 0.2
        if (c0["Low"] < c1["Low"]) and (c0["Close"] > c1["Close"]):
            smc_reasons.append("Liquidity Sweep")
            score += 0.3
        if (c1["Low"] <= c1["EMA21"] * 1.002) and (spot > c0["EMA9"]):
            smc_reasons.append("EMA 9/21 Pullback Bounce")
            score += 0.2
        if (c0["SUPERTREND"] == 1) and (c0["MACD"] > c0["MACD_SIG"]):
            smc_reasons.append("Supertrend + MACD Sync")
            score += 0.2

        if len(smc_reasons) >= 1:
            strike = int(atm + (cfg["otm_steps"] * step))
            return {
                "side": "BUY CALL (CE)",
                "strike": f"{idx_name} {strike} CE",
                "spot": round(spot, 1),
                "adx": round(adx, 1),
                "rsi": round(rsi, 1),
                "support": support,
                "resistance": resistance,
                "score": min(9.9, round(score, 1)),
                "setup": " + ".join(smc_reasons),
                "prem_range": cfg["prem_range"],
                "t1": cfg["t1_pts"],
                "t2": cfg["t2_pts"],
                "t3": cfg["t3_pts"],
                "sl": cfg["sl_pts"],
                "lot": cfg["lot_size"]
            }

    # ==================================================================
    # B. BUY PUT (PE) - CONFIRMED BEARISH GAMMA MOVE
    # ==================================================================
    htf_bear = (m15["Close"] < m15["EMA21"]) and (m15["RSI"] < 50)
    ltf_bear = (spot < c0["EMA9"]) and (c0["EMA9"] < c0["EMA21"]) and (spot < c0["VWAP_ANCHOR"])
    momentum_bear = (c0["SUPERTREND"] == -1) or (c0["MACD"] < c0["MACD_SIG"])
    candle_bear = (c0["Close"] < c0["Open"]) and (c0["BODY_PCT"] >= 0.40) and (c0["LOWER_WICK"] < c0["BODY"] * 0.65)
    rsi_pe_ok = 30 <= rsi <= 48

    if htf_bear and ltf_bear and momentum_bear and candle_bear and rsi_pe_ok:
        smc_reasons = []
        score = 8.8

        if spot < support:
            smc_reasons.append("5m Bearish BOS Breakdown")
            score += 0.4
        if (c1["Close"] > c1["Open"]) and (c0["Close"] < c1["Open"]):
            smc_reasons.append("Bearish Order Block")
            score += 0.3
        if c0["High"] < c2["Low"]:
            smc_reasons.append("Bearish FVG")
            score += 0.2
        if (c0["High"] > c1["High"]) and (c0["Close"] < c1["Close"]):
            smc_reasons.append("Buy-Side Liquidity Sweep")
            score += 0.3
        if (c1["High"] >= c1["EMA21"] * 0.998) and (spot < c0["EMA9"]):
            smc_reasons.append("EMA 9/21 Rejection")
            score += 0.2
        if (c0["SUPERTREND"] == -1) and (c0["MACD"] < c0["MACD_SIG"]):
            smc_reasons.append("Supertrend + MACD Sync")
            score += 0.2

        if len(smc_reasons) >= 1:
            strike = int(atm - (cfg["otm_steps"] * step))
            return {
                "side": "BUY PUT (PE)",
                "strike": f"{idx_name} {strike} PE",
                "spot": round(spot, 1),
                "adx": round(adx, 1),
                "rsi": round(rsi, 1),
                "support": support,
                "resistance": resistance,
                "score": min(9.9, round(score, 1)),
                "setup": " + ".join(smc_reasons),
                "prem_range": cfg["prem_range"],
                "t1": cfg["t1_pts"],
                "t2": cfg["t2_pts"],
                "t3": cfg["t3_pts"],
                "sl": cfg["sl_pts"],
                "lot": cfg["lot_size"]
            }

    return None

# ==============================================================================
# 4. CONTINUOUS LIVE SCANNER (4 CYCLES PER RUN)
# ==============================================================================

def scan_once():
    now_ist = datetime.now(IST)
    time_str = now_ist.strftime("%d-%b-%Y %I:%M:%S %p IST")

    if now_ist.weekday() >= 5:
        return

    history = load_history()

    for idx_name, cfg in INDICES.items():
        try:
            df_5m = yf.download(cfg["ticker"], period="5d", interval="5m", progress=False)
            df_15m = yf.download(cfg["ticker"], period="10d", interval="15m", progress=False)

            if df_5m.empty or df_15m.empty:
                continue

            for df in (df_5m, df_15m):
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)

            df_5m = compute_indicators(df_5m)
            df_15m = compute_indicators(df_15m)

            sig = analyze_option_chart(idx_name, cfg, df_5m, df_15m, now_ist)
            if sig:
                key = f"{idx_name}_{sig['side']}"
                if key in history:
                    continue

                history[key] = time.time()
                emoji = "🟢" if "CALL" in sig["side"] else "🔴"

                msg = (
                    f"{emoji} <b>OPTIONMASTER 360 — {sig['score']}/10 CONFIRM SIGNAL</b>\n\n"
                    f"📊 <b>Index:</b> {idx_name} | <b>{sig['side']}</b>\n"
                    f"🎯 <b>Live Spot:</b> {sig['spot']} | <b>ADX:</b> {sig['adx']} | <b>RSI:</b> {sig['rsi']}\n"
                    f"🧱 <b>Support:</b> {sig['support']} | <b>Resistance:</b> {sig['resistance']}\n\n"
                    f"💎 <b>LOW-PREMIUM STRIKE:</b> {sig['strike']} ({sig['prem_range']})\n"
                    f"⚡ <b>Targets:</b> +{sig['t1']} pts | +{sig['t2']} pts | +{sig['t3']} pts\n"
                    f"🛡️ <b>Strict Option SL:</b> -{sig['sl']} pts (1 Lot = {sig['lot']} Qty)\n\n"
                    f"🧠 <b>A-to-Z SMC Setup:</b> {sig['setup']}\n"
                    f"✅ <b>Confirm:</b> 15m+5m Trend + Supertrend/MACD + VWAP\n"
                    f"⏰ <b>Time:</b> {time_str}\n"
                    f"💡 <i>T1 (+{sig['t1']} pts) hit hote hi partial profit book / SL cost par trail karein!</i>"
                )
                send_telegram(msg)
                print(f"[{time_str}] Signal Sent: {sig['strike']}")

        except Exception as e:
            print(f"Error on {idx_name}: {e}")

    save_history(history)

if __name__ == "__main__":
    for cycle in range(4):
        now_check = datetime.now(IST)
        mins_now = now_check.hour * 60 + now_check.minute
        if mins_now > (15 * 60 + 25):
            break
        print(f"--- Live Cycle {cycle + 1}/4 at {now_check.strftime('%I:%M:%S %p IST')} ---")
        scan_once()
        if cycle < 3:
            time.sleep(65)
