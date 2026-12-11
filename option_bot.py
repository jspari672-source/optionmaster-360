import os
import sys
import json
import time
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor

import ccxt
import numpy as np
import pandas as pd
import requests

# ============================================================
# COINPULSE 360 PRO SMC - TOP-DOWN SNIPER EDITION
# 1H + 30m + 15m Trend & Big Reversal Targets + 5m Sniper Entry
# All 160+ A-Z CoinDCX/CoinSwitch Pairs
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "coinpulse_state.json"

TOKEN = os.getenv("TELEGRAM_TOKEN", "9221211203:AAFTZf2XXYeUOKQm8rKda-oghMwxUtTgtcA").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "8614440597").strip()

IST = timezone(timedelta(hours=5, minutes=30))

TIMEFRAME_SNIPER = "5m"
TIMEFRAME_SWING = "15m"
TIMEFRAME_MID = "30m"
TIMEFRAME_HTF = "1h"

MIN_SCORE = 8.4
MAX_OPEN_TRADES = 5
COOLDOWN_MINUTES = 180
MAX_DAILY_LOSSES = 3
EXPIRY_HOURS = 36

SCAN_INTERVAL = 60

# A-to-Z All CoinDCX & CoinSwitch Liquid USDT Pairs (Futures & Spot)
PAIRS = [
    # 1000-Multiplier Meme / Micro Pairs (CoinDCX / CoinSwitch Futures Standard)
    "1000BONK/USDT", "1000CAT/USDT", "1000FLOKI/USDT", "1000LUNC/USDT",
    "1000PEPE/USDT", "1000RATS/USDT", "1000SATS/USDT", "1000SHIB/USDT",
    "1000WHY/USDT", "1000X/USDT", "1000XEC/USDT",
    # A
    "AAVE/USDT", "ACE/USDT", "ACH/USDT", "ACT/USDT", "ADA/USDT", "AEVO/USDT",
    "AGLD/USDT", "AI/USDT", "ALGO/USDT", "ALICE/USDT", "ALPHA/USDT", "ALT/USDT",
    "ANKR/USDT", "APE/USDT", "API3/USDT", "APT/USDT", "AR/USDT", "ARB/USDT",
    "ARKM/USDT", "ASTR/USDT", "ATOM/USDT", "AUCTION/USDT", "AVAX/USDT", "AXL/USDT", "AXS/USDT",
    # B
    "BAKE/USDT", "BANANA/USDT", "BAND/USDT", "BAT/USDT", "BCH/USDT", "BEAMX/USDT",
    "BEL/USDT", "BICO/USDT", "BIGTIME/USDT", "BLUR/USDT", "BNB/USDT", "BOME/USDT",
    "BONK/USDT", "BRETT/USDT", "BSV/USDT", "BTC/USDT",
    # C
    "C98/USDT", "CAKE/USDT", "CATI/USDT", "CELO/USDT", "CELR/USDT", "CFX/USDT",
    "CHR/USDT", "CHZ/USDT", "CKB/USDT", "COMP/USDT", "CORE/USDT", "COTI/USDT",
    "CRV/USDT", "CTSI/USDT", "CYBER/USDT",
    # D
    "DASH/USDT", "DENT/USDT", "DOGE/USDT", "DOGS/USDT", "DOT/USDT", "DYDX/USDT", "DYM/USDT",
    # E
    "EDU/USDT", "EGLD/USDT", "EIGEN/USDT", "ENA/USDT", "ENJ/USDT", "ENS/USDT",
    "EOS/USDT", "ETC/USDT", "ETH/USDT", "ETHFI/USDT",
    # F
    "FET/USDT", "FIL/USDT", "FLOKI/USDT", "FLOW/USDT", "FTM/USDT", "FXS/USDT",
    # G
    "GALA/USDT", "GAS/USDT", "GLM/USDT", "GMT/USDT", "GMX/USDT", "GOAT/USDT",
    "GRASS/USDT", "GRT/USDT",
    # H
    "HBAR/USDT", "HIFI/USDT", "HIGH/USDT", "HMSTR/USDT", "HOOK/USDT", "HOT/USDT",
    # I
    "ICP/USDT", "ICX/USDT", "ID/USDT", "IMX/USDT", "INJ/USDT", "IO/USDT",
    "IOST/USDT", "IOTA/USDT", "IOTX/USDT",
    # J
    "JASMY/USDT", "JTO/USDT", "JUP/USDT",
    # K
    "KAS/USDT", "KAVA/USDT", "KDA/USDT", "KNC/USDT", "KSM/USDT",
    # L
    "LDO/USDT", "LINK/USDT", "LISTA/USDT", "LPT/USDT", "LQTY/USDT", "LRC/USDT",
    "LTC/USDT", "LUNA2/USDT",
    # M
    "MAGIC/USDT", "MANA/USDT", "MANTA/USDT", "MASK/USDT", "MATIC/USDT", "ME/USDT",
    "MEME/USDT", "METIS/USDT", "MEW/USDT", "MINA/USDT", "MKR/USDT", "MOODENG/USDT", "MOVE/USDT",
    # N
    "NEAR/USDT", "NEIRO/USDT", "NEO/USDT", "NFP/USDT", "NOT/USDT", "NTRN/USDT",
    # O
    "OM/USDT", "ONDO/USDT", "ONE/USDT", "ONT/USDT", "OP/USDT", "ORDI/USDT",
    # P
    "PENDLE/USDT", "PEOPLE/USDT", "PEPE/USDT", "PIXEL/USDT", "PNUT/USDT", "POL/USDT",
    "POPCAT/USDT", "PORTAL/USDT", "PYTH/USDT",
    # Q - R
    "QNT/USDT", "QTUM/USDT", "RARE/USDT", "RDNT/USDT", "RENDER/USDT", "REZ/USDT",
    "RLC/USDT", "ROSE/USDT", "RSR/USDT", "RUNE/USDT", "RVN/USDT",
    # S
    "SAGA/USDT", "SAND/USDT", "SCR/USDT", "SEI/USDT", "SFP/USDT", "SHIB/USDT",
    "SKL/USDT", "SNX/USDT", "SOL/USDT", "SPELL/USDT", "SSV/USDT", "STORJ/USDT",
    "STRK/USDT", "STX/USDT", "SUI/USDT", "SUN/USDT", "SUPER/USDT", "SUSHI/USDT", "SXP/USDT",
    # T
    "TAO/USDT", "THETA/USDT", "TIA/USDT", "TLM/USDT", "TON/USDT", "TRB/USDT",
    "TRU/USDT", "TRX/USDT", "TURBO/USDT", "TWT/USDT",
    # U - V - W - X - Y - Z
    "UMA/USDT", "UNI/USDT", "USTC/USDT", "VANRY/USDT", "VET/USDT", "VIRTUAL/USDT",
    "W/USDT", "WIF/USDT", "WLD/USDT", "WOO/USDT", "XAI/USDT", "XLM/USDT",
    "XRP/USDT", "XTZ/USDT", "YFI/USDT", "YGG/USDT", "ZEC/USDT", "ZEN/USDT",
    "ZETA/USDT", "ZIL/USDT", "ZK/USDT", "ZRO/USDT", "ZRX/USDT"
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

# Multi-Exchange Fallback (KuCoin -> OKX -> Binance)
EXCHANGES = [
    ("KuCoin", ccxt.kucoinfutures({"enableRateLimit": True, "timeout": 12000})),
    ("OKX", ccxt.okx({"enableRateLimit": True, "timeout": 12000, "options": {"defaultType": "swap"}})),
    ("Binance", ccxt.binanceusdm({"enableRateLimit": True, "timeout": 12000})),
]


# ============================================================
# STATE MANAGEMENT
# ============================================================

def now():
    return datetime.now(IST)


def default_state():
    return {
        "date": now().strftime("%Y-%m-%d"),
        "daily_losses": 0,
        "total_signals": 0,
        "wins": 0,
        "losses": 0,
        "cooldowns": {},
        "open_trades": []
    }


def load_state():
    if not STATE_FILE.exists():
        return default_state()
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        base = default_state()
        base.update(state)
        if base["date"] != now().strftime("%Y-%m-%d"):
            base["date"] = now().strftime("%Y-%m-%d")
            base["daily_losses"] = 0
        return base
    except Exception:
        logging.exception("State load failed")
        return default_state()


def _json_safe(obj):
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    return str(obj)


def save_state(state):
    temp = STATE_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2, default=_json_safe), encoding="utf-8")
    temp.replace(STATE_FILE)


