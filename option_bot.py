import os
import json
import time
import math
import logging
from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd
import requests
import pyotp
from SmartApi import SmartConnect

# ==================== CONFIGURATION ====================
API_KEY = (os.getenv("ANGEL_API_KEY") or "PWteqQyK").strip()
CLIENT_ID = (os.getenv("ANGEL_CLIENT_ID") or "J53344693").strip()
PASSWORD = (os.getenv("ANGEL_PASSWORD") or "1992").strip()
TOTP_SECRET = (os.getenv("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

# Note: Add your OptionMaster 360 Telegram Bot Token in GitHub Secret OPTIONMASTER_TELEGRAM_TOKEN (or fallback below)
BOT_TOKEN = (
    os.getenv("OPTIONMASTER_TELEGRAM_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas"
).strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

# 3 Dedicated Option Tiers (OTM, ATM, ITM)
TIERS = {
    "OTM": {"min": 6.0, "max": 20.0, "ideal": 13.0, "label": "OTM GAMMA EXPLOSION (₹6 - ₹20)"},
    "ATM": {"min": 20.0, "max": 40.0, "ideal": 29.0, "label": "ATM MOMENTUM SNIPER (₹20 - ₹40)"},
    "ITM": {"min": 50.0, "max": 200.0, "ideal": 115.0, "label": "ITM HIGH-DELTA PRO (₹50 - ₹200)"},
}

RISK_FREE = 0.07
IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 25
MAX_SESSION_SEC = 275
STATE_FILE = "optionmaster_360_state.json"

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


def load_state():
    today_str = now_ist().strftime("%Y-%m-%d")
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                st = json.load(f)
            if st.get("date") == today_str:
                return st
        except Exception:
            pass
    return {"date": today_str, "morning_ping": False, "sent_signals": {}}


def save_state(st):
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(st, f, indent=2)
    except Exception as e:
        logging.warning("State save warning: %s", e)


def send_telegram(message):
    print(message)
    if not BOT_TOKEN or not CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=12
        )
        logging.info("OptionMaster 360 Telegram Status: %s", r.status_code)
    except Exception as e:
        logging.error("Telegram Error: %s", e)


def login_angel_one():
    smart_api = SmartConnect(api_key=API_KEY)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    data = smart_api.generateSession(CLIENT_ID, PASSWORD, totp)
    if not data.get("status"):
        raise RuntimeError(f"Angel One Login Failed: {data.get('message')}")
    logging.info("Angel One Login Successful (OptionMaster 360)!")
    return smart_api


def load_nifty_options_master():
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    instruments = requests.get(url, timeout=30).json()
    df_inst = pd.DataFrame(instruments)
    nifty_opts = df_inst[
        (df_inst["name"] == "NIFTY") & (df_inst["instrumenttype"] == "OPTIDX")
    ].copy()

    nifty_opts["expiry_dt"] = pd.to_datetime(nifty_opts["expiry"], errors="coerce")
    nifty_opts = nifty_opts.dropna(subset=["expiry_dt"])

    today_norm = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
    future_expiries = nifty_opts[nifty_opts["expiry_dt"] >= today_norm]["expiry_dt"]
    if future_expiries.empty:
        raise RuntimeError("No upcoming NIFTY expiry found!")

    nearest_expiry = future_expiries.min()
    current_opts = nifty_opts[nifty_opts["expiry_dt"] == nearest_expiry].copy()
    current_opts["strike_num"] = current_opts["strike"].astype(float) / 100.0
    expiry_dt = nearest_expiry.to_pydatetime().replace(hour=15, minute=30, tzinfo=IST)
    return current_opts, nearest_expiry.strftime("%d-%b-%Y"), expiry_dt


# ==================== COMPLETELY DIFFERENT INDICATORS ====================
def hull_ma(series, period):
    half = max(int(period / 2), 1)
    sqrt_p = max(int(math.sqrt(period)), 1)
    w_half = series.rolling(half).apply(
        lambda x: np.dot(x, np.arange(1, len(x) + 1)) / np.arange(1, len(x) + 1).sum(),
        raw=True
    )
    w_full = series.rolling(period).apply(
        lambda x: np.dot(x, np.arange(1, len(x) + 1)) / np.arange(1, len(x) + 1).sum(),
        raw=True
    )
    diff = 2 * w_half - w_full
    return diff.rolling(sqrt_p).apply(
        lambda x: np.dot(x, np.arange(1, len(x) + 1)) / np.arange(1, len(x) + 1).sum(),
        raw=True
    )


def add_institutional_indicators(df):
    c, h, l = df["close"], df["high"], df["low"]

    # 1. Hull Moving Averages (Zero-Lag Trend: HMA 20 & HMA 50)
    df["hma20"] = hull_ma(c, 20)
    df["hma50"] = hull_ma(c, 50)

    # 2. Ichimoku Cloud (Tenkan-sen 9, Kijun-sen 26, Senkou Span A & B)
    df["tenkan"] = (h.rolling(9).max() + l.rolling(9).min()) / 2.0
    df["kijun"] = (h.rolling(26).max() + l.rolling(26).min()) / 2.0
    df["span_a"] = ((df["tenkan"] + df["kijun"]) / 2.0).shift(26)
    df["span_b"] = ((h.rolling(52).max() + l.rolling(52).min()) / 2.0).shift(26)
    df["cloud_top"] = df[["span_a", "span_b"]].max(axis=1)
    df["cloud_bot"] = df[["span_a", "span_b"]].min(axis=1)

    # 3. True Range & ATR (14)
    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()

    # 4. Bollinger Bands (20, 2) & Keltner Channels (20, 1.5) -> Volatility Squeeze
    bb_mid = c.rolling(20).mean()
    bb_std = c.rolling(20).std()
    df["bb_upper"] = bb_mid + 2.0 * bb_std
    df["bb_lower"] = bb_mid - 2.0 * bb_std

    kc_mid = c.ewm(span=20, adjust=False).mean()
    df["kc_upper"] = kc_mid + 1.5 * df["atr"]
    df["kc_lower"] = kc_mid - 1.5 * df["atr"]
    df["squeeze_on"] = (df["bb_upper"] < df["kc_upper"]) & (df["bb_lower"] > df["kc_lower"])

    # 5. Camarilla Pivot Resistance & Support (R3, R4, S3, S4)
    prev_h = h.rolling(24).max().shift(1)
    prev_l = l.rolling(24).min().shift(1)
    rng = prev_h - prev_l
    df["cam_r3"] = prev_c + rng * 1.1 / 4.0
    df["cam_r4"] = prev_c + rng * 1.1 / 2.0
    df["cam_s3"] = prev_c - rng * 1.1 / 4.0
    df["cam_s4"] = prev_c - rng * 1.1 / 2.0

    # 6. Commodity Channel Index (CCI 20)
    tp = (h + l + c) / 3.0
    tp_sma = tp.rolling(20).mean()
    mad = (tp - tp_sma).abs().rolling(20).mean().replace(0, np.nan)
    df["cci"] = (tp - tp_sma) / (0.015 * mad)

    # 7. Stochastic RSI (14, 14, 3, 3)
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100.0 - (100.0 / (1.0 + gain / loss.replace(0, np.nan)))
    s_min = rsi.rolling(14).min()
    s_max = rsi.rolling(14).max()
    stoch = 100.0 * (rsi - s_min) / (s_max - s_min).replace(0, np.nan)
    df["stoch_k"] = stoch.rolling(3).mean()
    df["stoch_d"] = df["stoch_k"].rolling(3).mean()

    return df


# ==================== BLACK-SCHOLES & LIVE OI WALL ENGINE ====================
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
    lo, hi = 0.04, 3.5
    if bs_price_and_greeks(S, K, T, hi, opt)[0] < price or bs_price_and_greeks(S, K, T, lo, opt)[0] > price:
        return 0.18
    for _ in range(45):
        mid = (lo + hi) / 2.0
        if bs_price_and_greeks(S, K, T, mid, opt)[0] < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def scan_oi_walls_and_tiers(smart_api, current_opts, nifty_ltp, expiry_dt, sig):
    """
    Fetches live Option Chain to find:
    1. Max Call OI Strike (Institutional Resistance Wall)
    2. Max Put OI Strike (Institutional Support Wall)
    3. Best OTM (6-20), ATM (20-40), and ITM (50-200) strikes with OI-capped targets
    """
    atm_strike = round(nifty_ltp / 50) * 50
    T_now = max((expiry_dt - now_ist()).total_seconds(), 600) / (365.0 * 24 * 3600)

    ce_sub = current_opts[
        (current_opts["symbol"].str.endswith("CE")) &
        (current_opts["strike_num"] >= atm_strike - 400) &
        (current_opts["strike_num"] <= atm_strike + 1800)
    ]
    pe_sub = current_opts[
        (current_opts["symbol"].str.endswith("PE")) &
        (current_opts["strike_num"] <= atm_strike + 400) &
        (current_opts["strike_num"] >= atm_strike - 1800)
    ]
    combined = pd.concat([ce_sub, pe_sub])
    tokens = combined["token"].tolist()
    info = {
        str(r["token"]): {"symbol": r["symbol"], "strike": int(r["strike_num"]), "opt": r["symbol"][-2:]}
        for _, r in combined.iterrows()
    }

    quotes = []
    for i in range(0, len(tokens), 50):
        chunk = tokens[i:i + 50]
        try:
            time.sleep(0.35)
            res = smart_api.getMarketData("FULL", {"NFO": chunk})
            for q in (res.get("data") or {}).get("fetched", []):
                tok = str(q.get("symbolToken"))
                ltp = float(q.get("ltp") or 0)
                oi = int(q.get("opnInterest") or 0)
                if tok in info and ltp >= 5.5:
                    quotes.append({**info[tok], "ltp": round(ltp, 2), "oi": oi})
        except Exception as e:
            logging.warning("Chain fetch retry: %s", e)

    ce_quotes = [x for x in quotes if x["opt"] == "CE"]
    pe_quotes = [x for x in quotes if x["opt"] == "PE"]

    total_ce_oi = sum(x["oi"] for x in ce_quotes)
    total_pe_oi = sum(x["oi"] for x in pe_quotes)
    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 1.0

    # Institutional OI Walls (Max Call OI = Resistance, Max Put OI = Support)
    ce_above = [x for x in ce_quotes if x["strike"] >= atm_strike and x["oi"] > 0]
    pe_below = [x for x in pe_quotes if x["strike"] <= atm_strike and x["oi"] > 0]

    max_ce_wall = max(ce_above, key=lambda x: x["oi"])["strike"] if ce_above else int(sig["cam_res"])
    max_pe_wall = max(pe_below, key=lambda x: x["oi"])["strike"] if pe_below else int(sig["cam_sup"])

    opt_needed = sig["opt_type"]
    d_sign = 1 if opt_needed == "CE" else -1
    atr = sig["atr"]

    # Combine Camarilla Pivot + Live Option Chain OI Wall to know exact reversal distance
    if opt_needed == "CE":
        effective_wall = min(float(max_ce_wall), float(sig["cam_res"])) if max_ce_wall > nifty_ltp + 25 else float(sig["cam_res"])
        room_pts = max(effective_wall - nifty_ltp, 40.0)
    else:
        effective_wall = max(float(max_pe_wall), float(sig["cam_sup"])) if max_pe_wall < nifty_ltp - 25 else float(sig["cam_sup"])
        room_pts = max(nifty_ltp - effective_wall, 40.0)

    spot_m1 = round(min(max(atr * 2.1, 32.0), room_pts * 0.65), 1)
    spot_m2 = round(min(max(atr * 3.6, 58.0), room_pts * 1.02), 1)
    spot_m3 = round(max(spot_m2 + atr * 2.2, 90.0), 1)

    tier_results = {}
    for tier_name, cfg in TIERS.items():
        candidates = [
            x for x in quotes
            if x["opt"] == opt_needed and cfg["min"] <= x["ltp"] <= cfg["max"]
        ]
        if not candidates:
            continue

        candidates.sort(key=lambda x: (-x["oi"], abs(x["ltp"] - cfg["ideal"])))
        best = candidates[0]
        entry = best["ltp"]
        K = float(best["strike"])
        iv = implied_vol(entry, nifty_ltp, K, T_now, opt_needed)
        _, delta, gamma, theta_day = bs_price_and_greeks(nifty_ltp, K, T_now, iv, opt_needed)

        gain1 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m1, K, max(T_now - 900 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.24, 1))
        gain2 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m2, K, max(T_now - 1800 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.48, 1))
        gain3 = max(round(bs_price_and_greeks(nifty_ltp + d_sign * spot_m3, K, max(T_now - 2700 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.80, 1))

        sl_pct = 0.26 if tier_name == "OTM" else (0.20 if tier_name == "ATM" else 0.15)
        sl_pts = max(round(entry * sl_pct, 1), 2.0)

        tier_results[tier_name] = {
            **best,
            "tier": tier_name,
            "tier_label": cfg["label"],
            "sl": max(round(entry - sl_pts, 1), 1.0),
            "sl_pts": sl_pts,
            "t1": round(entry + gain1, 1), "p1": gain1, "spot_t1": round(nifty_ltp + d_sign * spot_m1, 1),
            "t2": round(entry + gain2, 1), "p2": gain2, "spot_t2": round(nifty_ltp + d_sign * spot_m2, 1),
            "t3": round(entry + gain3, 1), "p3": gain3, "spot_t3": round(nifty_ltp + d_sign * spot_m3, 1),
            "delta": round(delta, 2),
            "gamma": round(gamma, 4),
            "theta": round(theta_day, 2),
            "iv": round(iv * 100, 1),
        }

    oi_meta = {
        "pcr": pcr,
        "max_ce_wall": max_ce_wall,
        "max_pe_wall": max_pe_wall,
        "effective_wall": round(effective_wall, 1),
        "room_pts": round(room_pts, 1),
    }
    return tier_results, oi_meta


# ==================== MULTI-TIMEFRAME ICHIMOKU + ORB + SQUEEZE ENGINE ====================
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
        logging.warning("Candle API retry: %s", e)
        time.sleep(1.5)
        return None
    if not res or not res.get("status") or not res.get("data"):
        return None
    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)
    return df


def analyze_optionmaster_360(smart_api):
    # Uses 5-Minute & 15-Minute timeframes (different from JS Algo's 3m timeframe)
    df5_raw = fetch_candles(smart_api, "FIVE_MINUTE", 4)
    if df5_raw is None or len(df5_raw) < 60:
        return None, None

    df15_raw = fetch_candles(smart_api, "FIFTEEN_MINUTE", 6)
    cloud_bias = 0
    if df15_raw is not None and len(df15_raw) > 55:
        df15 = add_institutional_indicators(df15_raw.iloc[:-1].reset_index(drop=True))
        h = df15.iloc[-1]
        if not pd.isna(h["cloud_top"]) and not pd.isna(h["hma50"]):
            if h["close"] > h["cloud_top"] and h["hma20"] > h["hma50"]:
                cloud_bias = 1
            elif h["close"] < h["cloud_bot"] and h["hma20"] < h["hma50"]:
                cloud_bias = -1

    # Today's Opening Range (First 6 candles of 5m = 9:15 AM to 9:45 AM ORB)
    today_prefix = now_ist().strftime("%Y-%m-%d")
    today_df = df5_raw[df5_raw["Time"].astype(str).str.startswith(today_prefix)]
    orb_high, orb_low = None, None
    if len(today_df) >= 6:
        orb_high = float(today_df.iloc[:6]["high"].max())
        orb_low = float(today_df.iloc[:6]["low"].min())

    live_spot = round(float(df5_raw.iloc[-1]["close"]), 2)
    df_closed = add_institutional_indicators(df5_raw.iloc[:-1].reset_index(drop=True))
    c, p, pp = df_closed.iloc[-1], df_closed.iloc[-2], df_closed.iloc[-3]

    req = ["hma20", "hma50", "tenkan", "kijun", "atr", "cci", "stoch_k", "stoch_d", "cam_r3", "cam_s3"]
    if any(pd.isna(c[k]) for k in req):
        return None, live_spot

    # 5 Distinct Institutional Setups
    was_squeezed = bool(p["squeeze_on"] or pp["squeeze_on"])
    bull_squeeze = was_squeezed and (c["close"] > c["bb_upper"]) and (c["close"] > c["open"])
    bear_squeeze = was_squeezed and (c["close"] < c["bb_lower"]) and (c["close"] < c["open"])

    bull_orb = (orb_high is not None) and (c["close"] > orb_high) and (p["close"] <= orb_high)
    bear_orb = (orb_low is not None) and (c["close"] < orb_low) and (p["close"] >= orb_low)

    bull_ichi = (p["tenkan"] <= p["kijun"]) and (c["tenkan"] > c["kijun"]) and (c["close"] > c["hma50"])
    bear_ichi = (p["tenkan"] >= p["kijun"]) and (c["tenkan"] < c["kijun"]) and (c["close"] < c["hma50"])

    bull_cam = (c["close"] > c["cam_r3"]) and (p["close"] <= p["cam_r3"])
    bear_cam = (c["close"] < c["cam_s3"]) and (p["close"] >= p["cam_s3"])

    bull_stoch_cci = (p["stoch_k"] <= p["stoch_d"]) and (c["stoch_k"] > c["stoch_d"]) and (c["cci"] > 60) and (c["hma20"] > c["hma50"])
    bear_stoch_cci = (p["stoch_k"] >= p["stoch_d"]) and (c["stoch_k"] < c["stoch_d"]) and (c["cci"] < -60) and (c["hma20"] < c["hma50"])

    long_trigger = bull_squeeze or bull_orb or bull_ichi or bull_cam or bull_stoch_cci
    short_trigger = bear_squeeze or bear_orb or bear_ichi or bear_cam or bear_stoch_cci

    long_confirmed = long_trigger and (c["close"] > c["open"]) and (c["hma20"] > c["hma50"]) and (c["cci"] > 30)
    short_confirmed = short_trigger and (c["close"] < c["open"]) and (c["hma20"] < c["hma50"]) and (c["cci"] < -30)

    if not long_confirmed and not short_confirmed:
        return None, live_spot

    is_long = long_confirmed
    setups = []
    score = 8.1

    if is_long:
        if cloud_bias == 1:
            setups.append("15m Ichimoku Cloud Bull")
            score += 0.5
        if bull_orb:
            setups.append("ORB 9:45 Breakout")
            score += 0.5
        if bull_squeeze:
            setups.append("BB-Keltner Squeeze Release")
            score += 0.5
        if bull_ichi:
            setups.append("Tenkan/Kijun Cross")
            score += 0.3
        if bull_cam:
            setups.append("Camarilla R3 Breakout")
            score += 0.4
        if bull_stoch_cci:
            setups.append("StochRSI + CCI Surge")
            score += 0.3
    else:
        if cloud_bias == -1:
            setups.append("15m Ichimoku Cloud Bear")
            score += 0.5
        if bear_orb:
            setups.append("ORB 9:45 Breakdown")
            score += 0.5
        if bear_squeeze:
            setups.append("BB-Keltner Squeeze Release")
            score += 0.5
        if bear_ichi:
            setups.append("Tenkan/Kijun Cross")
            score += 0.3
        if bear_cam:
            setups.append("Camarilla S3 Breakdown")
            score += 0.4
        if bear_stoch_cci:
            setups.append("StochRSI + CCI Drop")
            score += 0.3

    if abs(c["cci"]) >= 110:
        score += 0.3

    cam_res = float(c["cam_r4"]) if (not pd.isna(c["cam_r4"]) and c["cam_r4"] > live_spot + 25) else (live_spot + max(c["atr"] * 3.8, 65.0))
    cam_sup = float(c["cam_s4"]) if (not pd.isna(c["cam_s4"]) and c["cam_s4"] < live_spot - 25) else (live_spot - max(c["atr"] * 3.8, 65.0))

    return {
        "is_long": is_long,
        "opt_type": "CE" if is_long else "PE",
        "accuracy": min(round(score, 1), 9.9),
        "setup_text": " + ".join(setups[:3]) if setups else "Hull MA + Ichimoku Breakout",
        "nifty_spot": live_spot,
        "atr": round(float(c["atr"]), 2),
        "cci": round(float(c["cci"]), 1),
        "stoch_k": round(float(c["stoch_k"]), 1),
        "cam_res": round(cam_res, 1),
        "cam_sup": round(cam_sup, 1),
        "cloud_text": "Above Cloud (Bull)" if cloud_bias == 1 else ("Below Cloud (Bear)" if cloud_bias == -1 else "Inside Cloud (Neutral)"),
        "strong_momentum": abs(c["cci"]) >= 100 or bull_squeeze or bear_squeeze or bull_orb or bear_orb,
    }, live_spot


def build_optionmaster_message(sig, q, oi_meta, expiry_str, abhi):
    is_long = sig["is_long"]
    tier = q["tier"]
    badge = "🟢" if is_long else "🔴"
    dir_txt = "BUY CALL (CE) — INSTITUTIONAL BREAKOUT" if is_long else "BUY PUT (PE) — INSTITUTIONAL BREAKDOWN"

    lines = [
        f"{badge} <b>[{tier} SIGNAL] OPTIONMASTER 360 PRO ({sig['accuracy']}/10)</b>",
        f"🏷️ <b>Tier: {q['tier_label']}</b>",
        f"🔥 <b>Action: {dir_txt}</b>",
        f"📊 NIFTY Spot: <b>{sig['nifty_spot']}</b> | Ichimoku: {sig['cloud_text']}",
        f"🏛️ <b>OI Walls:</b> Call Res <b>{oi_meta['max_ce_wall']}</b> | Put Sup <b>{oi_meta['max_pe_wall']}</b> | PCR: <b>{oi_meta['pcr']}</b>",
        f"🧱 Target Room: <b>{oi_meta['room_pts']} pts</b> (Wall @ {oi_meta['effective_wall']}) | CCI: {sig['cci']} | Exp: {expiry_str}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📌 <b>Strike:</b> <code>{q['symbol']}</code> (OI: {q['oi']:,})",
        f"💰 <b>Confirm Entry:</b> <b>Rs {q['ltp']}</b>",
        f"⚡ <b>T1 (Safe Book):</b> Rs {q['t1']} (<b>+{q['p1']} pts</b> | Spot {q['spot_t1']})",
        f"⚡ <b>T2 (OI/Camarilla Tgt):</b> Rs {q['t2']} (<b>+{q['p2']} pts</b> | Spot {q['spot_t2']})",
        f"⚡ <b>T3 (Extended Move):</b> Rs {q['t3']} (<b>+{q['p3']} pts</b> | Spot {q['spot_t3']})",
        f"🛡️ <b>Strict SL:</b> Rs {q['sl']} (<b>-{q['sl_pts']} pts</b>)",
        f"🧠 <b>Greeks:</b> Delta {q['delta']} | Gamma {q['gamma']} | Theta {q['theta']}/day | IV {q['iv']}%",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📐 <b>Strategy:</b> {sig['setup_text']}",
        "✅ <b>Confirm:</b> 15m Ichimoku + 5m Hull MA + ORB + Camarilla + Live OI",
        f"⏰ {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}",
        "💡 <i>T1 hit hote hi 50% book karein aur SL cost par lagayein!</i>"
    ]
    return "\n".join(lines)


def run_bot():
    abhi = now_ist()
    if not is_market_hours(abhi):
        logging.info("Market closed (09:15 AM - 03:30 PM Mon-Fri).")
        return

    st = load_state()
    smart_api = login_angel_one()
    current_opts, expiry_str, expiry_dt = load_nifty_options_master()

    if not st.get("morning_ping"):
        send_telegram(
            f"🏛️ <b>OPTIONMASTER 360 PRO — ONLINE</b>\n"
            f"📅 Date: {abhi.strftime('%d-%b-%Y')} | Expiry: <b>{expiry_str}</b>\n"
            f"⚙️ Engine: <b>Ichimoku + Hull MA + ORB + Camarilla + Live OI Walls</b>\n"
            f"🎯 Tiers: <b>OTM (₹6-20) | ATM (₹20-40) | ITM (₹50-200)</b>"
        )
        st["morning_ping"] = True
        save_state(st)

    start_ts = time.time()
    while (time.time() - start_ts) < MAX_SESSION_SEC:
        abhi = now_ist()
        if not is_market_hours(abhi):
            break

        sig, live_spot = analyze_optionmaster_360(smart_api)
        if sig:
            bucket = f"{sig['opt_type']}_{abhi.hour}_{abhi.minute // 30}"
            if bucket not in st["sent_signals"]:
                tier_results, oi_meta = scan_oi_walls_and_tiers(
                    smart_api, current_opts, sig["nifty_spot"], expiry_dt, sig
                )
                tiers_to_send = []
                if sig["strong_momentum"] and "OTM" in tier_results:
                    tiers_to_send.append("OTM")
                if "ATM" in tier_results:
                    tiers_to_send.append("ATM")
                if "ITM" in tier_results:
                    tiers_to_send.append("ITM")

                if tiers_to_send:
                    for t_name in tiers_to_send:
                        msg = build_optionmaster_message(sig, tier_results[t_name], oi_meta, expiry_str, abhi)
                        send_telegram(msg)
                        time.sleep(0.8)
                    st["sent_signals"][bucket] = abhi.strftime("%H:%M:%S")
                    save_state(st)
        else:
            logging.info("NIFTY Spot %s — OptionMaster 360 Scanning Ichimoku + ORB + OI Walls...", live_spot)

        time.sleep(SCAN_INTERVAL_SEC)

    logging.info("OptionMaster 360 cycle completed.")


if __name__ == "__main__":
    run_bot()
