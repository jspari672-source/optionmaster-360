"""
OptionMaster 360 - FINAL CONFIRMED SIGNAL BOT (TP1/TP2/TP3 + Points + Option Rs Estimate)
Angel One SmartAPI + Telegram + State + Paper/Live Adapter
Fixes: Rate Limit Guard, Telegram HTML-Safe, Confirm Signal, Target 1/2/3 Tracking,
Market Hours Guard, Fresh Candle Guard, Bull/Bear Reasons Separation,
Best Signal Per Symbol, Duplicate/Conflict Removal, Cooldown Per Symbol,
Expected Spot Points + Estimated Option Premium (Rs) Entry/SL/T1/T2/T3.
"""
import os
import json
import time
import numpy as np
import pandas as pd
import requests
from datetime import datetime, timedelta, timezone, time as dtime
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

IST = timezone(timedelta(hours=5, minutes=30))
STATE_FILE = "optionmaster_360_state.json"


def _sf(x, default=0.0):
    try:
        v = float(x)
        if np.isnan(v) or np.isinf(v):
            return default
        return v
    except Exception:
        return default


# ================== CONFIG ==================
@dataclass
class Config:
    symbol: str = "NIFTY"
    timeframes: List[str] = field(default_factory=lambda: ["15m", "5m"])
    capital: float = 100000.0
    risk_per_trade_pct: float = 1.0
    daily_loss_limit_pct: float = 3.0
    rr_target: float = 3.0
    partial_at_r: float = 1.0
    confluence_threshold: float = 6.0
    min_volume_ratio: float = 0.8
    paper_mode: bool = True
    cooldown_minutes: int = 30
    asian_start: str = "05:30"
    asian_end: str = "13:30"
    london_open: str = "13:30"
    # Estimated ATM Option Premium & Delta for Rs. levels (when live NFO token LTP is not fetched)
    est_atm_premium: float = 100.0
    atm_delta: float = 0.50


SYMBOLS = {
    "NIFTY": {"token": "99926000", "strike_step": 50},
    "BANKNIFTY": {"token": "99926009", "strike_step": 100},
}


# ================== MARKET HOURS & FRESH CANDLE ==================
def is_market_open_ist() -> bool:
    now = datetime.now(IST)
    if now.weekday() >= 5:  # Sat/Sun
        return False
    return dtime(9, 15) <= now.time() <= dtime(15, 35)


def is_candle_fresh(df: pd.DataFrame, tf: str) -> bool:
    if df is None or len(df) == 0 or not isinstance(df.index, pd.DatetimeIndex):
        return False
    now = datetime.now(IST)
    last_ts = df.index[-1]
    try:
        if last_ts.tz is None:
            last_ts = last_ts.tz_localize("UTC")
        last_ist = last_ts.tz_convert("Asia/Kolkata").to_pydatetime()
    except Exception:
        return False
    age_min = (now - last_ist).total_seconds() / 60.0
    max_age = {"5m": 25.0, "15m": 45.0, "1h": 95.0}.get(tf, 45.0)
    return -5.0 <= age_min <= max_age


# ================== STATE ==================
def load_state() -> Dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        except Exception as e:
            print("[WARN] State load failed:", e)
    return {}


def save_state(state: Dict):
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2, default=str)
    except Exception as e:
        print("[ERROR] State save failed:", e)


def symbol_cooldown_ok(state: Dict, sym: str, minutes: int) -> bool:
    last = state.get(sym, {})
    if not last.get("telegram_sent", False):
        return True
    ts = last.get("time")
    if not ts:
        return True
    try:
        last_dt = datetime.fromisoformat(ts)
        return datetime.now(IST) - last_dt >= timedelta(minutes=minutes)
    except Exception:
        return True


def daily_loss_ok(state: Dict, cfg: Config) -> bool:
    daily = state.get("daily", {})
    today = datetime.now(IST).strftime("%Y-%m-%d")
    if daily.get("date") != today:
        return True
    pnl = float(daily.get("pnl", 0.0))
    return pnl > -cfg.capital * (cfg.daily_loss_limit_pct / 100.0)


# ================== TELEGRAM ==================
def send_telegram(msg: str) -> bool:
    token = (os.getenv("OPTIONMASTER_TELEGRAM_TOKEN") or "9107159543:AAF5grjOlD0Jp7F_T9Vo05R2Ji7Jt75BXas").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "8614440597").strip()
    if not token or not chat_id:
        print("[WARN] Telegram token/chat_id missing")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        safe_msg = msg.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        safe_msg = safe_msg.replace("&lt;b&gt;", "<b>").replace("&lt;/b&gt;", "</b>")
        r = requests.post(
            url,
            data={"chat_id": chat_id, "text": safe_msg, "parse_mode": "HTML"},
            timeout=15,
        )
        print("[TELEGRAM]", r.status_code, r.text[:200])
        if r.status_code == 400:
            plain = msg.replace("<b>", "").replace("</b>", "")
            r = requests.post(
                url,
                data={"chat_id": chat_id, "text": plain},
                timeout=15,
            )
            print("[TELEGRAM-PLAIN]", r.status_code, r.text[:200])
        return r.ok
    except Exception as e:
        print("[ERROR] Telegram send failed:", e)
        return False


# ================== ANGEL ONE ==================
def angel_login():
    api_key = (os.getenv("ANGEL_API_KEY") or "PWteqQyK").strip()
    client_id = (os.getenv("ANGEL_CLIENT_ID") or "J53344693").strip()
    password = (os.getenv("ANGEL_PASSWORD") or "1992").strip()
    totp_secret = (os.getenv("ANGEL_TOTP_SECRET") or "ZU4PXBTL546UV3AKOJSOK2PPTY").strip()
    if not all([api_key, client_id, password, totp_secret]):
        print("[WARN] Angel One secrets missing")
        return None
    try:
        from SmartApi import SmartConnect
        import pyotp
        obj = SmartConnect(api_key=api_key)
        totp = pyotp.TOTP(totp_secret).now()
        data = obj.generateSession(client_id, password, totp)
        if not data.get("status"):
            print("[ERROR] Angel login failed:", data)
            return None
        print("[OK] Angel One login successful")
        return obj
    except Exception as e:
        print("[ERROR] Angel login exception:", e)
        return None


def fetch_candles(obj, token: str, interval: str = "FIFTEEN_MINUTE", days: int = 10):
    now_ist = datetime.now(IST)
    from_dt = now_ist - timedelta(days=days)
    params = {
        "exchange": "NSE",
        "symboltoken": token,
        "interval": interval,
        "fromdate": from_dt.strftime("%Y-%m-%d %H:%M"),
        "todate": now_ist.strftime("%Y-%m-%d %H:%M"),
    }
    # Rate limit se bachne ke liye 1.2 second delay
    time.sleep(1.2)

    for attempt in range(3):
        try:
            res = obj.getCandleData(params)
            if not res.get("status") or not res.get("data"):
                print("[WARN] No candle data:", res)
                return None
            raw = pd.DataFrame(res["data"])
            if raw.shape[1] < 6:
                return None
            raw = raw.iloc[:, :6]
            raw.columns = ["timestamp", "open", "high", "low", "close", "volume"]
            raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True)
            df = raw.set_index("timestamp").sort_index()
            for c in ["open", "high", "low", "close", "volume"]:
                df[c] = pd.to_numeric(df[c], errors="coerce")
            df.dropna(inplace=True)
            if df["volume"].fillna(0).sum() <= 0:
                df["volume"] = 1.0
            return df
        except Exception as e:
            err = str(e)
            print(f"[ERROR] fetch_candles (Try {attempt+1}):", err)
            if "exceeding access rate" in err or "AB1021" in err:
                time.sleep(5)
            else:
                return None
    return None


def resample_4h(df_1h: pd.DataFrame) -> Optional[pd.DataFrame]:
    if df_1h is None or len(df_1h) < 10:
        return None
    try:
        agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        out = df_1h.resample("4h").agg(agg).dropna()
        return out if len(out) >= 3 else None
    except Exception as e:
        print("[WARN] resample_4h:", e)
        return None


