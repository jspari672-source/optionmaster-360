loc[i] > lower_band.iloc[i - 1] or c.iloc[i - 1] < lower_band.iloc[i - 1]) else lower_band.iloc[i - 1]
        if st_dir.iloc[i - 1] == 1: st_dir.iloc[i] = -1 if c.iloc[i] < lower_band.iloc[i] else 1
        else: st_dir.iloc[i] = 1 if c.iloc[i] > upper_band.iloc[i] else -1
    df["supertrend_dir"] = st_dir
    return df

def detect_5m_sniper(df5):
    c, p = df5.iloc[-1], df5.iloc[-2]
    bull_sweep = (((c.low < c.support_10 and c.close > c.support_10) or (p.low < p.support_10 and p.close > p.support_10)) and c.close > c.open)
    bear_sweep = (((c.high > c.resistance_10 and c.close < c.resistance_10) or (p.high > p.resistance_10 and p.close < p.resistance_10)) and c.close < c.open)
    p_body, c_body = abs(p.close - p.open), abs(c.close - c.open)
    bull_engulf = (p_body > 0 and p.close < p.open and c.close > c.open and c.open <= p.close and c.close >= p.open and c_body >= (1.1 * p_body))
    bear_engulf = (p_body > 0 and p.close > p.open and c.close < c.open and c.open >= p.close and c.close <= p.open and c_body >= (1.1 * p_body))
    bull_fvg, bear_fvg = False, False
    for idx in range(len(df5) - 7, len(df5) - 2):
        if idx < 2: continue
        c1, c3 = df5.iloc[idx - 2], df5.iloc[idx]
        if c3.low > c1.high and c.low <= c3.low and c.close > c1.high and c.close > c.open: bull_fvg = True
        if c3.high < c1.low and c.high >= c3.high and c.close < c1.low and c.close < c.open: bear_fvg = True
    swing_high, swing_low = df5["high"].iloc[-22:-2].max(), df5["low"].iloc[-22:-2].min()
    bull_bos = c.close > swing_high and p.close <= swing_high and c.close > c.open
    bear_bos = c.close < swing_low and p.close >= swing_low and c.close < c.open
    ema_bull = ((p.ema9 <= p.ema15 and c.ema9 > c.ema15) or (c.ema9 > c.ema15 and c.low <= c.ema20 and c.close > c.ema9)) and c.close > c.open
    ema_bear = ((p.ema9 >= p.ema15 and c.ema9 < c.ema15) or (c.ema9 < c.ema15 and c.high >= c.ema20 and c.close < c.ema9)) and c.close < c.open
    return {"bull_sweep": bool(bull_sweep), "bear_sweep": bool(bear_sweep), "bull_engulf": bool(bull_engulf), "bear_engulf": bool(bear_engulf), "bull_fvg": bool(bull_fvg), "bear_fvg": bool(bear_fvg), "bull_bos": bool(bull_bos), "bear_bos": bool(bear_bos), "ema_bull": bool(ema_bull), "ema_bear": bool(ema_bear)}

def get_htf_structure(df, lookback=30):
    if df is None or len(df) < 55: return "NEUTRAL", None, None, None
    c = df.iloc[-1]
    if pd.isna(c.ema21) or pd.isna(c.ema50) or pd.isna(c.atr): return "NEUTRAL", None, None, None
    major_supply, major_demand, atr_val = float(df["high"].iloc[-lookback:-1].max()), float(df["low"].iloc[-lookback:-1].min()), float(c.atr)
    if c.close > c.ema50 and c.ema21 > c.ema50: return "BULL", major_supply, major_demand, atr_val
    if c.close < c.ema50 and c.ema21 < c.ema50: return "BEAR", major_supply, major_demand, atr_val
    return "NEUTRAL", major_supply, major_demand, atr_val

def market_filters(symbol, direction):
    funding, book = fetch_funding(symbol), fetch_orderbook(symbol)
    if direction == "LONG" and funding > 0.001: return False, funding, book
    if direction == "SHORT" and funding < -0.001: return False, funding, book
    if book is not None:
        if direction == "LONG" and book["imbalance"] < -0.25: return False, funding, book
        if direction == "SHORT" and book["imbalance"] > 0.25: return False, funding, book
    return True, funding, book

def format_price(price):
    if price >= 1000: return f"{price:,.2f}"
    if price >= 1: return f"{price:.4f}"
    if price >= 0.01: return f"{price:.6f}"
    return f"{price:.8f}"