# ============================================================
# TELEGRAM
# ============================================================

def telegram(message):
    print(message)
    if not TOKEN or not CHAT_ID:
        return
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": message,
                "parse_mode": "HTML"
            },
            timeout=15
        )
        response.raise_for_status()
    except Exception as exc:
        logging.error("Telegram error: %s", exc)


# ============================================================
# MARKET DATA ENGINE (MULTI-EXCHANGE LIVE)
# ============================================================

def _map_symbol(ex_name, symbol):
    if ex_name in ("KuCoin", "OKX"):
        return symbol.replace("/USDT", "/USDT:USDT")
    return symbol


def fetch_ohlcv(symbol, timeframe, limit=100, preferred_ex=None):
    ordered = EXCHANGES
    if preferred_ex:
        ordered = [x for x in EXCHANGES if x[0] == preferred_ex] + [x for x in EXCHANGES if x[0] != preferred_ex]

    for ex_name, ex in ordered:
        try:
            mapped = _map_symbol(ex_name, symbol)
            raw = ex.fetch_ohlcv(mapped, timeframe=timeframe, limit=limit)
            if not raw or len(raw) < 65:
                continue

            df = pd.DataFrame(raw, columns=[
                "timestamp", "open", "high", "low", "close", "volume"
            ])
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
            for col in ["open", "high", "low", "close", "volume"]:
                df[col] = pd.to_numeric(df[col], errors="coerce")

            df = df.iloc[:-1].dropna().reset_index(drop=True)
            if len(df) >= 60:
                return df, ex_name
        except Exception:
            continue
    return None, None