def crt_confirm(df_4h: Optional[pd.DataFrame], df_5m: Optional[pd.DataFrame]) -> str:
    if df_4h is None or df_5m is None or len(df_4h) < 3 or len(df_5m) < 3:
        return "WAIT"
    h, p = df_4h.iloc[-1], df_4h.iloc[-2]
    bull_4h = h["low"] < p["low"] and h["close"] > p["low"]
    bear_4h = h["high"] > p["high"] and h["close"] < p["high"]
    c, cp = df_5m.iloc[-1], df_5m.iloc[-2]
    if bull_4h and c["close"] > c["open"] and c["close"] > cp["high"]:
        return "BUY_CALL"
    if bear_4h and c["close"] < c["open"] and c["close"] < cp["low"]:
        return "BUY_PUT"
    return "WAIT"


# ================== INDICATORS ==================
class Indicators:
    @staticmethod
    def ema(s, n):
        return s.ewm(span=n, adjust=False).mean()

    @staticmethod
    def sma(s, n):
        return s.rolling(n).mean()

    @staticmethod
    def wma(s, n):
        weights = np.arange(1, n + 1)
        return s.rolling(n).apply(lambda x: np.dot(x, weights) / weights.sum(), raw=True)

    @staticmethod
    def rsi(close, n=14):
        delta = close.diff()
        gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
        rs = gain / (loss.replace(0, np.nan))
        return 100 - (100 / (1 + rs))

    @staticmethod
    def atr(df, n=14):
        tr = pd.concat([
            df["high"] - df["low"],
            (df["high"] - df["close"].shift()).abs(),
            (df["low"] - df["close"].shift()).abs(),
        ], axis=1).max(axis=1)
        return tr.ewm(alpha=1 / n, adjust=False).mean()

    @staticmethod
    def vwap(df):
        tp = (df["high"] + df["low"] + df["close"]) / 3
        vol = df["volume"].replace(0, np.nan)
        pv = tp * vol
        tmp = pd.DataFrame({"pv": pv.values, "vol": vol.values}, index=df.index)
        if isinstance(df.index, pd.DatetimeIndex):
            tmp["date"] = tmp.index.date
            return tmp.groupby("date")["pv"].cumsum() / tmp.groupby("date")["vol"].cumsum()
        return tmp["pv"].cumsum() / tmp["vol"].cumsum()

    @staticmethod
    def volume_profile(df, bins=24):
        tail = df.tail(120)
        if len(tail) < 20:
            return {"poc": _sf(df["close"].iloc[-1]), "vah": _sf(df["high"].max()), "val": _sf(df["low"].min())}
        price = ((tail["high"] + tail["low"] + tail["close"]) / 3).values
        vol = tail["volume"].values.astype(float)
        hist, edges = np.histogram(price, bins=bins, weights=vol)
        if hist.sum() <= 0:
            return {"poc": _sf(df["close"].iloc[-1]), "vah": _sf(df["high"].max()), "val": _sf(df["low"].min())}
        poc_idx = int(np.argmax(hist))
        poc = (edges[poc_idx] + edges[poc_idx + 1]) / 2
        order = np.argsort(hist)[::-1]
        cum, va_idx, total = 0.0, [], hist.sum()
        for idx in order:
            cum += hist[idx]
            va_idx.append(idx)
            if cum >= 0.70 * total:
                break
        return {"poc": float(poc), "vah": float(edges[max(va_idx) + 1]), "val": float(edges[min(va_idx)])}

    @staticmethod
    def rsi_divergence(df):
        if len(df) < 20:
            return False, False
        recent, prev = df.iloc[-10:], df.iloc[-20:-10]
        bull = recent["low"].min() < prev["low"].min() and recent["rsi"].min() > prev["rsi"].min()
        bear = recent["high"].max() > prev["high"].max() and recent["rsi"].max() < prev["rsi"].max()
        return bool(bull), bool(bear)

    @staticmethod
    def add_all(df):
        df = df.copy()
        df["ema9"] = Indicators.ema(df["close"], 9)
        df["ema15"] = Indicators.ema(df["close"], 15)
        df["ema10"] = Indicators.ema(df["close"], 10)
        df["ema21"] = Indicators.ema(df["close"], 21)
        df["sma5"] = Indicators.sma(df["close"], 5)
        df["sma10"] = Indicators.sma(df["close"], 10)
        df["sma20"] = Indicators.sma(df["close"], 20)
        df["wma5"] = Indicators.wma(df["close"], 5)
        df["wma10"] = Indicators.wma(df["close"], 10)
        df["wma20"] = Indicators.wma(df["close"], 20)
        df["vwap"] = Indicators.vwap(df)
        df["rsi"] = Indicators.rsi(df["close"], 14)
        df["atr"] = Indicators.atr(df, 14)
        df["vol_ma"] = df["volume"].rolling(20).mean()
        return df


# ================== CANDLESTICK DETECTOR ==================
class CandlestickDetector:
    @staticmethod
    def body(o, c):
        return abs(c - o)

    @staticmethod
    def rng(h, l):
        return max(h - l, 1e-9)

    def detect(self, df) -> Tuple[List[str], List[str]]:
        bull, bear = [], []
        if len(df) < 4:
            return bull, bear

        c0, c1 = df.iloc[-1], df.iloc[-2]
        o, h, l, c = c0["open"], c0["high"], c0["low"], c0["close"]
        po, ph, pl, pc = c1["open"], c1["high"], c1["low"], c1["close"]
        rng, body = self.rng(h, l), self.body(o, c)
        upper, lower = h - max(o, c), min(o, c) - l
        prior_up = len(df) >= 7 and df["close"].iloc[-2] > df["close"].iloc[-6]
        prior_down = len(df) >= 7 and df["close"].iloc[-2] < df["close"].iloc[-6]

        is_doji = body <= 0.1 * rng
        if is_doji:
            if lower >= 0.5 * rng and upper <= 0.15 * rng:
                bull.append("Dragonfly_Doji")
            elif upper >= 0.5 * rng and lower <= 0.15 * rng:
                bear.append("Gravestone_Doji")
            elif upper > 0.3 * rng and lower > 0.3 * rng:
                bull.append("LongLegged_Doji_Wait")
                bear.append("LongLegged_Doji_Wait")
            else:
                bull.append("Standard_Doji_Wait")
                bear.append("Standard_Doji_Wait")

        if not is_doji and body <= 0.3 * rng and upper > 0.25 * rng and lower > 0.25 * rng:
            bull.append("Spinning_Top_Wait")
            bear.append("Spinning_Top_Wait")

        if body >= 0.9 * rng:
            (bull if c > o else bear).append("Marubozu")

        if (not is_doji) and body <= 0.35 * rng:
            if lower >= 0.5 * rng and upper <= 0.2 * rng:
                if prior_up:
                    bear.append("Hanging_Man")
                elif prior_down:
                    bull.append("Hammer")
                else:
                    bull.append("Bullish_Pinbar")
            elif upper >= 0.5 * rng and lower <= 0.2 * rng:
                if prior_down:
                    bull.append("Inverted_Hammer")
                elif prior_up:
                    bear.append("Shooting_Star")
                else:
                    bear.append("Bearish_Pinbar")

        if pc < po and c > o and c >= po and o <= pc and body > self.body(po, pc):
            bull.append("Bullish_Engulfing")
        if pc > po and c < o and c <= po and o >= pc and body > self.body(po, pc):
            bear.append("Bearish_Engulfing")

        if pc < po and c > o and c < po and o > pc and body < self.body(po, pc):
            bull.append("Bullish_Harami")
        if pc > po and c < o and c > po and o < pc and body < self.body(po, pc):
            bear.append("Bearish_Harami")

        if pc < po and c > o and o < pc and c > (po + pc) / 2 and c < po:
            bull.append("Piercing_Line")
        if pc > po and c < o and o > pc and c < (po + pc) / 2 and c > po:
            bear.append("Dark_Cloud_Cover")

        if len(df) >= 4:
            a, b, c3 = df.iloc[-3], df.iloc[-2], df.iloc[-1]
            ba, bb, bc = self.body(a["open"], a["close"]), self.body(b["open"], b["close"]), self.body(c3["open"], c3["close"])
            if a["close"] < a["open"] and c3["close"] > c3["open"] and ba > 0 and bc > 0.6 * ba and bb <= 0.4 * ba:
                if c3["close"] > (a["open"] + a["close"]) / 2 and b["low"] <= a["low"] * 1.001:
                    bull.append("Morning_Star")
            if a["close"] > a["open"] and c3["close"] < c3["open"] and ba > 0 and bc > 0.6 * ba and bb <= 0.4 * ba:
                if c3["close"] < (a["open"] + a["close"]) / 2 and b["high"] >= a["high"] * 0.999:
                    bear.append("Evening_Star")

        if len(df) >= 3:
            last3 = df.iloc[-3:]
            if all(last3["close"] > last3["open"]) and last3["close"].is_monotonic_increasing:
                bull.append("Three_White_Soldiers")
            if all(last3["close"] < last3["open"]) and last3["close"].is_monotonic_decreasing:
                bear.append("Three_Black_Crows")

        if len(df) >= 4:
            a, b, c3 = df.iloc[-3], df.iloc[-2], df.iloc[-1]
            ba, bb = self.body(a["open"], a["close"]), self.body(b["open"], b["close"])
            if a["close"] < a["open"] and b["close"] > b["open"] and b["close"] < a["open"] and b["open"] > a["close"] and bb < ba and c3["close"] > b["open"]:
                bull.append("Three_Inside_Up")
            if a["close"] > a["open"] and b["close"] < b["open"] and b["close"] > a["open"] and b["open"] < a["close"] and bb < ba and c3["close"] < b["open"]:
                bear.append("Three_Inside_Down")
            if a["close"] < a["open"] and b["close"] > b["open"] and b["close"] >= a["open"] and b["open"] <= a["close"] and c3["close"] > b["close"]:
                bull.append("Three_Outside_Up")
            if a["close"] > a["open"] and b["close"] < b["open"] and b["close"] <= a["open"] and b["open"] >= a["close"] and c3["close"] < b["close"]:
                bear.append("Three_Outside_Down")

        if pc < po and o > po and c > o:
            bull.append("Bullish_Kicker")
        if pc > po and o < po and c < o:
            bear.append("Bearish_Kicker")
        if abs(l - pl) <= 0.05 * rng and pc < po and c > o:
            bull.append("Tweezer_Bottom")
        if abs(h - ph) <= 0.05 * rng and pc > po and c < o:
            bear.append("Tweezer_Top")

        if len(df) >= 4:
            a, b, c3 = df.iloc[-3], df.iloc[-2], df.iloc[-1]
            br = self.rng(b["high"], b["low"])
            if self.body(b["open"], b["close"]) <= 0.1 * br:
                if b["high"] < a["low"] and c3["low"] > b["high"] and c3["close"] > c3["open"]:
                    bull.append("Bullish_Abandoned_Baby")
                if b["low"] > a["high"] and c3["high"] < b["low"] and c3["close"] < c3["open"]:
                    bear.append("Bearish_Abandoned_Baby")

        return bull, bear