def analyze(symbol):
    df15, src = fetch_ohlcv(symbol, TIMEFRAME_SWING, limit=90)
    if df15 is None: return None
    df30, _ = fetch_ohlcv(symbol, TIMEFRAME_MID, limit=80, preferred_ex=src)
    df1h, _ = fetch_ohlcv(symbol, TIMEFRAME_HTF, limit=80, preferred_ex=src)
    if df30 is None or df1h is None: return None

    df15, df30, df1h = add_indicators(df15), add_indicators(df30), add_indicators(df1h)
    bias15, sup15, dem15, atr15 = get_htf_structure(df15, lookback=45)
    bias30, sup30, dem30, _ = get_htf_structure(df30, lookback=36)
    bias1h, sup1h, dem1h, _ = get_htf_structure(df1h, lookback=30)

    if not ((bias15 == "BULL" and bias30 == "BULL" and bias1h == "BULL") or (bias15 == "BEAR" and bias30 == "BEAR" and bias1h == "BEAR")): return None

    df5, _ = fetch_ohlcv(symbol, TIMEFRAME_SNIPER, limit=90, preferred_ex=src)
    if df5 is None: return None
    df5 = add_indicators(df5)
    c5 = df5.iloc[-1]

    required = ["ema9", "ema15", "ema20", "ema50", "macd", "macd_signal", "rsi", "atr", "adx", "vol_ratio", "supertrend_dir"]
    if any(pd.isna(c5[x]) for x in required) or c5.atr <= 0 or atr15 is None or atr15 <= 0: return None

    candle_range, candle_body = c5.high - c5.low, abs(c5.close - c5.open)
    if candle_range <= 0 or (candle_body / candle_range) < 0.35: return None
    if candle_body > 2.2 * c5.atr: return None
    if abs(c5.close - c5.ema20) > 1.8 * c5.atr: return None

    smc5 = detect_5m_sniper(df5)
    long_trigger = any([smc5["bull_sweep"], smc5["bull_engulf"], smc5["bull_fvg"], smc5["bull_bos"], smc5["ema_bull"]])
    short_trigger = any([smc5["bear_sweep"], smc5["bear_engulf"], smc5["bear_fvg"], smc5["bear_bos"], smc5["ema_bear"]])

    long_sniper = (bias15 == "BULL" and long_trigger and c5.close > c5.open and c5.close > c5.ema50 and c5.supertrend_dir == 1 and c5.macd > c5.macd_signal and (45 <= c5.rsi <= 68) and c5.adx >= 16 and c5.vol_ratio >= 1.15)
    short_sniper = (bias15 == "BEAR" and short_trigger and c5.close < c5.open and c5.close < c5.ema50 and c5.supertrend_dir == -1 and c5.macd < c5.macd_signal and (32 <= c5.rsi <= 55) and c5.adx >= 16 and c5.vol_ratio >= 1.15)

    if not long_sniper and not short_sniper: return None

    direction = "LONG" if long_sniper else "SHORT"
    allowed, funding, book = market_filters(symbol, direction)
    if not allowed: return None

    entry = float(c5.close)
    atr_5m = float(c5.atr)

    if direction == "LONG":
        walls = [w for w in [sup15, sup30, sup1h] if w is not None and w > entry]
        reversal_wall = min(walls) if walls else (entry + 4.5 * atr15)
        room_to_wall = reversal_wall - entry
        if room_to_wall < (1.40 * atr15): return None
        sl = max(entry - (2.2 * atr_5m), entry - (1.25 * atr15))
        t1 = entry + (1.20 * atr15)
        t2 = min(entry + (2.30 * atr15), reversal_wall - (0.25 * atr15))
        t3 = min(entry + (3.50 * atr15), reversal_wall - (0.08 * atr15))
        if t2 <= t1: t2 = entry + (1.85 * atr15)
        if t3 <= t2: t3 = t2 + (0.85 * atr15)
        t1_pct, t3_pct, sl_pct = ((t1 - entry) / entry) * 100, ((t3 - entry) / entry) * 100, ((entry - sl) / entry) * 100
    else:
        floors = [f for f in [dem15, dem30, dem1h] if f is not None and f < entry]
        reversal_wall = max(floors) if floors else (entry - 4.5 * atr15)
        room_to_wall = entry - reversal_wall
        if room_to_wall < (1.40 * atr15): return None
        sl = min(entry + (2.2 * atr_5m), entry + (1.25 * atr15))
        t1 = entry - (1.20 * atr15)
        t2 = max(entry - (2.30 * atr15), reversal_wall + (0.25 * atr15))
        t3 = max(entry - (3.50 * atr15), reversal_wall + (0.08 * atr15))
        if t2 >= t1: t2 = entry - (1.85 * atr15)
        if t3 >= t2: t3 = t2 - (0.85 * atr15)
        t1_pct, t3_pct, sl_pct = ((entry - t1) / entry) * 100, ((entry - t3) / entry) * 100, ((sl - entry) / entry) * 100

    if t1_pct < 0.75: return None

    smc_labels = []
    if smc5["bull_sweep"] or smc5["bear_sweep"]: smc_labels.append("5m SMC Sweep")
    if smc5["bull_engulf"] or smc5["bear_engulf"]: smc_labels.append("5m Engulfing")
    if smc5["bull_fvg"] or smc5["bear_fvg"]: smc_labels.append("5m FVG Bounce")
    if smc5["bull_bos"] or smc5["bear_bos"]: smc_labels.append("5m BOS")
    if smc5["ema_bull"] or smc5["ema_bear"]: smc_labels.append("5m EMA Bounce")

    score = 8.5
    if len(smc_labels) >= 2: score += 0.6
    if any([smc5["bull_sweep"], smc5["bear_sweep"], smc5["bull_engulf"], smc5["bear_engulf"]]): score += 0.4
    if c5.vol_ratio >= 1.40: score += 0.3
    if room_to_wall >= (2.8 * atr15): score += 0.2
    score = round(min(score, 10.0), 1)
    if score < MIN_SCORE: return None

    return {"symbol": symbol, "direction": direction, "entry": entry, "sl": sl, "t1": t1, "t2": t2, "t3": t3, "reversal_wall": reversal_wall, "t1_pct": round(t1_pct, 2), "t3_pct": round(t3_pct, 2), "sl_pct": round(sl_pct, 2), "score": score, "smc_str": " + ".join(smc_labels[:3]), "funding": float(funding), "imbalance": float(book["imbalance"]) if book else 0.0, "source": src, "timestamp": float(time.time()), "hit1": False, "hit2": False, "hit3": False}

