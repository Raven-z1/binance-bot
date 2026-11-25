# Binance USD-M Futures 4-Candle Momentum Trading Bot

A high-performance automated trading bot and mobile-first dashboard for **Binance USD-M Futures**, developed in Python with **FastAPI**, **aiohttp**, and responsive dark-mode mobile UI.

---

## 🎯 Features & Requirements Implemented

### 1. Market Scanner
- Automatically discovers **all active USDT perpetual contracts** on Binance USD-M Futures (`520+ symbols`).
- Caches and tracks symbol metadata: `tickSize`, `stepSize`, `minQty`, `maxQty`, and `minNotional`.

### 2. Candle Data (Last 4 Closed Candles)
- Asynchronously queries the last 5 klines (`limit=5`) from Binance:
  - `klines[-5]` = Candle 1 (Closed)
  - `klines[-4]` = Candle 2 (Closed)
  - `klines[-3]` = Candle 3 (Closed)
  - `klines[-2]` = Candle 4 (Last Closed Candle)
  - `klines[-1]` = Currently open unclosed candle (**strictly excluded** from pattern evaluation).

### 3. Pattern Detection & Volatility Filter
- **LONG Setup**: 
  - Pattern: `RED` ➔ `GREEN` ➔ `GREEN` ➔ `GREEN`
  - Validates `Close > Open` for candles 2, 3, 4, and `Close < Open` for candle 1.
- **SHORT Setup**: 
  - Pattern: `GREEN` ➔ `RED` ➔ `RED` ➔ `RED`
  - Validates `Close < Open` for candles 2, 3, 4, and `Close > Open` for candle 1.
- **Range Filter (Entry to 4th Candle Wick ≥ 1%)**:
  - **LONG**: `((Entry - 4th Candle Low) / Entry) * 100.0 >= 1.0%`
  - **SHORT**: `((4th Candle High - Entry) / Entry) * 100.0 >= 1.0%`
  - Filters out narrow-range setups while keeping SL fixed at 1% and TP at 1.3% (1:1.3 R:R).

### 4. Multithreaded Scanning Engine
- Uses **`ThreadPoolExecutor` with 40 native worker threads** and thread-local connection-pooled HTTP sessions.
- Scans all **520+ USDT perpetual pairs concurrently in ~2 seconds**.

### 5. Stop Loss (SL) & Take Profit (TP)
- Stop loss is a **fixed 1% distance from entry** (`SL_DISTANCE_PCT` in `strategy.py`), with Take Profit at **`1:1.3` Risk/Reward** (`RR_RATIO` in `strategy.py`).
- **LONG**:
  - `SL` = `Entry × 0.99` (**1% below entry**).
  - `TP` = `Entry + (Entry - SL) × 1.3` (**1:1.3 Risk/Reward Ratio**, i.e. 1.3% above entry).
- **SHORT**:
  - `SL` = `Entry × 1.01` (**1% above entry**).
  - `TP` = `Entry - (SL - Entry) × 1.3` (**1:1.3 Risk/Reward Ratio**, i.e. 1.3% below entry).

### 6. 5% Capital Risk Position Sizing Formula
- Automatically fetches current wallet balance / capital.
- **Risk Amount ($)** = `Total Capital × 5% (0.05)`
- **Risk per Unit ($)** = `|Entry Price - SL Price|`
- **Quantity** = `Risk Amount / Risk per Unit`
- Clamps to:
  - Lot size precision (`stepSize`).
  - Minimum notional value (e.g. `$5` or `$50`).
  - Account available margin based on configured leverage.

### 7. Streamlined Mobile UI (Direct Auto-Pilot Dashboard)
- Unified direct trading screen:
  - **Auto-Pilot Controller**: Timeframe selector (`1m` to `4h`) + Total Positions stepper (`1` to `10`) + 1-tap `[ START AUTO TRADING ]`.
  - **Active Positions**: Real-time position cards with live PnL %, SL/TP bracket marker, and 1-tap `[ CLOSE ]` button.
  - **Logs**: Closed trade history, win rate %, and realized PnL.
  - **Config**: Mode switcher (`Paper`, `Testnet`, `Live`), risk slider, leverage slider.

---

## 🚀 Quick Start

### 1. Launch the Server
```bash
./run.sh
```
Or directly:
```bash
python3 -m uvicorn app:app --host 0.0.0.0 --port 8000
```

### 2. Open the Web Dashboard
Open your browser (or mobile browser connected to the same network):
```
http://localhost:8000
```

### 3. Modes
- **PAPER (Default)**: Practice with simulated capital ($1,000 USDT) with live Binance market data. No API keys required.
- **TESTNET**: Connects to Binance Futures Testnet (`https://testnet.binancefuture.com`).
- **LIVE**: Connects to Binance USD-M Futures (`https://fapi.binance.com`).

---

## 🚂 Deploy to Railway

Deploy this bot to [Railway](https://railway.app) for continuous 24/7 autonomous trading:
- **No Sleep**: Runs continuously without spinning down (ideal for trading bots).
- **Auto Configuration**: Built-in [`railway.json`](railway.json), [`Procfile`](Procfile), and [`nixpacks.toml`](nixpacks.toml).
- **Container Support**: Production [`Dockerfile`](Dockerfile) with health checks.
- Detailed step-by-step instructions available in **[RAILWAY_DEPLOY.md](RAILWAY_DEPLOY.md)**.

Quick deployment steps:
1. Push this project to GitHub.
2. In Railway, click **New Project ➔ Deploy from GitHub repo**.
3. Under **Variables**, click **RAW Editor** and paste your [`.env`](.env).
4. Under **Settings ➔ Networking**, click **Generate Domain** to get your public URL!

---

## 📁 Project Architecture

```
binance bot/
├── app.py                 # FastAPI Web & WebSocket Server
├── binance_client.py      # Async Binance USD-M Client & Order Manager
├── bot_engine.py          # Background Scanner & Position Engine
├── config.py              # Configuration Loader & Environment Overrides
├── config.json            # Local user settings
├── config.example.json    # Example configuration template
├── strategy.py            # 4-Candle Pattern & 5% Risk Math
├── run.sh                 # Launcher script (respects $PORT)
├── requirements.txt       # Production dependencies for Railway / Python
├── runtime.txt            # Python runtime version
├── railway.json           # Railway configuration & healthcheck schema
├── Procfile               # Process file for Railway deployment
├── nixpacks.toml          # Nixpacks build definition for Railway
├── Dockerfile             # Containerized deployment for Railway / Docker
├── .dockerignore          # Docker build exclusions
├── .gitignore             # Git exclusions
├── .env                   # Live trading credentials (git-ignored)
├── .env.example           # Environment template
├── RAILWAY_DEPLOY.md      # Step-by-step Railway deployment guide
├── static/
│   ├── index.html         # Mobile Single Page Application
│   ├── style.css          # Dark OLED Theme & Mobile Layout
│   └── app.js             # WebSocket Client, Sound FX & State
└── README.md              # Documentation
```