# ================== SMC / ICT ENGINE ==================
class SMCEngine:
    def __init__(self, swing_len=3):
        self.swing_len = swing_len

    def swings(self, df):
        highs, lows, s = [], [], self.swing_len
        if len(df) < 2 * s + 2:
            return highs, lows
        for i in range(s, len(df) - s):
            h, l = df["high"].iloc[i], df["low"].iloc[i]
            if h == df["high"].iloc[i - s:i + s + 1].max():
                highs.append(h)
            if l == df["low"].iloc[i - s:i + s + 1].min():
                lows.append(l)
        return highs[-5:], lows[-5:]

    def market_structure(self, df):
        highs, lows = self.swings(df)
        close = df["close"].iloc[-1]
        res = {"bos_bull": False, "bos_bear": False, "choch": False, "eq_highs": False, "eq_lows": False}
        if len(highs) >= 2:
            if close > highs[-2]:
                res["bos_bull"] = True
            if abs(highs[-1] - highs[-2]) < 0.001 * close:
                res["eq_highs"] = True
        if len(lows) >= 2:
            if close < lows[-2]:
                res["bos_bear"] = True
            if abs(lows[-1] - lows[-2]) < 0.001 * close:
                res["eq_lows"] = True
        if len(df) >= 4 and len(lows) >= 2 and len(highs) >= 2:
            if df["close"].iloc[-3] < lows[-1] and close > highs[-1]:
                res["choch"] = True
            if df["close"].iloc[-3] > highs[-1] and close < lows[-1]:
                res["choch"] = True
        return res

    def liquidity_sweep(self, df):
        if len(df) < 10:
            return {"bull_sweep": False, "bear_sweep": False}
        prev_low = df["low"].iloc[-8:-1].min()
        prev_high = df["high"].iloc[-8:-1].max()
        c = df.iloc[-1]
        return {
            "bull_sweep": bool(c["low"] < prev_low and c["close"] > prev_low),
            "bear_sweep": bool(c["high"] > prev_high and c["close"] < prev_high),
        }

    def fvg(self, df):
        if len(df) < 3:
            return {"bull_fvg": None, "bear_fvg": None}
        c1, c3 = df.iloc[-3], df.iloc[-1]
        return {
            "bull_fvg": (c1["high"], c3["low"]) if c1["high"] < c3["low"] else None,
            "bear_fvg": (c3["high"], c1["low"]) if c3["high"] < c1["low"] else None,
        }

    def order_block(self, df):
        if len(df) < 8:
            return {"bull_ob": None, "bear_ob": None}
        last = df.iloc[-1]
        bull_ob, bear_ob = None, None
        for i in range(len(df) - 2, max(len(df) - 12, 0), -1):
            row = df.iloc[i]
            if row["close"] < row["open"] and last["close"] > df["high"].iloc[i]:
                bull_ob = (row["low"], row["high"])
                break
        for i in range(len(df) - 2, max(len(df) - 12, 0), -1):
            row = df.iloc[i]
            if row["close"] > row["open"] and last["close"] < df["low"].iloc[i]:
                bear_ob = (row["low"], row["high"])
                break
        return {"bull_ob": bull_ob, "bear_ob": bear_ob}

    def breaker(self, df):
        res = {"bull_breaker": False, "bear_breaker": False}
        if len(df) < 15:
            return res
        last = df.iloc[-1]
        highs, lows = self.swings(df)
        if len(highs) >= 2:
            h = max(highs[-2:])
            if last["low"] <= h <= last["high"] and last["close"] > h:
                res["bull_breaker"] = True
        if len(lows) >= 2:
            l = min(lows[-2:])
            if last["low"] <= l <= last["high"] and last["close"] < l:
                res["bear_breaker"] = True
        return res

    def dealing_range(self, df):
        tail = df.tail(60)
        return float(tail["high"].max()), float(tail["low"].min())

    def premium_discount(self, df):
        if len(df) < 20:
            return "unknown"
        hi, lo = self.dealing_range(df)
        if hi <= lo:
            return "unknown"
        mid = (hi + lo) / 2
        return "premium" if df["close"].iloc[-1] > mid else "discount"

    def _ist_index(self, df):
        if not isinstance(df.index, pd.DatetimeIndex) or len(df) == 0:
            return None
        try:
            if df.index.tz is None:
                return df.index.tz_localize("Asia/Kolkata")
            return df.index.tz_convert("Asia/Kolkata")
        except Exception:
            return None

    def asian_london_sweep(self, df):
        res = {"london_bull_sweep": False, "london_bear_sweep": False}
        idx = self._ist_index(df)
        if idx is None:
            return res
        times = list(idx.time)
        last_date = idx[-1].date()
        masks = []
        for i, d in enumerate(idx.date):
            t = times[i]
            masks.append(d == last_date and dtime(5, 30) <= t < dtime(13, 30))
        masks = np.array(masks)
        asian_df = df[masks]
        if len(asian_df) < 5:
            return res
        asian_high, asian_low = asian_df["high"].max(), asian_df["low"].min()
        last = df.iloc[-1]
        if times[-1] >= dtime(13, 30):
            if last["low"] < asian_low and last["close"] > asian_low:
                res["london_bull_sweep"] = True
            if last["high"] > asian_high and last["close"] < asian_high:
                res["london_bear_sweep"] = True
        return res

    def judas_swing(self, df):
        res = {"judas_bull": False, "judas_bear": False}
        if len(df) < 30:
            return res
        idx = self._ist_index(df)
        if idx is None:
            return res
        times = list(idx.time)
        if times[-1] < dtime(13, 30):
            return res
        prev_low = df["low"].iloc[-25:-3].min()
        prev_high = df["high"].iloc[-25:-3].max()
        last = df.iloc[-1]
        if last["low"] < prev_low and last["close"] > prev_low:
            res["judas_bull"] = True
        if last["high"] > prev_high and last["close"] < prev_high:
            res["judas_bear"] = True
        return res


