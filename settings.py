"""
IWM 0DTE Options Scalping Bot — Configuration
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
⚠️  0DTE options can expire worthless within minutes.
    Tune these parameters carefully. Start with small contract counts.
"""

# ─── IB CONNECTION ────────────────────────────────────────────────────────────
IB_HOST      = "127.0.0.1"
IB_PORT      = 7497        # 7497=TWS Paper | 7496=TWS Live | 4002=GW Paper
IB_CLIENT_ID = 2

# ─── UNDERLYING ───────────────────────────────────────────────────────────────
SYMBOL    = "IWM"
EXCHANGE  = "SMART"
CURRENCY  = "USD"
OPT_EXCHANGE = "CBOE"

# ─── TRADING WINDOW ───────────────────────────────────────────────────────────
# 0DTE options are most liquid 9:45–15:30 ET. Avoid first/last 15 min.
MARKET_OPEN_BUFFER_MINS  = 15    # Wait this long after open before trading
MARKET_CLOSE_CUTOFF_MINS = 30    # Stop opening NEW positions this many mins before close
FORCE_CLOSE_MINS         = 10    # Force-exit ALL positions this many mins before close
SCAN_INTERVAL_SECONDS    = 30    # How often the main loop ticks

# ─── OPTION SELECTION ─────────────────────────────────────────────────────────
# Prefer 0DTE; fall back to 1DTE if 0DTE has no liquidity
MAX_DTE               = 1        # Maximum days to expiry
MIN_OPEN_INTEREST     = 100      # Skip strikes with low OI
MIN_VOLUME            = 50       # Skip strikes with low daily volume
DELTA_TARGET_MIN      = 0.30     # Target delta range (not too far OTM)
DELTA_TARGET_MAX      = 0.55     # Not too deep ITM either (0.40–0.45 is ATM)
MIN_BID_ASK_RATIO     = 0.50     # Skip if spread > 50% of mid (illiquid)
MAX_CONTRACT_PRICE    = 5.00     # Don't pay more than $X per contract (controls risk)

# ─── POSITION SIZING ──────────────────────────────────────────────────────────
MAX_CONTRACTS_PER_TRADE = 3      # Max contracts per single entry
MAX_OPEN_LEGS           = 2      # Max simultaneous open option legs (call + put at most)
MAX_DAILY_PREMIUM_SPENT = 2000   # Hard cap: total premium spent today in $
CONTRACTS_PER_SIGNAL    = 1      # Start with 1 contract — scale up after testing

# ─── SIGNAL THRESHOLDS ────────────────────────────────────────────────────────
# Composite score must exceed these to trigger a trade
BUY_CALL_THRESHOLD  =  0.55      # Score range: -1.0 to +1.0
BUY_PUT_THRESHOLD   = -0.55      # Negative = bearish

# Minimum conditions (any one failure blocks the trade)
MIN_RSI_FOR_CALL    = 45         # RSI must be above this to buy call
MAX_RSI_FOR_PUT     = 55         # RSI must be below this to buy put
MIN_ADX             = 20         # Trend must have some strength

# ─── VIX REGIME ───────────────────────────────────────────────────────────────
VIX_LOW_REGIME      = 15         # VIX < 15: low vol, smaller positions, tighter filters
VIX_HIGH_REGIME     = 30         # VIX > 30: dangerous — reduce size, widen profit targets
VIX_EXTREME_CUTOFF  = 45         # VIX > 45: HALT all new trades (too dangerous for 0DTE)

# Multiplier applied to MAX_CONTRACTS_PER_TRADE based on VIX regime
VIX_SIZE_MULTIPLIER = {
    "low":     1.0,   # VIX < 15
    "normal":  1.0,   # 15 ≤ VIX < 30
    "high":    0.5,   # 30 ≤ VIX < 45 — half size
    "extreme": 0.0,   # VIX ≥ 45 — no new trades
}

# ─── PROFIT / LOSS TARGETS ────────────────────────────────────────────────────
PROFIT_TARGET_PCT   = 0.40       # Close when position gains 40% of premium paid
STOP_LOSS_PCT       = 0.50       # Close when position loses 50% of premium paid
TIME_STOP_MINUTES   = 45         # Close if position held > 45 mins without target hit
TRAIL_AFTER_PCT     = 0.25       # Start trailing after 25% gain
TRAIL_DISTANCE_PCT  = 0.15       # Trail by 15% of original premium

# ─── RISK KILL SWITCHES ───────────────────────────────────────────────────────
MAX_DAILY_LOSS_USD  = 1000       # Halt trading if day P&L < -$1000
MAX_DAILY_TRADES    = 20         # No more than 20 round-trips per day
MAX_CONSECUTIVE_LOSSES = 4       # Halt after 4 losses in a row

# ─── FUNDAMENTALS & MACRO ─────────────────────────────────────────────────────
# These are fetched at session start and used as regime filters
CHECK_EARNINGS_BLACKOUT = True   # Avoid trading IWM around major macro events
MACRO_EVENTS = [                 # Labels only (user should verify dates manually)
    "FOMC", "CPI", "NFP", "GDP"
]

# ─── LOGGING ──────────────────────────────────────────────────────────────────
LOG_LEVEL = "INFO"
LOG_DIR   = "logs"
LOG_FILE  = "iwm_0dte.log"
