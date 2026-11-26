# 🚂 Deploying Binance Futures Bot to Railway

This guide walks you through deploying the Binance USD-M Futures 2-Candle Body Reversal Bot to [Railway](https://railway.app).

---

## ⚡ Why Railway is Ideal for This Trading Bot

- **No Sleeping / Idling**: Unlike Render's free tier, Railway does not shut down your service after 15 minutes of inactivity. Background scanning loops run continuously 24/7.
- **Native WebSockets**: Built-in edge routing with seamless `wss://` WebSocket support for live price streams and PnL updates.
- **Automated Builds**: Railway detects [`railway.json`](railway.json), [`Procfile`](Procfile), or [`Dockerfile`](Dockerfile) automatically.
- **Dynamic Port Management**: Automatically routes external web traffic to `$PORT`.

---

## 📋 Table of Contents
- [Prerequisites](#prerequisites)
- [Method 1: Deploy via GitHub (Recommended)](#method-1-deploy-via-github-recommended)
- [Method 2: Deploy via Railway CLI (`railway up`)](#method-2-deploy-via-railway-cli)
- [Generating Your Public URL](#generating-your-public-url)
- [Environment Variables Configuration](#environment-variables-configuration)
- [Optional: Persistent Volume for State Storage](#optional-persistent-volume-for-state-storage)
- [Security Guidelines](#security-guidelines)

---

## Prerequisites
1. A [Railway Account](https://railway.app).
2. A GitHub account with this repository pushed.
3. If trading Live or Testnet:
   - Binance API Key and Secret with Futures enabled.
   - (For Paper mode: No API keys required).

---

## Method 1: Deploy via GitHub (Recommended)

### Step 1: Push Code to GitHub
```bash
git add .
git commit -m "Configure for Railway deployment"
git branch -M main
git remote add origin https://github.com/<your-username>/<your-repo-name>.git
git push -u origin main
```

### Step 2: Create a New Project on Railway
1. Go to [railway.app/dashboard](https://railway.app/dashboard).
2. Click **New Project** ➔ **Deploy from GitHub repo**.
3. Select your repository.
4. Railway will automatically detect the Python configuration and start the initial build.

### Step 3: Add Environment Variables
1. Click on your newly created service card in the Railway dashboard.
2. Go to the **Variables** tab.
3. Click **RAW Editor** in the top right corner.
4. Paste the contents of your [`.env`](.env) file:
   ```ini
   MODE=live
   BINANCE_API_KEY=your_actual_binance_api_key
   BINANCE_API_SECRET=your_actual_binance_api_secret
   TIMEFRAME=5m
   RISK_PERCENT=5.0
   LEVERAGE=auto
   AUTO_TRADE=true
   MAX_OPEN_POSITIONS=2
   SCAN_INTERVAL_SEC=30
   SOUND_ALERTS=true
   # If deploying on Railway in US / restricted regions, route Binance requests through a proxy:
   BINANCE_PROXY=http://username:password@proxy-host:port
   ```
5. Click **Save Variables**. Railway will automatically redeploy with your settings active.

---

## Method 2: Deploy via Railway CLI

If you prefer terminal deployment without linking GitHub:

1. **Install Railway CLI**:
   ```bash
   npm i -g @railway/cli
   # or on macOS: brew install railway
   ```
2. **Login to Railway**:
   ```bash
   railway login
   ```
3. **Initialize Project**:
   ```bash
   railway init
   ```
4. **Deploy Directly**:
   ```bash
   railway up
   ```
5. **Set Environment Variables**:
   ```bash
   railway variables set MODE=live TIMEFRAME=5m LEVERAGE=auto MAX_OPEN_POSITIONS=2 AUTO_TRADE=true
   ```

---

## 🌐 Generating Your Public URL

By default, Railway does not expose an external URL until requested:

1. In the Railway project dashboard, click on your service.
2. Go to the **Settings** tab.
3. Scroll down to the **Networking** section.
4. Click **Generate Domain**.
5. Railway will assign a public URL like:
   ```
   https://binance-momentum-bot-production.up.railway.app
   ```
6. Open this URL on your phone or computer to access the mobile-first trading dashboard!

---

## ⚙️ Environment Variables Reference

| Variable | Default | Description |
|---|---|---|
| `MODE` | `live` | Trading mode: `paper`, `testnet`, or `live`. |
| `BINANCE_API_KEY` | `""` | Binance API Key (required for `live` and `testnet`). |
| `BINANCE_API_SECRET` | `""` | Binance API Secret (required for `live` and `testnet`). |
| `TIMEFRAME` | `5m` | Candle pattern timeframe (`1m`, `3m`, `5m`, `15m`, `30m`, `1h`, `4h`). |
| `LEVERAGE` | `auto` | `auto` (uses max leverage supported per symbol) or specific integer (e.g. `10`, `20`). |
| `RISK_PERCENT` | `5.0` | Risk percentage per trade (5.0 = 5% of futures wallet balance). |
| `RR_RATIO` | `1.0` | Risk/Reward ratio (e.g. `1.0` or `1:1`, `2.0` or `1:2`). |
| `AUTO_TRADE` | `true` | Automatically execute trades on scanner signals (`true` / `false`). |
| `MAX_OPEN_POSITIONS` | `2` | Maximum concurrent open positions. |
| `SCAN_INTERVAL_SEC` | `30` | Seconds between market scan cycles (scans all 520+ perpetual pairs). |
| `PAPER_BALANCE` | `1000.0` | Initial simulated USDT balance for paper mode. |
| `CONFIG_PATH` | `config.json` | Path to persistent config file if using persistent storage. |

---

## 💾 Optional: Persistent Volume for State Storage

Railway containers have an ephemeral filesystem on redeploy. If you want user settings saved in `config.json` or trade logs persisted across deployments:

1. In your Railway service, click **+ Add Volume**.
2. Mount path: `/app/data`.
3. In your Environment Variables, add:
   ```ini
   CONFIG_PATH=/app/data/config.json
   ```
4. Now your settings and state are saved on persistent SSD storage.

---

## 🔒 Security Best Practices for Binance API

1. **Never commit `.env` or API keys to Git**. Keep `.env` in `.gitignore` (pre-configured).
2. In your Binance API settings:
   - ✅ Check **Enable Futures**
   - ❌ **DO NOT** check **Enable Withdrawals**
3. Verify that your browser connects over `https://` and WebSocket connects over `wss://`.
