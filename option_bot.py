import os
import time
import math
import logging
from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd
import requests
import pyotp
from SmartApi import SmartConnect

# ------------------------- CREDENTIALS (Angel One GitHub Secrets se) -------------------------
API_KEY = (os.getenv("ANGEL_API_KEY") or "").strip()
CLIENT_ID = (os.getenv("ANGEL_CLIENT_ID") or "").strip()
PASSWORD = (os.getenv("ANGEL_PASSWORD") or "").strip()
TOTP_SECRET = (os.getenv("ANGEL_TOTP_SECRET") or "").strip()

BOT_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

# ------------------------- STRATEGY & OPTION CONFIG -------------------------
MIN_OTM_PREMIUM = 5.0
MAX_OTM_PREMIUM = 12.5
IDEAL_OTM_PREMIUM = 6.5
MIN_OI = 50000
MIN_PRO_SCORE = 8.5
RISK_FREE = 0.07

IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 25
MAX_SESSION_SEC = 285

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)


def now_ist():
    return datetime.now(IST)


def is_market_hours(abhi):
    if abhi.weekday() >= 5:
        return False
    mins = abhi.hour * 60 + abhi.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


def send_telegram(message):
    print(message)
    if not BOT_TOKEN or not CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=10
        )
        logging.info("Telegram Sent Status: %s", r.status_code)
    except Exception as e:
        logging.error("Telegram Error: %s", e)


def login_angel_one():
    missing = [k for k, v in [
        ("ANGEL_API_KEY", API_KEY),
        ("ANGEL_CLIENT_ID", CLIENT_ID),
        ("ANGEL_PASSWORD", PASSWORD),
        ("ANGEL_TOTP_SECRET", TOTP_SECRET)
    ] if not v]
    if missing:
        raise RuntimeError(f"GitHub Secrets missing: {', '.join(missing)}")

    smart_api = SmartConnect(api_key=API_KEY)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    data = smart_api.generateSession(CLIENT_ID, PASSWORD, totp)
    if not data.get("status"):
        raise RuntimeError(f"Angel One Login Failed: {data.get('message')}")
    logging.info("Angel One Login Successful!")
    return smart_api


def load_nifty_options_master():
    logging.info("Angel One Nifty Option Scrip Master load ho raha hai...")
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    instruments = requests.get(url, timeout=25).json()
    df_inst = pd.DataFrame(instruments)
    nifty_opts = df_inst[
        (df_inst["name"] == "NIFTY") & (df_inst["instrumenttype"] == "OPTIDX")
    ].copy()
    nifty_opts["expiry_dt"] = pd.to_datetime(
        nifty_opts["expiry"], format="%d%b%Y", errors="coerce"
    )
    today_norm = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
    nearest_expiry = nifty_opts[nifty_opts["expiry_dt"] >= today_norm]["expiry_dt"].min()
    current_opts = nifty_opts[nifty_opts["expiry_dt"] == nearest_expiry].copy()
    current_opts["strike_num"] = current_opts["strike"].astype(float) / 100.0
    expiry_dt = nearest_expiry.to_pydatetime().replace(hour=15, minute=30, tzinfo=IST)
    logging.info("Nearest Expiry Loaded: %s", nearest_expiry.strftime("%d-%b-%Y"))
    return current_opts, nearest_expiry.strftime("%d-%b-%Y"), expiry_dt


# ------------------------- TOP INDICATORS -------------------------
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
    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema21"] = c.ewm(span=21, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    df["res_channel"] = df["high"].rolling(10).max().shift(1)
    df["sup_channel"] = df["low"].rolling(10).min().shift(1)
    df["liq_high"] = df["high"].rolling(20).max().shift(1)
    df["liq_low"] = df["low"].rolling(20).min().shift(1)

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_sig"]

    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    prev_c = c.shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_c).abs(),
        (df["low"] - prev_c).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()

    df = compute_supertrend(df, period=10, multiplier=3.0)

    up = df["high"].diff()
    dn = -df["low"].diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / df["atr"].replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1 / 14, adjust=False).mean()

    # Bollinger Bands (20, 2) for volatility squeeze / breakout confirmation
    bb_mid = c.rolling(20).mean()
    bb_std = c.rolling(20).std()
    df["bb_upper"] = bb_mid + 2 * bb_std
    df["bb_lower"] = bb_mid - 2 * bb_std
    return df