def fetch_live_price(symbol):
    for ex_name, ex in EXCHANGES:
        try:
            mapped = _map_symbol(ex_name, symbol)
            ticker = ex.fetch_ticker(mapped)
            if ticker and ticker.get("last"):
                return float(ticker["last"])
        except Exception:
            continue
    return None


def fetch_orderbook(symbol):
    for ex_name, ex in EXCHANGES:
        try:
            mapped = _map_symbol(ex_name, symbol)
            book = ex.fetch_order_book(mapped, limit=20)
            bid_volume = sum(float(x[1]) for x in book["bids"][:10])
            ask_volume = sum(float(x[1]) for x in book["asks"][:10])
            total = bid_volume + ask_volume
            if total <= 0:
                continue
            return {
                "bid": bid_volume,
                "ask": ask_volume,
                "imbalance": (bid_volume - ask_volume) / total
            }
        except Exception:
            continue
    return None


def fetch_funding(symbol):
    for ex_name, ex in EXCHANGES:
        try:
            mapped = _map_symbol(ex_name, symbol)
            result = ex.fetch_funding_rate(mapped)
            if result and result.get("fundingRate") is not None:
                return float(result["fundingRate"])
        except Exception:
            continue
    return 0.0


# ============================================================
# TECHNICAL INDICATORS + SUPPLY/DEMAND ZONES
# ============================================================

def add_indicators(df):
    df = df.copy()
    c = df["close"]
    h = df["high"]
    l = df["low"]
    v = df["volume"]

    for period in [9, 15, 20, 21, 50]:
        df[f"ema{period}"] = c.ewm(span=period, adjust=False).mean()

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    df["macd"] = ema12 - ema26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()

    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    previous = c.shift(1)
    tr = pd.concat([
        h - l,
        (h - previous).abs(),
        (l - previous).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()

    up = h.diff()
    down = -l.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0), index=df.index)
    plus_di = 100 * plus_dm.ewm(alpha=1/14).mean() / df["atr"].replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=1/14).mean() / df["atr"].replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1/14).mean()

    df["vol_ma"] = v.rolling(20).mean()
    df["vol_ratio"] = v / df["vol_ma"].replace(0, np.nan)

    df["support_10"] = l.rolling(10).min().shift(1)
    df["resistance_10"] = h.rolling(10).max().shift(1)
    df["demand_zone_50"] = l.rolling(50).min().shift(1)
    df["supply_zone_50"] = h.rolling(50).max().shift(1)

    # Proper Supertrend (10, 3)
    hl2 = (h + l) / 2.0
    upper_basic = hl2 + 3.0 * df["atr"]
    lower_basic = hl2 - 3.0 * df["atr"]
    upper_band = upper_basic.copy()
    lower_band = lower_basic.copy()
    st_dir = pd.Series(1, index=df.index)

    for i in range(1, len(df)):
        if upper_basic.iloc[i] < upper_band.iloc[i - 1] or c.iloc[i - 1] > upper_band.iloc[i - 1]:
            upper_band.iloc[i] = upper_basic.iloc[i]
        else:
            upper_band.iloc[i] = upper_band.iloc[i - 1]

        if lower_basic.iloc[i] > lower_band.iloc[i - 1] or c.iloc[i - 1] < lower_band.iloc[i - 1]:
            lower_band.iloc[i] = lower_basic.iloc[i]
        else:
            lower_band.iloc[i] = lower_band.iloc[i - 1]

        if st_dir.iloc[i - 1] == 1:
            st_dir.iloc[i] = -1 if c.iloc[i] < lower_band.iloc[i] else 1
        else:
            st_dir.iloc[i] = 1 if c.iloc[i] > upper_band.iloc[i] else -1

    df["supertrend_dir"] = st_dir
    return df