# ================== CHART PATTERNS ==================
class ChartPatternEngine:
    @staticmethod
    def _swing_points(df, left=3, right=3):
        highs, lows = [], []
        if len(df) < left + right + 2:
            return highs, lows
        for i in range(left, len(df) - right):
            h, l = df["high"].iloc[i], df["low"].iloc[i]
            if h == df["high"].iloc[i - left:i + right + 1].max():
                highs.append(h)
            if l == df["low"].iloc[i - left:i + right + 1].min():
                lows.append(l)
        return highs, lows

    @staticmethod
    def detect(df):
        res = {
            "double_top": False, "double_bottom": False,
            "head_shoulders": False, "inv_head_shoulders": False,
            "rising_wedge": False, "falling_wedge": False,
            "bull_flag": False, "bear_flag": False,
            "triangle": False, "cup_handle": False, "bull_scallop": False,
        }
        if len(df) < 30:
            return res
        close = df["close"]
        highs, lows = ChartPatternEngine._swing_points(df)

        if len(highs) >= 3:
            left, head, right = highs[-3], highs[-2], highs[-1]
            if head > left * 1.002 and head > right * 1.002 and abs(left - right) / max(left, 1e-9) < 0.015:
                res["head_shoulders"] = True
        if len(lows) >= 3:
            left, head, right = lows[-3], lows[-2], lows[-1]
            if head < left * 0.998 and head < right * 0.998 and abs(left - right) / max(left, 1e-9) < 0.015:
                res["inv_head_shoulders"] = True

        high1, high2 = df["high"].iloc[-25:-15].max(), df["high"].iloc[-15:-5].max()
        low1, low2 = df["low"].iloc[-25:-15].min(), df["low"].iloc[-15:-5].min()
        if abs(high1 - high2) / max(high1, 1e-9) < 0.01 and close.iloc[-1] < min(high1, high2):
            res["double_top"] = True
        if abs(low1 - low2) / max(low1, 1e-9) < 0.01 and close.iloc[-1] > max(low1, low2):
            res["double_bottom"] = True

        x = np.arange(20)
        avg_price = max(_sf(close.iloc[-1]), 1e-9)
        slope_high = np.polyfit(x, df["high"].iloc[-20:], 1)[0] * 20 / avg_price
        slope_low = np.polyfit(x, df["low"].iloc[-20:], 1)[0] * 20 / avg_price
        if slope_high > 0.002 and slope_low > 0.002 and slope_low > slope_high:
            res["rising_wedge"] = True
        if slope_high < -0.002 and slope_low < -0.002 and slope_high < slope_low:
            res["falling_wedge"] = True
        if (abs(slope_high) < 0.001 and slope_low > 0.002) or (slope_high < -0.002 and abs(slope_low) < 0.001) or (slope_high < -0.001 and slope_low > 0.001):
            res["triangle"] = True

        impulse = abs(df["close"].iloc[-20] - df["close"].iloc[-12])
        consolidation = df["high"].iloc[-10:].max() - df["low"].iloc[-10:].min()
        if consolidation < 0.5 * impulse:
            if df["close"].iloc[-20] < df["close"].iloc[-12]:
                res["bull_flag"] = True
            else:
                res["bear_flag"] = True

        mid_low = df["low"].iloc[-30:-15].min()
        rim1, rim2 = df["high"].iloc[-30], df["high"].iloc[-5]
        if abs(rim1 - rim2) / max(rim1, 1e-9) < 0.02 and mid_low < rim1 * 0.97:
            res["cup_handle"] = True

        tail30 = df.tail(30)
        if len(tail30) == 30:
            mid_low = tail30["low"].iloc[10:20].min()
            left_low, right_low = tail30["low"].iloc[:10].min(), tail30["low"].iloc[20:].min()
            if mid_low < left_low and mid_low < right_low and close.iloc[-1] > tail30["high"].iloc[:10].max():
                res["bull_scallop"] = True
        return res


class AdvancedPatterns:
    @staticmethod
    def detect(df):
        res = {
            "triple_top": False, "triple_bottom": False,
            "rectangle": False, "pennant": False,
            "inv_flag_pole": False, "desc_triangle": False,
            "three_drives_bull": False, "three_drives_bear": False,
            "hookah_breakout": False, "trendline_break_bull": False,
            "trendline_break_bear": False,
        }
        if len(df) < 35:
            return res
        close = df["close"]
        highs = df["high"].iloc[-30:].values
        lows = df["low"].iloc[-30:].values

        def clusters(arr, tol=0.008):
            vals = sorted(arr)
            out = []
            for v in vals:
                if not out or abs(v - out[-1][-1]) / max(v, 1e-9) > tol:
                    out.append([v])
                else:
                    out[-1].append(v)
            return [max(g) for g in out]

        top_levels, bot_levels = clusters(highs), clusters(lows)
        if len(top_levels) >= 3 and close.iloc[-1] < min(top_levels[-3:]):
            res["triple_top"] = True
        if len(bot_levels) >= 3 and close.iloc[-1] > max(bot_levels[-3:]):
            res["triple_bottom"] = True

        rng20 = df["high"].iloc[-20:].max() - df["low"].iloc[-20:].min()
        atr = max(_sf(df["atr"].iloc[-1]), 1e-9)
        if rng20 < 2.5 * atr:
            res["rectangle"] = True

        x = np.arange(20)
        sh = np.polyfit(x, df["high"].iloc[-20:], 1)[0]
        sl = np.polyfit(x, df["low"].iloc[-20:], 1)[0]
        avg = max(_sf(close.iloc[-1]), 1e-9)
        sh_n, sl_n = sh * 20 / avg, sl * 20 / avg
        if sh_n < -0.001 and sl_n > 0.001 and abs(sh_n + sl_n) < 0.002:
            res["pennant"] = True
        if sh_n < -0.002 and abs(sl_n) < 0.0008:
            res["desc_triangle"] = True

        pole = df["close"].iloc[-20] - df["close"].iloc[-12]
        cons = df["high"].iloc[-10:].max() - df["low"].iloc[-10:].min()
        if pole < -2.5 * atr and cons < 0.45 * abs(pole):
            res["inv_flag_pole"] = True

        h1, h2, h3 = highs[-24:-18].max(), highs[-12:-6].max(), highs[-6:].max()
        l1, l2, l3 = lows[-24:-18].min(), lows[-12:-6].min(), lows[-6:].min()
        if h1 < h2 < h3 and l1 < l2 < l3:
            res["three_drives_bull"] = True
        if h1 > h2 > h3 and l1 > l2 > l3:
            res["three_drives_bear"] = True

        if sh_n < -0.002 and close.iloc[-1] > df["high"].iloc[-5:-1].max():
            res["hookah_breakout"] = True
            res["trendline_break_bull"] = True
        if sh_n > 0.002 and close.iloc[-1] < df["low"].iloc[-5:-1].min():
            res["trendline_break_bear"] = True
        return res


