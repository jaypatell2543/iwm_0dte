"""
0DTE Options Risk Manager
━━━━━━━━━━━━━━━━━━━━━━━━━
Tracks:
  - Open legs (calls + puts)
  - Premium spent today
  - Daily P&L
  - Kill-switch triggers
  - Per-position profit/loss targets and trailing stops
  - Time-based forced exits
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, Optional

from config.settings import (
    MAX_OPEN_LEGS, MAX_DAILY_PREMIUM_SPENT, MAX_DAILY_LOSS_USD,
    MAX_DAILY_TRADES, MAX_CONSECUTIVE_LOSSES,
    PROFIT_TARGET_PCT, STOP_LOSS_PCT,
    TRAIL_AFTER_PCT, TRAIL_DISTANCE_PCT,
    TIME_STOP_MINUTES, FORCE_CLOSE_MINS
)

logger = logging.getLogger(__name__)


@dataclass
class OptionLeg:
    contract_id: int          # IB conId
    symbol_desc: str          # e.g. "IWM 195C 0DTE"
    direction: str            # "CALL" or "PUT"
    contracts: int
    entry_price: float        # Premium paid per contract
    entry_time: datetime
    stop_price: float         # = entry * (1 - STOP_LOSS_PCT)
    target_price: float       # = entry * (1 + PROFIT_TARGET_PCT)
    trail_activated: bool = False
    trail_stop: float = 0.0
    highest_price: float = 0.0
    closed: bool = False
    exit_price: float = 0.0
    exit_reason: str = ""


class RiskManager0DTE:
    def __init__(self):
        self.legs: Dict[int, OptionLeg] = {}        # conId → leg
        self.daily_premium_spent: float = 0.0
        self.daily_pnl: float           = 0.0
        self.daily_trades: int          = 0
        self.consecutive_losses: int    = 0
        self.halted: bool               = False
        self.halt_reason: str           = ""
        self._session_date              = datetime.now().date()

    # ─── Session Reset ────────────────────────────────────────────────────────

    def new_session(self):
        """Call at start of each trading day."""
        self.legs                 = {}
        self.daily_premium_spent  = 0.0
        self.daily_pnl            = 0.0
        self.daily_trades         = 0
        self.consecutive_losses   = 0
        self.halted               = False
        self.halt_reason          = ""
        self._session_date        = datetime.now().date()
        logger.info("🔄 New session started — risk counters reset.")

    # ─── Kill Switch Checks ───────────────────────────────────────────────────

    def _check_kill_switches(self):
        if self.daily_pnl <= -MAX_DAILY_LOSS_USD:
            self._halt(f"Daily loss limit hit: ${self.daily_pnl:.2f}")
        elif self.daily_trades >= MAX_DAILY_TRADES:
            self._halt(f"Max daily trades reached: {self.daily_trades}")
        elif self.consecutive_losses >= MAX_CONSECUTIVE_LOSSES:
            self._halt(f"Consecutive losses: {self.consecutive_losses}")

    def _halt(self, reason: str):
        self.halted      = True
        self.halt_reason = reason
        logger.critical(f"🛑 KILL SWITCH: {reason}")

    # ─── Entry Gate ───────────────────────────────────────────────────────────

    def can_enter(self, direction: str, contracts: int, premium_per_contract: float) -> tuple[bool, str]:
        if self.halted:
            return False, f"Trading halted: {self.halt_reason}"

        open_legs = [l for l in self.legs.values() if not l.closed]
        if len(open_legs) >= MAX_OPEN_LEGS:
            return False, f"Max open legs ({MAX_OPEN_LEGS}) reached"

        # Don't hold two of same direction simultaneously
        for leg in open_legs:
            if leg.direction == direction:
                return False, f"Already holding a {direction} position"

        cost = contracts * premium_per_contract * 100
        if self.daily_premium_spent + cost > MAX_DAILY_PREMIUM_SPENT:
            return False, f"Daily premium cap: spent=${self.daily_premium_spent:.0f} cap=${MAX_DAILY_PREMIUM_SPENT}"

        self._check_kill_switches()
        if self.halted:
            return False, self.halt_reason

        return True, "OK"

    # ─── Position Registration ────────────────────────────────────────────────

    def register_entry(self, contract_id: int, symbol_desc: str,
                       direction: str, contracts: int, fill_price: float):
        stop   = fill_price * (1 - STOP_LOSS_PCT)
        target = fill_price * (1 + PROFIT_TARGET_PCT)
        leg = OptionLeg(
            contract_id=contract_id,
            symbol_desc=symbol_desc,
            direction=direction,
            contracts=contracts,
            entry_price=fill_price,
            entry_time=datetime.now(),
            stop_price=stop,
            target_price=target,
            highest_price=fill_price,
        )
        self.legs[contract_id] = leg
        self.daily_premium_spent += contracts * fill_price * 100
        self.daily_trades += 1
        logger.info(
            f"📥 Entry: {symbol_desc} {contracts}x @ ${fill_price:.2f} | "
            f"stop=${stop:.2f} target=${target:.2f}"
        )

    # ─── Exit Evaluation ──────────────────────────────────────────────────────

    def evaluate_exit(self, contract_id: int, current_price: float) -> tuple[bool, str]:
        """
        Given the current option mid price, decide if we should exit.
        Returns (should_exit, reason).
        """
        if contract_id not in self.legs:
            return False, ""
        leg = self.legs[contract_id]
        if leg.closed:
            return False, ""

        now = datetime.now()
        held_mins = (now - leg.entry_time).total_seconds() / 60

        # 1. Profit target
        if current_price >= leg.target_price:
            return True, f"Profit target hit: ${current_price:.2f} ≥ ${leg.target_price:.2f}"

        # 2. Stop loss
        if current_price <= leg.stop_price:
            return True, f"Stop loss hit: ${current_price:.2f} ≤ ${leg.stop_price:.2f}"

        # 3. Time stop
        if held_mins >= TIME_STOP_MINUTES:
            return True, f"Time stop: held {held_mins:.0f} min"

        # 4. Trailing stop
        if current_price > leg.highest_price:
            leg.highest_price = current_price

        gain_pct = (leg.highest_price - leg.entry_price) / leg.entry_price
        if gain_pct >= TRAIL_AFTER_PCT:
            if not leg.trail_activated:
                leg.trail_activated = True
                leg.trail_stop = leg.highest_price * (1 - TRAIL_DISTANCE_PCT)
                logger.info(f"🔔 Trailing stop activated for {leg.symbol_desc} @ ${leg.trail_stop:.2f}")
            else:
                new_trail = leg.highest_price * (1 - TRAIL_DISTANCE_PCT)
                if new_trail > leg.trail_stop:
                    leg.trail_stop = new_trail

            if current_price <= leg.trail_stop:
                return True, f"Trailing stop: ${current_price:.2f} ≤ ${leg.trail_stop:.2f}"

        return False, ""

    # ─── Record Exit ─────────────────────────────────────────────────────────

    def record_exit(self, contract_id: int, exit_price: float, reason: str):
        if contract_id not in self.legs:
            return
        leg = self.legs[contract_id]
        leg.closed     = True
        leg.exit_price = exit_price
        leg.exit_reason = reason

        pnl = (exit_price - leg.entry_price) * leg.contracts * 100
        self.daily_pnl += pnl

        if pnl > 0:
            self.consecutive_losses = 0
            emoji = "🟢"
        else:
            self.consecutive_losses += 1
            emoji = "🔴"

        logger.info(
            f"{emoji} Exit: {leg.symbol_desc} @ ${exit_price:.2f} | "
            f"P&L=${pnl:+.2f} | reason={reason} | "
            f"Day P&L=${self.daily_pnl:+.2f} | consec_losses={self.consecutive_losses}"
        )
        self._check_kill_switches()

    # ─── Forced Close at EOD ──────────────────────────────────────────────────

    def get_legs_to_force_close(self) -> list[OptionLeg]:
        """Returns all open legs that must be closed before market close."""
        return [l for l in self.legs.values() if not l.closed]

    def get_summary(self) -> dict:
        open_legs = [l for l in self.legs.values() if not l.closed]
        return {
            "open_legs":          len(open_legs),
            "daily_pnl":          round(self.daily_pnl, 2),
            "daily_trades":       self.daily_trades,
            "premium_spent":      round(self.daily_premium_spent, 2),
            "consecutive_losses": self.consecutive_losses,
            "halted":             self.halted,
            "halt_reason":        self.halt_reason,
        }