# ============================================================
# 5M SNIPER SMC DETECTION (SWEEP + ENGULFING + FVG + BOS + EMA BOUNCE)
# ============================================================

def detect_5m_sniper(df5):
    c = df5.iloc[-1]
    p = df5.iloc[-2]

    # 1. 5m Liquidity Sweep
    bull_sweep = (
        ((c.low < c.support_10 and c.close > c.support_10) or
         (p.low < p.support_10 and p.close > p.support_10))
        and c.close > c.open
    )
    bear_sweep = (
        ((c.high > c.resistance_10 and c.close < c.resistance_10) or
         (p.high > p.resistance_10 and p.close < p.resistance_10))
        and c.close < c.open
    )

    # 2. 5m Engulfing Order Block
    p_body = abs(p.close - p.open)
    c_body = abs(c.close - c.open)
    bull_engulf = (
        p_body > 0 and p.close < p.open and c.close > c.open and
        c.open <= p.close and c.close >= p.open and c_body >= (1.1 * p_body)
    )
    bear_engulf = (
        p_body > 0 and p.close > p.open and c.close < c.open and
        c.open >= p.close and c.close <= p.open and c_body >= (1.1 * p_body)
    )

    # 3. 5m Fair Value Gap (FVG) Bounce
    bull_fvg = False
    bear_fvg = False
    for idx in range(len(df5) - 7, len(df5) - 2):
        if idx < 2:
            continue
        c1 = df5.iloc[idx - 2]
        c3 = df5.iloc[idx]
        if c3.low > c1.high and c.low <= c3.low and c.close > c1.high and c.close > c.open:
            bull_fvg = True
        if c3.high < c1.low and c.high >= c3.high and c.close < c1.low and c.close < c.open:
            bear_fvg = True

    # 4. 5m Swing Break of Structure (BOS)
    swing_high = df5["high"].iloc[-22:-2].max()
    swing_low = df5["low"].iloc[-22:-2].min()
    bull_bos = c.close > swing_high and p.close <= swing_high and c.close > c.open
    bear_bos = c.close < swing_low and p.close >= swing_low and c.close < c.open

    # 5. 5m Fresh EMA 9/15 Cross or 20 EMA Pullback Bounce
    ema_bull = (
        (p.ema9 <= p.ema15 and c.ema9 > c.ema15) or
        (c.ema9 > c.ema15 and c.low <= c.ema20 and c.close > c.ema9)
    ) and c.close > c.open

    ema_bear = (
        (p.ema9 >= p.ema15 and c.ema9 < c.ema15) or
        (c.ema9 < c.ema15 and c.high >= c.ema20 and c.close < c.ema9)
    ) and c.close < c.open

    return {
        "bull_sweep": bool(bull_sweep),
        "bear_sweep": bool(bear_sweep),
        "bull_engulf": bool(bull_engulf),
        "bear_engulf": bool(bear_engulf),
        "bull_fvg": bool(bull_fvg),
        "bear_fvg": bool(bear_fvg),
        "bull_bos": bool(bull_bos),
        "bear_bos": bool(bear_bos),
        "ema_bull": bool(ema_bull),
        "ema_bear": bool(ema_bear)
    }


