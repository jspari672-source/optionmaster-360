import os
import json
import time
import pyotp
import requests
import pandas as pd
import numpy as np
from pathlib import Path
from datetime import datetime, timezone, timedelta
from SmartApi import SmartConnect

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "option_state.json"
IST = timezone(timedelta(hours=5, minutes=30))

TELEGRAM_TOKEN = (os.environ.get("TELEGRAM_TOKEN") or "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas").strip()
CHAT_ID = (os.environ.get("CHAT_ID") or "8614440597").strip()

ANGEL_API_KEY = (os.environ.get("ANGEL_API_KEY") or "PWteqQyK").strip()
ANGEL_CLIENT_ID = (os.environ.get("ANGEL_CLIENT_ID") or "J53344693").strip()
ANGEL_PIN = (os.environ.get("ANGEL_PIN") or os.environ.get("ANGEL_PASSWORD") or "1992").strip()
ANGEL_TOTP_SECRET = (os.environ.get("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()

MIN_PREMIUM = 5.5
MAX_PREMIUM = 20.5
IDEAL_PREMIUM = 11.5

MIN_CONFIRM_SCORE = 8.5
COOLDOWN_MINUTES = 30
MAX_SESSION_SEC = 300

INDICES = {
    "NIFTY": {"spot_exch": "NSE", "spot_token": "99926000", "opt_exch": "NFO", "step": 50},
    "BANKNIFTY": {"spot_exch": "NSE", "spot_token": "99926009", "opt_exch": "NFO", "step": 100},
    "SENSEX": {"spot_exch": "BSE", "spot_token": "99919000", "opt_exch": "BFO", "step": 100},
}


def now_ist():
    return datetime.now(IST)


def load_state():
    today_str = now_ist().strftime("%Y-%m-%d")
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


def send_telegram(msg):
    print(msg)
    if not TELEGRAM_TOKEN or not CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML"}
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
        print("Angel One Login Failed:", data)
        return None
    except Exception as e:
        print("Angel One Login Error:", e)
        return None


def fetch_angel_scrip_master():
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    res = requests.get(url, timeout=30)
    return pd.DataFrame(res.json())


def safe_ltp_fetch(smartApi, exchange, sym, tok):
    for _ in range(2):
        try:
            time.sleep(0.65)
            res = smartApi.ltpData(exchange, sym, tok)
            if res and res.get("status") and res.get("data"):
                return float(res["data"]["ltp"])
        except Exception as e:
            if "exceeding access rate" in str(e).lower():
                time.sleep(2.0)
            else:
                break
    return None


def find_live_low_premium(smartApi, scrip_df, index_name, exchange, spot_price, direction, step):
    opt_df = scrip_df[
        (scrip_df["exch_seg"] == exchange) &
        (scrip_df["name"] == index_name) &
        (scrip_df["symbol"].str.endswith(direction))
    ].copy()

    if opt_df.empty:
        return None

    opt_df["expiry_dt"] = pd.to_datetime(opt_df["expiry"], format="%d%b%Y", errors="coerce")
    opt_df = opt_df.dropna(subset=["expiry_dt"])
    today = now_ist().date()
    opt_df = opt_df[opt_df["expiry_dt"].dt.date >= today]

    if opt_df.empty:
        return None

    nearest_expiry = opt_df["expiry_dt"].min()
    exp_df = opt_df[opt_df["expiry_dt"] == nearest_expiry].copy()
    exp_df["strike_val"] = exp_df["strike"].astype(float) / 100.0

    # Deeper OTM range for SENSEX/BANKNIFTY so Rs 6-20 option is always found
    max_pct = 0.06 if index_name == "SENSEX" else 0.08
    atm_strike = round(spot_price / step) * step

    if direction == "CE":
        exp_df = exp_df[
            (exp_df["strike_val"] >= atm_strike + (step * 4)) &
            (exp_df["strike_val"] <= spot_price * (1 + max_pct))
        ].sort_values("strike_val", ascending=True)
    else:
        exp_df = exp_df[
            (exp_df["strike_val"] <= atm_strike - (step * 4)) &
            (exp_df["strike_val"] >= spot_price * (1 - max_pct))
        ].sort_values("strike_val", ascending=False)

    # Sample evenly across OTM strikes (max 8 API calls)
    if len(exp_df) > 8:
        indices_pick = np.linspace(0, len(exp_df) - 1, 8, dtype=int)
        exp_df = exp_df.iloc[indices_pick]

    matched = []
    closest_any = None
    closest_diff = 9999.0

    for _, row in exp_df.iterrows():
        token = str(row["token"])
        tsym = str(row["symbol"])
        strike_v = float(row["strike_val"])
        ltp = safe_ltp_fetch(smartApi, exchange, tsym, token)
        if ltp is None or ltp <= 1.0:
            continue

        diff = abs(ltp - IDEAL_PREMIUM)
        if diff < closest_diff:
            closest_diff = diff
            closest_any = {"symbol": tsym, "strike": strike_v, "ltp": round(ltp, 2), "diff": diff}

        if MIN_PREMIUM <= ltp <= MAX_PREMIUM:
            matched.append({"symbol": tsym, "strike": strike_v, "ltp": round(ltp, 2), "diff": diff})
            if len(matched) >= 2:
                break

    if matched:
        matched.sort(key=lambda x: x["diff"])
        return matched[0]
    return closest_any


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


def add_all_indicators(df):
    c = df["close"]
    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema15"] = c.ewm(span=15, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()

    df["res_10"] = df["high"].rolling(10).max().shift(1)
    df["sup_10"] = df["low"].rolling(10).min().shift(1)

    pp = (df["high"].rolling(24).max().shift(1) + df["low"].rolling(24).min().shift(1) + c.shift(1)) / 3.0
    df["pivot"] = pp
    df["r1"] = (2 * pp) - df["low"].rolling(24).min().shift(1)
    df["s1"] = (2 * pp) - df["high"].rolling(24).max().shift(1)

    bb_mid = c.rolling(20).mean()
    bb_std = c.rolling(20).std()
    df["bb_upper"] = bb_mid + (2.0 * bb_std)
    df["bb_lower"] = bb_mid - (2.0 * bb_std)

    tp = (df["high"] + df["low"] + c) / 3.0
    vol = df["volume"].replace(0, 1.0)
    df["vwap"] = (tp * vol).rolling(20).sum() / vol.rolling(20).sum()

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
    sup = c1["sup_10"]
    res = c1["res_10"]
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


def detect_sr_and_pivot_signals(df):
    c = df.iloc[-1]
    p = df.iloc[-2]
    sr_break_long = (c["close"] > c["res_10"]) and (p["close"] <= p["res_10"])
    sup_bounce_long = (c["low"] <= c["sup_10"] * 1.001) and (c["close"] > c["sup_10"]) and (c["close"] > c["open"])
    pivot_long = ((c["close"] > c["pivot"] and p["close"] <= p["pivot"]) or (c["close"] > c["r1"] and p["close"] <= p["r1"]))

    sr_break_short = (c["close"] < c["sup_10"]) and (p["close"] >= p["sup_10"])
    res_reject_short = (c["high"] >= c["res_10"] * 0.999) and (c["close"] < c["res_10"]) and (c["close"] < c["open"])
    pivot_short = ((c["close"] < c["pivot"] and p["close"] >= p["pivot"]) or (c["close"] < c["s1"] and p["close"] >= p["s1"]))

    return (sr_break_long or sup_bounce_long or pivot_long), (sr_break_short or res_reject_short or pivot_short)


def analyze_index_10_by_10(smartApi, scrip_df, name, info):
    abhi = now_ist()
    to_date = abhi.strftime("%Y-%m-%d %H:%M")
    from_date = (abhi - timedelta(days=5)).strftime("%Y-%m-%d 09:15")

    try:
        time.sleep(0.55)
        res = smartApi.getCandleData({
            "exchange": info["spot_exch"],
            "symboltoken": info["spot_token"],
            "interval": "FIVE_MINUTE",
            "fromdate": from_date,
            "todate": to_date
        })
    except Exception as e:
        print(f"{name}: Candle API wait ({e})")
        return None

    if not res or not res.get("status") or not res.get("data"):
        return None

    df = pd.DataFrame(res["data"], columns=["Time", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = df[col].astype(float)

    if len(df) < 65:
        return None

    live_spot = round(float(df.iloc[-1]["close"]), 2)
    df_closed = df.iloc[:-1].reset_index(drop=True)
    df_closed = add_all_indicators(df_closed)

    c = df_closed.iloc[-1]
    p = df_closed.iloc[-2]
    live_c = df.iloc[-1]

    req = ["ema9", "ema15", "ema50", "res_10", "sup_10", "macd", "macd_sig", "supertrend_dir", "rsi", "atr", "adx", "vwap", "bb_upper", "bb_lower"]
    if any(pd.isna(c[k]) for k in req):
        return None

    atr = float(c["atr"])
    rsi = float(c["rsi"])
    adx = float(c["adx"])

    c_range = c["high"] - c["low"]
    c_body = abs(c["close"] - c["open"])
    if c_range <= 0 or (c_body / c_range) < 0.30:
        return None
    if c_body > (2.1 * atr):
        return None

    ema_cross_long = (ema_9_15_crossed(df_closed, "LONG", lookback=4) or (c["close"] > c["ema9"] and p["close"] <= p["ema9"])) and (c["ema9"] > c["ema15"])
    ema_cross_short = (ema_9_15_crossed(df_closed, "SHORT", lookback=4) or (c["close"] < c["ema9"] and p["close"] >= p["ema9"])) and (c["ema9"] < c["ema15"])

    sr_pivot_long, sr_pivot_short = detect_sr_and_pivot_signals(df_closed)
    bull_sweep, bear_sweep = detect_liquidity_sweep(df_closed)
    bull_engulf, bear_engulf = detect_engulfing(df_closed)
    bull_fvg, bear_fvg = detect_fvg_retest(df_closed)
    bull_fibo, bear_fibo = detect_fibo_golden_pocket(df_closed)

    bb_break_long = (c["close"] > c["bb_upper"]) and (p["close"] <= p["bb_upper"])
    bb_break_short = (c["close"] < c["bb_lower"]) and (p["close"] >= p["bb_lower"])

    trigger_long = ema_cross_long or sr_pivot_long or bull_sweep or bull_engulf or bull_fvg or bull_fibo or bb_break_long
    trigger_short = ema_cross_short or sr_pivot_short or bear_sweep or bear_engulf or bear_fvg or bear_fibo or bb_break_short

    macd_long = (c["macd"] > c["macd_sig"]) or bull_sweep or bull_engulf
    macd_short = (c["macd"] < c["macd_sig"]) or bear_sweep or bear_engulf

    trend_long = (c["supertrend_dir"] == 1) or (c["close"] > c["ema50"]) or bull_sweep
    trend_short = (c["supertrend_dir"] == -1) or (c["close"] < c["ema50"]) or bear_sweep

    vwap_long = (c["close"] >= c["vwap"]) or bull_sweep
    vwap_short = (c["close"] <= c["vwap"]) or bear_sweep

    if adx < 16.0 and not (bull_sweep or bear_sweep):
        return None

    live_ok_long = live_c["close"] >= (c["close"] - 0.30 * atr)
    live_ok_short = live_c["close"] <= (c["close"] + 0.30 * atr)

    long_confirmed = (
        trigger_long
        and macd_long
        and trend_long
        and vwap_long
        and live_ok_long
        and c["close"] > c["open"]
        and (42 <= rsi <= 73)
    )

    short_confirmed = (
        trigger_short
        and macd_short
        and trend_short
        and vwap_short
        and live_ok_short
        and c["close"] < c["open"]
        and (27 <= rsi <= 58)
    )

    if not long_confirmed and not short_confirmed:
        return None

    is_long = long_confirmed
    direction = "CE" if is_long else "PE"

    setups = []
    score = 7.6

    if (is_long and bull_sweep) or (not is_long and bear_sweep):
        setups.append("SMC Liquidity Sweep")
        score += 0.8
    if (is_long and bull_engulf) or (not is_long and bear_engulf):
        setups.append("Engulfing OrderBlock")
        score += 0.6
    if (is_long and bull_fvg) or (not is_long and bear_fvg):
        setups.append("FVG Retest")
        score += 0.6
    if (is_long and bull_fibo) or (not is_long and bear_fibo):
        setups.append("Fibo 61.8% Pocket")
        score += 0.6
    if (is_long and sr_pivot_long) or (not is_long and sr_pivot_short):
        setups.append("S/R & Pivot Breakout")
        score += 0.6
    if (is_long and ema_cross_long) or (not is_long and ema_cross_short):
        setups.append("EMA 9/15 Cross")
        score += 0.5
    if (is_long and bb_break_long) or (not is_long and bb_break_short):
        setups.append("Bollinger Breakout")
        score += 0.5

    if (is_long and c["close"] > c["vwap"]) or (not is_long and c["close"] < c["vwap"]):
        score += 0.4
    if adx >= 20:
        score += 0.4

    final_score = min(round(score, 1), 10.0)
    if final_score < MIN_CONFIRM_SCORE:
        return None

    setup_text = " + ".join(setups[:4])
    low_opt = find_live_low_premium(
        smartApi, scrip_df, name, info["opt_exch"], live_spot, direction, info["step"]
    )

    icon = "🟢" if is_long else "🔴"
    act = "BUY CALL (CE)" if is_long else "BUY PUT (PE)"
    t_str = now_ist().strftime("%d-%b-%Y %I:%M:%S %p IST")

    lines = [
        f"{icon} <b>OPTIONMASTER 360 — {final_score}/10 CONFIRM SIGNAL</b>",
        "",
        f"📊 <b>Index:</b> {name} | <b>{act}</b>",
        f"🎯 <b>Live Spot:</b> {live_spot} | ADX: {adx:.1f} | RSI: {rsi:.1f}",
        f"🧱 <b>Support:</b> {round(float(c['sup_10']), 1)} | <b>Resistance:</b> {round(float(c['res_10']), 1)}",
        ""
    ]

    if low_opt:
        lp = low_opt["ltp"]
        sl_pts = round(max(3.0, lp * 0.25), 1)
        t1_pts = round(max(4.0, lp * 0.35), 1)
        t2_pts = round(max(7.0, lp * 0.65), 1)
        t3_pts = round(max(10.5, lp * 1.0), 1)
        lines.extend([
            "💎 <b>LOW PREMIUM OPTION (LIVE):</b>",
            f"   📌 <b>Strike:</b> <code>{low_opt['symbol']}</code>",
            f"   💰 <b>Entry:</b> <b>Rs {lp}</b>",
            f"   ⚡ <b>T1:</b> Rs {round(lp + t1_pts, 2)} (+{t1_pts})",
            f"   ⚡ <b>T2:</b> Rs {round(lp + t2_pts, 2)} (+{t2_pts})",
            f"   ⚡ <b>T3:</b> Rs {round(lp + t3_pts, 2)} (+{t3_pts})",
            f"   🛡️ <b>Strict SL:</b> Rs {max(1.0, round(lp - sl_pts, 2))} (-{sl_pts} pts)",
            ""
        ])
    else:
        step = info["step"]
        approx_k = round(live_spot / step) * step + (step * 5 if is_long else -step * 5)
        lines.extend([
            f"💎 <b>Strike:</b> <code>{name} {int(approx_k)} {direction}</code> (Rs 6-20 range)",
            "   💰 <b>Entry:</b> Rs 10 - Rs 15 | <b>T1:</b> +4 | <b>T2:</b> +7 | <b>SL:</b> -3 pts",
            ""
        ])

    lines.extend([
        f"📐 <b>A-to-Z Setup:</b> {setup_text}",
        "✅ <b>Confirm:</b> VWAP + Pivot S/R + MACD + Supertrend + EMA 50",
        f"⏰ <b>Time:</b> {t_str}",
        "",
        "💡 <i>T1 hit hote hi partial profit book / SL trail karein!</i>"
    ])

    return "\n".join(lines), direction


def main():
    abhi = now_ist()
    print(f"Scan Time: {abhi.strftime('%d-%m-%Y %I:%M:%S %p IST')}")

    if abhi.weekday() >= 5:
        return

    mins = abhi.hour * 60 + abhi.minute
    if not ((9 * 60 + 15) <= mins <= (15 * 60 + 30)):
        return

    state = load_state()
    smartApi = angel_login()
    if not smartApi:
        return

    scrip_df = fetch_angel_scrip_master()
    start_ts = time.time()

    while (time.time() - start_ts) < MAX_SESSION_SEC:
        cur = now_ist()
        if (cur.hour * 60 + cur.minute) > (15 * 60 + 30):
            break

        for name, info in INDICES.items():
            res = analyze_index_10_by_10(smartApi, scrip_df, name, info)
            if res:
                msg, direction = res
                cd_key = f"{name}_{direction}"
                if is_in_cooldown(state, cd_key):
                    continue
                send_telegram(msg)
                state["cooldowns"][cd_key] = time.time()
                save_state(state)

        time.sleep(25)

    print("Scan cycle completed cleanly.")


if __name__ == "__main__":
    main()