class GapDetector:
    @staticmethod
    def detect(df):
        res = {
            "gap_up": False, "gap_down": False,
            "gap_and_go": False, "gap_and_fill": False,
            "breakaway_gap": False, "exhaustion_gap": False,
        }
        if len(df) < 6:
            return res
        c, p = df.iloc[-1], df.iloc[-2]
        gap_up = c["low"] > p["high"] * 1.0005
        gap_down = c["high"] < p["low"] * 0.9995
        if not (gap_up or gap_down):
            return res
        res["gap_up"], res["gap_down"] = bool(gap_up), bool(gap_down)
        atr = max(_sf(df["atr"].iloc[-1]), 1e-9)
        filled = (c["low"] <= p["high"]) if gap_up else (c["high"] >= p["low"])
        strong_body = abs(c["close"] - c["open"]) > 0.6 * max(c["high"] - c["low"], 1e-9)
        if not filled and strong_body:
            res["gap_and_go"] = True
        if filled:
            res["gap_and_fill"] = True
        if abs(c["open"] - p["close"]) > 0.8 * atr and len(df) >= 5 and df["close"].iloc[-6] < df["close"].iloc[-2]:
            res["breakaway_gap"] = True
        if abs(c["close"] - df["close"].iloc[-5]) > 4 * atr and filled:
            res["exhaustion_gap"] = True
        return res


# ================== FAKEOUT / WAIT ==================
class FilterEngine:
    @staticmethod
    def is_fakeout(df):
        if len(df) < 5:
            return {"fake_bull": False, "fake_bear": False}
        c, p = df.iloc[-1], df.iloc[-2]
        rng = max(c["high"] - c["low"], 1e-9)
        upper = c["high"] - max(c["open"], c["close"])
        lower = min(c["open"], c["close"]) - c["low"]
        body = abs(c["close"] - c["open"])
        atr = max(_sf(df["atr"].iloc[-1]), 1e-9)
        prev_high10 = df["high"].iloc[-11:-1].max() if len(df) >= 11 else df["high"].iloc[:-1].max()
        prev_low10 = df["low"].iloc[-11:-1].min() if len(df) >= 11 else df["low"].iloc[:-1].min()
        tiny = False
        if len(df) >= 4:
            tiny = all(
                abs(df["close"].iloc[-i] - df["open"].iloc[-i]) < 0.3 * (df["high"].iloc[-i] - df["low"].iloc[-i] + 1e-9)
                for i in range(1, 4)
            )
        fake_bull = (
            (upper > 0.55 * rng and c["high"] > prev_high10 and c["close"] < prev_high10)
            or (p["close"] > p["open"] and c["close"] < c["open"] and c["close"] < p["open"])
            or (tiny and c["close"] >= prev_high10 * 0.995)
            or (len(df) >= 6 and (df["close"].iloc[-2] - df["close"].iloc[-6]) > 3 * atr and body < 0.3 * rng)
        )
        fake_bear = (
            (lower > 0.55 * rng and c["low"] < prev_low10 and c["close"] > prev_low10)
            or (p["close"] < p["open"] and c["close"] > c["open"] and c["close"] > p["open"])
            or (tiny and c["close"] <= prev_low10 * 1.005)
            or (len(df) >= 6 and (df["close"].iloc[-6] - df["close"].iloc[-2]) > 3 * atr and body < 0.3 * rng)
        )
        return {"fake_bull": bool(fake_bull), "fake_bear": bool(fake_bear)}

    @staticmethod
    def wait_condition(df):
        if len(df) < 15:
            return True
        c = df.iloc[-1]
        rng = max(c["high"] - c["low"], 1e-9)
        body = abs(c["close"] - c["open"])
        atr = max(_sf(df["atr"].iloc[-1]), 1e-9)
        small = body < 0.15 * rng
        choppy = df["close"].iloc[-5:].std() < 0.2 * atr
        real_vol = df["volume"].sum() > len(df) * 1.5
        low_vol = real_vol and c["volume"] < 0.4 * max(_sf(c["vol_ma"]), 1e-9)
        hi20, lo20 = df["high"].iloc[-20:].max(), df["low"].iloc[-20:].min()
        r20 = hi20 - lo20
        mid_wait = r20 > 0 and (lo20 + 0.35 * r20 < c["close"] < hi20 - 0.35 * r20) and r20 < 1.8 * atr
        severe = (small and choppy) or low_vol or (mid_wait and r20 < 1.2 * atr)
        return bool(severe)


# ================== SIGNAL & RISK (TP1/TP2/TP3 + PTS + OPTION RS) ==================
@dataclass
class TradeSignal:
    action: str
    symbol: str
    entry: float
    stop_loss: float
    target: float
    score: float
    reasons: List[str] = field(default_factory=list)
    option_type: str = ""
    strike: float = 0.0
    lot_size: int = 1
    timeframe: str = ""
    partial_price: float = 0.0
    breakeven_price: float = 0.0
    target1: float = 0.0
    target2: float = 0.0
    target3: float = 0.0
    # Expected spot points
    risk_pts: float = 0.0
    t1_pts: float = 0.0
    t2_pts: float = 0.0
    t3_pts: float = 0.0
    # Estimated ATM option premium in Rs (based on est_atm_premium & atm_delta)
    opt_entry: float = 0.0
    opt_sl: float = 0.0
    opt_t1: float = 0.0
    opt_t2: float = 0.0
    opt_t3: float = 0.0