def get_htf_structure(df, lookback=30):
    """15m / 30m / 1H Trend Direction + Major Supply/Demand Reversal Levels"""
    if df is None or len(df) < 55:
        return "NEUTRAL", None, None, None
    c = df.iloc[-1]
    if pd.isna(c.ema21) or pd.isna(c.ema50) or pd.isna(c.atr):
        return "NEUTRAL", None, None, None

    major_supply = float(df["high"].iloc[-lookback:-1].max())
    major_demand = float(df["low"].iloc[-lookback:-1].min())
    atr_val = float(c.atr)

    if c.close > c.ema50 and c.ema21 > c.ema50:
        return "BULL", major_supply, major_demand, atr_val
    if c.close < c.ema50 and c.ema21 < c.ema50:
        return "BEAR", major_supply, major_demand, atr_val
    return "NEUTRAL", major_supply, major_demand, atr_val


def market_filters(symbol, direction):
    funding = fetch_funding(symbol)
    book = fetch_orderbook(symbol)

    if direction == "LONG" and funding > 0.001:
        return False, funding, book
    if direction == "SHORT" and funding < -0.001:
        return False, funding, book

    if book is not None:
        imbalance = book["imbalance"]
        if direction == "LONG" and imbalance < -0.25:
            return False, funding, book
        if direction == "SHORT" and imbalance > 0.25:
            return False, funding, book

    return True, funding, book


def format_price(price):
    if price >= 1000:
        return f"{price:,.2f}"
    if price >= 1:
        return f"{price:.4f}"
    if price >= 0.01:
        return f"{price:.6f}"
    return f"{price:.8f}"


# ============================================================
# TOP-DOWN SNIPER ENGINE (1H + 30M + 15M TREND -> 5M SNIPER ENTRY)
# ============================================================

