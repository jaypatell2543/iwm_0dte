"""
Intraday Data Feed
━━━━━━━━━━━━━━━━━━
Fetches:
  - IWM 1-min and 5-min intraday bars
  - VIX spot price
  - IWM last price
  - Account NAV
"""

import logging
import pandas as pd
from typing import Optional

from ib_insync import IB, Stock, Index, util

from config.settings import SYMBOL, EXCHANGE, CURRENCY

logger = logging.getLogger(__name__)


class IntradayFeed:
    def __init__(self, ib: IB):
        self.ib = ib
        self._iwm_contract = Stock(SYMBOL, EXCHANGE, CURRENCY)
        self._vix_contract = Index("VIX", "CBOE", "USD")
        ib.qualifyContracts(self._iwm_contract)

    def get_intraday_bars(
        self,
        bar_size: str = "1 min",
        duration: str = "1 D",
    ) -> Optional[pd.DataFrame]:
        """Fetch intraday OHLCV bars for IWM."""
        try:
            bars = self.ib.reqHistoricalData(
                self._iwm_contract,
                endDateTime="",
                durationStr=duration,
                barSizeSetting=bar_size,
                whatToShow="TRADES",
                useRTH=True,
                formatDate=1,
            )
            if not bars:
                logger.warning(f"No {bar_size} bars returned for {SYMBOL}")
                return None
            df = util.df(bars)
            df["date"] = pd.to_datetime(df["date"])
            df = df.set_index("date")[["open", "high", "low", "close", "volume"]].copy()
            df = df[df["volume"] > 0]
            return df
        except Exception as e:
            logger.error(f"Failed to fetch {bar_size} bars: {e}")
            return None

    def get_vix(self) -> float:
        """Return current VIX level."""
        try:
            self.ib.reqMktData(self._vix_contract, "", True, False)
            self.ib.sleep(1)
            ticker = self.ib.ticker(self._vix_contract)
            self.ib.cancelMktData(self._vix_contract)
            price = ticker.last or ticker.close or ticker.bid
            if price and price > 0:
                return float(price)
        except Exception as e:
            logger.error(f"Failed to fetch VIX: {e}")
        logger.warning("VIX unavailable — using default 20.0")
        return 20.0

    def get_last_price(self) -> Optional[float]:
        """IWM last trade price."""
        try:
            self.ib.reqMktData(self._iwm_contract, "", True, False)
            self.ib.sleep(1)
            ticker = self.ib.ticker(self._iwm_contract)
            self.ib.cancelMktData(self._iwm_contract)
            price = ticker.last or ticker.close
            return float(price) if price and price > 0 else None
        except Exception as e:
            logger.error(f"Failed to get IWM price: {e}")
            return None

    def get_nav(self) -> float:
        """Account Net Asset Value."""
        try:
            for av in self.ib.accountValues():
                if av.tag == "NetLiquidation" and av.currency == "USD":
                    return float(av.value)
        except Exception as e:
            logger.error(f"NAV fetch error: {e}")
        return 0.0

    def get_option_price(self, contract) -> tuple[float, float, float]:
        """Returns (bid, ask, mid) for an option contract."""
        try:
            self.ib.reqMktData(contract, "", True, False)
            self.ib.sleep(1)
            ticker = self.ib.ticker(contract)
            self.ib.cancelMktData(contract)
            bid = ticker.bid or 0.0
            ask = ticker.ask or 0.0
            mid = (bid + ask) / 2
            return bid, ask, mid
        except Exception as e:
            logger.error(f"Failed to get option price: {e}")
            return 0.0, 0.0, 0.0
