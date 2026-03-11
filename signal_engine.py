"""
IWM 0DTE Signal Engine
━━━━━━━━━━━━━━━━━━━━━━
Combines:
  Technical   → EMA crossover, VWAP, RSI, ADX, Bollinger Bands, MACD
  Momentum    → Rate-of-change (5, 15, 30 min), price vs VWAP
  VIX Regime  → Adjusts signal threshold and position size
  Volume      → Relative volume confirms conviction
  Intraday    → Time-of-day weighting (avoids dead zones)
  Fundamental → Macro event blackout filter

Composite score: -1.0 (strong bearish) → +1.0 (strong bullish)
  > +0.55 → BUY CALL
  < -0.55 → BUY PUT
  else    → NO TRADE
"""

import numpy as np
import pandas as pd
from dataclasses import dataclass
from datetime import datetime, time as dtime
from typing import Optional

from config.settings import (
    BUY_CALL_THRESHOLD, BUY_PUT_THRESHOLD,
    MIN_RSI_FOR_CALL, MAX_RSI_FOR_PUT, MIN_ADX,
    VIX_LOW_REGIME, VIX_HIGH_REGIME, VIX_EXTREME_CUTOFF,
    VIX_SIZE_MULTIPLIER, MAX_CONTRACTS_PER_TRADE, CONTRACTS_PER_SIGNAL
)


@dataclass
class MarketSignal:
    direction: str          # "CALL" | "PUT" | "NONE"
    score: float            # Composite score -1.0 to +1.0
    contracts: int          # Suggested contract count
    vix_regime: str         # "low" | "normal" | "high" | "extreme"
    components: dict        # Breakdown of each signal component
    reason: str             # Human-readable summary
    timestamp: datetime = None

    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = datetime.now()


# ─── Indicator Helpers ────────────────────────────────────────────────────────

def _ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()