def analyze(symbol):
    # Step 1: Pehle 15m, 30m, 1H ka bada rasta check karein
    df15, src = fetch_ohlcv(symbol, TIMEFRAME_SWING, limit=90)
    if df15 is None:
        return None

    df30, _ = fetch_ohlcv(symbol, TIMEFRAME_MID, limit=80, preferred_ex=src)
    df1h, _ = fetch_ohlcv(symbol, TIMEFRAME_HTF, limit=80, preferred_ex=src)
    if df30 is None or df1h is None:
        return None

    df15 = add_indicators(df15)
    df30 = add_indicators(df30)
    df1h = add_indicators(df1h)

    bias15, sup15, dem15, atr15 = get_htf_structure(df15, lookback=45)
    bias30, sup30, dem30, _ = get_htf_structure(df30, lookback=36)
    bias1h, sup1h, dem1h, _ = get_htf_structure(df1h, lookback=30)

    # Agar 15m + 30m + 1H teeno ek direction me nahi hain to turant skip (fast scan)
    if not ((bias15 == "BULL" and bias30 == "BULL" and bias1h == "BULL") or
            (bias15 == "BEAR" and bias30 == "BEAR" and bias1h == "BEAR")):
        return None

    # Step 2: Jab teeno bade timeframes confirm hon, tab 5m Sniper Entry pakdein
    df5, _ = fetch_ohlcv(symbol, TIMEFRAME_SNIPER, limit=90, preferred_ex=src)
    if df5 is None:
        return None

    df5 = add_indicators(df5)
    c5 = df5.iloc[-1]

    required = ["ema9", "ema15", "ema20", "ema50", "macd", "macd_signal", "rsi", "atr", "adx", "vol_ratio", "supertrend_dir"]
    if any(pd.isna(c5[x]) for x in required) or c5.atr <= 0 or atr15 is None or atr15 <= 0:
        return None

    # 5m Anti-FOMO Filter (Move shuru hote hi sniper entry, bhaagti candle ke peeche nahi)
    candle_range = c5.high - c5.low
    candle_body = abs(c5.close - c5.open)
    if candle_range <= 0 or (candle_body / candle_range) < 0.35:
        return None
    if candle_body > 2.2 * c5.atr:
        return None
    if abs(c5.close - c5.ema20) > 1.8 * c5.atr:
        return None

    smc5 = detect_5m_sniper(df5)

    long_trigger = any([
        smc5["bull_sweep"], smc5["bull_engulf"], smc5["bull_fvg"],
        smc5["bull_bos"], smc5["ema_bull"]
    ])
    short_trigger = any([
        smc5["bear_sweep"], smc5["bear_engulf"], smc5["bear_fvg"],
        smc5["bear_bos"], smc5["ema_bear"]
    ])

    long_sniper = (
        bias15 == "BULL" and
        long_trigger and
        c5.close > c5.open and
        c5.close > c5.ema50 and
        c5.supertrend_dir == 1 and
        c5.macd > c5.macd_signal and
        (45 <= c5.rsi <= 68) and
        c5.adx >= 16 and
        c5.vol_ratio >= 1.15
    )

    short_sniper = (
        bias15 == "BEAR" and
        short_trigger and
        c5.close < c5.open and
        c5.close < c5.ema50 and
        c5.supertrend_dir == -1 and
        c5.macd < c5.macd_signal and
        (32 <= c5.rsi <= 55) and
        c5.adx >= 16 and
        c5.vol_ratio >= 1.15
    )

    if not long_sniper and not short_sniper:
        return None

    direction = "LONG" if long_sniper else "SHORT"
    allowed, funding, book = market_filters(symbol, direction)
    if not allowed:
        return None

    entry = float(c5.close)
    atr_5m = float(c5.atr)

    # Step 3: 5m Sniper SL + 15m/30m/1H Bade Swing Targets (Reversal Wall Se Pehle)
    if direction == "LONG":
        walls = [w for w in [sup15, sup30, sup1h] if w is not None and w > entry]
        reversal_wall = min(walls) if walls else (entry + 4.5 * atr15)
        room_to_wall = reversal_wall - entry

        if room_to_wall < (1.40 * atr15):
            return None

        # Tight 5m Sniper SL (15m swing ke muqable chhota SL, lekin 5m noise ke bahar)
        sl = max(entry - (2.2 * atr_5m), entry - (1.25 * atr15))
        t1 = entry + (1.20 * atr15)
        t2 = min(entry + (2.30 * atr15), reversal_wall - (0.25 * atr15))
        t3 = min(entry + (3.50 * atr15), reversal_wall - (0.08 * atr15))

        if t2 <= t1:
            t2 = entry + (1.85 * atr15)
        if t3 <= t2:
            t3 = t2 + (0.85 * atr15)

        t1_pct = ((t1 - entry) / entry) * 100
        t3_pct = ((t3 - entry) / entry) * 100
        sl_pct = ((entry - sl) / entry) * 100
    else:
        floors = [f for f in [dem15, dem30, dem1h] if f is not None and f < entry]
        reversal_wall = max(floors) if floors else (entry - 4.5 * atr15)
        room_to_wall = entry - reversal_wall

        if room_to_wall < (1.40 * atr15):
            return None

        sl = min(entry + (2.2 * atr_5m), entry + (1.25 * atr15))
        t1 = entry - (1.20 * atr15)
        t2 = max(entry - (2.30 * atr15), reversal_wall + (0.25 * atr15))
        t3 = max(entry - (3.50 * atr15), reversal_wall + (0.08 * atr15))

        if t2 >= t1:
            t2 = entry - (1.85 * atr15)
        if t3 >= t2:
            t3 = t2 - (0.85 * atr15)

        t1_pct = ((entry - t1) / entry) * 100
        t3_pct = ((entry - t3) / entry) * 100
        sl_pct = ((sl - entry) / entry) * 100

    # Bade target ki shart: T1 kam se kam +0.75% hona chahiye
    if t1_pct < 0.75:
        return None

    smc_labels = []
    if smc5["bull_sweep"] or smc5["bear_sweep"]:
        smc_labels.append("5m SMC Sweep")
    if smc5["bull_engulf"] or smc5["bear_engulf"]:
        smc_labels.append("5m Engulfing")
    if smc5["bull_fvg"] or smc5["bear_fvg"]:
        smc_labels.append("5m FVG Bounce")
    if smc5["bull_bos"] or smc5["bear_bos"]:
        smc_labels.append("5m BOS")
    if smc5["ema_bull"] or smc5["ema_bear"]:
        smc_labels.append("5m EMA Bounce")

    score = 8.5
    if len(smc_labels) >= 2:
        score += 0.6
    if any([smc5["bull_sweep"], smc5["bear_sweep"], smc5["bull_engulf"], smc5["bear_engulf"]]):
        score += 0.4
    if c5.vol_ratio >= 1.40:
        score += 0.3
    if room_to_wall >= (2.8 * atr15):
        score += 0.2
    score = round(min(score, 10.0), 1)

    if score < MIN_SCORE:
        return None

    return {
        "symbol": symbol,
        "direction": direction,
        "entry": entry,
        "sl": sl,
        "t1": t1,
        "t2": t2,
        "t3": t3,
        "reversal_wall": reversal_wall,
        "t1_pct": round(t1_pct, 2),
        "t3_pct": round(t3_pct, 2),
        "sl_pct": round(sl_pct, 2),
        "score": score,
        "smc_str": " + ".join(smc_labels[:3]),
        "funding": float(funding),
        "imbalance": float(book["imbalance"]) if book else 0.0,
        "source": src,
        "timestamp": float(time.time()),
        "hit1": False,
        "hit2": False,
        "hit3": False
    }


