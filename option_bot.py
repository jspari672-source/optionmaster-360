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

BOT_TOKEN = (
    os.getenv("OPTIONMASTER_TELEGRAM_TOKEN")
    or os.getenv("TELEGRAM_TOKEN")
    or "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas"
).strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "8614440597").strip()

# 3 Major Indices Configuration (NIFTY, BANKNIFTY, SENSEX)
INDICES = {
    "NIFTY": {
        "spot_exchange": "NSE",
        "spot_token": "99926000",
        "opt_exchange": "NFO",
        "master_name": "NIFTY",
        "strike_step": 50,
        "scan_range": 1500,
        "tiers": {
            "OTM": {"min": 6.0, "max": 20.0, "ideal": 13.0, "label": "OTM GAMMA (₹6 - ₹20)"},
            "ATM": {"min": 20.0, "max": 45.0, "ideal": 32.0, "label": "ATM SNIPER (₹20 - ₹45)"},
            "ITM": {"min": 50.0, "max": 200.0, "ideal": 115.0, "label": "ITM HIGH-DELTA (₹50 - ₹200)"},
        }
    },
    "BANKNIFTY": {
        "spot_exchange": "NSE",
        "spot_token": "99926009",
        "opt_exchange": "NFO",
        "master_name": "BANKNIFTY",
        "strike_step": 100,
        "scan_range": 3000,
        "tiers": {
            "OTM": {"min": 15.0, "max": 60.0, "ideal": 35.0, "label": "OTM GAMMA (₹15 - ₹60)"},
            "ATM": {"min": 60.0, "max": 180.0, "ideal": 120.0, "label": "ATM SNIPER (₹60 - ₹180)"},
            "ITM": {"min": 180.0, "max": 500.0, "ideal": 320.0, "label": "ITM HIGH-DELTA (₹180 - ₹500)"},
        }
    },
    "SENSEX": {
        "spot_exchange": "BSE",
        "spot_token": "99919000",
        "opt_exchange": "BFO",
        "master_name": "SENSEX",
        "strike_step": 100,
        "scan_range": 3500,
        "tiers": {
            "OTM": {"min": 20.0, "max": 80.0, "ideal": 45.0, "label": "OTM GAMMA (₹20 - ₹80)"},
            "ATM": {"min": 80.0, "max": 250.0, "ideal": 160.0, "label": "ATM SNIPER (₹80 - ₹250)"},
            "ITM": {"min": 250.0, "max": 700.0, "ideal": 450.0, "label": "ITM HIGH-DELTA (₹250 - ₹700)"},
        }
    }
}

RISK_FREE = 0.07
IST = timezone(timedelta(hours=5, minutes=30))
SCAN_INTERVAL_SEC = 30
MAX_SESSION_SEC = 270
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
    if not BOT_TOKEN or not CHAT_ID or "YOUR_" in BOT_TOKEN:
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
    logging.info("Angel One Login Successful (OptionMaster 360 PRO)!")
    return smart_api


def load_all_options_master():
    """Loads nearest expiry option chain for NIFTY, BANKNIFTY, and SENSEX."""
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    instruments = requests.get(url, timeout=35).json()
    df_inst = pd.DataFrame(instruments)
    today_norm = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()

    master = {}
    for idx_name, cfg in INDICES.items():
        sub = df_inst[
            (df_inst["name"] == cfg["master_name"]) &
            (df_inst["instrumenttype"] == "OPTIDX") &
            (df_inst["exch_seg"] == cfg["opt_exchange"])
        ].copy()

        sub["expiry_dt"] = pd.to_datetime(sub["expiry"], errors="coerce")
        sub = sub.dropna(subset=["expiry_dt"])
        future_expiries = sub[sub["expiry_dt"] >= today_norm]["expiry_dt"]
        if future_expiries.empty:
            logging.warning("No upcoming expiry found for %s", idx_name)
            continue

        nearest_expiry = future_expiries.min()
        cur = sub[sub["expiry_dt"] == nearest_expiry].copy()
        cur["strike_num"] = cur["strike"].astype(float) / 100.0
        expiry_dt = nearest_expiry.to_pydatetime().replace(hour=15, minute=30, tzinfo=IST)
        master[idx_name] = {
            "opts": cur,
            "expiry_str": nearest_expiry.strftime("%d-%b-%Y"),
            "expiry_dt": expiry_dt,
        }
    return master


