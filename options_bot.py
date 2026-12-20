"""
A-to-Z OPTIONS TRADING BOT (Paper + Broker Adapter)
Concepts: EMA 9/15/10/21, VWAP, Volume Profile (POC/VAH/VAL), RSI, Volume,
Candlesticks, Price Action S/R, Breakout-Retest, Fakeout Filter,
Chart Patterns, SMC/ICT (BOS/CHOCH/FVG/OB/Liquidity Sweep/London Sweep/CRT),
Risk Management (1-2%, 1:3 RR, Partial, Breakeven, Trailing), Options CE/PE.
"""
import numpy as np
import pandas as pd
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# ================== CONFIG ==================
@dataclass
class Config:
    symbol: str = "NIFTY"
    timeframe: str = "15m"
    capital: float = 100000.0          # Total capital
    risk_per_trade_pct: float = 1.0    # 1% risk
    daily_loss_limit_pct: float = 3.0  # 3% daily loss stop
    rr_target: float = 3.0             # 1:3 Risk-Reward
    partial_at_r: float = 1.0          # 1R par partial profit
    confluence_threshold: float = 6.0  # Min score for signal
    session_tz: str = "Asia/Kolkata"
    asian_start: str = "05:30"
    asian_end: str = "13:30"
    london_open: str = "13:30"
    min_volume_ratio: float = 0.8      # Volume filter
    atr_sl_buffer: float = 0.15        # ATR buffer for SL
    paper_mode: bool = True            # True = Paper, False = Live