def _safe_analyze(symbol):
    try:
        return analyze(symbol)
    except Exception:
        logging.exception("Analysis failed for %s", symbol)
        return None


# ============================================================
# LIVE TRADE TRACKER (T1 / T2 / T3 / SL ALERTS)
# ============================================================

def track_trades(state):
    for trade in list(state["open_trades"]):
        price = fetch_live_price(trade["symbol"])
        if price is None:
            continue

        is_long = trade["direction"] == "LONG"
        tag = f"<b>{trade['symbol']}</b> ({trade['direction']})"

        if time.time() - trade["timestamp"] > EXPIRY_HOURS * 3600:
            state["open_trades"].remove(trade)
            telegram(f"⏳ {tag}: 36h complete @ <b>${format_price(price)}</b> — Trade review/close karein.")
            continue

        sl_hit = price <= trade["sl"] if is_long else price >= trade["sl"]
        if sl_hit:
            state["open_trades"].remove(trade)
            if trade.get("hit2"):
                state["wins"] += 1
                telegram(f"✅ {tag}: T2 ke baad Trailing SL (T1) par safe profit exit @ <b>${format_price(price)}</b>!")
            elif trade.get("hit1"):
                state["wins"] += 1
                telegram(f"🟰 {tag}: T1 (50%) book ke baad Cost-to-Cost SL hit @ <b>${format_price(price)}</b> (No Loss)!")
            else:
                state["losses"] += 1
                state["daily_losses"] += 1
                telegram(f"❌ {tag}: SL HIT @ <b>${format_price(price)}</b> | Exit karein! (Aaj SL: {state['daily_losses']}/{MAX_DAILY_LOSSES})")
            continue

        t1_hit = price >= trade["t1"] if is_long else price <= trade["t1"]
        if not trade["hit1"] and t1_hit:
            trade["hit1"] = True
            trade["sl"] = trade["entry"]
            telegram(
                f"⚡ {tag}: <b>TARGET 1 HIT (+{trade['t1_pct']}%) @ ${format_price(price)}</b>!\n"
                f"💰 50% profit book karein aur SL ko Entry (<b>${format_price(trade['entry'])}</b>) par le aayein!"
            )

        t2_hit = price >= trade["t2"] if is_long else price <= trade["t2"]
        if trade["hit1"] and not trade["hit2"] and t2_hit:
            trade["hit2"] = True
            trade["sl"] = trade["t1"]
            telegram(
                f"✅ {tag}: <b>TARGET 2 HIT @ ${format_price(price)}</b>!\n"
                f"💰 25% aur book karein aur SL ko T1 (<b>${format_price(trade['t1'])}</b>) par trail karein!"
            )

        t3_hit = price >= trade["t3"] if is_long else price <= trade["t3"]
        if trade["hit2"] and t3_hit:
            state["wins"] += 1
            state["open_trades"].remove(trade)
            telegram(
                f"🏆 {tag}: <b>ALL TARGETS (T1, T2, T3 +{trade['t3_pct']}%) HIT @ ${format_price(price)}</b>!\n"
                f"🎉 Reversal zone se pehle poora profit book karke exit karein!"
            )


# ============================================================
# SEND REAL TRADING SIGNAL
# ============================================================

