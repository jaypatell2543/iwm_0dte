# IWM 0DTE Options Scalping Bot

Automated intraday options scalping on IWM (iShares Russell 2000 ETF).
Trades 0DTE (same-day expiry) Call and Put options multiple times per session.

---

## ⚠️ Critical Risk Warning

**0DTE options are among the highest-risk instruments available.**

- They can lose 100% of their value within minutes
- Theta decay accelerates dramatically throughout the day
- There are **no guaranteed returns** in any trading system
- **Always paper trade for weeks before using real capital**
- Start with 1 contract only

---

## How It Works

### Scan Cycle (every 30 seconds)
```
Fetch IWM 1-min + 5-min bars + VIX
        ↓
Monitor open positions → exit if target/stop/time hit
        ↓
Generate composite signal
        ↓
If signal ≥ ±0.55 AND risk checks pass → enter CALL or PUT
        ↓
Force-close everything 10 min before 4pm ET
```

### Signal Engine (7 components → composite score −1 to +1)
| Component | Weight | What it measures |
|---|---|---|
| EMA 9/21 cross (5m) | 20% | Short-term trend direction |
| VWAP distance | 20% | Price vs fair value |
| Momentum ROC 5/15/30m | 20% | Rate of price change |
| RSI (5m) | 15% | Overbought/oversold |
| MACD (5m) | 15% | Trend momentum |
| Bollinger Band position | 10% | Volatility context |

**Modifiers applied:** ADX strength × Relative volume × Time-of-day weight

**VIX Regime Adjustments:**
| VIX | Regime | Action |
|---|---|---|
| < 15 | Low | Tighter filters (momentum less reliable) |
| 15–30 | Normal | Full signals |
| 30–45 | High | Half position size |
| > 45 | Extreme | **No new trades** |

### Exit Rules (first trigger wins)
- **Profit target:** +40% of premium paid
- **Stop loss:** −50% of premium paid  
- **Time stop:** 45 minutes held
- **Trailing stop:** Activates after +25% gain; trails 15% below peak
- **EOD force-close:** 10 minutes before 4pm ET (market order)

---

## Kill Switches
| Trigger | Default |
|---|---|
| Daily loss | −$1,000 |
| Daily trades | 20 round-trips |
| Consecutive losses | 4 in a row |
| VIX extreme | VIX > 45 |

---

## Project Structure
```
iwm_0dte/
├── main.py                     # Orchestrator + main loop
├── config/settings.py          # All tunable parameters
├── strategies/signal_engine.py # 7-factor composite signal
├── risk/manager.py             # Stops, sizing, kill-switches
├── execution/engine.py         # IB option order management
├── data/
│   ├── feed.py                 # IWM bars + VIX + NAV
│   └── option_selector.py      # Strike/expiry selection
└── utils/logger.py             # Rotating log + CSV journal
```

---

## Setup

### 1. IB Configuration
- Open TWS or IB Gateway
- Enable API: `Edit → Global Configuration → API → Settings`
  - Socket port: `7497` (paper) or `7496` (live)
  - Allow connections from `127.0.0.1`
- Subscribe to **IWM real-time data** (required for option chains)
- Subscribe to **CBOE VIX data**

### 2. Install
```bash
pip install -r requirements.txt
```

### 3. Run
```bash
# Dry run — signals only, no orders
python main.py --dry-run

# Paper trading
python main.py --paper

# Live ⚠️
python main.py --live
```

---

## Key Parameters to Tune (`config/settings.py`)

```python
CONTRACTS_PER_SIGNAL    = 1      # ← Start here. Never go above 3 without testing.
MAX_DAILY_LOSS_USD      = 1000   # ← Your absolute stop for the day
PROFIT_TARGET_PCT       = 0.40   # ← Take profit at 40% gain
STOP_LOSS_PCT           = 0.50   # ← Cut loss at 50%
BUY_CALL_THRESHOLD      = 0.55   # ← Higher = fewer but higher-quality signals
TIME_STOP_MINUTES       = 45     # ← Don't let theta eat you alive
```

---

## Trade Journal
Every trade logged to `logs/trades_0dte.csv` with:
- Entry/exit price, P&L ($ and %)
- Time held
- Exit reason
- All signal components (for backtesting/refinement)

---

## Realistic Expectations

In a **trending day** (clear directional move): 3–8 signals, 2–5 trades executed  
In a **choppy/rangebound day**: 0–2 signals (ADX and momentum filters block most entries)  
In a **high-VIX day** (VIX 30+): reduced size, wider targets needed  
In a **VIX > 45 day**: bot sits out entirely

**This bot does not predict the future. It reacts to momentum and structure.**
Losses on individual trades are expected and normal. Manage your daily loss limit strictly.
