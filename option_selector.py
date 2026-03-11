"""
Option Chain Selector
━━━━━━━━━━━━━━━━━━━━━
Queries IB for IWM option chains and selects the best 0DTE
strike/expiry based on:
  - Days to expiry (prefer 0, allow 1)
  - Delta target (near ATM: 0.35–0.55)
  - Bid/ask spread quality
  - Open interest & volume (liquidity)
  - Contract price cap
"""

import logging
from datetime import date, timedelta
from typing import Optional

from ib_insync import IB, Option, Contract
from ib_insync.ticker import Ticker

from config.settings import (
    SYMBOL, OPT_EXCHANGE, CURRENCY,
    MAX_DTE, MIN_OPEN_INTEREST, MIN_VOLUME,
    DELTA_TARGET_MIN, DELTA_TARGET_MAX,
    MIN_BID_ASK_RATIO, MAX_CONTRACT_PRICE
)

logger = logging.getLogger(__name__)


def _dte(expiry_str: str) -> int:
    """Days to expiry from YYYYMMDD string."""
    exp = date(int(expiry_str[:4]), int(expiry_str[4:6]), int(expiry_str[6:8]))
    return (exp - date.today()).days


def select_option(
    ib: IB,
    direction: str,     # "CALL" or "PUT"
    underlying_price: float,
) -> Optional[Contract]:
    """
    Find the best 0DTE IWM option contract for the given direction.
    Returns a qualified IB Contract, or None if nothing suitable found.
    """
    right = "C" if direction == "CALL" else "P"

    # ── Fetch chains ────────────────────────────────────────────────────────
    chains = ib.reqSecDefOptParams(SYMBOL, "", "STK", ib.qualifyContracts(
        __import__('ib_insync').Stock(SYMBOL, 'SMART', CURRENCY)
    )[0].conId)

    if not chains:
        logger.error("No option chains returned from IB")
        return None

    # Filter to 0–1 DTE expiries
    valid_expiries = []
    for chain in chains:
        for exp in chain.expirations:
            dte = _dte(exp)
            if 0 <= dte <= MAX_DTE:
                valid_expiries.append((dte, exp, chain.strikes))

    if not valid_expiries:
        logger.warning("No 0/1 DTE expiries found")
        return None

    # Prefer smallest DTE
    valid_expiries.sort(key=lambda x: x[0])

    for dte, expiry, strikes in valid_expiries:
        # Focus strikes within ±3% of underlying
        candidates = [s for s in strikes
                      if abs(s - underlying_price) / underlying_price <= 0.03]
        if not candidates:
            continue

        best_contract = None
        best_score    = -1.0

        for strike in sorted(candidates, key=lambda s: abs(s - underlying_price)):
            contract = Option(SYMBOL, expiry, strike, right, OPT_EXCHANGE, currency=CURRENCY)
            try:
                [contract] = ib.qualifyContracts(contract)
            except Exception:
                continue

            # Request market data snapshot
            ticker: Ticker = ib.reqMktData(contract, "106", True, False)
            ib.sleep(1.5)
            ib.cancelMktData(contract)

            bid  = ticker.bid  or 0.0
            ask  = ticker.ask  or 0.0
            mid  = (bid + ask) / 2 if bid > 0 and ask > 0 else 0.0
            delta = abs(ticker.modelGreeks.delta) if ticker.modelGreeks else None
            oi    = ticker.openInterest or 0
            vol   = ticker.volume       or 0

            if mid <= 0 or mid > MAX_CONTRACT_PRICE:
                continue
            if ask <= 0:
                continue
            spread_ratio = (ask - bid) / ask
            if spread_ratio > (1 - MIN_BID_ASK_RATIO):
                logger.debug(f"  Skip {strike}{right}: wide spread {spread_ratio:.0%}")
                continue
            if oi < MIN_OPEN_INTEREST:
                logger.debug(f"  Skip {strike}{right}: low OI {oi}")
                continue
            if vol < MIN_VOLUME:
                logger.debug(f"  Skip {strike}{right}: low vol {vol}")
                continue
            if delta is not None and not (DELTA_TARGET_MIN <= delta <= DELTA_TARGET_MAX):
                logger.debug(f"  Skip {strike}{right}: delta={delta:.2f} out of range")
                continue

            # Score: prefer closer to ATM, tighter spread, higher OI
            delta_score  = 1.0 - abs((delta or 0.45) - 0.45) / 0.15
            spread_score = 1.0 - spread_ratio
            liq_score    = min(oi / 1000, 1.0)
            score        = 0.4 * delta_score + 0.4 * spread_score + 0.2 * liq_score

            logger.debug(
                f"  {strike}{right} exp={expiry} mid=${mid:.2f} delta={delta} "
                f"spread={spread_ratio:.0%} OI={oi} score={score:.3f}"
            )

            if score > best_score:
                best_score    = score
                best_contract = contract

        if best_contract:
            logger.info(
                f"✅ Selected {direction}: {best_contract.strike}{right} "
                f"exp={expiry} DTE={dte} score={best_score:.3f}"
            )
            return best_contract

    logger.warning(f"No suitable {direction} contract found")
    return None
