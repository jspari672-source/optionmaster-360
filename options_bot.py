import os
import json
import time
import pyotp
import requests
import yfinance as yf
import pandas as pd
import numpy as np
from pathlib import Path
from datetime import datetime, timezone, timedelta
from SmartApi import SmartConnect

# ========================================================
# OPTIONMASTER 360 PRO SMC BOT (A-TO-Z COINPULSE 360 ENGINE)
# Setups: EMA 9/15 Cross/Bounce | SR(10) Breakout | Liquidity Sweep |
#         Bullish/Bearish Engulfing | FVG Retest | Fibo 50%-61.8% Golden Pocket
# ========================================================

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "option_state.json"
IST = timezone(timedelta(hours=5, minutes=30))

TELEGRAM_TOKEN = (os.environ.get("TELEGRAM_TOKEN") or "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas").strip()
CHAT_ID = (os.environ.get("CHAT_ID") or "8614440597").strip()

ANGEL_API_KEY = (os.environ.get("ANGEL_API_KEY") or "PWteqQyK").strip()
ANGEL_CLIENT_ID = (os.environ.get("ANGEL_CLIENT_ID") or "J53344693").strip()
ANGEL_PIN = (os.environ.get("ANGEL_PIN") or "50750").strip()
ANGEL_TOTP_SECRET = (os.environ.get("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

MIN_ACCURACY_SCORE = 8.5  # Strict 8.5/10 to 10/10 Pro Confirm Filter
COOLDOWN_MINUTES = 45     # Ek index par 45 min baad naya signal

INDICES = {
    "NIFTY": {"yf_symbol": "^NSEI", "exchange": "NFO", "step": 50},
    "BANKNIFTY": {"yf_symbol": "^NSEBANK", "exchange": "NFO", "step": 100},
    "SENSEX": {"yf_symbol": "^BSESN", "exchange": "BFO", "step": 100},
}


# ========================================================
# STATE & COOLDOWN MANAGEMENT
# ========================================================

def load_state():
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    default_state = {"date": today_str, "cooldowns": {}}
    if not STATE_FILE.exists():
        return default_state
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if data.get("date") != today_str:
            return default_state
        data.setdefault("cooldowns", {})
        return data
    except Exception:
        return default_state


def save_state(state):
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass


def is_in_cooldown(state, key):
    last_ts = state["cooldowns"].get(key)
    if last_ts is None:
        return False
    return (time.time() - last_ts) < (COOLDOWN_MINUTES * 60)


# ========================================================
# TELEGRAM & ANGEL ONE SMARTAPI
# ========================================================

def send_telegram(msg):
    print(msg)
    if not TELEGRAM_TOKEN or not CHAT_ID:
        print("Telegram credentials missing!")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": msg, "parse_mode": "Markdown"}
    try:
        r = requests.post(url, json=payload, timeout=15)
        print("Telegram Status:", r.status_code)
    except Exception as e:
        print("Telegram Error:", e)


def angel_login():
    try:
        smartApi = SmartConnect(api_key=ANGEL_API_KEY)
        totp = pyotp.TOTP(ANGEL_TOTP_SECRET).now()
        data = smartApi.generateSession(ANGEL_CLIENT_ID, ANGEL_PIN, totp)
        if data.get("status"):
            print("Angel One SmartAPI Login Successful!")
            return smartApi
        else:
            print("Angel One Login Failed:", data)
            return None
    except Exception as e:
        print("Angel One Login Error:", e)
        return None


def fetch_angel_scrip_master():
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    res = requests.get(url, timeout=30)
    return pd.DataFrame(res.json())


def find_live_options(smartApi, scrip_df, index_name, exchange, spot_price, direction):
    opt_df = scrip_df[
        (scrip_df["exch_seg"] == exchange) &
        (scrip_df["name"] == index_name) &
        (scrip_df["symbol"].str.endswith(direction))
    ].copy()

    if opt_df.empty:
        return None, None

    opt_df["expiry_dt"] = pd.to_datetime(opt_df["expiry"], format="%d%b%Y", errors="coerce")
    opt_df = opt_df.dropna(subset=["expiry_dt"])
    today = datetime.now(IST).date()
    opt_df = opt_df[opt_df["expiry_dt"].dt.date >= today]

    if opt_df.empty:
        return None, None

    nearest_expiry = opt_df["expiry_dt"].min()
    exp_df = opt_df[opt_df["expiry_dt"] == nearest_expiry].copy()
    exp_df["strike_val"] = exp_df["strike"].astype(float) / 100.0

    # Filter OTM/ATM strikes in 12% range for Low-Premium (Rs 5 - Rs 11.5)
    if direction == "CE":
        exp_df = exp_df[
            (exp_df["strike_val"] >= spot_price * 0.99) &
            (exp_df["strike_val"] <= spot_price * 1.12)
        ].copy()
    else:
        exp_df = exp_df[
            (exp_df["strike_val"] <= spot_price * 1.01) &
            (exp_df["strike_val"] >= spot_price * 0.88)
        ].copy()

    exp_df["dist"] = (exp_df["strike_val"] - spot_price).abs()
    exp_df = exp_df.sort_values("dist")

    low_prem_opt = None
    atm_opt = None

    for idx, (_, row) in enumerate(exp_df.iterrows()):
        token = str(row["token"])
        tsym = str(row["symbol"])
        strike_v = float(row["strike_val"])
        try:
            ltp_res = smartApi.ltpData(exchange, tsym, token)
            if ltp_res.get("status") and ltp_res.get("data"):
                ltp = float(ltp_res["data"]["ltp"])
                if idx == 0:
                    atm_opt = {"symbol": tsym, "strike": strike_v, "ltp": ltp}
                if 5.0 <= ltp <= 11.5 and low_prem_opt is None:
                    low_prem_opt = {"symbol": tsym, "strike": strike_v, "ltp": ltp}
            time.sleep(0.15)
        except Exception:
            continue

        if low_prem_opt and atm_opt:
            break

    return low_prem_opt, atm_opt


# ========================================================
# INDICATORS: EMA 9/15/50 + SR CHANNEL + MACD + SUPERTREND + ADX
# ========================================================

def compute_supertrend(df, period=10, multiplier=3.0):
    hl2 = (df["high"] + df["low"]) / 2.0
    atr = df["atr"]
    upper_basic = hl2 + (multiplier * atr)
    lower_basic = hl2 - (multiplier * atr)

    upper_band = upper_basic.copy()
    lower_band = lower_basic.copy()
    st_dir = pd.Series(1, index=df.index)

    for i in range(1, len(df)):
        if upper_basic.iloc[i] < upper_band.iloc[i - 1] or df["close"].iloc[i - 1] > upper_band.iloc[i - 1]:
            upper_band.iloc[i] = upper_basic.iloc[i]
        else:
            upper_band.iloc[i] = upper_band.iloc[i - 1]

        if lower_basic.iloc[i] > lower_band.iloc[i - 1] or df["close"].iloc[i - 1] < lower_band.iloc[i - 1]:
            lower_band.iloc[i] = lower_basic.iloc[i]
        else:
            lower_band.iloc[i] = lower_band.iloc[i - 1]

        if st_dir.iloc[i - 1] == 1:
            st_dir.iloc[i] = -1 if df["close"].iloc[i] < lower_band.iloc[i] else 1
        else:
            st_dir.iloc[i] = 1 if df["close"].iloc[i] > upper_band.iloc[i] else -1

    df["supertrend_dir"] = st_dir
    return df


def add_indicators(df):
    c = df["close"]

    # EMA 9, EMA 15 & EMA 50
    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    # SR Channel (10) & Liquidity Pool (20)
    df["res_channel"] = df["high"].rolling(10).max().shift(1)
    df["sup_channel"] = df["low"].rolling(10).min().shift(1)
    df["liq_high"] = df["high"].rolling(20).max().shift(1)
    df["liq_low"] = df["low"].rolling(20).min().shift(1)

    # MACD (12, 26, 9)
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()

    # RSI 14
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # ATR 14
    prev_c = c.shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_c).abs(),
        (df["low"] - prev_c).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()

    # Supertrend (10, 3)
    df = compute_supertrend(df, period=10, multiplier=3.0)

    # ADX 14
    up = df["high"].diff()
    dn = -df["low"].diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    pdi = 100 * pdm.ewm(alpha=1/14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    mdi = 100 * mdm.ewm(alpha=1/14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1/14, adjust=False).mean()

    return df


# ========================================================
# COINPULSE 360 A-TO-Z PRO SMC DETECTORS
# ========================================================

def ema_9_15_crossed(df, direction="LONG", lookback=5):
    for i in range(1, lookback + 1):
        cur = df.iloc[-i]
        prev = df.iloc[-i - 1]
        if direction == "LONG":
            if prev["ema9"] <= prev["ema15"] and cur["ema9"] > cur["ema15"]:
                return True
        else:
            if prev["ema9"] >= prev["ema15"] and cur["ema9"] < cur["ema15"]:
                return True
    return False


def detect_liquidity_sweep(df):
    """Operator SL Hunting / Fake-Out Reversal"""
    c1 = df.iloc[-1]
    c2 = df.iloc[-2]
    sup = c1["sup_channel"]
    res = c1["res_channel"]

    bull_sweep = (
        ((c1["low"] < sup and c1["close"] > sup) or (c2["low"] < sup and c2["close"] > sup))
        and c1["close"] > c1["open"]
    )
    bear_sweep = (
        ((c1["high"] > res and c1["close"] < res) or (c2["high"] > res and c2["close"] < res))
        and c1["close"] < c1["open"]
    )
    return bull_sweep, bear_sweep


def detect_engulfing(df):
    """Bullish & Bearish Engulfing (Institutional Order Block)"""
    c = df.iloc[-1]
    p = df.iloc[-2]
    p_body = abs(p["close"] - p["open"])
    c_body = abs(c["close"] - c["open"])
    if p_body <= 0:
        return False, False

    bull_engulf = (
        p["close"] < p["open"]
        and c["close"] > c["open"]
        and c["open"] <= p["close"]
        and c["close"] >= p["open"]
        and c_body >= (1.1 * p_body)
    )
    bear_engulf = (
        p["close"] > p["open"]
        and c["close"] < c["open"]
        and c["open"] >= p["close"]
        and c["close"] <= p["open"]
        and c_body >= (1.1 * p_body)
    )
    return bull_engulf, bear_engulf


def detect_fvg_retest(df):
    """Fair Value Gap (FVG) Imbalance Retest & Bounce"""
    c = df.iloc[-1]
    bull_fvg = False
    bear_fvg = False

    for idx in range(len(df) - 7, len(df) - 2):
        if idx < 2:
            continue
        c1_fvg = df.iloc[idx - 2]
        c3_fvg = df.iloc[idx]

        if c3_fvg["low"] > c1_fvg["high"]:
            gap_low = c1_fvg["high"]
            gap_high = c3_fvg["low"]
            if c["low"] <= gap_high and c["close"] > gap_low and c["close"] > c["open"]:
                bull_fvg = True

        if c3_fvg["high"] < c1_fvg["low"]:
            gap_high = c1_fvg["low"]
            gap_low = c3_fvg["high"]
            if c["high"] >= gap_low and c["close"] < gap_high and c["close"] < c["open"]:
                bear_fvg = True

    return bull_fvg, bear_fvg


def detect_fibo_golden_pocket(df):
    """Fibonacci 50% - 61.8% Golden Pocket Pullback"""
    recent = df.iloc[-25:-1]
    c = df.iloc[-1]
    swing_high = recent["high"].max()
    swing_low = recent["low"].min()
    swing_range = swing_high - swing_low
    if swing_range <= 0:
        return False, False

    fib_long_top = swing_high - (0.382 * swing_range)
    fib_long_bot = swing_high - (0.650 * swing_range)
    bull_fibo = (
        c["ema9"] > c["ema15"]
        and fib_long_bot <= c["low"] <= fib_long_top
        and c["close"] > c["open"]
        and c["close"] >= c["ema15"]
    )

    fib_short_bot = swing_low + (0.382 * swing_range)
    fib_short_top = swing_low + (0.650 * swing_range)
    bear_fibo = (
        c["ema9"] < c["ema15"]
        and fib_short_bot <= c["high"] <= fib_short_top
        and c["close"] < c["open"]
        and c["close"] <= c["ema15"]
    )

    return bull_fibo, bear_fibo


# ========================================================
# MAIN CONFIRMATION ENGINE (A-TO-Z SMC + LOW PREMIUM STRIKE)
# ========================================================

def analyze_index(smartApi, scrip_df, name, info):
    df = yf.download(info["yf_symbol"], period="5d", interval="15m", progress=False)
    if df is None or df.empty or len(df) < 55:
        print(f"{name}: Data insufficient.")
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df.columns = [str(col).lower() for col in df.columns]
    # Use completed candles (drop incomplete live forming candle if needed, keep latest closed)
    if len(df) > 60:
        df = df.iloc[:-1].reset_index(drop=True)

    df = add_indicators(df)
    c15 = df.iloc[-1]
    p15 = df.iloc[-2]

    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c15[k]) for k in req):
        return None

    spot = float(c15["close"])
    atr = float(c15["atr"])
    rsi = float(c15["rsi"])
    adx = float(c15["adx"])
    liq_high = float(c15["liq_high"])
    liq_low = float(c15["liq_low"])

    # 1. Anti-FOMO / Over-Extended Candle Filter
    c_range = c15["high"] - c15["low"]
    c_body = abs(c15["close"] - c15["open"])
    if c_range <= 0 or (c_body / c_range) < 0.30:
        print(f"{name} @ {spot:.2f}: Indecision/Doji candle skipped.")
        return None
    if c_body > (2.5 * atr):
        print(f"{name} @ {spot:.2f}: Over-extended FOMO candle skipped.")
        return None

    # 2. Classic Setups: EMA 9/15 Cross/Bounce + SR(10) Breakout
    ema_cross_long = ema_9_15_crossed(df, "LONG", lookback=5) and (c15["ema9"] > c15["ema15"])
    ema_cross_short = ema_9_15_crossed(df, "SHORT", lookback=5) and (c15["ema9"] < c15["ema15"])

    sr_break_long = (c15["close"] > c15["res_channel"]) and (p15["close"] <= p15["res_channel"])
    sr_break_short = (c15["close"] < c15["sup_channel"]) and (p15["close"] >= p15["sup_channel"])

    ema_push_long = (c15["ema9"] > c15["ema15"]) and (c15["close"] > c15["ema9"]) and (p15["close"] <= p15["ema9"])
    ema_push_short = (c15["ema9"] < c15["ema15"]) and (c15["close"] < c15["ema9"]) and (p15["close"] >= p15["ema9"])

    # 3. Pro SMC Setups: Sweep + Engulfing + FVG + Fibo 61.8%
    bull_sweep, bear_sweep = detect_liquidity_sweep(df)
    bull_engulf, bear_engulf = detect_engulfing(df)
    bull_fvg, bear_fvg = detect_fvg_retest(df)
    bull_fibo, bear_fibo = detect_fibo_golden_pocket(df)

    smc_long = bull_sweep or bull_engulf or bull_fvg or bull_fibo
    smc_short = bear_sweep or bear_engulf or bear_fvg or bear_fibo

    trigger_long = ema_cross_long or sr_break_long or ema_push_long or smc_long
    trigger_short = ema_cross_short or sr_break_short or ema_push_short or smc_short

    # 4. Trend & Momentum Confirmation (MACD + Supertrend + EMA 50 + ADX)
    macd_long = (c15["macd"] > c15["macd_sig"]) or bull_sweep or bull_engulf
    macd_short = (c15["macd"] < c15["macd_sig"]) or bear_sweep or bear_engulf

    trend_long = (c15["supertrend_dir"] == 1) or (c15["close"] > c15["ema50"]) or bull_sweep
    trend_short = (c15["supertrend_dir"] == -1) or (c15["close"] < c15["ema50"]) or bear_sweep

    adx_ok = (adx > 15.0) or bull_sweep or bear_sweep or bull_engulf or bear_engulf
    if not adx_ok:
        print(f"{name} @ {spot:.2f}: Sideways market (ADX={adx:.1f} < 15) skipped.")
        return None

    long_confirmed = (
        trigger_long
        and macd_long
        and trend_long
        and c15["close"] > c15["open"]
        and (40 <= rsi <= 74)
    )

    short_confirmed = (
        trigger_short
        and macd_short
        and trend_short
        and c15["close"] < c15["open"]
        and (26 <= rsi <= 60)
    )

    if not long_confirmed and not short_confirmed:
        print(f"{name} @ {spot:.2f}: Abhi koi A-to-Z confirm setup nahi bana (RSI={rsi:.1f}, ADX={adx:.1f}).")
        return None

    is_long = long_confirmed
    direction = "CE" if is_long else "PE"

    # Build Setup Labels & Calculate Strict Accuracy Score
    setups = []
    score = 7.5

    if (is_long and bull_sweep) or (not is_long and bear_sweep):
        setups.append("Liquidity Sweep (SL Hunt)")
        score += 1.0
    if (is_long and bull_engulf) or (not is_long and bear_engulf):
        setups.append("SMC Engulfing OrderBlock")
        score += 0.8
    if (is_long and bull_fvg) or (not is_long and bear_fvg):
        setups.append("FVG Imbalance Retest")
        score += 0.8
    if (is_long and bull_fibo) or (not is_long and bear_fibo):
        setups.append("Fibo 61.8% Golden Pocket")
        score += 0.8
    if (is_long and sr_break_long) or (not is_long and sr_break_short):
        setups.append("SR(10) Breakout")
        score += 0.6
    if (is_long and (ema_cross_long or ema_push_long)) or (not is_long and (ema_cross_short or ema_push_short)):
        setups.append("EMA 9/15 Cross/Bounce")
        score += 0.5

    if adx > 20:
        score += 0.5
    if (is_long and c15["supertrend_dir"] == 1 and spot > c15["ema50"]) or (not is_long and c15["supertrend_dir"] == -1 and spot < c15["ema50"]):
        score += 0.5

    score = min(round(score, 1), 10.0)

    if score < MIN_ACCURACY_SCORE:
        print(f"{name}: Setup mila ({' + '.join(setups)}) lekin score {score}/10 kam hai — skipped.")
        return None

    setup_text = " + ".join(setups)
    print(f"{name}: CONFIRMED SIGNAL ({direction}) | {setup_text} | Score: {score}/10")

    low_opt, atm_opt = find_live_options(
        smartApi, scrip_df, name, info["exchange"], spot, direction
    )

    if is_long:
        t1 = spot + (0.8 * atr)
        sl = spot - (0.7 * atr)
        action_label = "CALL BUY (CE)"
        icon = "🟢"
        sl_zone_info = f"Buyers SL ({liq_low:.1f}) safe | Target Liquidity ({liq_high:.1f})"
    else:
        t1 = spot - (0.8 * atr)
        sl = spot + (0.7 * atr)
        action_label = "PUT BUY (PE)"
        icon = "🔴"
        sl_zone_info = f"Sellers SL ({liq_high:.1f}) safe | Target Liquidity ({liq_low:.1f})"

    if low_opt:
        lp = low_opt["ltp"]
        low_block = (
            f"💎 *LOW PREMIUM OPTION (₹5–₹11.5 OTM):*\n"
            f"   📌 *Strike:* `{low_opt['symbol']}`\n"
            f"   🎯 *Live Entry:* *₹{lp:.2f}*\n"
            f"   ⚡ *Targets:* ₹{lp+4:.1f} → ₹{lp+6.5:.1f} → ₹{lp+9:.1f}\n"
            f"   🛡️ *Strict SL:* ₹{max(1.0, lp-2.5):.1f} (-2.5 pts)\n\n"
        )
    else:
        step = info["step"]
        approx_strike = round(spot / step) * step + (step * 4 if is_long else -step * 4)
        low_block = f"💎 *LOW PREMIUM OPTION:* `{name} {int(approx_strike)} {direction}` (₹6–₹10 range check karein)\n\n"

    atm_line = (
        f"⚖️ *ATM Reference:* `{atm_opt['symbol']}` @ *₹{atm_opt['ltp']:.2f}*\n"
        if atm_opt else ""
    )

    now_str = datetime.now(IST).strftime("%d-%m-%Y %I:%M %p IST")

    msg = (
        f"{icon} *OPTIONMASTER 360 PRO — CONFIRM SIGNAL ({score}/10)*\n\n"
        f"📊 *Index:* {name} | *Action:* *{action_label}*\n"
        f"⭐ *Accuracy:* *{score}/10* | ADX: {adx:.1f} | RSI: {rsi:.1f}\n\n"
        f"📐 *PRO SMC SETUP:*\n"
        f"   👉 *{setup_text}*\n\n"
        f"🔍 *LIQUIDITY ZONE:*\n"
        f"   👉 {sl_zone_info}\n\n"
        f"🎯 *Spot:* {spot:.2f} | ⚡ *T1:* {t1:.2f}