# ==================== INSTITUTIONAL INDICATORS ====================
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

    # Hull Moving Averages (Zero-Lag Trend)
    df["hma20"] = hull_ma(c, 20)
    df["hma50"] = hull_ma(c, 50)

    # Ichimoku Cloud
    df["tenkan"] = (h.rolling(9).max() + l.rolling(9).min()) / 2.0
    df["kijun"] = (h.rolling(26).max() + l.rolling(26).min()) / 2.0
    df["span_a"] = ((df["tenkan"] + df["kijun"]) / 2.0).shift(26)
    df["span_b"] = ((h.rolling(52).max() + l.rolling(52).min()) / 2.0).shift(26)
    df["cloud_top"] = df[["span_a", "span_b"]].max(axis=1)
    df["cloud_bot"] = df[["span_a", "span_b"]].min(axis=1)

    # ATR (14)
    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()

    # Bollinger Bands & Keltner Channels (Volatility Squeeze)
    bb_mid = c.rolling(20).mean()
    bb_std = c.rolling(20).std()
    df["bb_upper"] = bb_mid + 2.0 * bb_std
    df["bb_lower"] = bb_mid - 2.0 * bb_std

    kc_mid = c.ewm(span=20, adjust=False).mean()
    df["kc_upper"] = kc_mid + 1.5 * df["atr"]
    df["kc_lower"] = kc_mid - 1.5 * df["atr"]
    df["squeeze_on"] = (df["bb_upper"] < df["kc_upper"]) & (df["bb_lower"] > df["kc_lower"])

    # Camarilla Pivots
    prev_h = h.rolling(24).max().shift(1)
    prev_l = l.rolling(24).min().shift(1)
    rng = prev_h - prev_l
    df["cam_r3"] = prev_c + rng * 1.1 / 4.0
    df["cam_r4"] = prev_c + rng * 1.1 / 2.0
    df["cam_s3"] = prev_c - rng * 1.1 / 4.0
    df["cam_s4"] = prev_c - rng * 1.1 / 2.0

    # CCI (20)
    tp = (h + l + c) / 3.0
    tp_sma = tp.rolling(20).mean()
    mad = (tp - tp_sma).abs().rolling(20).mean().replace(0, np.nan)
    df["cci"] = (tp - tp_sma) / (0.015 * mad)

    # Stoch RSI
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