# ================== INDICATORS ==================
class Indicators:
    @staticmethod
    def ema(s: pd.Series, n: int) -> pd.Series:
        return s.ewm(span=n, adjust=False).mean()

    @staticmethod
    def sma(s: pd.Series, n: int) -> pd.Series:
        return s.rolling(n).mean()

    @staticmethod
    def rsi(close: pd.Series, n: int = 14) -> pd.Series:
        delta = close.diff()
        gain = delta.clip(lower=0).ewm(alpha=1/n, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
        rs = gain / (loss.replace(0, np.nan))
        return 100 - (100 / (1 + rs))

    @staticmethod
    def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
        tr = pd.concat([
            df["high"] - df["low"],
            (df["high"] - df["close"].shift()).abs(),
            (df["low"] - df["close"].shift()).abs()
        ], axis=1).max(axis=1)
        return tr.ewm(alpha=1/n, adjust=False).mean()

    @staticmethod
    def vwap(df: pd.DataFrame) -> pd.Series:
        tp = (df["high"] + df["low"] + df["close"]) / 3
        return (tp * df["volume"]).cumsum() / df["volume"].replace(0, np.nan).cumsum()

    @staticmethod
    def volume_profile(df: pd.DataFrame, bins: int = 24) -> Dict[str, float]:
        """Approx Volume Profile -> POC, VAH, VAL"""
        if len(df) < 20:
            return {"poc": df["close"].iloc[-1], "vah": df["high"].max(), "val": df["low"].min()}
        price = ((df["high"] + df["low"] + df["close"]) / 3).values
        vol = df["volume"].values
        hist, edges = np.histogram(price, bins=bins, weights=vol)
        poc_idx = int(np.argmax(hist))
        poc = (edges[poc_idx] + edges[poc_idx + 1]) / 2
        # Value area ~70% volume
        order = np.argsort(hist)[::-1]
        cum, va_idx = 0, []
        total = hist.sum()
        for idx in order:
            cum += hist[idx]
            va_idx.append(idx)
            if cum >= 0.70 * total:
                break
        vah = edges[max(va_idx) + 1]
        val = edges[min(va_idx)]
        return {"poc": float(poc), "vah": float(vah), "val": float(val)}

    @staticmethod
    def add_all(df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        df["ema9"] = Indicators.ema(df["close"], 9)
        df["ema15"] = Indicators.ema(df["close"], 15)
        df["ema10"] = Indicators.ema(df["close"], 10)
        df["ema21"] = Indicators.ema(df["close"], 21)
        df["vwap"] = Indicators.vwap(df)
        df["rsi"] = Indicators.rsi(df["close"], 14)
        df["atr"] = Indicators.atr(df, 14)
        df["vol_ma"] = df["volume"].rolling(20).mean()
        return df

# ================== CANDLESTICK DETECTOR ==================
class CandlestickDetector:
    @staticmethod
    def body(o, c): return abs(c - o)
    @staticmethod
    def rng(h, l): return max(h - l, 1e-9)

    def detect(self, df: pd.DataFrame) -> Tuple[List[str], List[str]]:
        """Returns (bull_patterns, bear_patterns) for latest candles"""
        bull, bear = [], []
        if len(df) < 4:
            return bull, bear
        c0, c1, c2 = df.iloc[-1], df.iloc[-2], df.iloc[-3]
        o, h, l, c = c0["open"], c0["high"], c0["low"], c0["close"]
        po, ph, pl, pc = c1["open"], c1["high"], c1["low"], c1["close"]
        ppo, pph, ppl, ppc = c2["open"], c2["high"], c2["low"], c2["close"]
        rng = self.rng(h, l)
        body = self.body(o, c)
        upper = h - max(o, c)
        lower = min(o, c) - l

        # Doji family
        if body <= 0.1 * rng:
            if lower >= 2 * body and upper <= 0.15 * rng: bull.append("Dragonfly_Doji")
            elif upper >= 2 * body and lower <= 0.15 * rng: bear.append("Gravestone_Doji")
            elif upper > 0.3*rng and lower > 0.3*rng: bull.append("Doji_Wait"); bear.append("Doji_Wait")
            else: bull.append("Standard_Doji"); bear.append("Standard_Doji")

        # Spinning top
        if body <= 0.3*rng and upper > 0.25*rng and lower > 0.25*rng:
            bull.append("Spinning_Top"); bear.append("Spinning_Top")

        # Marubozu
        if body >= 0.9 * rng:
            if c > o: bull.append("Bullish_Marubozu")
            else: bear.append("Bearish_Marubozu")

        # Hammer / Shooting star / Pinbar
        if lower >= 2 * body and upper <= 0.2 * rng:
            if c >= o: bull.append("Hammer")
            else: bull.append("Bullish_Pinbar")
        if upper >= 2 * body and lower <= 0.2 * rng:
            if c <= o: bear.append("Shooting_Star")
            else: bear.append("Bearish_Pinbar")

        # Engulfing
        if pc < po and c > o and c >= po and o <= pc and body > self.body(po, pc):
            bull.append("Bullish_Engulfing")
        if pc > po and c < o and c <= po and o >= pc and body > self.body(po, pc):
            bear.append("Bearish_Engulfing")

        # Harami
        if pc < po and c > o and c < po and o > pc and body < self.body(po, pc):
            bull.append("Bullish_Harami")
        if pc > po and c < o and c > po and o < pc and body < self.body(po, pc):
            bear.append("Bearish_Harami")

        # Morning / Evening star
        mid_body = self.body(po, pc)
        if len(df) >= 4:
            prev = df.iloc[-4]
            if pc < po and self.body(pc, po) > 0 and body > 0.7 * mid_body and c > (po + pc) / 2 and prev["close"] < prev["open"]:
                if min(c1["high"], c2["high"]) - max(c1["low"], c2["low"]) < 0.4 * mid_body:
                    bull.append("Morning_Star")
            if pc > po and body > 0.7 * mid_body and c < (po + pc) / 2 and prev["close"] > prev["open"]:
                if min(c1["high"], c2["high"]) - max(c1["low"], c2["low"]) < 0.4 * mid_body:
                    bear.append("Evening_Star")

        # 3 soldiers / crows
        if len(df) >= 3:
            last3 = df.iloc[-3:]
            if all(last3["close"] > last3["open"]) and last3["close"].is_monotonic_increasing:
                bull.append("Three_White_Soldiers")
            if all(last3["close"] < last3["open"]) and last3["close"].is_monotonic_decreasing:
                bear.append("Three_Black_Crows")

        # Kicker
        if pc < po and o > pc and c > o: bull.append("Bullish_Kicker")
        if pc > po and o < pc and c < o: bear.append("Bearish_Kicker")

        # Tweezer
        if abs(l - pl) <= 0.05 * rng and pc < po and c > o: bull.append("Tweezer_Bottom")
        if abs(h - ph) <= 0.05 * rng and pc > po and c < o: bear.append("Tweezer_Top")

        return bull, bear

# ================== SMC / ICT ENGINE ==================
class SMCEngine:
    def __init__(self, swing_len: int = 3):
        self.swing_len = swing_len

    def swings(self, df: pd.DataFrame) -> Tuple[List[float], List[float]]:
        highs, lows = [], []
        s = self.swing_len
        for i in range(s, len(df) - s):
            h = df["high"].iloc[i]
            l = df["low"].iloc[i]
            if h == df["high"].iloc[i-s:i+s+1].max():
                highs.append(h)
            if l == df["low"].iloc[i-s:i+s+1].min():
                lows.append(l)
        return highs[-5:], lows[-5:]

    def market_structure(self, df: pd.DataFrame) -> Dict[str, bool]:
        highs, lows = self.swings(df)
        close = df["close"].iloc[-1]
        res = {"bos_bull": False, "bos_bear": False, "choch": False, "eq_highs": False, "eq_lows": False}
        if len(highs) >= 2:
            if close > highs[-2]: res["bos_bull"] = True
            if abs(highs[-1] - highs[-2]) < 0.001 * close: res["eq_highs"] = True
        if len(lows) >= 2:
            if close < lows[-2]: res["bos_bear"] = True
            if abs(lows[-1] - lows[-2]) < 0.001 * close: res["eq_lows"] = True
        # CHOCH proxy: recent direction flip
        if len(lows) >= 2 and len(highs) >= 2:
            if df["close"].iloc[-3] < lows[-1] and close > highs[-1]: res["choch"] = True
            if df["close"].iloc[-3] > highs[-1] and close < lows[-1]: res["choch"] = True
        return res

    def liquidity_sweep(self, df: pd.DataFrame) -> Dict[str, bool]:
        """Wick sweep + close back inside"""
        if len(df) < 10: return {"bull_sweep": False, "bear_sweep": False}
        prev_low = df["low"].iloc[-8:-1].min()
        prev_high = df["high"].iloc[-8:-1].max()
        c = df.iloc[-1]
        bull_sweep = (c["low"] < prev_low) and (c["close"] > prev_low)
        bear_sweep = (c["high"] > prev_high) and (c["close"] < prev_high)
        return {"bull_sweep": bool(bull_sweep), "bear_sweep": bool(bear_sweep)}

    def fvg(self, df: pd.DataFrame) -> Dict[str, Optional[Tuple[float, float]]]:
        if len(df) < 3: return {"bull_fvg": None, "bear_fvg": None}
        c1, c3 = df.iloc[-3], df.iloc[-1]
        # Bullish FVG: candle1 high < candle3 low
        bull = (c1["high"], c3["low"]) if c1["high"] < c3["low"] else None
        bear = (c3["high"], c1["low"]) if c3["high"] < c1["low"] else None
        return {"bull_fvg": bull, "bear_fvg": bear}

    def order_block(self, df: pd.DataFrame) -> Dict[str, Optional[Tuple[float, float]]]:
        """Last opposite candle before strong move/BOS"""
        if len(df) < 8: return {"bull_ob": None, "bear_ob": None}
        last = df.iloc[-1]
        bull_ob, bear_ob = None, None
        # Find last red candle before bullish impulse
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

    def asian_london_sweep(self, df: pd.DataFrame) -> Dict[str, bool]:
        """Asian range sweep during London open (IST timestamps required)"""
        res = {"london_bull_sweep": False, "london_bear_sweep": False}
        if not isinstance(df.index, pd.DatetimeIndex):
            return res
        try:
            idx = df.index.tz_convert("Asia/Kolkata")
        except Exception:
            return res
        asian_mask = (idx.time >= pd.Timestamp("05:30").time()) & (idx.time < pd.Timestamp("13:30").time())
        if asian_mask.sum() < 5: return res
        asian_high = df.loc[asian_mask, "high"].max()
        asian_low = df.loc[asian_mask, "low"].min()
        last = df.iloc[-1]
        last_time = idx[-1].time()
        if last_time >= pd.Timestamp("13:30").time():
            if last["low"] < asian_low and last["close"] > asian_low:
                res["london_bull_sweep"] = True
            if last["high"] > asian_high and last["close"] < asian_high:
                res["london_bear_sweep"] = True
        return res

# ================== CHART PATTERN ENGINE ==================
class ChartPatternEngine:
    @staticmethod
    def detect(df: pd.DataFrame) -> Dict[str, bool]:
        res = {
            "double_top": False, "double_bottom": False,
            "head_shoulders": False, "inv_head_shoulders": False,
            "rising_wedge": False, "falling_wedge": False,
            "bull_flag": False, "bear_flag": False,
            "triangle": False, "cup_handle": False
        }
        if len(df) < 30: return res
        close = df["close"]
        # Double top/bottom (approx local extrema)
        high1, high2 = df["high"].iloc[-25:-15].max(), df["high"].iloc[-15:-5].max()
        low1, low2 = df["low"].iloc[-25:-15].min(), df["low"].iloc[-15:-5].min()
        if abs(high1 - high2) / max(high1, 1e-9) < 0.01 and close.iloc[-1] < min(high1, high2):
            res["double_top"] = True
        if abs(low1 - low2) / max(low1, 1e-9) < 0.01 and close.iloc[-1] > max(low1, low2):
            res["double_bottom"] = True

        # Trendline slope approx via linear regression on highs/lows
        x = np.arange(20)
        slope_high = np.polyfit(x, df["high"].iloc[-20:], 1)[0]
        slope_low = np.polyfit(x, df["low"].iloc[-20:], 1)[0]
        if slope_high > 0 and slope_low > 0 and slope_high < slope_low * 0.8:
            res["rising_wedge"] = True
        if slope_high < 0 and slope_low < 0 and slope_high > slope_low * 0.8:
            res["falling_wedge"] = True

        # Flag: impulse + tight consolidation
        impulse = abs(df["close"].iloc[-20] - df["close"].iloc[-12])
        consolidation = df["high"].iloc[-10:].max() - df["low"].iloc[-10:].min()
        if consolidation < 0.5 * impulse:
            if df["close"].iloc[-20] < df["close"].iloc[-12]: res["bull_flag"] = True
            else: res["bear_flag"] = True

        # Cup & Handle proxy
        mid_low = df["low"].iloc[-30:-15].min()
        rim1, rim2 = df["high"].iloc[-30], df["high"].iloc[-5]
        if abs(rim1 - rim2) / max(rim1, 1e-9) < 0.02 and mid_low < rim1 * 0.97:
            res["cup_handle"] = True
        return res

# ================== FAKEOUT & WAIT FILTER ==================
class FilterEngine:
    @staticmethod
    def is_fakeout(df: pd.DataFrame) -> Dict[str, bool]:
        if len(df) < 3: return {"fake_bull": False, "fake_bear": False}
        c, p = df.iloc[-1], df.iloc[-2]
        rng = max(c["high"] - c["low"], 1e-9)
        upper = c["high"] - max(c["open"], c["close"])
        lower = min(c["open"], c["close"]) - c["low"]
        body = abs(c["close"] - c["open"])
        # Long upper wick breakout fakeout
        fake_bull = upper > 0.6 * rng and c["close"] < p["high"]
        # Immediate red engulf
        fake_bull = fake_bull or (p["close"] > p["open"] and c["close"] < c["open"] and c["close"] < p["open"])
        fake_bear = lower > 0.6 * rng and c["close"] > p["low"]
        fake_bear = fake_bear or (p["close"] < p["open"] and c["close"] > c["open"] and c["close"] > p["open"])
        return {"fake_bull": bool(fake_bull), "fake_bear": bool(fake_bear)}

    @staticmethod
    def wait_condition(df: pd.DataFrame) -> bool:
        """Choppy / small bodies / no direction"""
        if len(df) < 10: return True
        c = df.iloc[-1]
        rng = c["high"] - c["low"]
        body = abs(c["close"] - c["open"])
        small = body < 0.25 * max(rng, 1e-9)
        choppy = df["close"].iloc[-5:].std() < 0.3 * df["atr"].iloc[-1]
        low_vol = c["volume"] < 0.5 * c["vol_ma"]
        return bool(small or choppy or low_vol)

# ================== OPTIONS RISK MANAGER ==================
@dataclass
class TradeSignal:
    action: str          # "BUY_CALL", "BUY_PUT", "WAIT"
    symbol: str
    entry: float
    stop_loss: float
    target: float
    score: float
    reasons: List[str] = field(default_factory=list)
    option_type: str = ""
    strike: float = 0.0
    lot_size: int = 1

class RiskManager:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.daily_pnl = 0.0
        self.trades_today = 0

    def can_trade(self) -> bool:
        limit = -self.cfg.capital * (self.cfg.daily_loss_limit_pct / 100)
        return self.daily_pnl > limit

    def build_signal(self, action: str, df: pd.DataFrame, score: float, reasons: List[str]) -> TradeSignal:
        c = df.iloc[-1]
        atr = max(float(c["atr"]), 1e-6)
        entry = float(c["close"])
        if action == "BUY_CALL":
            sl = entry - max(1.2 * atr, 0.004 * entry)
            risk = entry - sl
            tp = entry + self.cfg.rr_target * risk
            opt, strike = "CE", round(entry / 50) * 50
        elif action == "BUY_PUT":
            sl = entry + max(1.2 * atr, 0.004 * entry)
            risk = sl - entry
            tp = entry - self.cfg.rr_target * risk
            opt, strike = "PE", round(entry / 50) * 50
        else:
            return TradeSignal("WAIT", self.cfg.symbol, entry, 0, 0, score, reasons)
        # Position sizing (approx lots)
        risk_amt = self.cfg.capital * (self.cfg.risk_per_trade_pct / 100)
        lot = max(1, int(risk_amt / max(risk, 1e-6)))
        return TradeSignal(action, self.cfg.symbol, entry, sl, tp, score, reasons, opt, strike, lot)

# ================== CONFLUENCE ENGINE ==================
class ConfluenceEngine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.candle = CandlestickDetector()
        self.smc = SMCEngine()
        self.patterns = ChartPatternEngine()
        self.filters = FilterEngine()

    def analyze(self, df: pd.DataFrame) -> TradeSignal:
        df = Indicators.add_all(df)
        c = df.iloc[-1]
        bull_score, bear_score = 0.0, 0.0
        reasons = []

        # 1. Trend EMA 9/15 & 10/21
        if c["ema9"] > c["ema15"]: bull_score += 1.5; reasons.append("EMA9>15_Bull")
        else: bear_score += 1.5; reasons.append("EMA9<15_Bear")
        if c["ema10"] > c["ema21"] and c["close"] > c["ema21"]: bull_score += 1.0
        if c["ema10"] < c["ema21"] and c["close"] < c["ema21"]: bear_score += 1.0

        # 2. VWAP
        if c["close"] > c["vwap"]: bull_score += 1.0; reasons.append("Above_VWAP")
        else: bear_score += 1.0; reasons.append("Below_VWAP")

        # 3. Volume Profile POC/VAH/VAL
        vp = Indicators.volume_profile(df)
        if c["close"] > vp["vah"]: bull_score += 1.0; reasons.append("Above_VAH")
        elif c["close"] < vp["val"]: bear_score += 1.0; reasons.append("Below_VAL")
        elif c["close"] > vp["poc"]: bull_score += 0.5
        else: bear_score += 0.5

        # 4. RSI
        if 50 < c["rsi"] < 70: bull_score += 1.0
        elif 30 < c["rsi"] < 50: bear_score += 1.0
        if c["rsi"] > 70: bear_score += 0.5; reasons.append("RSI_Overbought")
        if c["rsi"] < 30: bull_score += 0.5; reasons.append("RSI_Oversold")

        # 5. Volume filter
        vol_ok = c["volume"] >= self.cfg.min_volume_ratio * c["vol_ma"]
        if not vol_ok: reasons.append("Low_Volume")

        # 6. Candlesticks
        cb, cs = self.candle.detect(df)
        bull_score += 2.0 * len(cb)
        bear_score += 2.0 * len(cs)
        reasons += cb + cs

        # 7. SMC
        ms = self.smc.market_structure(df)
        if ms["bos_bull"]: bull_score += 2.0; reasons.append("BOS_Bull")
        if ms["bos_bear"]: bear_score += 2.0; reasons.append("BOS_Bear")
        if ms["choch"]: reasons.append("CHOCH")
        if ms["eq_highs"]: bear_score += 1.0
        if ms["eq_lows"]: bull_score += 1.0

        sw = self.smc.liquidity_sweep(df)
        if sw["bull_sweep"]: bull_score += 2.0; reasons.append("Bull_Liq_Sweep")
        if sw["bear_sweep"]: bear_score += 2.0; reasons.append("Bear_Liq_Sweep")

        sess = self.smc.asian_london_sweep(df)
        if sess["london_bull_sweep"]: bull_score += 2.0; reasons.append("London_Bull_Sweep")
        if sess["london_bear_sweep"]: bear_score += 2.0; reasons.append("London_Bear_Sweep")

        fvg = self.smc.fvg(df)
        if fvg["bull_fvg"] and fvg["bull_fvg"][0] <= c["close"] <= fvg["bull_fvg"][1]:
            bull_score += 1.5; reasons.append("Bull_FVG_Retest")
        if fvg["bear_fvg"] and fvg["bear_fvg"][0] <= c["close"] <= fvg["bear_fvg"][1]:
            bear_score += 1.5; reasons.append("Bear_FVG_Retest")

        ob = self.smc.order_block(df)
        if ob["bull_ob"] and ob["bull_ob"][0] <= c["close"] <= ob["bull_ob"][1]:
            bull_score += 1.5; reasons.append("Bull_OB_Retest")
        if ob["bear_ob"] and ob["bear_ob"][0] <= c["close"] <= ob["bear_ob"][1]:
            bear_score += 1.5; reasons.append("Bear_OB_Retest")

        # 8. Chart Patterns
        pat = self.patterns.detect(df)
        if pat["double_bottom"] or pat["inv_head_shoulders"] or pat["falling_wedge"] or pat["bull_flag"] or pat["cup_handle"]:
            bull_score += 1.5; reasons.append("Bull_ChartPattern")
        if pat["double_top"] or pat["head_shoulders"] or pat["rising_wedge"] or pat["bear_flag"]:
            bear_score += 1.5; reasons.append("Bear_ChartPattern")

        # 9. Fakeout & Wait filter
        fake = self.filters.is_fakeout(df)
        if fake["fake_bull"]: bull_score *= 0.5; reasons.append("Fakeout_Bull_Filter")
        if fake["fake_bear"]: bear_score *= 0.5; reasons.append("Fakeout_Bear_Filter")
        if self.filters.wait_condition(df):
            return TradeSignal("WAIT", self.cfg.symbol, float(c["close"]), 0, 0, 0, reasons + ["WAIT_Filter"])

        # Decision
        if bull_score >= self.cfg.confluence_threshold and bull_score > bear_score + 1:
            return RiskManager(self.cfg).build_signal("BUY_CALL", df, bull_score, reasons)
        if bear_score >= self.cfg.confluence_threshold and bear_score > bull_score + 1:
            return RiskManager(self.cfg).build_signal("BUY_PUT", df, bear_score, reasons)
        return TradeSignal("WAIT", self.cfg.symbol, float(c["close"]), 0, 0, max(bull_score, bear_score), reasons)

# ================== BROKER / PAPER EXECUTION ==================
class PaperBroker:
    def __init__(self, capital: float):
        self.capital = capital
        self.positions = []

    def place_option_order(self, sig: TradeSignal):
        if sig.action == "WAIT": return
        print(f"[PAPER ORDER] {sig.action} {sig.symbol} {sig.strike}{sig.option_type} | Entry={sig.entry:.2f} SL={sig.stop_loss:.2f} TP={sig.target:.2f} Lots={sig.lot_size}")
        self.positions.append(sig)

# Live Broker Adapter Placeholder (Zerodha Kite / Angel SmartAPI)
class BrokerAdapter:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.kite = None
        if not cfg.paper_mode:
            try:
                from kiteconnect import KiteConnect
                self.kite = KiteConnect(api_key="YOUR_API_KEY")
                self.kite.set_access_token("YOUR_ACCESS_TOKEN")
            except Exception as e:
                print("Broker init skipped/error:", e)

    def place_option_order(self, sig: TradeSignal):
        if self.cfg.paper_mode:
            PaperBroker(self.cfg.capital).place_option_order(sig)
            return
        # Example: find option instrument token & place market/limit order
        print(f"[LIVE] Would place {sig.action} strike {sig.strike}{sig.option_type} lots={sig.lot_size}")

# ================== MAIN RUN ==================
def run_bot(df: pd.DataFrame, cfg: Config):
    engine = ConfluenceEngine(cfg)
    broker = BrokerAdapter(cfg)
    sig = engine.analyze(df)
    print("\n=== SIGNAL REPORT ===")
    print(f"Symbol: {sig.symbol} | Action: {sig.action} | Score: {sig.score:.2f}")
    print(f"Option: {sig.strike}{sig.option_type} | Entry: {sig.entry:.2f} | SL: {sig.stop_loss:.2f} | TP: {sig.target:.2f} | Lots: {sig.lot_size}")
    print("Reasons:", ", ".join(sig.reasons))
    broker.place_option_order(sig)
    return sig

if __name__ == "__main__":
    # Demo data (replace with yfinance/broker historical API in live)
    np.random.seed(42)
    n = 300
    price = 24500 + np.cumsum(np.random.normal(0, 15, n))
    df = pd.DataFrame({
        "open": price + np.random.normal(0, 5, n),
        "high": price + np.abs(np.random.normal(20, 10, n)),
        "low": price - np.abs(np.random.normal(20, 10, n)),
        "close": price + np.random.normal(0, 5, n),
        "volume": np.random.randint(10000, 100000, n)
    }, index=pd.date_range("2026-01-01 09:15", periods=n, freq="15min", tz="Asia/Kolkata"))
    df["high"] = df[["open","high","close"]].max(axis=1) + 5
    df["low"] = df[["open","low","close"]].min(axis=1) - 5

    cfg = Config(symbol="NIFTY", paper_mode=True)
    run_bot(df, cfg)
