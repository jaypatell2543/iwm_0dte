"""
IWM 0DTE Options Scalping Bot — Main Orchestrator
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Usage:
  python main.py --paper              # Paper trading (safe, default)
  python main.py --paper --dry-run    # Signal generation only, no orders
  python main.py --live               # ⚠️  Live trading — requires confirmation

Loop logic (every 30 seconds):
  1. Fetch IWM 1m + 5m bars, VIX
  2. Generate composite signal (technicals + momentum + VIX)
  3. If signal strong enough AND risk checks pass → enter CALL or PUT
  4. Monitor all open legs every tick → exit on profit/stop/time
  5. Force-close all positions 10 min before market close
"""

import argparse
import logging
import signal as os_signal
import sys
import time
from datetime import datetime, time as dtime

from ib_insync import IB

from config.settings import (
    IB_HOST, IB_PORT, IB_CLIENT_ID,
    SCAN_INTERVAL_SECONDS,
    MARKET_OPEN_BUFFER_MINS, MARKET_CLOSE_CUTOFF_MINS, FORCE_CLOSE_MINS,
    VIX_EXTREME_CUTOFF, CONTRACTS_PER_SIGNAL,
)
from data.feed           import IntradayFeed
from data.option_selector import select_option
from execution.engine    import OptionsExecutor
from risk.manager        import RiskManager0DTE
from strategies.signal_engine import generate_0dte_signal
from utils.logger        import setup_logger, TradeJournal

logger = logging.getLogger(__name__)

# Market hours (ET)
MARKET_OPEN  = dtime(9, 30)
MARKET_CLOSE = dtime(16, 0)


def _mins_to_close(now: datetime) -> float:
    close = now.replace(hour=16, minute=0, second=0, microsecond=0)
    return (close - now).total_seconds() / 60


def _mins_since_open(now: datetime) -> float:
    open_t = now.replace(hour=9, minute=30, second=0, microsecond=0)
    return (now - open_t).total_seconds() / 60


def _is_market_hours(now: datetime) -> bool:
    t = now.time()
    return MARKET_OPEN <= t < MARKET_CLOSE