# ------------------------- A-TO-Z SMC SETUPS -------------------------
def ema_9_15_crossed(df, direction="LONG", lookback=4):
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
    c1, c2 = df.iloc[-1], df.iloc[-2]
    sup, res = c1["sup_channel"], c1["res_channel"]
    bull_sweep = ((c1["low"] < sup and c1["close"] > sup) or (c2["low"] < sup and c2["close"] > sup)) and c1["close"] > c1["open"]
    bear_sweep = ((c1["high"] > res and c1["close"] < res) or (c2["high"] > res and c2["close"] < res)) and c1["close"] < c1["open"]
    return bull_sweep, bear_sweep


def detect_engulfing(df):
    c, p = df.iloc[-1], df.iloc[-2]
    p_body, c_body = abs(p["close"] - p["open"]), abs(c["close"] - c["open"])
    if p_body <= 0:
        return False, False
    bull_engulf = p["close"] < p["open"] and c["close"] > c["open"] and c["open"] <= p["close"] and c["close"] >= p["open"] and c_body >= 1.1 * p_body
    bear_engulf = p["close"] > p["open"] and c["close"] < c["open"] and c["open"] >= p["close"] and c["close"] <= p["open"] and c_body >= 1.1 * p_body
    return bull_engulf, bear_engulf


def detect_fvg_retest(df):
    c = df.iloc[-1]
    bull_fvg, bear_fvg = False, False
    for idx in range(len(df) - 7, len(df) - 2):
        if idx < 2:
            continue
        c1_fvg, c3_fvg = df.iloc[idx - 2], df.iloc[idx]
        if c3_fvg["low"] > c1_fvg["high"]:
            if c["low"] <= c3_fvg["low"] and c["close"] > c1_fvg["high"] and c["close"] > c["open"]:
                bull_fvg = True
        if c3_fvg["high"] < c1_fvg["low"]:
            if c["high"] >= c3_fvg["high"] and c["close"] < c1_fvg["low"] and c["close"] < c["open"]:
                bear_fvg = True
    return bull_fvg, bear_fvg


def detect_fibo_golden_pocket(df):
    recent = df.iloc[-25:-1]
    c = df.iloc[-1]
    swing_high, swing_low = recent["high"].max(), recent["low"].min()
    rng = swing_high - swing_low
    if rng <= 0:
        return False, False
    bull_fibo = c["ema9"] > c["ema15"] and (swing_high - 0.65 * rng) <= c["low"] <= (swing_high - 0.382 * rng) and c["close"] > c["open"] and c["close"] >= c["ema15"]
    bear_fibo = c["ema9"] < c["ema15"] and (swing_low + 0.382 * rng) <= c["high"] <= (swing_low + 0.65 * rng) and c["close"] < c["open"] and c["close"] <= c["ema15"]
    return bull_fibo, bear_fibo


# ------------------------- A-TO-Z OPTION GREEKS & STRIKE ENGINE -------------------------
def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _npdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bs_price_and_greeks(S, K, T, sigma, opt):
    if T <= 0 or sigma <= 0:
        intrinsic = max(0.0, (S - K) if opt == "CE" else (K - S))
        return intrinsic, (1.0 if intrinsic > 0 else 0.0), 0.0, 0.0
    sqrtT = math.sqrt(T)
    d1 = (math.log(S / K) + (RISK_FREE + 0.5 * sigma ** 2) * T) / (sigma * sqrtT)
    d2 = d1 - sigma * sqrtT
    if opt == "CE":
        price = S * _ncdf(d1) - K * math.exp(-RISK_FREE * T) * _ncdf(d2)
        delta = _ncdf(d1)
    else:
        price = K * math.exp(-RISK_FREE * T) * _ncdf(-d2) - S * _ncdf(-d1)
        delta = _ncdf(d1) - 1.0
    gamma = _npdf(d1) / (S * sigma * sqrtT)
    theta_day = -(S * _npdf(d1) * sigma) / (2.0 * sqrtT * 365.0)
    return price, abs(delta), gamma, theta_day


