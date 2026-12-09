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

API_KEY = (os.getenv("ANGEL_API_KEY") or "PWteqQyK").strip()
CLIENT_ID = (os.getenv("ANGEL_CLIENT_ID") or "J53344693").strip()
PASSWORD = (os.getenv("ANGEL_PASSWORD") or "1992").strip()
TOTP_SECRET = (os.getenv("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

BOT_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

# Low-Premium OTM Range (Rs 5 se Rs 12.5, ideal Rs 6)
MIN_OTM_PREMIUM = 5.0
MAX_OTM_PREMIUM = 12.5
IDEAL_OTM_PREMIUM = 6.5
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
    if not PASSWORD:
        raise RuntimeError("ANGEL_PASSWORD secret missing!")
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
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    df["res_channel"] = df["high"].rolling(10).max().shift(1)
    df["sup_channel"] = df["low"].rolling(10).min().shift(1)
    df["liq_high"] = df["high"].rolling(20).max().shift(1)
    df["liq_low"] = df["low"].rolling(20).min().shift(1)

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()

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
    return df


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


def fetch_all_3_low_strikes(smart_api, current_opts, nifty_ltp, opt_type):
    """
    Teeno (OTM Rs 5-12 + Lowest ATM + Lowest ITM) ek hi bulk scan mein nikalta hai:
    1. OTM: Rs 5.0 se Rs 12.5 ke beech (sabse sasta / Rs 6 ke kareeb)
    2. ATM: Exact spot strike (sabse kam premium ATM)
    3. ITM: Sirf 50 pts ITM (sabse kam premium ITM)
    """
    atm_strike = round(nifty_ltp / 50) * 50
    itm_strike = (atm_strike - 50) if opt_type == "CE" else (atm_strike + 50)

    sub = current_opts[current_opts["symbol"].str.endswith(opt_type)].copy()
    if sub.empty:
        return None

    # ITM se lekar 2500 pts OTM tak saare strikes ek saath fetch karein
    if opt_type == "CE":
        candidates = sub[
            (sub["strike_num"] >= itm_strike) & (sub["strike_num"] <= atm_strike + 2500)
        ]
    else:
        candidates = sub[
            (sub["strike_num"] <= itm_strike) & (sub["strike_num"] >= atm_strike - 2500)
        ]

    tokens = candidates["token"].tolist()
    info = {
        str(r["token"]): {"symbol": r["symbol"], "strike": int(r["strike_num"]), "token": str(r["token"])}
        for _, r in candidates.iterrows()
    }

    quotes_by_strike = {}
    otm_matches = []

    for i in range(0, len(tokens), 50):
        chunk = tokens[i:i + 50]
        try:
            time.sleep(0.45)
            res = smart_api.getMarketData("FULL", {"NFO": chunk})
            for q in (res.get("data") or {}).get("fetched", []):
                tok = str(q.get("symbolToken"))
                ltp = float(q.get("ltp") or 0)
                oi = int(q.get("opnInterest") or 0)
                if tok in info and ltp > 0:
                    item = {**info[tok], "ltp": round(ltp, 2), "oi": oi}
                    quotes_by_strike[item["strike"]] = item

                    is_otm = (item["strike"] > atm_strike) if opt_type == "CE" else (item["strike"] < atm_strike)
                    if is_otm and MIN_OTM_PREMIUM <= ltp <= MAX_OTM_PREMIUM and oi >= 50000:
                        item["diff"] = abs(ltp - IDEAL_OTM_PREMIUM)
                        otm_matches.append(item)
        except Exception as e:
            logging.warning("Bulk chain error: %s", e)

    otm_q = None
    if otm_matches:
        otm_matches.sort(key=lambda x: (round(x["diff"], 1), -x["oi"]))
        otm_q = otm_matches[0]

    atm_q = quotes_by_strike.get(atm_strike)
    itm_q = quotes_by_strike.get(itm_strike)

    if not (otm_q or atm_q or itm_q):
        return None

    return {"OTM": otm_q, "ATM": atm_q, "ITM": itm_q}


# ------------------------- BLACK-SCHOLES POINT PROJECTION -------------------------
def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(S, K, T, sigma, opt):
    if T <= 0 or sigma <= 0:
        return max(0.0, (S - K) if opt == "CE" else (K - S))
    d1 = (math.log(S / K) + (RISK_FREE + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if opt == "CE":
        return S * _ncdf(d1) - K * math.exp(-RISK_FREE * T) * _ncdf(d2)
    return K * math.exp(-RISK_FREE * T) * _ncdf(-d2) - S * _ncdf(-d1)


def implied_vol(price, S, K, T, opt):
    lo, hi = 0.03, 3.5
    if bs_price(S, K, T, hi, opt) < price or bs_price(S, K, T, lo, opt) > price:
        return 0.25
    for _ in range(50):
        mid = (lo + hi) / 2.0
        if bs_price(S, K, T, mid, opt) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def project_strike_points(quote, spot, atr, is_long, opt_type, expiry_dt, min_pts=(3.0, 6.5, 11.0)):
    """Har strike (OTM, ATM, ITM) ke liye exact projected points aur SL nikalta hai."""
    if not quote:
        return None
    entry = quote["ltp"]
    K = float(quote["strike"])
    d = 1 if is_long else -1
    T_now = max((expiry_dt - now_ist()).total_seconds(), 300) / (365.0 * 24 * 3600)
    iv = implied_vol(entry, spot, K, T_now, opt_type)

    move1 = max(atr * 1.8, 25.0)
    move2 = max(atr * 3.0, 45.0)
    move3 = max(atr * 4.5, 70.0)

    t1_raw = bs_price(spot + d * move1, K, max(T_now - 15 * 60 / (365 * 24 * 3600), 1e-5), iv, opt_type)
    t2_raw = bs_price(spot + d * move2, K, max(T_now - 25 * 60 / (365 * 24 * 3600), 1e-5), iv, opt_type)
    t3_raw = bs_price(spot + d * move3, K, max(T_now - 40 * 60 / (365 * 24 * 3600), 1e-5), iv, opt_type)

    p1 = max(round(t1_raw - entry, 1), min_pts[0])
    p2 = max(round(t2_raw - entry, 1), min_pts[1])
    p3 = max(round(t3_raw - entry, 1), min_pts[2])

    sl_pts = max(round(entry * 0.30, 1), 2.0) if entry <= 25 else max(round(entry * 0.12, 1), 8.0)
    sl_price = max(round(entry - sl_pts, 1), 1.0)

    return {
        "symbol": quote["symbol"],
        "entry": entry,
        "sl": sl_price,
        "sl_pts": sl_pts,
        "t1": round(entry + p1, 1),
        "p1": p1,
        "t2": round(entry + p2, 1),
        "p2": p2,
        "t3": round(entry + p3, 1),
        "p3": p3,
    }


def analyze_nifty_early_smc(smart_api):
    abhi = now_ist()
    to_date = abhi.strftime("%Y-%m-%d %H:%M")
    from_date = (abhi - timedelta(days=3)).strftime("%Y-%m-%d 09:15")

    try:
        res = smart_api.getCandleData({
            "exchange": "NSE",
            "symboltoken": "99926000",
            "interval": "THREE_MINUTE",
            "fromdate": from_date,
            "todate": to_date
        })
    except Exception as e:
        logging.warning("Candle API rate wait: %s", e)
        time.sleep(2.0)
        return None, None

    if not res or not res.get("status") or not res.get("data"):
        return None, None

    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)

    if len(df) < 60:
        return None, None

    live_spot = round(float(df.iloc[-1]["close"]), 2)
    df_closed = df.iloc[:-1].reset_index(drop=True)
    df_closed = add_indicators(df_closed)

    c = df_closed.iloc[-1]
    p = df_closed.iloc[-2]
    live_c = df.iloc[-1]

    req = ["ema9", "ema15", "ema50", "res_channel", "sup_channel", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx"]
    if any(pd.isna(c[k]) for k in req):
        return None, live_spot

    c_range = c["high"] - c["low"]
    c_body = abs(c["close"] - c["open"])
    if c_range <= 0 or (c_body / c_range) < 0.30:
        return None, live_spot
    if c_body > (2.0 * c["atr"]):
        return None, live_spot

    ema_cross_long = ema_9_15_crossed(df_closed, "LONG", lookback=4) and (c["ema9"] > c["ema15"])
    ema_cross_short = ema_9_15_crossed(df_closed, "SHORT", lookback=4) and (c["ema9"] < c["ema15"])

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

    macd_long = (c["macd"] > c["macd_sig"]) or bull_sweep or bull_engulf
    macd_short = (c["macd"] < c["macd_sig"]) or bear_sweep or bear_engulf

    trend_long = (c["supertrend_dir"] == 1) or (c["close"] > c["ema50"]) or bull_sweep
    trend_short = (c["supertrend_dir"] == -1) or (c["close"] < c["ema50"]) or bear_sweep

    if c["adx"] <= 16.0 and not (bull_sweep or bear_sweep or bull_engulf or bear_engulf):
        return None, live_spot

    live_ok_long = live_c["close"] >= (c["close"] - 0.35 * c["atr"])
    live_ok_short = live_c["close"] <= (c["close"] + 0.35 * c["atr"])

    long_confirmed = (
        trigger_long
        and macd_long
        and trend_long
        and live_ok_long
        and c["close"] > c["open"]
        and (40 <= c["rsi"] <= 73)
    )

    short_confirmed = (
        trigger_short
        and macd_short
        and trend_short
        and live_ok_short
        and c["close"] < c["open"]
        and (27 <= c["rsi"] <= 60)
    )

    if not long_confirmed and not short_confirmed:
        return None, live_spot

    is_long = long_confirmed
    setups = []
    score = 8.4
    if is_long:
        if bull_sweep:
            setups.append("Liquidity Sweep")
            score += 0.6
        if bull_engulf:
            setups.append("SMC Engulfing OB")
            score += 0.5
        if bull_fvg:
            setups.append("FVG Retest")
            score += 0.5
        if bull_fibo:
            setups.append("Fibo 61.8% Pocket")
            score += 0.5
        if ema_cross_long or ema_push_long:
            setups.append("EMA 9/15 Cross")
            score += 0.3
        if sr_break_long:
            setups.append("SR(10) Breakout")
            score += 0.4
    else:
        if bear_sweep:
            setups.append("Liquidity Sweep")
            score += 0.6
        if bear_engulf:
            setups.append("SMC Engulfing OB")
            score += 0.5
        if bear_fvg:
            setups.append("FVG Retest")
            score += 0.5
        if bear_fibo:
            setups.append("Fibo 61.8% Pocket")
            score += 0.5
        if ema_cross_short or ema_push_short:
            setups.append("EMA 9/15 Cross")
            score += 0.3
        if sr_break_short:
            setups.append("SR(10) Breakout")
            score += 0.4

    if c["adx"] >= 21:
        score += 0.3
    accuracy = min(round(score, 1), 9.9)

    return {
        "is_long": is_long,
        "buy_opt": "CE" if is_long else "PE",
        "sell_opt": "PE" if is_long else "CE",
        "accuracy": accuracy,
        "setup_text": " + ".join(setups[:3]),
        "nifty_spot": live_spot,
        "atr": round(float(c["atr"]), 2),
        "adx": round(float(c["adx"]), 1),
        "rsi": round(float(c["rsi"]), 1)
    }, live_spot


def format_proj_line(title, p):
    if not p:
        return f"• <b>{title}:</b> N/A"
    return (
        f"🔹 <b>{title}:</b> <code>{p['symbol']}</code>\n"
        f"   💰 Entry: <b>Rs {p['entry']}</b> | 🛡️ SL: Rs {p['sl']} (-{p['sl_pts']})\n"
        f"   🎯 T1: Rs {p['t1']} (<b>+{p['p1']} pts</b>) | T2: Rs {p['t2']} (<b>+{p['p2']} pts</b>) | T3: Rs {p['t3']} (<b>+{p['p3']} pts</b>)"
    )


def build_alert_message(sig, buy_projs, sell_quotes, expiry_str, abhi):
    is_long = sig["is_long"]
    icon = "🟢" if is_long else "🔴"
    direction = "BUY CALL (CE)" if is_long else "BUY PUT (PE)"
    sell_dir = "SELL PUT (PE)" if is_long else "SELL CALL (CE)"

    lines = [
        f"{icon} <b>JS ALGO 3-IN-1 OPTIONS ({sig['accuracy']}/10)</b>",
        f"📊 <b>NIFTY:</b> {direction} | Spot: <b>{sig['nifty_spot']}</b>",
        f"📅 Expiry: {expiry_str} | ADX: {sig['adx']} | RSI: {sig['rsi']}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"💎 <b>OPTION BUY ({direction}) — Lowest Premiums:</b>",
        format_proj_line("1. OTM (Rs 5-12)", buy_projs.get("OTM")),
        format_proj_line("2. ATM (Lowest)", buy_projs.get("ATM")),
        format_proj_line("3. ITM (50-pt Lowest)", buy_projs.get("ITM")),
    ]

    if sell_quotes:
        lines.append("━━━━━━━━━━━━━━━━━━━━")
        lines.append(f"🛡️ <b>OPTION SELL ({sell_dir}) — Lowest Premiums:</b>")
        for tag, lbl in [("OTM", "OTM (Rs 5-12)"), ("ATM", "ATM (Lowest)"), ("ITM", "ITM (50-pt)")]:
            sq = sell_quotes.get(tag)
            if sq:
                s_sl = round(sq["ltp"] * 1.35, 1)
                s_t = max(round(sq["ltp"] * 0.45, 1), 1.0)
                lines.append(f"🔸 <b>{lbl}:</b> <code>{sq['symbol']}</code> @ <b>Rs {sq['ltp']}</b> (SL Rs {s_sl} -> Tgt Rs {s_t})")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━",
        f"📐 <b>Setup:</b> {sig['setup_text']}",
        f"⏰ {abhi.strftime('%d-%b-%Y %I:%M:%S %p IST')}",
        "💡 <i>Black-Scholes + ATR projection hai; T1 par partial profit book karke SL entry par laayein.</i>"
    ])
    return "\n".join(lines)


def run_bot():
    abhi = now_ist()
    if not is_market_hours(abhi):
        logging.info("Market closed (09:15 AM - 03:30 PM Mon-Fri).")
        return

    smart_api = login_angel_one()
    current_opts, expiry_str, expiry_dt = load_nifty_options_master()

    logging.info("JS 3-in-1 Low-Premium Sniper Online | Expiry: %s", expiry_str)

    start_ts = time.time()
    last_signal_key = None

    while (time.time() - start_ts) < MAX_SESSION_SEC:
        abhi = now_ist()
        if not is_market_hours(abhi):
            break

        sig, live_spot = analyze_nifty_early_smc(smart_api)
        if sig:
            sig_key = f"{sig['buy_opt']}_{sig['setup_text']}"
            if sig_key != last_signal_key:
                buy_q = fetch_all_3_low_strikes(
                    smart_api, current_opts, sig["nifty_spot"], sig["buy_opt"]
                )
                if buy_q:
                    buy_projs = {
                        "OTM": project_strike_points(buy_q.get("OTM"), sig["nifty_spot"], sig["atr"], sig["is_long"], sig["buy_opt"], expiry_dt, (3.0, 6.5, 11.0)),
                        "ATM": project_strike_points(buy_q.get("ATM"), sig["nifty_spot"], sig["atr"], sig["is_long"], sig["buy_opt"], expiry_dt, (11.0, 20.0, 32.0)),
                        "ITM": project_strike_points(buy_q.get("ITM"), sig["nifty_spot"], sig["atr"], sig["is_long"], sig["buy_opt"], expiry_dt, (14.0, 25.0, 40.0)),
                    }
                    sell_q = fetch_all_3_low_strikes(
                        smart_api, current_opts, sig["nifty_spot"], sig["sell_opt"]
                    )
                    msg = build_alert_message(sig, buy_projs, sell_q, expiry_str, abhi)
                    send_telegram(msg)
                    last_signal_key = sig_key
        else:
            logging.info("NIFTY Spot %s — Scanning 3-Min A-to-Z SMC...", live_spot)

        time.sleep(SCAN_INTERVAL_SEC)

    logging.info("Scan cycle completed cleanly.")


if __name__ == "__main__":
    run_bot()