def publish_signal(state, signal):
    symbol = signal["symbol"]
    if any(t["symbol"] == symbol for t in state["open_trades"]):
        return
    if len(state["open_trades"]) >= MAX_OPEN_TRADES:
        return

    last = state["cooldowns"].get(symbol, 0)
    if time.time() - last < COOLDOWN_MINUTES * 60:
        return

    state["total_signals"] += 1
    state["open_trades"].append(signal)
    state["cooldowns"][symbol] = time.time()

    emoji = "🟢" if signal["direction"] == "LONG" else "🔴"
    action_line = "📈 Action: <b>BUY / LONG (5m Sniper Entry)</b>" if signal["direction"] == "LONG" else "📉 Action: <b>SELL / SHORT (5m Sniper Entry)</b>"
    wall_label = "Major Resistance (Reversal Zone)" if signal["direction"] == "LONG" else "Major Support (Reversal Zone)"
    trend_dir = "BULL" if signal["direction"] == "LONG" else "BEAR"
    time_str = now().strftime("%I:%M %p IST")

    telegram(
        f"{emoji} <b>COINPULSE 360 PRO SNIPER SIGNAL</b>\n\n"
        f"🪙 Pair: <b>{symbol}</b> (CoinDCX / CoinSwitch)\n"
        f"{action_line}\n"
        f"⭐ Accuracy: <b>{signal['score']}/10</b> | 15m+30m+1H: <b>ALL {trend_dir}</b>\n"
        f"⚙️ Leverage: <b>3x - 5x Isolated</b>\n"
        f"🎯 5m Sniper Entry: <b>${format_price(signal['entry'])}</b>\n\n"
        f"⚡ <b>TARGET 1: ${format_price(signal['t1'])}</b> (+{signal['t1_pct']}%)\n"
        f"✅ Target 2: <b>${format_price(signal['t2'])}</b>\n"
        f"🏆 Target 3: <b>${format_price(signal['t3'])}</b> (+{signal['t3_pct']}%)\n"
        f"🛡️ Sniper SL: <b>${format_price(signal['sl'])}</b> (-{signal['sl_pct']}%)\n"
        f"🚧 {wall_label}: <b>${format_price(signal['reversal_wall'])}</b>\n\n"
        f"📐 Trigger: <b>{signal['smc_str']}</b>\n"
        f"📊 OrderBook: <b>{signal['imbalance']:+.2f}</b> | Funding: <b>{signal['funding']:.5f}</b>\n"
        f"📡 Data: {signal['source']} | ⏰ {time_str}\n"
        f"💡 <i>T1 hit par 50% book + SL entry par lagayein!</i>"
    )


# ============================================================
# MAIN SCANNER & RUNNER
# ============================================================

def run_scan(state):
    track_trades(state)

    if state["daily_losses"] >= MAX_DAILY_LOSSES:
        logging.warning("Daily SL limit reached (%d). Naye signals band.", MAX_DAILY_LOSSES)
        return

    open_symbols = {t["symbol"] for t in state["open_trades"]}
    if len(open_symbols) >= MAX_OPEN_TRADES:
        return

    todo = [
        sym for sym in PAIRS
        if sym not in open_symbols
        and (time.time() - state["cooldowns"].get(sym, 0)) >= COOLDOWN_MINUTES * 60
    ]

    with ThreadPoolExecutor(max_workers=6) as pool:
        candidates = [sig for sig in pool.map(_safe_analyze, todo) if sig]

    logging.info("Scanned %d A-Z pairs (15m+30m+1H -> 5m Sniper) | Found %d signals", len(todo), len(candidates))

    candidates.sort(key=lambda x: x["score"], reverse=True)

    for signal in candidates[:2]:
        if len(state["open_trades"]) >= MAX_OPEN_TRADES:
            break
        publish_signal(state, signal)


def main():
    state = load_state()

    if "--once" in sys.argv:
        run_scan(state)
        save_state(state)
        return

    telegram("🚀 <b>COINPULSE 360 PRO SNIPER BOT STARTED</b>")
    while True:
        try:
            if now().strftime("%Y-%m-%d") != state["date"]:
                state["date"] = now().strftime("%Y-%m-%d")
                state["daily_losses"] = 0

            run_scan(state)
            save_state(state)
            time.sleep(SCAN_INTERVAL)
        except KeyboardInterrupt:
            save_state(state)
            break
        except Exception:
            logging.exception("Main loop error")
            save_state(state)
            time.sleep(30)


if __name__ == "__main__":
    main()