def implied_vol(price, S, K, T, opt):
    lo, hi = 0.03, 3.5
    if bs_price_and_greeks(S, K, T, hi, opt)[0] < price or bs_price_and_greeks(S, K, T, lo, opt)[0] > price:
        return 0.22
    for _ in range(50):
        mid = (lo + hi) / 2.0
        if bs_price_and_greeks(S, K, T, mid, opt)[0] < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def scan_full_option_chain(smart_api, current_opts, nifty_ltp, opt_type):
    """
    Ek hi scan mein OTM (Low Premium Rs 5-12.5), ATM (High Premium), aur ITM (High Premium)
    teeno strikes + live PCR nikalta hai.
    """
    atm_strike = round(nifty_ltp / 50) * 50
    itm_strike = (atm_strike - 100) if opt_type == "CE" else (atm_strike + 100)

    sub = current_opts[
        (current_opts["strike_num"] >= atm_strike - 2200) &
        (current_opts["strike_num"] <= atm_strike + 2200)
    ]
    tokens = sub["token"].tolist()
    info = {
        str(r["token"]): {"symbol": r["symbol"], "strike": int(r["strike_num"]), "opt": r["symbol"][-2:]}
        for _, r in sub.iterrows()
    }

    quotes_by_strike = {}
    otm_matches = []
    ce_oi_sum = 0
    pe_oi_sum = 0

    for i in range(0, len(tokens), 50):
        chunk = tokens[i:i + 50]
        try:
            time.sleep(0.45)
            res = smart_api.getMarketData("FULL", {"NFO": chunk})
            for q in (res.get("data") or {}).get("fetched", []):
                tok = str(q.get("symbolToken"))
                ltp = float(q.get("ltp") or 0)
                oi = int(q.get("opnInterest") or 0)
                if tok not in info or ltp <= 0:
                    continue
                item = {**info[tok], "ltp": round(ltp, 2), "oi": oi}

                if abs(item["strike"] - atm_strike) <= 600:
                    if item["opt"] == "CE":
                        ce_oi_sum += oi
                    else:
                        pe_oi_sum += oi

                if item["opt"] == opt_type:
                    quotes_by_strike[item["strike"]] = item
                    is_otm = (item["strike"] > atm_strike) if opt_type == "CE" else (item["strike"] < atm_strike)
                    if is_otm and MIN_OTM_PREMIUM <= ltp <= MAX_OTM_PREMIUM and oi >= MIN_OI:
                        item["diff"] = abs(ltp - IDEAL_OTM_PREMIUM)
                        otm_matches.append(item)
        except Exception as e:
            logging.warning("Bulk chain wait: %s", e)

    pcr = round(pe_oi_sum / ce_oi_sum, 2) if ce_oi_sum > 0 else 1.0

    otm_q = None
    if otm_matches:
        otm_matches.sort(key=lambda x: (round(x["diff"], 1), -x["oi"]))
        otm_q = otm_matches[0]

    atm_q = quotes_by_strike.get(atm_strike)
    itm_q = quotes_by_strike.get(itm_strike)

    if not (otm_q or atm_q or itm_q):
        return None, pcr

    return {"OTM": otm_q, "ATM": atm_q, "ITM": itm_q}, pcr


def project_option_strike(quote, spot, atr, is_long, opt_type, expiry_dt, floor_pts):
    """Har strike ke liye Greeks (Delta, Gamma, Theta, IV) + T1/T2/T3 points aur SL calculate karta hai."""
    if not quote:
        return None
    entry = quote["ltp"]
    K = float(quote["strike"])
    d = 1 if is_long else -1
    T_now = max((expiry_dt - now_ist()).total_seconds(), 300) / (365.0 * 24 * 3600)

    iv = implied_vol(entry, spot, K, T_now, opt_type)
    _, delta, gamma, theta_day = bs_price_and_greeks(spot, K, T_now, iv, opt_type)

    m1 = max(atr * 2.0, 30.0)
    m2 = max(atr * 3.5, 55.0)
    m3 = max(atr * 5.0, 85.0)

    t1_raw = bs_price_and_greeks(spot + d * m1, K, max(T_now - 900 / 31536000, 1e-5), iv, opt_type)[0]
    t2_raw = bs_price_and_greeks(spot + d * m2, K, max(T_now - 1800 / 31536000, 1e-5), iv, opt_type)[0]
    t3_raw = bs_price_and_greeks(spot + d * m3, K, max(T_now - 2700 / 31536000, 1e-5), iv, opt_type)[0]

    p1 = max(round(t1_raw - entry, 1), floor_pts[0])
    p2 = max(round(t2_raw - entry, 1), floor_pts[1])
    p3 = max(round(t3_raw - entry, 1), floor_pts[2])

    sl_pts = max(round(entry * 0.30, 1), 1.8) if entry <= 25 else max(round(entry * 0.12, 1), 10.0)
    sl_price = max(round(entry - sl_pts, 1), 1.0)

    return {
        "symbol": quote["symbol"],
        "oi": quote["oi"],
        "entry": entry,
        "sl": sl_price,
        "sl_pts": sl_pts,
        "t1": round(entry + p1, 1), "p1": p1,
        "t2": round(entry + p2, 1), "p2": p2,
        "t3": round(entry + p3, 1), "p3": p3,
        "delta": round(delta, 2),
        "gamma": round(gamma, 4),
        "theta": round(theta_day, 2),
        "iv": round(iv * 100, 1),
        "spot_t2": round(spot + d * m2, 1),
    }