def _safe_analyze(symbol):
    try: return analyze(symbol)
    except Exception: return None

def track_trades(state):
    for trade in list(state["open_trades"]):
        price = fetch_live_price(trade["symbol"])
        if price is None: continue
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
        
        if not trade["hit1"] and (price >= trade["t1"] if is_long else price <= trade["t1"]):
            trade["hit1"] = True
            trade["sl"] = trade["entry"]
            telegram(f"⚡ {tag}: <b>TARGET 1 HIT (+{trade['t1_pct']}%) @ ${format_price(price)}</b>!\n💰 50% profit book karein aur SL ko Entry (<b>${format_price(trade['entry'])}</b>) par le aayein!")
        
        if trade["hit1"] and not trade["hit2"] and (price >= trade["t2"] if is_long else price <= trade["t2"]):
            trade["hit2"] = True
            trade["sl"] = trade["t1"]
            telegram(f"✅ {tag}: <b>TARGET 2 HIT @ ${format_price(price)}</b>!\n💰 25% aur book karein aur SL ko T1 (<b>${format_price(trade['t1'])}</b>) par trail karein!")
        
        if trade["hit2"] and (price >= trade["t3"] if is_long else price <= trade["t3"]):
            state["wins"] += 1
            state["open_trades"].remove(trade)
            telegram(f"🏆 {tag}: <b>ALL TARGETS (T1, T2, T3 +{trade['t3_pct']}%) HIT @ ${format_price(price)}</b>!\n🎉 Reversal zone se pehle poora profit book karke exit karein!")

def publish_signal(state, signal):
    symbol = signal["symbol"]
    if any(t["symbol"] == symbol for t in state["open_trades"]): return
    if len(state["open_trades"]) >= MAX_OPEN_TRADES: return
    last = state["cooldowns"].get(symbol, 0)
    if time.time() - last < COOLDOWN_MINUTES * 60: return
    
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

def run_scan(state):
    track_trades(state)
    if state["daily_losses"] >= MAX_DAILY_LOSSES: return
    open_symbols = {t["symbol"] for t in state["open_trades"]}
    if len(open_symbols) >= MAX_OPEN_TRADES: return
    todo = [sym for sym in PAIRS if sym not in open_symbols and (time.time() - state["cooldowns"].get(sym, 0)) >= COOLDOWN_MINUTES * 60]
    
    with ThreadPoolExecutor(max_workers=6) as pool:
        candidates = [sig for sig in pool.map(_safe_analyze, todo) if sig]
        
    logging.info("Scanned %d A-Z pairs | Found %d signals", len(todo), len(candidates))
    candidates.sort(key=lambda x: x["score"], reverse=True)
    
    for signal in candidates[:3]:
        if len(state["open_trades"]) >= MAX_OPEN_TRADES: break
        publish_signal(state, signal)

def main():
    state = load_state()
    if "--once" in sys.argv:
        run_scan(state)
        save_state(state)
        return
    if "--loop" in sys.argv:
        telegram("🚀 <b>COINPULSE 360 FAST SNIPER STARTED</b>\nScanning 250+ Coins (15m+30m+1H -> 5m).")
        start_time = time.time()
        while time.time() - start_time < 840:
            try:
                if now().strftime("%Y-%m-%d") != state["date"]:
                    state["date"] = now().strftime("%Y-%m-%d")
                    state["daily_losses"] = 0
                run_scan(state)
                save_state(state)
                time.sleep(SCAN_INTERVAL)
            except KeyboardInterrupt: break
            except Exception as e: 
                logging.error(f"Error: {e}")
                time.sleep(30)
        return

if __name__ == "__main__":
    main()