class IWM0DTEBot:
    def __init__(self, dry_run: bool = False, live: bool = False):
        self.dry_run = dry_run
        self.ib      = IB()
        port         = 7496 if live else IB_PORT
        self.ib.connect(IB_HOST, port, clientId=IB_CLIENT_ID)

        self.feed      = IntradayFeed(self.ib)
        self.executor  = OptionsExecutor(self.ib)
        self.risk      = RiskManager0DTE()
        self.journal   = TradeJournal()

        # Map conId → contract object for monitoring
        self._open_contracts: dict[int, object] = {}
        self._signal_cache:   dict[int, dict]   = {}   # conId → signal components

        mode = "LIVE 🔴" if live else "PAPER 🟢"
        logger.info(
            f"{'🟡 DRY-RUN ' if dry_run else ''}IWM 0DTE Bot ready | {mode} | port={port}"
        )

    # ─── Main Loop ─────────────────────────────────────────────────────────────

    def run(self):
        logger.info("🚀 Bot started — waiting for market hours...")
        self.risk.new_session()

        while True:
            try:
                now = datetime.now()

                if not _is_market_hours(now):
                    logger.debug("Outside market hours — sleeping 60s")
                    time.sleep(60)
                    continue

                mins_open  = _mins_since_open(now)
                mins_close = _mins_to_close(now)

                # ── Force-close window ────────────────────────────────────────
                if mins_close <= FORCE_CLOSE_MINS:
                    self._force_close_all(reason=f"EOD: {mins_close:.0f} min to close")
                    logger.info("All positions closed. Sleeping until end of day.")
                    time.sleep(mins_close * 60)
                    continue

                # ── Opening buffer ────────────────────────────────────────────
                if mins_open < MARKET_OPEN_BUFFER_MINS:
                    wait = MARKET_OPEN_BUFFER_MINS - mins_open
                    logger.info(f"⏳ Opening buffer — waiting {wait:.0f} more minutes")
                    time.sleep(min(wait * 60, 30))
                    continue

                # ── Main cycle ────────────────────────────────────────────────
                self._cycle(now, mins_close)
                self.ib.sleep(SCAN_INTERVAL_SECONDS)

            except KeyboardInterrupt:
                logger.info("Interrupted — shutting down.")
                break
            except Exception as e:
                logger.exception(f"Unhandled error: {e}")
                time.sleep(10)

        self._shutdown()

    # ─── One Scan Cycle ────────────────────────────────────────────────────────

    def _cycle(self, now: datetime, mins_close: float):
        # 1. Fetch market data
        bars_1m = self.feed.get_intraday_bars("1 min",  "1 D")
        bars_5m = self.feed.get_intraday_bars("5 mins", "1 D")
        vix     = self.feed.get_vix()
        price   = self.feed.get_last_price()

        if bars_1m is None or bars_5m is None or price is None:
            logger.warning("Data fetch incomplete — skipping cycle")
            return

        logger.info(
            f"━━ {now.strftime('%H:%M:%S')} | IWM=${price:.2f} | "
            f"VIX={vix:.1f} | {len(bars_1m)} 1m bars | "
            f"{mins_close:.0f}min to close"
        )

        # 2. Monitor open positions first
        self._monitor_positions()

        # 3. Check kill switch
        summary = self.risk.get_summary()
        if summary["halted"]:
            logger.warning(f"⛔ Trading halted: {summary['halt_reason']}")
            return

        # 4. Don't open new positions too close to close
        if mins_close <= MARKET_CLOSE_CUTOFF_MINS:
            logger.info("📵 New entry window closed — only monitoring")
            return

        # 5. Generate signal
        sig = generate_0dte_signal(bars_1m, bars_5m, vix, now)
        logger.info(f"  Signal: {sig.direction} | score={sig.score:+.4f} | {sig.reason[:100]}")

        # 6. Enter if signal is actionable
        if sig.direction in ("CALL", "PUT") and not self.dry_run:
            self._enter_position(sig, price)
        elif sig.direction in ("CALL", "PUT") and self.dry_run:
            logger.info(f"  [DRY RUN] Would enter {sig.direction} x{sig.contracts}")

        # 7. Print session summary
        logger.info(f"  📊 Session: {summary}")

    # ─── Position Entry ────────────────────────────────────────────────────────

    def _enter_position(self, sig, underlying_price: float):
        # Select the best contract
        contract = select_option(self.ib, sig.direction, underlying_price)
        if contract is None:
            logger.warning(f"No suitable {sig.direction} contract found")
            return

        # Get current bid/ask
        bid, ask, mid = self.feed.get_option_price(contract)
        if mid <= 0:
            logger.warning("Invalid option price — skipping")
            return

        # Risk check
        ok, reason = self.risk.can_enter(sig.direction, sig.contracts, mid)
        if not ok:
            logger.info(f"  Entry blocked: {reason}")
            return

        logger.info(f"  🎯 Entering {sig.direction} | {contract.localSymbol} | {sig.contracts}x @ ~${mid:.2f}")

        fill = self.executor.buy_to_open(contract, sig.contracts, mid)
        if fill is None:
            logger.warning("  Entry order not filled")
            return

        self.risk.register_entry(
            contract.conId,
            f"IWM {contract.strike}{sig.direction[0]} 0DTE",
            sig.direction,
            sig.contracts,
            fill,
        )
        self._open_contracts[contract.conId] = contract
        self._signal_cache[contract.conId]   = sig.components

    # ─── Position Monitoring ───────────────────────────────────────────────────

    def _monitor_positions(self):
        open_legs = [l for l in self.risk.legs.values() if not l.closed]
        if not open_legs:
            return

        for leg in open_legs:
            contract = self._open_contracts.get(leg.contract_id)
            if contract is None:
                continue

            bid, ask, mid = self.feed.get_option_price(contract)
            if mid <= 0:
                continue

            should_exit, reason = self.risk.evaluate_exit(leg.contract_id, mid)
            if should_exit:
                logger.info(f"  📤 Closing {leg.symbol_desc}: {reason}")
                fill = self.executor.sell_to_close(contract, leg.contracts, mid)
                if fill is not None:
                    self.risk.record_exit(leg.contract_id, fill, reason)
                    self.journal.log_trade(
                        leg, fill, reason,
                        self._signal_cache.get(leg.contract_id, {})
                    )
                    self._open_contracts.pop(leg.contract_id, None)
                    self._signal_cache.pop(leg.contract_id, None)

    # ─── Force Close All ──────────────────────────────────────────────────────

    def _force_close_all(self, reason: str = "EOD"):
        open_legs = self.risk.get_legs_to_force_close()
        if not open_legs:
            return
        logger.warning(f"⚠️  Force-closing {len(open_legs)} position(s): {reason}")
        for leg in open_legs:
            contract = self._open_contracts.get(leg.contract_id)
            if contract is None:
                continue
            bid, ask, mid = self.feed.get_option_price(contract)
            price = mid if mid > 0 else 0.01
            fill  = self.executor.sell_to_close(contract, leg.contracts, price, aggressive=True)
            if fill is not None:
                self.risk.record_exit(leg.contract_id, fill, reason)
                self.journal.log_trade(
                    leg, fill, reason,
                    self._signal_cache.get(leg.contract_id, {})
                )
        logger.info("✅ All positions closed.")

    # ─── Shutdown ─────────────────────────────────────────────────────────────

    def _shutdown(self):
        logger.info("Shutting down — cancelling orders...")
        self.executor.cancel_all()
        self._force_close_all("Bot shutdown")
        self.ib.disconnect()
        summary = self.risk.get_summary()
        logger.info(f"📋 Final session summary: {summary}")
        logger.info("👋 Bot shut down.")


# ─── Entry Point ──────────────────────────────────────────────────────────────

def main():
    setup_logger()
    parser = argparse.ArgumentParser(description="IWM 0DTE Options Bot")
    group  = parser.add_mutually_exclusive_group()
    group.add_argument("--paper", action="store_true", default=True)
    group.add_argument("--live",  action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.live:
        print("\n⚠️  LIVE TRADING: Real money at risk. 0DTE options can expire worthless.")
        print("Type YES to confirm: ", end="")
        if input().strip() != "YES":
            print("Aborted.")
            sys.exit(0)

    bot = IWM0DTEBot(dry_run=args.dry_run, live=args.live)

    def _handler(sig, frame):
        bot._shutdown()
        sys.exit(0)

    os_signal.signal(os_signal.SIGINT,  _handler)
    os_signal.signal(os_signal.SIGTERM, _handler)
    bot.run()


if __name__ == "__main__":
    main()