# ------------------------- MULTI-TIMEFRAME PRO ENGINE -------------------------
def fetch_candles(smart_api, interval, days):
    abhi = now_ist()
    try:
        res = smart_api.getCandleData({
            "exchange": "NSE",
            "symboltoken": "99926000",
            "interval": interval,
            "fromdate": (abhi - timedelta(days=days)).strftime("%Y-%m-%d 09:15"),
            "todate": abhi.strftime("%Y-%m-%d %H:%M")
        })
    except Exception as e:
        logging.warning("Candle API wait: %s", e)
        time.sleep(2.0)
        return None
    if not res or not res.get("status") or not res.get("data"):
        return None
    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)
    return df


def analyze_nifty_pro_smc(smart_api):
    df3_raw = fetch_candles(smart_api, "THREE_MINUTE", 3)
    if df3_raw is None or len(df3_raw) < 60:
        return None, None

    df15_raw = fetch_candles(smart_api, "FIFTEEN_MINUTE", 5)
    htf_trend = 0
    if df15_raw is not None and len(df15_raw) > 30:
        df15 = add_indicators(df15_raw.iloc[:-1].reset_index(drop=True))
        h = df15.iloc[-1]
        if not pd.isna(h["ema21"]):
            htf_trend = 1 if (h["ema9"] > h["ema21"] and h["supertrend_dir"] == 1) else (-1 if (h["ema9"] < h["ema21"] and h["supertrend_dir"] == -1) else 0)

    live_spot = round(float(df3_raw.iloc[-1]["close"]), 2)
    df_closed = add_indicators(df3_raw.iloc[:-1].reset_index(drop=True))
    c, p, live_c = df_closed.iloc[-1], df_closed.iloc[-2], df3_raw.iloc[-1]

    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd", "macd_sig", "macd_hist", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c[k]) for k in req):
        return None, live_spot

    c_range = c["high"] - c["low"]
    c_body = abs(c["close"] - c["open"])
    if c_range <= 0 or (c_body / c_range) < 0.32 or c_body > (2.0 * c["atr"]):
        return None, live_spot

    ema_cross_long = ema_9_15_crossed(df_closed, "LONG", 4) and (c["ema9"] > c["ema15"])
    ema_cross_short = ema_9_15_crossed(df_closed, "SHORT", 4) and (c["ema9"] < c["ema15"])
    sr_break_long = (c["close"] > c["res_channel"]) and (p["close"] <= p["res_channel"])
    sr_break_short = (c["close"] < c["sup_channel"]) and (p["close"] >= p["sup_channel"])
    ema_push_long = (c["ema9"] > c["ema15"]) and (c["close"] > c["ema9"]) and (p["close"] <= p["ema9"])
    ema_push_short = (c["ema9"] < c["ema15"]) and (c["close"] < c["ema9"]) and (p["close"] >= p["ema9"])

    bull_sweep, bear_sweep = detect_liquidity_sweep(df_closed)
    bull_engulf, bear_engulf = detect_engulfing(df_closed)
    bull_fvg, bear_fvg = detect_fvg_retest(df_closed)
    bull_fibo, bear_fibo = detect_fibo_golden_pocket(df_closed)

    smc_long = bull_sweep or bull_engulf or bull_fvg or bull_fibo
    smc_short = bear_sweep or bear_engulf or bear_fvg or bear_fibo

    trigger_long = ema_cross_long or sr_break_long or ema_push_long or smc_long
    trigger_short = ema_cross_short or sr_break_short or ema_push_short or smc_short

    macd_long = ((c["macd"] > c["macd_sig"]) and (c["macd_hist"] >= p["macd_hist"])) or bull_sweep or bull_engulf
    macd_short = ((c["macd"] < c["macd_sig"]) and (c["macd_hist"] <= p["macd_hist"])) or bear_sweep or bear_engulf
    trend_long = (c["supertrend_dir"] == 1) or (c["close"] > c["ema50"]) or bull_sweep
    trend_short = (c["supertrend_dir"] == -1) or (c["close"] < c["ema50"]) or bear_sweep

    if c["adx"] <= 16.5 and not (bull_sweep or bear_sweep or bull_engulf or bear_engulf):
        return None, live_spot

    live_ok_long = live_c["close"] >= (c["close"] - 0.35 * c["atr"])
    live_ok_short = live_c["close"] <= (c["close"] + 0.35 * c["atr"])

    long_confirmed = trigger_long and macd_long and trend_long and live_ok_long and c["close"] > c["open"] and (42 <= c["rsi"] <= 73)
    short_confirmed = trigger_short and macd_short and trend_short and live_ok_short and c["close"] < c["open"] and (27 <= c["rsi"] <= 58)

    if not long_confirmed and not short_confirmed:
        return None, live_spot

    is_long = long_confirmed
    setups = []
    score = 8.2
    if is_long:
        if htf_trend == 1:
            setups.append("15m Trend Align")
            score += 0.4
        if bull_sweep:
            setups.append("Liquidity Sweep")
            score += 0.5
        if bull_engulf:
            setups.append("SMC Engulfing OB")
            score += 0.4
        if bull_fvg:
            setups.append("FVG Retest")
            score += 0.4
        if bull_fibo:
            setups.append("Fibo 61.8% Pocket")
            score += 0.4
        if ema_cross_long or ema_push_long:
            setups.append("EMA 9/15 Cross")
            score += 0.3
        if sr_break_long:
            setups.append("SR(10) Breakout")
            score += 0.3
    else:
        if htf_trend == -1:
            setups.append("15m Trend Align")
            score += 0.4
        if bear_sweep:
            setups.append("Liquidity Sweep")
            score += 0.5
        if bear_engulf:
            setups.append("SMC Engulfing OB")
            score += 0.4
        if bear_fvg:
            setups.append("FVG Retest")
            score += 0.4
        if bear_fibo:
            setups.append("Fibo 61.8% Pocket")
            score += 0.4
        if ema_cross_short or ema_push_short:
            setups.append("EMA 9/15 Cross")
            score += 0.3
        if sr_break_short:
            setups.append("SR(10) Breakout")
            score += 0.3

    if c["adx"] >= 21:
        score += 0.3
    accuracy = min(round(score, 1), 9.9)

    if accuracy < MIN_PRO_SCORE:
        return None, live_spot

    return {
        "is_long": is_long,
        "buy_opt": "CE" if is_long else "PE",
        "sell_opt": "PE" if is_long else "CE",
        "accuracy": accuracy,
        "setup_text": " + ".join(setups[:3]),
        "nifty_spot": live_spot,
        "atr": round(float(c["atr"]), 2),
        "adx": round(float(c["adx"]), 1),
        "rsi": round(float(c["rsi"]), 1),
        "htf_text": "Bullish" if htf_trend == 1 else ("Bearish" if htf_trend == -1 else "Neutral")
    }, live_spot