class RiskManager:
    def __init__(self, cfg: Config, strike_step: int = 50):
        self.cfg = cfg
        self.strike_step = strike_step

    def build_signal(self, action, df, score, reasons, symbol, timeframe):
        c = df.iloc[-1]
        atr = max(_sf(c["atr"]), 1e-6)
        entry = float(c["close"])
        if action == "BUY_CALL":
            sl = entry - max(1.2 * atr, 0.004 * entry)
            risk = max(entry - sl, 1e-6)
            tp1 = entry + 1.0 * risk
            tp2 = entry + 2.0 * risk
            tp3 = entry + 3.0 * risk
            partial = tp1
            opt = "CE"
        elif action == "BUY_PUT":
            sl = entry + max(1.2 * atr, 0.004 * entry)
            risk = max(sl - entry, 1e-6)
            tp1 = entry - 1.0 * risk
            tp2 = entry - 2.0 * risk
            tp3 = entry - 3.0 * risk
            partial = tp1
            opt = "PE"
        else:
            return TradeSignal("WAIT", symbol, entry, 0, 0, score, reasons, timeframe=timeframe)

        strike = int((entry + self.strike_step / 2) // self.strike_step) * self.strike_step
        risk_amt = self.cfg.capital * (self.cfg.risk_per_trade_pct / 100.0)
        lots = max(1, int(risk_amt / max(risk, 1e-6)))

        # Expected Spot Points
        risk_pts = round(risk, 2)
        t1_pts = round(1.0 * risk, 2)
        t2_pts = round(2.0 * risk, 2)
        t3_pts = round(3.0 * risk, 2)

        # Estimated Option Premium (Rs) using ATM Delta ~0.50
        est_entry = float(os.getenv("EST_ATM_PREMIUM", str(self.cfg.est_atm_premium)))
        delta = self.cfg.atm_delta
        opt_sl = max(1.0, round(est_entry - (risk_pts * delta), 1))
        opt_t1 = round(est_entry + (t1_pts * delta), 1)
        opt_t2 = round(est_entry + (t2_pts * delta), 1)
        opt_t3 = round(est_entry + (t3_pts * delta), 1)

        return TradeSignal(
            action=action, symbol=symbol, entry=entry, stop_loss=sl, target=tp3,
            score=score, reasons=reasons, option_type=opt, strike=strike, lot_size=lots,
            timeframe=timeframe, partial_price=partial, breakeven_price=entry,
            target1=tp1, target2=tp2, target3=tp3,
            risk_pts=risk_pts, t1_pts=t1_pts, t2_pts=t2_pts, t3_pts=t3_pts,
            opt_entry=est_entry, opt_sl=opt_sl, opt_t1=opt_t1, opt_t2=opt_t2, opt_t3=opt_t3,
        )


# ================== CONFLUENCE ENGINE ==================
class ConfluenceEngine:
    def __init__(self, cfg: Config, strike_step: int = 50):
        self.cfg = cfg
        self.candle = CandlestickDetector()
        self.smc = SMCEngine()
        self.patterns = ChartPatternEngine()
        self.filters = FilterEngine()
        self.rm = RiskManager(cfg, strike_step)

    def analyze(self, df, symbol, timeframe, crt_action="WAIT"):
        if len(df) < 50:
            return TradeSignal("WAIT", symbol, _sf(df["close"].iloc[-1]), 0, 0, 0, ["Insufficient_Data"], timeframe=timeframe)

        df = Indicators.add_all(df)
        c, prev = df.iloc[-1], df.iloc[-2]
        bull, bear = 0.0, 0.0
        bull_reasons, bear_reasons, neutral_reasons = [], [], []

        if c["ema9"] > c["ema15"]:
            bull += 1.5; bull_reasons.append("EMA9_Above_15_Bull")
        else:
            bear += 1.5; bear_reasons.append("EMA9_Below_15_Bear")
        if c["ema10"] > c["ema21"] and c["close"] > c["ema21"]:
            bull += 1.0; bull_reasons.append("EMA10_Above_21_Bull")
        if c["ema10"] < c["ema21"] and c["close"] < c["ema21"]:
            bear += 1.0; bear_reasons.append("EMA10_Below_21_Bear")

        if c["wma5"] > c["wma10"] > c["wma20"]:
            bull += 1.0; bull_reasons.append("WMA_5_10_20_Bull")
        elif c["wma5"] < c["wma10"] < c["wma20"]:
            bear += 1.0; bear_reasons.append("WMA_5_10_20_Bear")
        if c["close"] > c["sma20"]:
            bull += 0.5; bull_reasons.append("Above_SMA20")
        else:
            bear += 0.5; bear_reasons.append("Below_SMA20")

        if c["close"] > c["vwap"]:
            bull += 1.0; bull_reasons.append("Above_VWAP")
        else:
            bear += 1.0; bear_reasons.append("Below_VWAP")
        if c["low"] <= c["vwap"] <= c["high"] and c["close"] > c["vwap"]:
            bull += 1.0; bull_reasons.append("VWAP_Bull_Retest")
        if c["low"] <= c["vwap"] <= c["high"] and c["close"] < c["vwap"]:
            bear += 1.0; bear_reasons.append("VWAP_Bear_Rejection")

        vp = Indicators.volume_profile(df)
        if c["close"] > vp["vah"]:
            bull += 1.0; bull_reasons.append("Above_VAH")
        elif c["close"] < vp["val"]:
            bear += 1.0; bear_reasons.append("Below_VAL")
        elif c["close"] > vp["poc"]:
            bull += 0.5; bull_reasons.append("Above_POC")
        else:
            bear += 0.5; bear_reasons.append("Below_POC")

        if 50 < c["rsi"] < 70:
            bull += 1.0; bull_reasons.append("RSI_Bull_Zone")
        elif 30 < c["rsi"] < 50:
            bear += 1.0; bear_reasons.append("RSI_Bear_Zone")
        if c["rsi"] > 70:
            bear += 0.5; bear_reasons.append("RSI_Overbought")
        if c["rsi"] < 30:
            bull += 0.5; bull_reasons.append("RSI_Oversold")
        if prev["rsi"] < 50 and c["rsi"] > 50:
            bull += 1.0; bull_reasons.append("RSI_Bull_50Cross")
        if prev["rsi"] > 50 and c["rsi"] < 50:
            bear += 1.0; bear_reasons.append("RSI_Bear_50Cross")
        rb, rs = Indicators.rsi_divergence(df)
        if rb:
            bull += 1.0; bull_reasons.append("RSI_Bull_Divergence")
        if rs:
            bear += 1.0; bear_reasons.append("RSI_Bear_Divergence")

        volma = max(_sf(c["vol_ma"]), 1e-9)
        real_vol = df["volume"].sum() > len(df) * 1.5
        if real_vol:
            if c["volume"] < self.cfg.min_volume_ratio * volma:
                neutral_reasons.append("Low_Volume")
            prev_high10 = df["high"].iloc[-11:-1].max() if len(df) >= 11 else df["high"].iloc[:-1].max()
            prev_low10 = df["low"].iloc[-11:-1].min() if len(df) >= 11 else df["low"].iloc[:-1].min()
            if c["close"] > prev_high10 and c["volume"] > 1.5 * volma:
                bull += 1.0; bull_reasons.append("HighVol_Breakout_Bull")
            if c["close"] < prev_low10 and c["volume"] > 1.5 * volma:
                bear += 1.0; bear_reasons.append("HighVol_Breakdown_Bear")
            if len(df) >= 10:
                price_up = c["close"] > df["close"].iloc[-6]
                vol_down = df["volume"].iloc[-5:].mean() < df["volume"].iloc[-10:-5].mean()
                if price_up and vol_down:
                    bear += 0.5; bear_reasons.append("Volume_Divergence_Bear")
                if (not price_up) and vol_down:
                    bull += 0.5; bull_reasons.append("Volume_Divergence_Bull")
            if _sf(df["vol_ma"].iloc[-1]) < 0.7 * _sf(df["vol_ma"].iloc[-10]):
                neutral_reasons.append("Volume_Squeeze")
            rng = max(c["high"] - c["low"], 1e-9)
            if c["volume"] > 3 * volma:
                if c["high"] - max(c["open"], c["close"]) > 0.5 * rng:
                    bear += 0.5; bear_reasons.append("Buying_Climax")
                elif min(c["open"], c["close"]) - c["low"] > 0.5 * rng:
                    bull += 0.5; bull_reasons.append("Selling_Climax")

        cb_raw, cs_raw = self.candle.detect(df)
        wait_items = [x for x in cb_raw + cs_raw if "Wait" in x]
        cb = [x for x in cb_raw if "Wait" not in x]
        cs = [x for x in cs_raw if "Wait" not in x]
        bull += min(2.0 * len(cb), 4.0)
        bear += min(2.0 * len(cs), 4.0)
        bull_reasons += cb
        bear_reasons += cs
        if wait_items:
            neutral_reasons.append("Indecision_Candle")

        ms = self.smc.market_structure(df)
        if ms["bos_bull"]:
            bull += 2.0; bull_reasons.append("BOS_Bull")
        if ms["bos_bear"]:
            bear += 2.0; bear_reasons.append("BOS_Bear")
        if ms["choch"]:
            neutral_reasons.append("CHOCH")
        if ms["eq_highs"]:
            bear += 1.0; bear_reasons.append("Equal_Highs")
        if ms["eq_lows"]:
            bull += 1.0; bull_reasons.append("Equal_Lows")

        sw = self.smc.liquidity_sweep(df)
        if sw["bull_sweep"]:
            bull += 2.0; bull_reasons.append("Bull_Liq_Sweep")
        if sw["bear_sweep"]:
            bear += 2.0; bear_reasons.append("Bear_Liq_Sweep")

        sess = self.smc.asian_london_sweep(df)
        if sess["london_bull_sweep"]:
            bull += 2.0; bull_reasons.append("London_Bull_Sweep")
        if sess["london_bear_sweep"]:
            bear += 2.0; bear_reasons.append("London_Bear_Sweep")

        fvg = self.smc.fvg(df)
        if fvg["bull_fvg"] and fvg["bull_fvg"][0] <= c["close"] <= fvg["bull_fvg"][1]:
            bull += 1.5; bull_reasons.append("Bull_FVG_Retest")
        if fvg["bear_fvg"] and fvg["bear_fvg"][0] <= c["close"] <= fvg["bear_fvg"][1]:
            bear += 1.5; bear_reasons.append("Bear_FVG_Retest")

        ob = self.smc.order_block(df)
        if ob["bull_ob"] and ob["bull_ob"][0] <= c["close"] <= ob["bull_ob"][1]:
            bull += 1.5; bull_reasons.append("Bull_OB_Retest")
        if ob["bear_ob"] and ob["bear_ob"][0] <= c["close"] <= ob["bear_ob"][1]:
            bear += 1.5; bear_reasons.append("Bear_OB_Retest")

        brk = self.smc.breaker(df)
        if brk["bull_breaker"]:
            bull += 1.0; bull_reasons.append("Bull_Breaker")
        if brk["bear_breaker"]:
            bear += 1.0; bear_reasons.append("Bear_Breaker")

        pd_state = self.smc.premium_discount(df)
        if pd_state == "discount":
            bull += 0.5; bull_reasons.append("Discount_Zone")
        elif pd_state == "premium":
            bear += 0.5; bear_reasons.append("Premium_Zone")

        jud = self.smc.judas_swing(df)
        if jud["judas_bull"]:
            bull += 2.0; bull_reasons.append("Judas_Bull_Sweep")
        if jud["judas_bear"]:
            bear += 2.0; bear_reasons.append("Judas_Bear_Sweep")

        pat = self.patterns.detect(df)
        bull_pat = any([pat["double_bottom"], pat["inv_head_shoulders"], pat["falling_wedge"], pat["bull_flag"], pat["cup_handle"], pat["bull_scallop"]])
        bear_pat = any([pat["double_top"], pat["head_shoulders"], pat["rising_wedge"], pat["bear_flag"]])
        if bull_pat and not bear_pat:
            bull += 1.5; bull_reasons.append("Bull_ChartPattern")
        elif bear_pat and not bull_pat:
            bear += 1.5; bear_reasons.append("Bear_ChartPattern")
        elif bull_pat and bear_pat:
            if c["close"] >= c["ema15"]:
                bull += 0.75; bull_reasons.append("Bull_ChartPattern_Mixed")
            else:
                bear += 0.75; bear_reasons.append("Bear_ChartPattern_Mixed")
        if pat["triangle"]:
            prev_high5 = df["high"].iloc[-6:-1].max()
            prev_low5 = df["low"].iloc[-6:-1].min()
            if c["close"] > prev_high5:
                bull += 1.0; bull_reasons.append("Triangle_Breakout_Bull")
            elif c["close"] < prev_low5:
                bear += 1.0; bear_reasons.append("Triangle_Breakout_Bear")
            else:
                neutral_reasons.append("Triangle_Neutral")

        adv = AdvancedPatterns.detect(df)
        adv_bull = any([adv["triple_bottom"], adv["three_drives_bull"], adv["hookah_breakout"], adv["trendline_break_bull"], adv["pennant"]])
        adv_bear = any([adv["triple_top"], adv["three_drives_bear"], adv["inv_flag_pole"], adv["desc_triangle"], adv["trendline_break_bear"]])
        if adv_bull and not adv_bear:
            bull += 1.5; bull_reasons.append("AdvBullPattern")
        elif adv_bear and not adv_bull:
            bear += 1.5; bear_reasons.append("AdvBearPattern")
        elif adv_bull and adv_bear:
            if c["close"] >= c["ema15"]:
                bull += 0.75; bull_reasons.append("AdvBullPattern_Mixed")
            else:
                bear += 0.75; bear_reasons.append("AdvBearPattern_Mixed")

        gaps = GapDetector.detect(df)
        if gaps["gap_and_go"] or gaps["breakaway_gap"]:
            if gaps["gap_up"]:
                bull += 1.0; bull_reasons.append("GapUp_GoOrBreakaway")
            if gaps["gap_down"]:
                bear += 1.0; bear_reasons.append("GapDown_GoOrBreakaway")
        if gaps["exhaustion_gap"]:
            if gaps["gap_up"]:
                bear += 1.0; bear_reasons.append("GapUp_Exhaustion")
            if gaps["gap_down"]:
                bull += 1.0; bear_reasons.append("GapDown_Exhaustion")

        if crt_action == "BUY_CALL":
            bull += 1.5; bull_reasons.append("CRT_Bull_4H_5m")
        elif crt_action == "BUY_PUT":
            bear += 1.5; bear_reasons.append("CRT_Bear_4H_5m")

        fake = self.filters.is_fakeout(df)
        if fake["fake_bull"]:
            bull *= 0.5; bear_reasons.append("Fakeout_Bull_Filter")
        if fake["fake_bear"]:
            bear *= 0.5; bull_reasons.append("Fakeout_Bear_Filter")

        bull_reasons = list(dict.fromkeys(bull_reasons))
        bear_reasons = list(dict.fromkeys(bear_reasons))
        neutral_reasons = list(dict.fromkeys(neutral_reasons))

        if self.filters.wait_condition(df):
            all_reasons = bull_reasons + bear_reasons + neutral_reasons + ["WAIT_Filter"]
            return TradeSignal("WAIT", symbol, float(c["close"]), 0, 0, max(bull, bear), all_reasons, timeframe=timeframe)

        if bull >= self.cfg.confluence_threshold and bull >= bear + 0.5:
            reasons = bull_reasons + neutral_reasons
            reasons.append(f"Bull={bull:.1f} Bear={bear:.1f}")
            return self.rm.build_signal("BUY_CALL", df, bull, reasons, symbol, timeframe)
        if bear >= self.cfg.confluence_threshold and bear >= bull + 0.5:
            reasons = bear_reasons + neutral_reasons
            reasons.append(f"Bull={bull:.1f} Bear={bear:.1f}")
            return self.rm.build_signal("BUY_PUT", df, bear, reasons, symbol, timeframe)

        all_reasons = bull_reasons + bear_reasons + neutral_reasons
        return TradeSignal("WAIT", symbol, float(c["close"]), 0, 0, max(bull, bear), all_reasons, timeframe=timeframe)


# ================== BROKER / PAPER ==================
class BrokerAdapter:
    def __init__(self, obj, cfg: Config):
        self.obj = obj
        self.cfg = cfg
        self.live = os.getenv("LIVE_TRADE", "false").lower() == "true" and not cfg.paper_mode

    def place_option_order(self, sig: TradeSignal) -> bool:
        if sig.action == "WAIT":
            return False
        if not self.live:
            print(
                f"[PAPER ORDER] {sig.action} {sig.symbol} {sig.timeframe} "
                f"{int(sig.strike)}{sig.option_type} | Entry={sig.entry:.2f} "
                f"SL={sig.stop_loss:.2f} TP1={sig.target1:.2f} TP2={sig.target2:.2f} TP3={sig.target3:.2f} "
                f"| EstOpt: ₹{sig.opt_entry:.0f} SL₹{sig.opt_sl:.0f} T1₹{sig.opt_t1:.0f} T2₹{sig.opt_t2:.0f} T3₹{sig.opt_t3:.0f}"
            )
            return True
        print("[LIVE ORDER] ScripMaster token mapping required before live auto-order.")
        return False


def record_paper_trade(state: Dict, sig: TradeSignal):
    trades = state.setdefault("paper_trades", [])
    trades.append({
        "time": datetime.now(IST).isoformat(),
        "symbol": sig.symbol,
        "timeframe": sig.timeframe,
        "action": sig.action,
        "option": f"{int(sig.strike)}{sig.option_type}",
        "entry": round(sig.entry, 2),
        "sl": round(sig.stop_loss, 2),
        "tp": round(sig.target3, 2),
        "tp1": round(sig.target1, 2),
        "tp2": round(sig.target2, 2),
        "tp3": round(sig.target3, 2),
        "partial": round(sig.partial_price, 2),
        "score": round(sig.score, 2),
        "reasons": sig.reasons[:15],
        "lots": sig.lot_size,
        "status": "OPEN",
        "tp1_hit": False,
        "tp2_hit": False,
        "tp3_hit": False,
    })
    state["paper_trades"] = trades[-100:]


def manage_paper_trades(state: Dict, current_prices: Dict[str, float]):
    trades = state.get("paper_trades", [])
    for t in trades:
        if t.get("status") in ("TP3_HIT", "SL_HIT"):
            continue
        px = current_prices.get(t["symbol"])
        if not px:
            continue
        entry, sl = t["entry"], t["sl"]
        tp1, tp2, tp3 = t.get("tp1", t.get("partial", 0)), t.get("tp2", 0), t.get("tp3", t.get("tp", 0))
        risk = abs(entry - sl)
        if risk <= 0:
            continue

        if t["action"] == "BUY_CALL":
            if not t.get("tp1_hit") and px >= tp1:
                t["tp1_hit"] = True
                t["sl"] = entry
                t["status"] = "TP1_HIT"
                msg = (
                    f"✅ <b>TARGET 1 HIT (1R)</b>\n"
                    f"Symbol: {t['symbol']} {t['timeframe']}\n"
                    f"Option: {t['option']}\n"
                    f"Spot Price: {px:.2f} (TP1: {tp1:.2f})\n"
                    f"SL moved to Breakeven: {entry:.2f}"
                )
                send_telegram(msg)
            if t.get("tp1_hit") and not t.get("tp2_hit") and px >= tp2:
                t["tp2_hit"] = True
                t["status"] = "TP2_HIT"
                msg = (
                    f"✅✅ <b>TARGET 2 HIT (2R)</b>\n"
                    f"Symbol: {t['symbol']} {t['timeframe']}\n"
                    f"Option: {t['option']}\n"
                    f"Spot Price: {px:.2f} (TP2: {tp2:.2f})"
                )
                send_telegram(msg)
            if t.get("tp2_hit") and not t.get("tp3_hit") and px >= tp3:
                t["tp3_hit"] = True
                t["status"] = "TP3_HIT"
                msg = (
                    f"🏆 <b>TARGET 3 HIT (3R - FULL TARGET)</b>\n"
                    f"Symbol: {t['symbol']} {t['timeframe']}\n"
                    f"Option: {t['option']}\n"
                    f"Spot Price: {px:.2f} (TP3: {tp3:.2f})"
                )
                send_telegram(msg)
            elif px <= t["sl"] and t.get("status") == "OPEN":
                t["status"] = "SL_HIT"
                send_telegram(f"❌ <b>STOP LOSS HIT</b>\n{t['symbol']} {t['option']} @ {px:.2f}")
        else:
            if not t.get("tp1_hit") and px <= tp1:
                t["tp1_hit"] = True
                t["sl"] = entry
                t["status"] = "TP1_HIT"
                msg = (
                    f"✅ <b>TARGET 1 HIT (1R)</b>\n"
                    f"Symbol: {t['symbol']} {t['timeframe']}\n"
                    f"Option: {t['option']}\n"
                    f"Spot Price: {px:.2f} (TP1: {tp1:.2f})\n"
                    f"SL moved to Breakeven: {entry:.2f}"
                )
                send_telegram(msg)
            if t.get("tp1_hit") and not t.get("tp2_hit") and px <= tp2:
                t["tp2_hit"] = True
                t["status"] = "TP2_HIT"
                msg = (
                    f"✅✅ <b>TARGET 2 HIT (2R)</b>\n"
                    f"Symbol: {t['symbol']} {t['timeframe']}\n"
                    f"Option: {t['option']}\n"
                    f"Spot Price: {px:.2f} (TP2: {tp2:.2f})"
                )
                send_telegram(msg)
            if t.get("tp2_hit") and not t.get("tp3_hit") and px <= tp3:
                t["tp3_hit"] = True
                t["status"] = "TP3_HIT"
                msg = (
                    f"🏆 <b>TARGET 3 HIT (3R - FULL TARGET)</b>\n"
                    f"Symbol: {t['symbol']} {t['timeframe']}\n"
                    f"Option: {t['option']}\n"
                    f"Spot Price: {px:.2f} (TP3: {tp3:.2f})"
                )
                send_telegram(msg)
            elif px >= t["sl"] and t.get("status") == "OPEN":
                t["status"] = "SL_HIT"
                send_telegram(f"❌ <b>STOP LOSS HIT</b>\n{t['symbol']} {t['option']} @ {px:.2f}")


# ================== MAIN ==================
def main():
    cfg = Config()
    state = load_state()

    if not daily_loss_ok(state, cfg):
        print("[STOP] Daily loss limit hit.")
        return

    if not is_market_open_ist():
        print(f"[SKIP] Market closed (IST {datetime.now(IST).strftime('%d-%b %H:%M')}). No alerts sent.")
        return

    obj = angel_login()
    if obj is None:
        print("[INFO] Angel credentials missing/invalid - exiting cleanly")
        return

    interval_map = {"5m": "FIVE_MINUTE", "15m": "FIFTEEN_MINUTE", "1h": "ONE_HOUR"}
    broker = BrokerAdapter(obj, cfg)
    current_prices = {}

    for sym, meta in SYMBOLS.items():
        df_1h = fetch_candles(obj, meta["token"], "ONE_HOUR", days=10)
        df_4h = resample_4h(df_1h)
        df_5m_crt = fetch_candles(obj, meta["token"], "FIVE_MINUTE", days=3)
        crt = crt_confirm(df_4h, df_5m_crt)
        print(f"[CRT] {sym} -> {crt}")

        candidates: List[TradeSignal] = []

        for tf in cfg.timeframes:
            api_tf = interval_map.get(tf)
            if not api_tf:
                continue
            print(f"\n=== Scanning {sym} {tf} ===")
            df = fetch_candles(obj, meta["token"], api_tf, days=10)
            if df is None or len(df) < 50:
                print(f"[WARN] Not enough data for {sym} {tf}")
                continue
            if not is_candle_fresh(df, tf):
                print(f"[SKIP] {sym} {tf} stale candle - no alert")
                continue
            current_prices[sym] = float(df["close"].iloc[-1])

            engine = ConfluenceEngine(cfg, strike_step=meta["strike_step"])
            sig = engine.analyze(df, sym, tf, crt_action=crt)

            print(
                f"{sym} {tf} -> {sig.action} | Score={sig.score:.2f} | "
                f"Entry={sig.entry:.2f} SL={sig.stop_loss:.2f} "
                f"TP1={sig.target1:.2f} TP2={sig.target2:.2f} TP3={sig.target3:.2f}"
            )
            if sig.reasons:
                print("Reasons:", ", ".join(sig.reasons[:15]))

            if sig.action in ("BUY_CALL", "BUY_PUT"):
                candidates.append(sig)
            else:
                print(f"[NO ALERT] {sym} {tf} action={sig.action}")

        if candidates:
            best = max(candidates, key=lambda s: s.score)
            key = best.symbol

            if not daily_loss_ok(state, cfg):
                print("[SKIP] Daily loss limit")
            elif not symbol_cooldown_ok(state, key, cfg.cooldown_minutes):
                print(f"[COOLDOWN] {key} skipped for {cfg.cooldown_minutes} min")
            else:
                msg = (
                    f"🚀 <b>{sym} {best.timeframe} CONFIRMED SIGNAL</b>\n"
                    f"Action: <b>{best.action}</b>\n"
                    f"Option: <b>{int(best.strike)} {best.option_type}</b>\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"<b>Spot Levels:</b>\n"
                    f"Entry: {best.entry:.2f} | SL: {best.stop_loss:.2f} (-{best.risk_pts:.1f} pts)\n"
                    f"T1 (1R): {best.target1:.2f} (+{best.t1_pts:.1f} pts)\n"
                    f"T2 (2R): {best.target2:.2f} (+{best.t2_pts:.1f} pts)\n"
                    f"T3 (3R): {best.target3:.2f} (+{best.t3_pts:.1f} pts)\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"<b>Est. Option Premium (₹, ~0.50 Delta):</b>\n"
                    f"Entry: ₹{best.opt_entry:.0f} | SL: ₹{best.opt_sl:.0f}\n"
                    f"T1: ₹{best.opt_t1:.0f} | T2: ₹{best.opt_t2:.0f} | T3: ₹{best.opt_t3:.0f}\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"CRT: {crt} | Score: {best.score:.2f}\n"
                    f"Reasons: {', '.join(best.reasons[:15])}\n"
                    f"Time: {datetime.now(IST).strftime('%d-%b %H:%M IST')}"
                )
                sent = send_telegram(msg)
                state[key] = {
                    "action": best.action,
                    "time": datetime.now(IST).isoformat(),
                    "score": round(best.score, 2),
                    "option": f"{int(best.strike)}{best.option_type}",
                    "timeframe": best.timeframe,
                    "telegram_sent": sent,
                }
                broker.place_option_order(best)
                record_paper_trade(state, best)
                if not sent:
                    print(f"[WARN] Telegram not sent for {key}, signal recorded locally")
        else:
            print(f"[NO ALERT] {sym} has no valid signal on any timeframe")

    manage_paper_trades(state, current_prices)
    state["last_run"] = datetime.now(IST).isoformat()
    save_state(state)
    print("[DONE] State saved.")


if __name__ == "__main__":
    main()