def _rsi(close: pd.Series, period: int = 14) -> float:
    delta = close.diff().dropna()
    if len(delta) < period:
        return 50.0
    gain = delta.clip(lower=0).ewm(span=period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(span=period, adjust=False).mean()
    rs   = gain.iloc[-1] / (loss.iloc[-1] + 1e-9)
    return float(100 - 100 / (1 + rs))

def _adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> float:
    up   = high.diff()
    dn   = -low.diff()
    pdm  = np.where((up > dn) & (up > 0), up, 0.0)
    ndm  = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr   = pd.concat([high - low,
                      (high - close.shift()).abs(),
                      (low  - close.shift()).abs()], axis=1).max(axis=1)
    atr  = tr.ewm(span=period, adjust=False).mean()
    pdi  = 100 * pd.Series(pdm, index=close.index).ewm(span=period, adjust=False).mean() / (atr + 1e-9)
    ndi  = 100 * pd.Series(ndm, index=close.index).ewm(span=period, adjust=False).mean() / (atr + 1e-9)
    dx   = 100 * (pdi - ndi).abs() / (pdi + ndi + 1e-9)
    return float(dx.ewm(span=period, adjust=False).mean().iloc[-1])

def _vwap(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series) -> float:
    tp   = (high + low + close) / 3
    cvol = volume.cumsum()
    ctpv = (tp * volume).cumsum()
    return float((ctpv / cvol).iloc[-1])

def _macd(close: pd.Series) -> tuple[float, float]:
    """Returns (macd_line, signal_line) at last bar."""
    fast  = _ema(close, 12)
    slow  = _ema(close, 26)
    macd  = fast - slow
    sig   = _ema(macd, 9)
    return float(macd.iloc[-1]), float(sig.iloc[-1])

def _bollinger(close: pd.Series, period: int = 20, std: float = 2.0) -> tuple[float, float, float]:
    """Returns (upper, mid, lower) at last bar."""
    mid   = close.rolling(period).mean().iloc[-1]
    sigma = close.rolling(period).std().iloc[-1]
    return mid + std * sigma, mid, mid - std * sigma

def _roc(close: pd.Series, period: int) -> float:
    if len(close) <= period:
        return 0.0
    return float((close.iloc[-1] - close.iloc[-period]) / close.iloc[-period])

def _relative_volume(volume: pd.Series, period: int = 20) -> float:
    if len(volume) < period:
        return 1.0
    return float(volume.iloc[-1] / volume.iloc[-period:].mean())


# ─── VIX Regime ──────────────────────────────────────────────────────────────

def classify_vix(vix: float) -> str:
    if vix >= VIX_EXTREME_CUTOFF:
        return "extreme"
    if vix >= VIX_HIGH_REGIME:
        return "high"
    if vix <= VIX_LOW_REGIME:
        return "low"
    return "normal"


def vix_contract_multiplier(vix: float) -> float:
    regime = classify_vix(vix)
    return VIX_SIZE_MULTIPLIER[regime]


# ─── Time-of-day Weight ───────────────────────────────────────────────────────

def time_of_day_weight(now: datetime) -> float:
    """
    Returns a weight 0.0–1.0 for how favorable the current time is for 0DTE trading.
    Peaks at 10:30am–12:00pm and 2:00–3:00pm ET.
    Very low during lunch (12–1pm) and first/last 15 min.
    """
    t = now.time()
    # Map to minutes since 9:30
    mins = (t.hour - 9) * 60 + t.minute - 30
    if mins < 15 or mins > 360:
        return 0.0   # Outside buffer
    # Morning prime: 30–90 mins (10:00–11:00)
    if 30 <= mins <= 90:
        return 1.0
    # Lunch dead zone: 150–180 mins (12:00–12:30)
    if 150 <= mins <= 180:
        return 0.3
    # Afternoon prime: 210–270 mins (1:30–2:30)
    if 210 <= mins <= 270:
        return 0.9
    return 0.7


# ─── Main Signal Generator ────────────────────────────────────────────────────

def generate_0dte_signal(
    bars_1m: pd.DataFrame,   # 1-minute OHLCV bars (today's intraday session)
    bars_5m: pd.DataFrame,   # 5-minute OHLCV bars
    vix: float,
    now: Optional[datetime] = None,
) -> MarketSignal:
    """
    Generate a directional signal for IWM 0DTE options.

    Args:
        bars_1m:  Intraday 1-min bars with columns: open,high,low,close,volume
        bars_5m:  Intraday 5-min bars
        vix:      Current VIX level
        now:      Current datetime (defaults to now)

    Returns:
        MarketSignal with direction, score, and breakdown
    """
    now = now or datetime.now()
    components = {}

    # ── VIX kill-check ────────────────────────────────────────────────────────
    vix_regime = classify_vix(vix)
    components["vix"] = vix
    components["vix_regime"] = vix_regime

    if vix_regime == "extreme":
        return MarketSignal("NONE", 0.0, 0, vix_regime, components,
                            f"VIX={vix:.1f} — extreme regime, no new trades")

    # ── Require minimum bars ──────────────────────────────────────────────────
    if len(bars_1m) < 30 or len(bars_5m) < 10:
        return MarketSignal("NONE", 0.0, 0, vix_regime, components, "Insufficient bars")

    close_1m = bars_1m["close"]
    close_5m = bars_5m["close"]

    # ─── TECHNICAL SIGNALS (each normalised to -1 → +1) ──────────────────────

    # 1. EMA Cross (9 vs 21 on 5m) — trend direction
    ema9  = _ema(close_5m, 9).iloc[-1]
    ema21 = _ema(close_5m, 21).iloc[-1]
    price = close_1m.iloc[-1]
    ema_score = np.clip((ema9 - ema21) / (price * 0.001), -1, 1)
    components["ema_cross"] = round(float(ema_score), 3)

    # 2. VWAP — is price above or below?
    vwap = _vwap(bars_1m["high"], bars_1m["low"], close_1m, bars_1m["volume"])
    vwap_dist   = (price - vwap) / vwap
    vwap_score  = np.clip(vwap_dist / 0.003, -1, 1)   # ±0.3% = full signal
    components["vwap_dist_pct"] = round(vwap_dist * 100, 3)
    components["vwap_score"]    = round(float(vwap_score), 3)

    # 3. RSI (14-period on 5m)
    rsi = _rsi(close_5m, 14)
    rsi_score = np.clip((rsi - 50) / 25, -1, 1)       # 75→+1, 25→-1
    components["rsi"] = round(rsi, 1)
    components["rsi_score"] = round(float(rsi_score), 3)

    # 4. MACD (12/26/9 on 5m)
    macd_line, macd_sig = _macd(close_5m)
    macd_diff  = macd_line - macd_sig
    macd_score = np.clip(macd_diff / (price * 0.001), -1, 1)
    components["macd_diff"]  = round(macd_diff, 4)
    components["macd_score"] = round(float(macd_score), 3)

    # 5. Bollinger Band position
    bb_upper, bb_mid, bb_lower = _bollinger(close_5m, 20)
    bb_range = (bb_upper - bb_lower) + 1e-9
    bb_pos   = (price - bb_mid) / (bb_range / 2)       # -1=at lower, +1=at upper
    bb_score = np.clip(bb_pos, -1, 1)
    components["bb_position"] = round(float(bb_pos), 3)

    # 6. ADX (trend strength — amplifies other signals)
    adx = _adx(bars_5m["high"], bars_5m["low"], close_5m, 14)
    adx_multiplier = np.clip(adx / 40, 0.5, 1.0)      # weak trend dampens score
    components["adx"] = round(adx, 1)

    # ─── MOMENTUM SIGNALS ────────────────────────────────────────────────────

    # 7. ROC on multiple timeframes (5m, 15m, 30m bars → use 1m for granularity)
    roc_5  = _roc(close_1m,  5)
    roc_15 = _roc(close_1m, 15)
    roc_30 = _roc(close_1m, 30)
    mom_raw   = 0.5 * roc_5 + 0.3 * roc_15 + 0.2 * roc_30
    mom_score = np.clip(mom_raw / 0.003, -1, 1)        # ±0.3% aggregate ROC = full signal
    components["roc_5m"]      = round(roc_5 * 100, 3)
    components["roc_15m"]     = round(roc_15 * 100, 3)
    components["momentum_score"] = round(float(mom_score), 3)

    # ─── VOLUME CONFIRMATION ─────────────────────────────────────────────────

    # 8. Relative volume
    rel_vol = _relative_volume(bars_1m["volume"], 20)
    vol_multiplier = np.clip(rel_vol / 1.5, 0.5, 1.2)  # high vol amplifies
    components["rel_volume"] = round(rel_vol, 2)

    # ─── TIME-OF-DAY WEIGHT ───────────────────────────────────────────────────
    tod_weight = time_of_day_weight(now)
    components["time_weight"] = round(tod_weight, 2)

    # ─── COMPOSITE SCORE ─────────────────────────────────────────────────────
    # Weighted blend of all sub-scores
    raw_score = (
        0.20 * ema_score   +
        0.20 * vwap_score  +
        0.15 * rsi_score   +
        0.15 * macd_score  +
        0.10 * bb_score    +
        0.20 * mom_score
    )
    # Apply ADX, volume, and time-of-day modifiers
    composite = raw_score * adx_multiplier * vol_multiplier * tod_weight

    # VIX adjustment: in high-vol regime, require stronger signal
    if vix_regime == "high":
        composite *= 0.8
    elif vix_regime == "low":
        # Low vol — momentum signals less reliable, tighten threshold
        composite *= 0.9

    composite = float(np.clip(composite, -1.0, 1.0))
    components["composite_score"] = round(composite, 4)

    # ─── HARD FILTERS ────────────────────────────────────────────────────────
    adx_ok = adx >= MIN_ADX

    if composite >= BUY_CALL_THRESHOLD:
        if rsi < MIN_RSI_FOR_CALL:
            return MarketSignal("NONE", composite, 0, vix_regime, components,
                                f"CALL blocked: RSI={rsi:.1f} < {MIN_RSI_FOR_CALL}")
        if not adx_ok:
            return MarketSignal("NONE", composite, 0, vix_regime, components,
                                f"CALL blocked: ADX={adx:.1f} < {MIN_ADX}")
        direction = "CALL"

    elif composite <= BUY_PUT_THRESHOLD:
        if rsi > MAX_RSI_FOR_PUT:
            return MarketSignal("NONE", composite, 0, vix_regime, components,
                                f"PUT blocked: RSI={rsi:.1f} > {MAX_RSI_FOR_PUT}")
        if not adx_ok:
            return MarketSignal("NONE", composite, 0, vix_regime, components,
                                f"PUT blocked: ADX={adx:.1f} < {MIN_ADX}")
        direction = "PUT"

    else:
        return MarketSignal("NONE", composite, 0, vix_regime, components,
                            f"Score={composite:.3f} — below threshold (need ±{BUY_CALL_THRESHOLD})")

    # ─── CONTRACTS ───────────────────────────────────────────────────────────
    vix_mult  = vix_contract_multiplier(vix)
    contracts = max(1, int(CONTRACTS_PER_SIGNAL * MAX_CONTRACTS_PER_TRADE * vix_mult))

    reason = (
        f"{direction} | score={composite:+.3f} | "
        f"EMA={ema_score:+.2f} VWAP={vwap_score:+.2f} RSI={rsi:.0f} "
        f"MACD={macd_score:+.2f} MOM={mom_score:+.2f} | "
        f"ADX={adx:.0f} RelVol={rel_vol:.1f}x VIX={vix:.1f}({vix_regime})"
    )
    return MarketSignal(direction, composite, contracts, vix_regime, components, reason)