# ------------------------- TELEGRAM MESSAGE FORMATTER -------------------------
def format_option_card(tag, p):
    if not p:
        return f"• <b>{tag}:</b> Strike unavailable"
    return (
        f"🔹 <b>{tag}</b> | <code>{p['symbol']}</code> (OI: {p['oi']:,})\n"
        f"   💰 Entry: <b>Rs {p['entry']}</b> | 🛡️ SL: Rs {p['sl']} (-{p['sl_pts']})\n"
        f"   🎯 T1: Rs {p['t1']} (<b>+{p['p1']} pts</b>) | T2: Rs {p['t2']} (<b>+{p['p2']} pts</b>) | T3: Rs {p['t3']} (<b>+{p['p3']} pts</b>)\n"
        f"   🧠 Delta: {p['delta']} | Gamma: {p['gamma']} | Theta: {p['theta']}/day | IV: {p['iv']}%"
    )


def build_alert_message(sig, buy_projs, sell_raw, pcr, expiry_str, abhi):
    is_long = sig["is_long"]
    icon = "🟢" if is_long else "🔴"
    buy_dir = "BUY CALL (CE) — BULLISH" if is_long else "BUY PUT (PE) — BEARISH"
    sell_dir = "SELL PUT (PE)" if is_long else "SELL CALL (CE)"

    ref_t2 = (buy_projs.get("OTM") or buy_projs.get("ATM") or buy_projs.get("ITM"))["spot_t2"]

    lines = [
        f"{icon} <b>PRO A-TO-Z NIFTY SNIPER ({sig['accuracy']}/10)</b>",
        f"🔥 <b>CONFIRM SIGNAL: {buy_dir}</b>",
        f"📊 Spot: <b>{sig['nifty_spot']}</b> -> Projected Spot: <b>{ref_t2}</b>",
        f"📈 15m: {sig['htf_text']} | PCR: {pcr} | ADX: {sig['adx']} | RSI: {sig['rsi']} | Exp: {expiry_str}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"🚀 <b>1. OPTION BUY ({sig['buy_opt']}) — LOW & HIGH PREMIUMS:</b>",
        format_option_card("OTM LOW-PREM (Rs 5-12)", buy_projs.get("OTM")),
        format_option_card("ATM HIGH-PREM (0-pt)", buy_projs.get("ATM")),
        format_option_card("ITM HIGH-PREM (100-pt)", buy_projs.get("ITM")),
    ]

    if sell_raw:
        lines.append("━━━━━━━━━━━━━━━━━━━━")
        lines.append(f"🛡️ <b>2. OPTION SELL ({sell_dir}) — THETA DECAY:</b>")
        for k, lbl in [("OTM", "OTM Low"), ("ATM", "ATM High"), ("ITM", "ITM High")]:
            sq = sell_raw.get(k)
            if sq:
                s_sl = round(sq["ltp"] * 1.30, 1)
                s_t = max(round(sq["ltp"] * 0.50, 1), 1.0)
                lines.append(f"🔸 <b>{lbl}:</b> <code>{sq['symbol']}</code> @ <b>Rs {sq['ltp']}</b> (SL Rs {s_sl} -> Tgt Rs {s_t})")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━",
        f"📐 <b>Advance SMC Setup:</b> {sig['setup_text']}",
        "✅ <b>Confirm:</b> 15m + 3m EMA + Supertrend + MACD Hist + RSI + ADX",
        f"⏰ {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}",
        "💡 <i>Black-Scholes + Greeks estimate hai; T1 hit hote hi SL entry par trail karein.</i>"
    ])
    return "\n".join(lines)


