"""All-30-timeframe engine + Master Agent.

MEXC natively serves only Min1/Min5/Min15/Min30 klines. To deliver live
signals for every minute timeframe 1..30 we aggregate the REAL Min1 stream
into N-minute bars (N=1..30). All bars are therefore derived 1:1 from real
MEXC XAU/USDT data - no synthetic prices.

The Master Agent scores every timeframe signal, measures confluence, and
reduces all 30 into ONE actionable call: IDEAL ENTRY / IDEAL STOP LOSS /
IDEAL TARGET(S), all from real data.
"""
import numpy as np
from collections import deque

from core.market_state import market_state
from core.indicators import QuantitativeEngine as Q

MIN_MS = 60_000

TF_MINUTES = list(range(1, 31))  # 1..30 minute scalp timeframes
TF_LABEL = {n: (f"{n}M" if n > 1 else "1M") for n in TF_MINUTES}

SPARK_BLOCKS = "▁▂▃▄▅▆▇█"


class MultiTimeframe:
    """Incrementally aggregates the live 1-minute series into N-minute bars
    for every scalp timeframe 1..30, keeps indicator-ready candle lists."""

    def __init__(self, history_len=200):
        self.history_len = history_len
        self.aggs = {n: deque(maxlen=history_len) for n in TF_MINUTES}
        # Each per-TF candle: [bucketStartMs, open, high, low, close, volume]
        self._idx = 0

    def rebuild(self, min1_candles):
        for n in TF_MINUTES:
            self.aggs[n].clear()
        self._idx = 0
        for c in min1_candles:
            self._seed(c)

    def _seed(self, candle):
        ms, o, h, l, cl, v = candle[:6]
        for n in TF_MINUTES:
            bucket_ms = ms - (ms % (n * MIN_MS))
            agg = self.aggs[n]
            if agg and agg[-1][0] == bucket_ms:
                last = agg[-1]
                if h > last[2]:
                    last[2] = h
                if l < last[3]:
                    last[3] = l
                last[4] = cl
                last[5] += v
            else:
                agg.append([bucket_ms, o, h, l, cl, v])

    def sync(self):
        """Fold any newly closed 1m candles into the aggregate windows and
        always refresh the current forming candle so live price moves show
        immediately in every timeframe."""
        arr = market_state.klines_1m
        n = len(arr)
        if n == 0:
            return
        if n > self._idx:
            for i in range(self._idx, n - 1):
                self._seed(arr[i])
            self._idx = n - 1
        self._seed(arr[-1])

    def candles(self, n):
        return self.aggs[n]

    def compute(self, tf):
        """Full indicator + signal snapshot for one timeframe (real data)."""
        agg = self.aggs[tf]
        d = {
            "tf": tf,
            "label": TF_LABEL[tf],
            "direction": "NEUTRAL",
            "entry": 0.0, "sl": 0.0,
            "tp1": 0.0, "tp2": 0.0, "tp3": 0.0,
            "risk": 0.0, "rsi": 50.0, "atr": 0.0,
            "ema9": 0.0, "ema21": 0.0, "vwap": 0.0,
            "close": 0.0, "bars": 0,
        }
        n = len(agg)
        d["bars"] = n
        if n < 2:
            return d

        opens = [k[1] for k in agg]
        highs = np.array([k[2] for k in agg])
        lows = np.array([k[3] for k in agg])
        closes_arr = np.array([k[4] for k in agg])
        closes_list = list(closes_arr)

        last = closes_arr[-1]
        rsi = Q.calculate_rsi(closes_arr)
        atr = Q.calculate_atr(closes_arr, highs, lows)
        ema9 = Q.calculate_ema(closes_list, 9)
        ema21 = Q.calculate_ema(closes_list, 21)
        vwap = Q.calculate_vwap(agg)

        d.update(dict(close=last, rsi=rsi, atr=atr,
                      ema9=ema9, ema21=ema21, vwap=vwap))

        direction = (
            "LONG" if last > ema9 and rsi < 62 else
            "SHORT" if last < ema9 and rsi > 38 else "NEUTRAL"
        )
        d["direction"] = direction
        if direction == "NEUTRAL":
            return d

        entry = last
        stop_dist = max(atr, last * 0.0015)  # scalp stop = ATR or 0.15% floor
        d["risk"] = stop_dist
        d["entry"] = entry
        if direction == "LONG":
            d["sl"] = entry - stop_dist
            d["tp1"] = entry + stop_dist * 1.5
            d["tp2"] = entry + stop_dist * 2.5
            d["tp3"] = entry + stop_dist * 4.0
        else:
            d["sl"] = entry + stop_dist
            d["tp1"] = entry - stop_dist * 1.5
            d["tp2"] = entry - stop_dist * 2.5
            d["tp3"] = entry - stop_dist * 4.0
        return d

    def snapshots(self):
        return [self.tf_snapshot(t) for t in TF_MINUTES]

    def tf_snapshot(self, tf):
        return self.compute(tf)

    def sparkline(self, tf, width=16):
        """Mini ASCII chart (block sparkline) of the last N bars for a TF."""
        agg = self.aggs[tf]
        if len(agg) < 2:
            return " " * width
        closes = np.array([k[4] for k in agg])[-width:]
        lo, hi = closes.min(), closes.max()
        rng = (hi - lo) or 1.0
        idx = np.clip(((closes - lo) / rng * (len(SPARK_BLOCKS) - 1)).astype(int), 0, len(SPARK_BLOCKS) - 1)
        return "".join(SPARK_BLOCKS[i] for i in idx)


