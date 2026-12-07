import os
import time
import pyotp
import requests
import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime, timezone, timedelta
from SmartApi import SmartConnect

# Reads from GitHub Secrets first; falls back to provided values if Secrets are empty
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN") or "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas"
CHAT_ID = os.environ.get("CHAT_ID") or "8614440597"

ANGEL_API_KEY = os.environ.get("ANGEL_API_KEY") or "PWteqQyK"
ANGEL_CLIENT_ID = os.environ.get("ANGEL_CLIENT_ID") or "J53344693"
ANGEL_PIN = os.environ.get("ANGEL_PIN") or "50750"
ANGEL_TOTP_SECRET = os.environ.get("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY"

MIN_ACCURACY_SCORE = 8.5  # Strict 8.5/10 to 10/10 Pro Filter

INDICES = {
    "NIFTY": {"yf_symbol": "^NSEI", "exchange": "NFO", "step": 50},
    "BANKNIFTY": {"yf_symbol": "^NSEBANK", "exchange": "NFO", "step": 100},
    "SENSEX": {"yf_symbol": "^BSESN", "exchange": "BFO", "step": 100},
}


def send_telegram(msg):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        print("Telegram credentials missing!")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": msg, "parse_mode": "Markdown"}
    r = requests.post(url, json=payload, timeout=15)
    print("Telegram Response:", r.status_code)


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
        return None, None, None

    opt_df["expiry_dt"] = pd.to_datetime(opt_df["expiry"], format="%d%b%Y", errors="coerce")
    opt_df = opt_df.dropna(subset=["expiry_dt"])
    ist = timezone(timedelta(hours=5, minutes=30))
    today = datetime.now(ist).date()
    opt_df = opt_df[opt_df["expiry_dt"].dt.date >= today]

    if opt_df.empty:
        return None, None, None

    nearest_expiry = opt_df["expiry_dt"].min()
    exp_df = opt_df[opt_df["expiry_dt"] == nearest_expiry].copy()
    exp_df["strike_val"] = exp_df["strike"].astype(float) / 100.0

    exp_df = exp_df[
        (exp_df["strike_val"] >= spot_price * 0.88) &
        (exp_df["strike_val"] <= spot_price * 1.12)
    ].copy()
    exp_df["dist"] = (exp_df["strike_val"] - spot_price).abs()
    exp_df = exp_df.sort_values("dist")

    low_prem_opt = None
    high_prem_opt = None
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
                if 115.0 <= ltp <= 145.0 and high_prem_opt is None:
                    high_prem_opt = {"symbol": tsym, "strike": strike_v, "ltp": ltp}
            time.sleep(0.15)
        except Exception:
            continue

        if low_prem_opt and high_prem_opt and atm_opt:
            break

    return low_prem_opt, high_prem_opt, atm_opt


def calculate_indicators(df):
    df["EMA9"] = df["Close"].ewm(span=9, adjust=False).mean()
    df["EMA15"] = df["Close"].ewm(span=15, adjust=False).mean()
    df["EMA50"] = df["Close"].ewm(span=50, adjust=False).mean()

    delta = df["Close"].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
    rs = gain / loss
    df["RSI"] = 100 - (100 / (1 + rs))

    high_low = df["High"] - df["Low"]
    high_close = np.abs(df["High"] - df["Close"].shift())
    low_close = np.abs(df["Low"] - df["Close"].shift())
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df["ATR"] = tr.rolling(14).mean()

    hl2 = (df["High"] + df["Low"]) / 2
    upperband = hl2 + (3.0 * df["ATR"])
    lowerband = hl2 - (3.0 * df["ATR"])
    supertrend = [True] * len(df)
    for i in range(1, len(df)):
        if df["Close"].iloc[i] > upperband.iloc[i - 1]:
            supertrend[i] = True
        elif df["Close"].iloc[i] < lowerband.iloc[i - 1]:
            supertrend[i] = False
        else:
            supertrend[i] = supertrend[i - 1]
    df["Supertrend_Bull"] = supertrend

    plus_dm = df["High"].diff()
    minus_dm = df["Low"].diff().abs()
    plus_dm = np.where((plus_dm > minus_dm) & (plus_dm > 0), plus_dm, 0.0)
    minus_dm = np.where((minus_dm > plus_dm) & (df["Low"].diff() < 0), minus_dm, 0.0)
    tr14 = tr.rolling(14).sum()
    plus_di = 100 * (pd.Series(plus_dm, index=df.index).rolling(14).sum() / tr14)
    minus_di = 100 * (pd.Series(minus_dm, index=df.index).rolling(14).sum() / tr14)
    dx = (np.abs(plus_di - minus_di) / (plus_di + minus_di)) * 100
    df["ADX"] = dx.rolling(14).mean()

    df["SR_High"] = df["High"].rolling(10).max().shift(1)
    df["SR_Low"] = df["Low"].rolling(10).min().shift(1)
    df["Liq_High"] = df["High"].rolling(20).max().shift(1)
    df["Liq_Low"] = df["Low"].rolling(20).min().shift(1)
    return df


def analyze_index(smartApi, scrip_df, name, info):
    df = yf.download(info["yf_symbol"], period="5d", interval="15m", progress=False)
    if df.empty or len(df) < 55:
        print(f"{name}: Data insufficient.")
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = calculate_indicators(df)
    curr = df.iloc[-1]
    prev = df.iloc[-2]

    spot = float(curr["Close"])
    ema9, ema15, ema50 = float(curr["EMA9"]), float(curr["EMA15"]), float(curr["EMA50"])
    prev_ema9, prev_ema15 = float(prev["EMA9"]), float(prev["EMA15"])
    rsi = float(curr["RSI"])
    adx = float(curr["ADX"])
    atr = float(curr["ATR"])
    st_bull = bool(curr["Supertrend_Bull"])
    sr_high, sr_low = float(curr["SR_High"]), float(curr["SR_Low"])
    liq_high, liq_low = float(curr["Liq_High"]), float(curr["Liq_Low"])

    setup = None
    direction = None
    sl_zone_info = ""
    score = 7.0

    # 1. SMC Liquidity Sweep (SL Hunting Reversal)
    if float(curr["Low"]) < liq_low and spot > liq_low and rsi < 48:
        setup = "SMC Bullish SL Hunt Reversal"
        direction = "CE"
        sl_zone_info = f"Buyers ke SL ({liq_low:.1f}) sweep ho chuke hain → Tez bounce!"
        score += 2.0
    elif float(curr["High"]) > liq_high and spot < liq_high and rsi > 52:
        setup = "SMC Bearish SL Hunt Reversal"
        direction = "PE"
        sl_zone_info = f"Sellers ke SL ({liq_high:.1f}) sweep ho chuke hain → Tez girawat!"
        score += 2.0

    # 2. SR Channel Breakout / Breakdown (BOS)
    elif spot > sr_high and st_bull and spot > ema50:
        setup = "SR Channel Breakout (BOS)"
        direction = "CE"
        sl_zone_info = f"Sellers ke SL ({liq_high:.1f}) ke upar breakout!"
        score += 1.5
    elif spot < sr_low and not st_bull and spot < ema50:
        setup = "SR Channel Breakdown (BOS)"
        direction = "PE"
        sl_zone_info = f"Buyers ke SL ({liq_low:.1f}) ke neeche breakdown!"
        score += 1.5

    # 3. EMA 9/15 Cross + Double Trend Filter
    elif prev_ema9 <= prev_ema15 and ema9 > ema15 and st_bull and spot > ema50:
        setup = "EMA 9/15 Bullish Cross"
        direction = "CE"
        sl_zone_info = f"Neeche {liq_low:.1f} par SL safe | Upar target {liq_high:.1f}"
        score += 1.5
    elif prev_ema9 >= prev_ema15 and ema9 < ema15 and not st_bull and spot < ema50:
        setup = "EMA 9/15 Bearish Cross"
        direction = "PE"
        sl_zone_info = f"Upar {liq_high:.1f} par SL safe | Neeche target {liq_low:.1f}"
        score += 1.5

    if not setup:
        print(f"{name} @ {spot:.2f}: Abhi koi breakout/SL-hunt setup nahi bana (RSI={rsi:.1f}, ADX={adx:.1f}).")
        return None

    # Extra Confirmation Points for 8.5/10 to 10/10 Rating
    if adx > 18:
        score += 0.5
    if adx > 25:
        score += 0.5
    if (direction == "CE" and 52 <= rsi <= 70) or (direction == "PE" and 30 <= rsi <= 48):
        score += 0.5
    if (direction == "CE" and ema9 > ema15 > ema50) or (direction == "PE" and ema9 < ema15 < ema50):
        score += 0.5

    score = min(round(score, 1), 10.0)

    if score < MIN_ACCURACY_SCORE:
        print(f"{name}: Setup mila ({setup}) lekin score {score}/10 kam hai — skipped.")
        return None

    print(f"{name}: SIGNAL CONFIRMED ({setup}) — Score {score}/10! Fetching live strikes...")

    low_opt, high_opt, atm_opt = find_live_options(
        smartApi, scrip_df, name, info["exchange"], spot, direction
    )

    if direction == "CE":
        t1 = spot + (0.8 * atr)
        t2 = spot + (1.5 * atr)
        sl = spot - (0.7 * atr)
        action_label = "CALL BUY (CE)"
        icon = "🟢"
    else:
        t1 = spot - (0.8 * atr)
        t2 = spot - (1.5 * atr)
        sl = spot + (0.7 * atr)
        action_label = "PUT BUY (PE)"
        icon = "🔴"

    if low_opt:
        lp = low_opt["ltp"]
        low_block = (
            f"💎 *1. LIVE LOW PREMIUM (₹5–₹11 OTM):*\n"
            f"   📌 *Symbol:* `{low_opt['symbol']}`\n"
            f"   🎯 *Live Entry:* *₹{lp:.2f}*\n"
            f"   ⚡ *Targets:* ₹{lp+4:.1f} → ₹{lp+6.5:.1f} → ₹{lp+9:.1f}\n"
            f"   🛡️ *Anti-Hunt SL:* ₹{max(1.0, lp-2.5):.1f} (-2.5 pts)\n\n"
        )
    else:
        low_block = "💎 *1. LOW PREMIUM (OTM):* Nearest ₹6–₹10 strike check karein\n\n"

    if high_opt:
        hp = high_opt["ltp"]
        high_block = (
            f"💰 *2. LIVE HIGH PREMIUM (₹115–₹145 ITM):*\n"
            f"   📌 *Symbol:* `{high_opt['symbol']}`\n"
            f"   🎯 *Live Entry:* *₹{hp:.2f}*\n"
            f"   ⚡ *Targets:* ₹{hp+25:.1f} → ₹{hp+45:.1f} → ₹{hp+70:.1f}\n"
            f"   🛡️ *Anti-Hunt SL:* ₹{hp-18:.1f} (-18 pts)\n\n"
        )
    else:
        high_block = "💰 *2. HIGH PREMIUM (ITM):* Nearest ₹120–₹140 strike check karein\n\n"

    atm_line = (
        f"⚖️ *Live ATM:* `{atm_opt['symbol']}` @ *₹{atm_opt['ltp']:.2f}*\n"
        if atm_opt else ""
    )

    ist = timezone(timedelta(hours=5, minutes=30))
    now_str = datetime.now(ist).strftime("%d-%m-%Y %I:%M %p IST")

    msg = (
        f"{icon} *OPTIONMASTER 360 — PRO SIGNAL ({score}/10)*\n\n"
        f"📊 *Index:* {name} | *Action:* *{action_label}*\n"
        f"⭐ *Accuracy:* *{score}/10* | ADX: {adx:.1f} | RSI: {rsi:.1f}\n\n"
        f"🔍 *LIQUIDITY / SL ZONE:*\n"
        f"   👉 {sl_zone_info}\n\n"
        f"🎯 *Spot:* {spot:.2f} | ⚡ *T1:* {t1:.2f} | 🛡️ *SL:* {sl:.2f}\n\n"
        f"{low_block}"
        f"{high_block}"
        f"{atm_line}"
        f"📐 *Setup:* {setup} | *Confirm:* Supertrend + EMA 50\n"
        f"⏰ *Time:* {now_str}\n\n"
        f"💡 _Target 1 hit hote hi profit book karein!_"
    )
    return msg


def main():
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    print(f"Scan Time: {now.strftime('%d-%m-%Y %I:%M:%S %p IST')}")

    if now.weekday() >= 5:
        print("Weekend - Indian Options Market Closed.")
        return

    current_time = now.time()
    market_open = datetime.strptime("09:15", "%H:%M").time()
    market_close = datetime.strptime("15:30", "%H:%M").time()

    if not (market_open <= current_time <= market_close):
        print("Outside Indian Market Hours (9:15 AM - 3:30 PM IST).")
        return

    smartApi = angel_login()
    if not smartApi:
        return

    scrip_df = fetch_angel_scrip_master()

    for name, info in INDICES.items():
        res = analyze_index(smartApi, scrip_df, name, info)
        if res:
            send_telegram(res)


if __name__ == "__main__":
    main()