# ------------------------- MAIN RUNNER -------------------------
def run_bot():
    abhi = now_ist()
    if not is_market_hours(abhi):
        logging.info("Market closed (09:15 AM - 03:30 PM Mon-Fri).")
        return

    smart_api = login_angel_one()
    current_opts, expiry_str, expiry_dt = load_nifty_options_master()

    logging.info("Pro A-to-Z NIFTY Sniper Online | Expiry: %s", expiry_str)

    start_ts = time.time()
    last_signal_key = None

    while (time.time() - start_ts) < MAX_SESSION_SEC:
        abhi = now_ist()
        if not is_market_hours(abhi):
            break

        sig, live_spot = analyze_nifty_pro_smc(smart_api)
        if sig:
            sig_key = f"{sig['buy_opt']}_{sig['setup_text']}"
            if sig_key != last_signal_key:
                buy_raw, pcr = scan_full_option_chain(
                    smart_api, current_opts, sig["nifty_spot"], sig["buy_opt"]
                )
                if buy_raw:
                    buy_projs = {
                        "OTM": project_option_strike(buy_raw.get("OTM"), sig["nifty_spot"], sig["atr"], sig["is_long"], sig["buy_opt"], expiry_dt, (3.5, 8.5, 14.0)),
                        "ATM": project_option_strike(buy_raw.get("ATM"), sig["nifty_spot"], sig["atr"], sig["is_long"], sig["buy_opt"], expiry_dt, (14.0, 26.0, 42.0)),
                        "ITM": project_option_strike(buy_raw.get("ITM"), sig["nifty_spot"], sig["atr"], sig["is_long"], sig["buy_opt"], expiry_dt, (18.0, 34.0, 52.0)),
                    }
                    sell_raw, _ = scan_full_option_chain(
                        smart_api, current_opts, sig["nifty_spot"], sig["sell_opt"]
                    )
                    msg = build_alert_message(sig, buy_projs, sell_raw, pcr, expiry_str, abhi)
                    send_telegram(msg)
                    last_signal_key = sig_key
        else:
            logging.info("NIFTY Spot %s — Scanning 15m + 3m Pro A-to-Z SMC...", live_spot)

        time.sleep(SCAN_INTERVAL_SEC)

    logging.info("Scan cycle completed cleanly.")


if __name__ == "__main__":
    run_bot()
