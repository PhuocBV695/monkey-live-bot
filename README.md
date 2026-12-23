<div align="center">

# Dynamic15mAdaptiveStrategy

**An adaptive long/short futures strategy for [Freqtrade](https://github.com/freqtrade/freqtrade) — Binance USD-M Perpetuals**

Continuous volatility-scaled leverage · Hill-function stop loss · setup-quality take-profit decay · CPPI drawdown brake

![Python](https://img.shields.io/badge/python-3.13-blue)
![Freqtrade](https://img.shields.io/badge/freqtrade-2026.11-green)
![Trading Mode](https://img.shields.io/badge/mode-futures%20isolated-orange)
![License](https://img.shields.io/badge/license-GPL--3.0-lightgrey)

</div>

---

> ⚠️ **Disclaimer** — Trading leveraged crypto perpetuals is highly risky. This
> software is provided for educational purposes, with no warranty of
> profitability. Past backtest performance does not guarantee future results.
> You are solely responsible for any capital you deploy. Never trade with money
> you cannot afford to lose.

## Why this strategy

Most retail strategies suffer from the same two failure modes: **static leverage**
(same exposure in calm and violent regimes) and **discrete step brackets**
(round TP/SL numbers that don't adapt to each coin's volatility).

`Dynamic15mAdaptiveStrategy` replaces both with continuous, strictly-causal
mechanics that re-price risk on every 15m candle:

| Component | Mechanism |
|---|---|
| **Adaptive leverage** | Online Bayesian EWMA + bounded Tanh-Kelly + smooth CPPI drawdown brake → effective leverage flows continuously in **[1.8x .. 4.5x]**; snapped to Binance-native integer leverage (2/3/4/5x) while slot margin is rescaled so realized notional matches the continuous target |
| **Volatility stop** | Continuous Hill-function SL: **[4.8% .. 6.0%]** of coin price, always above the wick floor |
| **Quality take-profit** | `tp = sl × (1.02 + 0.50 × q)` where `q` is a continuous setup-quality score; TP decays exponentially after 36h toward 68% of its initial value |
| **Regime awareness** | Strictly causal cross-sectional 15m `vol_rank` (top-10 over rolling 24h = 96 bars) + market breadth |
| **Universe** | Live `VolumePairList` (top 45 by quote volume, ≥ $15M), `AgeFilter` (≥ 30 days listed), `SpreadFilter` (≤ 0.5%) — programmatic exclusion of tokenized equities, stablecoins, and high-min-notional pairs |
| **Time integrity** | 3-layer Binance server-time sync (zero clock-drift entries in live) |

## Backtesting methodology

- **12-month window** on Binance USD-M futures, `15m` primary + `5m` intra-candle detail
- **Train/OOS split** — parameters were frozen on a 7-month train window and
  validated on an unseen 5-month out-of-sample window
- Features are **strictly causal**: rolling windows only, no full-dataframe
  normalization (the classic lookahead trap — see freqtrade's own
  [lookahead-bias examples](https://github.com/freqtrade/freqtrade-strategies/tree/main/user_data/strategies/lookahead_bias))
- Backtest results are dataset-sensitive; we recommend re-running on your own
  downloaded data before trusting any headline number

## Requirements

| Dependency | Version |
|---|---|
| Python | 3.13 |
| Freqtrade | 2026.11 |
| CCXT | 4.5.96 |
| TA-Lib | 0.8.4 (needs the C library — see installation) |
| technical | 1.8.0 |
| OS | Windows 10/11 (runtime scripts are PowerShell) |

## Installation

```powershell
git clone https://github.com/PhuocBV695/monkey-live-bot.git
cd monkey-live-bot

# 1. Environment
py -3.13 -m venv .venv
.\.venv\Scripts\pip install -r requirements-freeze.txt

# 2. TA-Lib C library (if pip fails)
#    Grab a prebuilt wheel for cp313: https://github.com/cgohlke/talib-build/
#    pip install TA_Lib-0.8.4-cp313-cp313-win_amd64.whl

# 3. Personal config from template (credentials left empty on purpose)
Copy-Item user_data\config.example.json user_data\config.json
notepad user_data\config.json
```

### Configuration — credentials

| Field | Notes |
|---|---|
| `exchange.key` / `exchange.secret` | Binance API key: enable **Futures**, **disable** Withdrawals, **IP-whitelist** it |
| `api_server.username/password` | FreqUI login (<http://127.0.0.1:18088>) |
| `api_server.jwt_secret_key` / `ws_token` | Generate fresh: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `telegram.token/chat_id` | Optional — notifications + public-IP change alerts (`check_ip_notify.py`) |

## Usage

| Command | What it does |
|---|---|
| `.\run_trade_ui.ps1` | Foreground run with live log + FreqUI |
| `.\start_bot_hidden.vbs` | Background run: watchdog loop (time-sync → trade → auto-restart) |
| `.\stop_bot.ps1` | Graceful stop of bot **and** watchdog |
| `.\run_backtest_ui.ps1` | FreqUI webserver for backtests / data download |
| `.\install_autostart.ps1` | Windows Scheduled Task: auto-start on logon + IP watcher |
| `.\uninstall_autostart.ps1` | Remove both scheduled tasks |

**Recommended path to live trading:**

```powershell
.\run_trade_ui.ps1                      # dry-run (config default) — validate 1–4 weeks
notepad user_data\config.json           # flip "dry_run": false
.\stop_bot.ps1 ; .\start_bot_hidden.vbs
.\install_autostart.ps1
```

## Backtesting

```powershell
freqtrade download-data --config user_data\config.json --timerange 20251210-20261210 --timeframes 15m 5m
freqtrade backtesting --config user_data\config.json `
  --strategy Dynamic15mAdaptiveStrategy `
  --timerange 20251210-20261210 --timeframe-detail 5m `
  --breakdown month
```

## Project structure

```
├─ user_data/
│  ├─ config.example.json                  # template — the ONLY file you edit
│  └─ strategies/Dynamic15mAdaptiveStrategy.py   # all trading logic
├─ run_trade_hidden.ps1                    # watchdog: sync → trade → restart
├─ start_bot_hidden.vbs / run_trade_ui.ps1 / run_backtest_ui.ps1
├─ stop_bot.ps1
├─ install_autostart.ps1 / uninstall_autostart.ps1
├─ check_ip_notify.py                      # Telegram alert on public-IP change
├─ sync_binance_time.py                    # 3-layer Binance time sync
└─ requirements-freeze.txt                 # pinned dependency set
```

## Security

- `.gitignore` blocks `user_data/config.json`, `*.sqlite*` (trade databases),
  logs, market data and backtest artifacts — **only the credential-free
  `config.example.json` is ever committed**
- Never commit a filled-in config. If a key leaks, revoke it on Binance
  immediately
- API key guidance: Futures enabled, Withdrawals disabled, IP whitelist on
- Leverage is isolated-margin per position; the CPPI brake scales exposure down
  as account drawdown deepens

## Roadmap

- [ ] Multi-exchange support (Bybit, OKX)
- [ ] Breakeven stop-loss variants (peak-triggered, R-multiple based)
- [ ] Web dashboard for walk-forward re-optimization
- [ ] Linux/macOS service scripts

## Contributing

Issues and PRs are welcome. Please keep any strategy changes strictly causal
and include a backtest with train/OOS split in the PR description.

## License

Released under the same license as [Freqtrade](https://github.com/freqtrade/freqtrade) — **GPL-3.0**.