# ==================== A-TO-Z IMAGE STRATEGIES ENGINE ====================
def detect_candlestick_patterns(df):
    """Detects all Bullish & Bearish Candlestick patterns from the user's images."""
    bull, bear = [], []
    if len(df) < 4:
        return bull, bear

    c, p, pp = df.iloc[-1], df.iloc[-2], df.iloc[-3]

    def metrics(row):
        o, h, l, cl = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        rng = max(h - l, 1e-6)
        body = abs(cl - o)
        upper_wick = h - max(o, cl)
        lower_wick = min(o, cl) - l
        return o, h, l, cl, rng, body, upper_wick, lower_wick

    co, ch, cl_l, cc, cr, cb, cuw, clw = metrics(c)
    po, ph, pl, pc, pr, pb, puw, plw = metrics(p)
    ppo, pph, ppl, ppc, ppr, ppb, ppuw, pplw = metrics(pp)

    # 1. Dragonfly Doji / Hammer (Bullish)
    if (cb <= cr * 0.15) and (clw >= cr * 0.60) and (cuw <= cr * 0.15):
        bull.append("Dragonfly Doji")
    elif (clw >= cb * 2.0) and (cuw <= cb * 0.5) and (cc >= co):
        bull.append("Hammer")

    # 2. Gravestone Doji / Inverted Hammer (Bearish)
    if (cb <= cr * 0.15) and (cuw >= cr * 0.60) and (clw <= cr * 0.15):
        bear.append("Gravestone Doji")
    elif (cuw >= cb * 2.0) and (clw <= cb * 0.5) and (cc <= co):
        bear.append("Inverted Hammer")

    # 3. Bullish / Bearish Engulfing
    if (pc < po) and (cc > co) and (cc >= po) and (co <= pc):
        bull.append("Bullish Engulfing")
    if (pc > po) and (cc < co) and (cc <= po) and (co >= pc):
        bear.append("Bearish Engulfing")

    # 4. Tweezer Bottom / Top
    tol = cr * 0.12
    if (pc < po) and (cc > co) and abs(pl - cl_l) <= tol:
        bull.append("Tweezer Bottom")
    if (pc > po) and (cc < co) and abs(ph - ch) <= tol:
        bear.append("Tweezer Top")

    # 5. Morning Star / Evening Star
    if (ppc < ppo) and (pb <= ppr * 0.35) and (cc > co) and (cc >= (ppo + ppc) / 2.0):
        bull.append("Morning Star")
    if (ppc > ppo) and (pb <= ppr * 0.35) and (cc < co) and (cc <= (ppo + ppc) / 2.0):
        bear.append("Evening Star")

    # 6. Three White Soldiers / Three Black Crows
    if (ppc > ppo) and (pc > po) and (cc > co) and (cc > pc > ppc):
        bull.append("Three White Soldiers")
    if (ppc < ppo) and (pc < po) and (cc < co) and (cc < pc < ppc):
        bear.append("Three Black Crows")

    return bull, bear


