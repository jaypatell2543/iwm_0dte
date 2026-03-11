"""
Options Execution Engine
━━━━━━━━━━━━━━━━━━━━━━━━
Places, monitors, and cancels option orders via IB.
Uses limit orders pegged to mid-price for better fills on options.
"""

import logging
import time
from typing import Optional

from ib_insync import IB, LimitOrder, MarketOrder, Trade
from ib_insync import Contract

from config.settings import ORDER_TIMEOUT_SECONDS if hasattr(__import__('config.settings', fromlist=['ORDER_TIMEOUT_SECONDS']), 'ORDER_TIMEOUT_SECONDS') else None

# Import timeout from parent config or use local default
try:
    from config.settings import ORDER_TIMEOUT_SECONDS
except ImportError:
    ORDER_TIMEOUT_SECONDS = 20

logger = logging.getLogger(__name__)


class OptionsExecutor:
    def __init__(self, ib: IB):
        self.ib = ib
        self._open_trades: dict[int, Trade] = {}   # conId → Trade

    def buy_to_open(
        self,
        contract: Contract,
        contracts: int,
        mid_price: float,
        aggressive: bool = False,
    ) -> Optional[float]:
        """
        Buy option contracts. Returns fill price or None.
        Uses limit at mid+1tick for fast fills; upgrades to market if aggressive=True.
        """
        if contracts <= 0:
            return None

        tick   = 0.01 if mid_price < 3.0 else 0.05
        limit  = round(mid_price + tick, 2)
        order  = MarketOrder("BUY", contracts) if aggressive else LimitOrder("BUY", contracts, limit)

        return self._place_and_wait(contract, order, "BUY")

    def sell_to_close(
        self,
        contract: Contract,
        contracts: int,
        mid_price: float,
        aggressive: bool = False,
    ) -> Optional[float]:
        """
        Sell option contracts to close. Returns fill price or None.
        Uses limit at mid-1tick; upgrades to market if aggressive (e.g. EOD force-close).
        """
        if contracts <= 0:
            return None

        tick   = 0.01 if mid_price < 3.0 else 0.05
        limit  = round(mid_price - tick, 2)
        limit  = max(limit, 0.01)
        order  = MarketOrder("SELL", contracts) if aggressive else LimitOrder("SELL", contracts, limit)

        return self._place_and_wait(contract, order, "SELL")

    def _place_and_wait(self, contract: Contract, order, action: str) -> Optional[float]:
        con_id = contract.conId
        try:
            trade = self.ib.placeOrder(contract, order)
            self._open_trades[con_id] = trade
            logger.info(
                f"📤 {action} {order.totalQuantity}x {contract.localSymbol} | "
                f"type={order.orderType} "
                f"{'lmt=$' + str(getattr(order, 'lmtPrice', '')) if order.orderType == 'LMT' else 'MKT'}"
            )
        except Exception as e:
            logger.error(f"Failed to place order: {e}")
            return None

        deadline = time.time() + ORDER_TIMEOUT_SECONDS
        while time.time() < deadline:
            self.ib.sleep(0.5)
            if trade.isDone():
                break

        if trade.orderStatus.status == "Filled":
            fill = trade.orderStatus.avgFillPrice
            logger.info(f"✅ Filled: {contract.localSymbol} @ ${fill:.2f}")
            self._open_trades.pop(con_id, None)
            return fill
        else:
            # Upgrade to market on timeout for closes, cancel for opens
            if action == "SELL":
                logger.warning(f"Limit timeout on close — upgrading to MARKET for {contract.localSymbol}")
                self.ib.cancelOrder(trade.order)
                self.ib.sleep(0.5)
                mkt_trade = self.ib.placeOrder(contract, MarketOrder("SELL", order.totalQuantity))
                self.ib.sleep(2)
                if mkt_trade.isDone() and mkt_trade.orderStatus.status == "Filled":
                    fill = mkt_trade.orderStatus.avgFillPrice
                    logger.info(f"✅ Market fill: {contract.localSymbol} @ ${fill:.2f}")
                    return fill
            else:
                logger.warning(f"⏰ Open order timeout — cancelling {contract.localSymbol}")
                self.ib.cancelOrder(trade.order)

            self._open_trades.pop(con_id, None)
            return None

    def cancel_all(self):
        for con_id, trade in list(self._open_trades.items()):
            try:
                self.ib.cancelOrder(trade.order)
                logger.info(f"Cancelled order for conId={con_id}")
            except Exception as e:
                logger.error(f"Cancel error: {e}")
        self._open_trades.clear()