class MasterAgent:
    """Reduces all 30 per-timeframe scalp signals into ONE best trade call."""

    def __init__(self):
        self.all_results = []
        self.chosen = None
        self.score = 0.0
        self.confidence = "LOW"
        self.updated = 0.0

    def analyze(self, results):
        actionable = [r for r in results if r["direction"] in ("LONG", "SHORT")]
        self.all_results = list(results)
        self.updated = 0.0
        if not actionable:
            self.chosen = None
            self.score = 0.0
            self.confidence = "NO SIGNAL"
            return self.chosen

        # Vote + confidence from real confluence (all signals real-data derived)
        longs = sum(1 for r in actionable if r["direction"] == "LONG")
        shorts = sum(1 for r in actionable if r["direction"] == "SHORT")
        side = "LONG" if longs >= shorts else "SHORT"
        agreement = max(longs, shorts) / len(actionable)

        # Risk-weighted average of real ATR stops from the aligning TFs
        aligning = [r for r in actionable if r["direction"] == side]
        price = market_state.last_price or aligning[-1]["close"]
        risk = sum(r["risk"] for r in aligning) / len(aligning) if aligning else max(price * 0.002, 1.0)

        entry = price
        if side == "LONG":
            ideal_sl = entry - risk
            tp1 = entry + risk * 1.5
            tp2 = entry + risk * 2.5
            tp3 = entry + risk * 4.0
        else:
            ideal_sl = entry + risk
            tp1 = entry - risk * 1.5
            tp2 = entry - risk * 2.5
            tp3 = entry - risk * 4.0

        # 0..100 confidence: 60% signal agreement + 40% trend strength
        strength = (abs(market_state.recent_cvd_5s) / 100.0)
        strength = min(1.0, strength)
        score = round(agreement * 60.0 + strength * 100.0 * 0.3 + 10.0, 1)
        score = min(score, 100.0)

        if score >= 75:
            conf = "HIGH"
        elif score >= 50:
            conf = "MEDIUM"
        else:
            conf = "LOW"

        self.chosen = {
            "side": side,
            "entry": entry,
            "sl": ideal_sl,
            "tp1": tp1, "tp2": tp2, "tp3": tp3,
            "risk": risk,
            "agreement": agreement,
            "longs": longs, "shorts": shorts,
            "actionable": len(actionable),
            "confidence": conf,
            "score": score,
        }
        return self.chosen


# Module-level singletons shared by main.py, web/server.py and the UI.
mtf = MultiTimeframe()
master_agent = MasterAgent()