def detect_smc_and_price_action(df):
    """
    Detects:
    - BOS / CHoCH (Market Structure Shift)
    - FVG (Fair Value Gap +FVG / -FVG)
    - Liquidity Grab / Sweep (BSL & SSL)
    - Support/Resistance Breakout & Retest
    - Supply & Demand Zone Rejection (RBD / DBR)
    - Double Top / Double Bottom
    """
    bull, bear = [], []
    if len(df) < 30:
        return bull, bear

    c, p, pp = df.iloc[-1], df.iloc[-2], df.iloc[-3]
    lookback = df.iloc[-21:-1]
    swing_high = float(lookback["high"].max())
    swing_low = float(lookback["low"].min())
    prev_swing_high = float(df.iloc[-35:-15]["high"].max()) if len(df) >= 35 else swing_high
    prev_swing_low = float(df.iloc[-35:-15]["low"].min()) if len(df) >= 35 else swing_low
    atr = float(c["atr"]) if not pd.isna(c["atr"]) else (swing_high - swing_low) * 0.1

    # 1. BOS / CHoCH (Market Structure Shift)
    if c["close"] > swing_high and p["close"] <= swing_high:
        bull.append("BOS / Market Shift (MSS)")
    if c["close"] < swing_low and p["close"] >= swing_low:
        bear.append("BOS / Market Shift (MSS)")

    # 2. Fair Value Gap (FVG) + Pullback into FVG
    bull_fvg_recent = float(pp["high"]) < float(c["low"])
    bear_fvg_recent = float(pp["low"]) > float(c["high"])
    if bull_fvg_recent:
        bull.append("+FVG Imbalance")
    if bear_fvg_recent:
        bear.append("-FVG Imbalance")

    # 3. Liquidity Grab / Sweep (SSL & BSL)
    if (p["low"] < swing_low and p["close"] > swing_low and c["close"] > c["open"]):
        bull.append("SSL Liquidity Sweep")
    if (p["high"] > swing_high and p["close"] < swing_high and c["close"] < c["open"]):
        bear.append("BSL Liquidity Sweep")

    # 4. Break & Retest (Support/Resistance)
    retest_tol = max(atr * 0.35, 1.0)
    if (p["close"] > swing_high - retest_tol) and (c["low"] <= swing_high + retest_tol) and (c["close"] > swing_high):
        bull.append("Breakout + Retest")
    if (p["close"] < swing_low + retest_tol) and (c["high"] >= swing_low - retest_tol) and (c["close"] < swing_low):
        bear.append("Breakdown + Retest")

    # 5. Supply & Demand Zone (Drop-Base-Rally / Rally-Base-Drop)
    base_range = float(df.iloc[-5:-1]["high"].max() - df.iloc[-5:-1]["low"].min())
    is_tight_base = base_range <= atr * 2.2
    if is_tight_base and (c["close"] - c["open"]) >= atr * 0.8 and c["close"] > float(df.iloc[-5:-1]["high"].max()):
        bull.append("Demand Zone (DBR/RBR)")
    if is_tight_base and (c["open"] - c["close"]) >= atr * 0.8 and c["close"] < float(df.iloc[-5:-1]["low"].min()):
        bear.append("Supply Zone (RBD/DBD)")

    # 6. Double Top / Double Bottom
    if abs(swing_high - prev_swing_high) <= atr * 0.8 and c["close"] < p["low"] and c["close"] < c["open"]:
        bear.append("Double Top Rejection")
    if abs(swing_low - prev_swing_low) <= atr * 0.8 and c["close"] > p["high"] and c["close"] > c["open"]:
        bull.append("Double Bottom Rejection")

    return bull, bear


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
    for _ in range(40):
        mid = (lo + hi) / 2.0
        if bs_price_and_greeks(S, K, T, mid, opt)[0] < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def scan_oi_walls_and_tiers(smart_api, idx_name, idx_cfg, current_opts, spot_ltp, expiry_dt, sig):
    step = idx_cfg["strike_step"]
    s_rng = idx_cfg["scan_range"]
    opt_exch = idx_cfg["opt_exchange"]
    tiers_cfg = idx_cfg["tiers"]

    atm_strike = round(spot_ltp / step) * step
    T_now = max((expiry_dt - now_ist()).total_seconds(), 600) / (365.0 * 24 * 3600)

    ce_sub = current_opts[
        (current_opts["symbol"].str.endswith("CE")) &
        (current_opts["strike_num"] >= atm_strike - step * 6) &
        (current_opts["strike_num"] <= atm_strike + s_rng)
    ]
    pe_sub = current_opts[
        (current_opts["symbol"].str.endswith("PE")) &
        (current_opts["strike_num"] <= atm_strike + step * 6) &
        (current_opts["strike_num"] >= atm_strike - s_rng)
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
            res = smart_api.getMarketData("FULL", {opt_exch: chunk})
            for q in (res.get("data") or {}).get("fetched", []):
                tok = str(q.get("symbolToken"))
                ltp = float(q.get("ltp") or 0)
                oi = int(q.get("opnInterest") or 0)
                if tok in info and ltp >= 5.0:
                    quotes.append({**info[tok], "ltp": round(ltp, 2), "oi": oi})
        except Exception as e:
            logging.warning("[%s] Chain fetch retry: %s", idx_name, e)

    ce_quotes = [x for x in quotes if x["opt"] == "CE"]
    pe_quotes = [x for x in quotes if x["opt"] == "PE"]

    total_ce_oi = sum(x["oi"] for x in ce_quotes)
    total_pe_oi = sum(x["oi"] for x in pe_quotes)
    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 1.0

    ce_above = [x for x in ce_quotes if x["strike"] >= atm_strike and x["oi"] > 0]
    pe_below = [x for x in pe_quotes if x["strike"] <= atm_strike and x["oi"] > 0]

    max_ce_wall = max(ce_above, key=lambda x: x["oi"])["strike"] if ce_above else int(sig["cam_res"])
    max_pe_wall = max(pe_below, key=lambda x: x["oi"])["strike"] if pe_below else int(sig["cam_sup"])

    opt_needed = sig["opt_type"]
    d_sign = 1 if opt_needed == "CE" else -1
    atr = sig["atr"]

    if opt_needed == "CE":
        effective_wall = min(float(max_ce_wall), float(sig["cam_res"])) if max_ce_wall > spot_ltp + step * 0.5 else float(sig["cam_res"])
        room_pts = max(effective_wall - spot_ltp, step * 0.8)
    else:
        effective_wall = max(float(max_pe_wall), float(sig["cam_sup"])) if max_pe_wall < spot_ltp - step * 0.5 else float(sig["cam_sup"])
        room_pts = max(spot_ltp - effective_wall, step * 0.8)

    spot_m1 = round(min(max(atr * 2.0, step * 0.6), room_pts * 0.65), 1)
    spot_m2 = round(min(max(atr * 3.5, step * 1.1), room_pts * 1.02), 1)
    spot_m3 = round(max(spot_m2 + atr * 2.0, step * 1.8), 1)

    tier_results = {}
    for tier_name, cfg in tiers_cfg.items():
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
        iv = implied_vol(entry, spot_ltp, K, T_now, opt_needed)
        _, delta, gamma, theta_day = bs_price_and_greeks(spot_ltp, K, T_now, iv, opt_needed)

        gain1 = max(round(bs_price_and_greeks(spot_ltp + d_sign * spot_m1, K, max(T_now - 900 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.24, 1))
        gain2 = max(round(bs_price_and_greeks(spot_ltp + d_sign * spot_m2, K, max(T_now - 1800 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.48, 1))
        gain3 = max(round(bs_price_and_greeks(spot_ltp + d_sign * spot_m3, K, max(T_now - 2700 / 31536000, 1e-5), iv, opt_needed)[0] - entry, 1), round(entry * 0.80, 1))

        sl_pct = 0.25 if tier_name == "OTM" else (0.20 if tier_name == "ATM" else 0.15)
        sl_pts = max(round(entry * sl_pct, 1), 2.0)

        tier_results[tier_name] = {
            **best,
            "tier": tier_name,
            "tier_label": cfg["label"],
            "sl": max(round(entry - sl_pts, 1), 1.0),
            "sl_pts": sl_pts,
            "t1": round(entry + gain1, 1), "p1": gain1, "spot_t1": round(spot_ltp + d_sign * spot_m1, 1),
            "t2": round(entry + gain2, 1), "p2": gain2, "spot_t2": round(spot_ltp + d_sign * spot_m2, 1),
            "t3": round(entry + gain3, 1), "p3": gain3, "spot_t3": round(spot_ltp + d_sign * spot_m3, 1),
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


# ==================== FETCH & ANALYZE ENGINE ====================
def fetch_candles(smart_api, exchange, token, interval, days):
    abhi = now_ist()
    try:
        res = smart_api.getCandleData({
            "exchange": exchange,
            "symboltoken": token,
            "interval": interval,
            "fromdate": (abhi - timedelta(days=days)).strftime("%Y-%m-%d 09:15"),
            "todate": abhi.strftime("%Y-%m-%d %H:%M")
        })
    except Exception as e:
        logging.warning("Candle API retry (%s): %s", token, e)
        time.sleep(1.0)
        return None
    if not res or not res.get("status") or not res.get("data"):
        return None
    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)
    return df


def analyze_index(smart_api, idx_name, idx_cfg):
    exch = idx_cfg["spot_exchange"]
    tok = idx_cfg["spot_token"]

    df5_raw = fetch_candles(smart_api, exch, tok, "FIVE_MINUTE", 4)
    if df5_raw is None or len(df5_raw) < 60:
        return None, None

    df15_raw = fetch_candles(smart_api, exch, tok, "FIFTEEN_MINUTE", 6)
    cloud_bias = 0
    if df15_raw is not None and len(df15_raw) > 55:
        df15 = add_institutional_indicators(df15_raw.iloc[:-1].reset_index(drop=True))
        h = df15.iloc[-1]
        if not pd.isna(h["cloud_top"]) and not pd.isna(h["hma50"]):
            if h["close"] > h["cloud_top"] and h["hma20"] > h["hma50"]:
                cloud_bias = 1
            elif h["close"] < h["cloud_bot"] and h["hma20"] < h["hma50"]:
                cloud_bias = -1

    # ORB (9:15 - 9:45 AM)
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

    # 1. Institutional Indicator Triggers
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

    # 2. A-to-Z Image Strategies (Candlesticks + SMC + Price Action)
    candle_bull, candle_bear = detect_candlestick_patterns(df_closed)
    smc_bull, smc_bear = detect_smc_and_price_action(df_closed)

    bull_setups = list(candle_bull) + list(smc_bull)
    bear_setups = list(candle_bear) + list(smc_bear)

    if cloud_bias == 1: bull_setups.append("15m Ichimoku Bull")
    if bull_orb: bull_setups.append("ORB 9:45 Breakout")
    if bull_squeeze: bull_setups.append("BB-KC Squeeze Release")
    if bull_ichi: bull_setups.append("Tenkan/Kijun Cross")
    if bull_cam: bull_setups.append("Camarilla R3 Break")
    if bull_stoch_cci: bull_setups.append("StochRSI+CCI Surge")

    if cloud_bias == -1: bear_setups.append("15m Ichimoku Bear")
    if bear_orb: bear_setups.append("ORB 9:45 Breakdown")
    if bear_squeeze: bear_setups.append("BB-KC Squeeze Release")
    if bear_ichi: bear_setups.append("Tenkan/Kijun Cross")
    if bear_cam: bear_setups.append("Camarilla S3 Break")
    if bear_stoch_cci: bear_setups.append("StochRSI+CCI Drop")

    # Confirmation: Require trend alignment (HMA + CCI) + at least 2 confluences (or 1 strong trigger)
    long_confirmed = (len(bull_setups) >= 2) and (c["close"] > c["open"]) and (c["hma20"] > c["hma50"]) and (c["cci"] > 20)
    short_confirmed = (len(bear_setups) >= 2) and (c["close"] < c["open"]) and (c["hma20"] < c["hma50"]) and (c["cci"] < -20)

    if not long_confirmed and not short_confirmed:
        return None, live_spot

    is_long = long_confirmed
    active_setups = bull_setups if is_long else bear_setups
    score = min(7.8 + (len(active_setups) * 0.4) + (0.3 if abs(c["cci"]) >= 110 else 0.0), 9.9)

    cam_res = float(c["cam_r4"]) if (not pd.isna(c["cam_r4"]) and c["cam_r4"] > live_spot + 25) else (live_spot + max(c["atr"] * 3.8, 65.0))
    cam_sup = float(c["cam_s4"]) if (not pd.isna(c["cam_s4"]) and c["cam_s4"] < live_spot - 25) else (live_spot - max(c["atr"] * 3.8, 65.0))

    return {
        "index": idx_name,
        "is_long": is_long,
        "opt_type": "CE" if is_long else "PE",
        "accuracy": round(score, 1),
        "setup_text": " + ".join(active_setups[:5]),
        "spot_ltp": live_spot,
        "atr": round(float(c["atr"]), 2),
        "cci": round(float(c["cci"]), 1),
        "cam_res": round(cam_res, 1),
        "cam_sup": round(cam_sup, 1),
        "cloud_text": "Above Cloud (Bull)" if cloud_bias == 1 else ("Below Cloud (Bear)" if cloud_bias == -1 else "Inside Cloud"),
        "strong_momentum": abs(c["cci"]) >= 95 or bull_squeeze or bear_squeeze or bull_orb or bear_orb or len(active_setups) >= 3,
    }, live_spot


def build_optionmaster_message(sig, q, oi_meta, expiry_str, abhi):
    is_long = sig["is_long"]
    tier = q["tier"]
    badge = "🟢" if is_long else "🔴"
    dir_txt = "BUY CALL (CE) — A-TO-Z CONFIRMED" if is_long else "BUY PUT (PE) — A-TO-Z CONFIRMED"

    lines = [
        f"{badge} <b>[{sig['index']} | {tier}] OPTIONMASTER 360 PRO ({sig['accuracy']}/10)</b>",
        f"🏷️ <b>Tier: {q['tier_label']}</b>",
        f"🔥 <b>Action: {dir_txt}</b>",
        f"📊 {sig['index']} Spot: <b>{sig['spot_ltp']}</b> | Ichimoku: {sig['cloud_text']}",
        f"🏛️ <b>OI Walls:</b> Call Res <b>{oi_meta['max_ce_wall']}</b> | Put Sup <b>{oi_meta['max_pe_wall']}</b> | PCR: <b>{oi_meta['pcr']}</b>",
        f"🧱 Room: <b>{oi_meta['room_pts']} pts</b> (Wall @ {oi_meta['effective_wall']}) | CCI: {sig['cci']} | Exp: {expiry_str}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📌 <b>Strike:</b> <code>{q['symbol']}</code> (OI: {q['oi']:,})",
        f"💰 <b>Confirm Entry:</b> <b>Rs {q['ltp']}</b>",
        f"⚡ <b>T1 (Safe Book):</b> Rs {q['t1']} (<b>+{q['p1']} pts</b> | Spot {q['spot_t1']})",
        f"⚡ <b>T2 (OI/Camarilla Tgt):</b> Rs {q['t2']} (<b>+{q['p2']} pts</b> | Spot {q['spot_t2']})",
        f"⚡ <b>T3 (Extended Move):</b> Rs {q['t3']} (<b>+{q['p3']} pts</b> | Spot {q['spot_t3']})",
        f"🛡️ <b>Strict SL:</b> Rs {q['sl']} (<b>-{q['sl_pts']} pts</b>)",
        f"🧠 <b>Greeks:</b> Delta {q['delta']} | Gamma {q['gamma']} | Theta {q['theta']}/day | IV {q['iv']}%",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📐 <b>Strategies:</b> {sig['setup_text']}",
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
    master = load_all_options_master()

    if not st.get("morning_ping"):
        exp_summary = " | ".join([f"{k}: {v['expiry_str']}" for k, v in master.items()])
        send_telegram(
            f"🏛️ <b>OPTIONMASTER 360 PRO — ONLINE</b>\n"
            f"📅 Date: {abhi.strftime('%d-%b-%Y')}\n"
            f"📆 Expiries: <b>{exp_summary}</b>\n"
            f"⚙️ Engine: <b>SMC + FVG + Liquidity + Candlesticks + Ichimoku + ORB + Squeeze + Live OI</b>\n"
            f"🎯 Indices: <b>NIFTY | BANKNIFTY | SENSEX</b> (OTM / ATM / ITM)"
        )
        st["morning_ping"] = True
        save_state(st)

    start_ts = time.time()
    while (time.time() - start_ts) < MAX_SESSION_SEC:
        abhi = now_ist()
        if not is_market_hours(abhi):
            break

        for idx_name, idx_cfg in INDICES.items():
            if idx_name not in master:
                continue

            sig, live_spot = analyze_index(smart_api, idx_name, idx_cfg)
            if sig:
                bucket = f"{idx_name}_{sig['opt_type']}_{abhi.hour}_{abhi.minute // 30}"
                if bucket not in st["sent_signals"]:
                    m_info = master[idx_name]
                    tier_results, oi_meta = scan_oi_walls_and_tiers(
                        smart_api, idx_name, idx_cfg, m_info["opts"],
                        sig["spot_ltp"], m_info["expiry_dt"], sig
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
                            msg = build_optionmaster_message(sig, tier_results[t_name], oi_meta, m_info["expiry_str"], abhi)
                            send_telegram(msg)
                            time.sleep(0.8)
                        st["sent_signals"][bucket] = abhi.strftime("%H:%M:%S")
                        save_state(st)
            else:
                logging.info("%s Spot %s — Scanning A-to-Z Strategies...", idx_name, live_spot)
            time.sleep(0.5)

        time.sleep(SCAN_INTERVAL_SEC)

    logging.info("OptionMaster 360 PRO cycle completed.")


if __name__ == "__main__":
    run_bot()
