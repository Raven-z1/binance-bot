import asyncio
import aiohttp
import hashlib
import hmac
import json
import logging
import os
import requests
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger("binance_client")

LIVE_API_URL = "https://fapi.binance.com"
TESTNET_API_URL = "https://testnet.binancefuture.com"

# Global proxy tracker (supports http, https, socks4, socks5)
_global_proxy: Optional[str] = (
    os.environ.get("BINANCE_PROXY") or
    os.environ.get("PROXY_URL") or
    os.environ.get("HTTPS_PROXY") or
    os.environ.get("HTTP_PROXY")
)

def set_global_proxy(proxy: Optional[str]):
    """Sets or clears the global proxy URL for all outgoing requests."""
    global _global_proxy
    _global_proxy = proxy.strip() if (proxy and proxy.strip()) else None
    if hasattr(_thread_local, "session"):
        try:
            _thread_local.session.close()
        except Exception:
            pass
        try:
            delattr(_thread_local, "session")
        except AttributeError:
            pass

# Thread-local storage for multithreaded scanner sessions
_thread_local = threading.local()

def _get_worker_session() -> requests.Session:
    """Returns a thread-local requests.Session with dedicated connection pool and proxy."""
    if not hasattr(_thread_local, "session"):
        s = requests.Session()
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=30,
            pool_maxsize=30,
            max_retries=1
        )
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        p = _global_proxy or os.environ.get("BINANCE_PROXY") or os.environ.get("PROXY_URL") or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
        if p:
            p = p.strip()
            s.proxies = {"http": p, "https": p}
        _thread_local.session = s
    return _thread_local.session

def _fetch_single_kline(sym: str, interval: str, limit: int) -> Tuple[str, Optional[List[Any]]]:
    """Worker task executed across multithreaded pool."""
    s = _get_worker_session()
    try:
        url = f"{LIVE_API_URL}/fapi/v1/klines?symbol={sym}&interval={interval}&limit={limit}"
        resp = s.get(url, timeout=4)
        if resp.status_code == 200:
            return sym, resp.json()
    except Exception:
        pass
    return sym, None

class BinanceFuturesClient:
    def __init__(self, api_key: str = "", api_secret: str = "", mode: str = "paper", proxy: str = ""):
        self.api_key = api_key
        self.api_secret = api_secret
        self.mode = mode.lower() # "paper", "testnet", "live"
        self.proxy = (
            proxy or
            os.environ.get("BINANCE_PROXY") or
            os.environ.get("PROXY_URL") or
            os.environ.get("HTTPS_PROXY") or
            os.environ.get("HTTP_PROXY") or
            ""
        ).strip()
        if self.proxy:
            set_global_proxy(self.proxy)
        self.symbols_cache: Dict[str, Dict[str, Any]] = {}
        self.cache_time: float = 0
        
        # Paper trading storage
        self.paper_balance: float = 1000.0
        self.paper_positions: Dict[str, Dict[str, Any]] = {}
        self.paper_history: List[Dict[str, Any]] = []

        # Leverage brackets cache (symbol -> max supported leverage)
        self.leverage_brackets_cache: Dict[str, int] = {}
        self.brackets_cache_time: float = 0

    def _create_session(self) -> aiohttp.ClientSession:
        """Creates an aiohttp.ClientSession with proxy support (HTTP, HTTPS, SOCKS4, SOCKS5)."""
        p = (self.proxy or _global_proxy or "").strip()
        if p:
            try:
                from aiohttp_socks import ProxyConnector
                connector = ProxyConnector.from_url(p)
                return aiohttp.ClientSession(connector=connector)
            except Exception as e:
                logger.warning(f"Failed to use ProxyConnector with '{p}': {e}")
                return aiohttp.ClientSession(trust_env=True)
        return aiohttp.ClientSession(trust_env=True)

    def get_symbol_max_leverage(self, symbol: str) -> int:
        """Returns maximum supported leverage for a given symbol."""
        sym_upper = symbol.upper()
        if sym_upper in self.leverage_brackets_cache:
            return self.leverage_brackets_cache[sym_upper]

        # Standard Binance USD-M tiers when brackets are not yet fetched or in paper mode
        if sym_upper == "BTCUSDT":
            return 125
        elif sym_upper == "ETHUSDT":
            return 100
        elif sym_upper in (
            "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT",
            "LTCUSDT", "BCHUSDT", "AVAXUSDT", "LINKUSDT", "SUIUSDT"
        ):
            return 75
        elif sym_upper in (
            "NEARUSDT", "APTUSDT", "TRXUSDT", "DOTUSDT", "MATICUSDT",
            "SHIBUSDT", "1000PEPEUSDT", "OPUSDT", "ARBUSDT", "TIAUSDT",
            "INJUSDT", "RUNEUSDT", "ETCUSDT", "ATOMUSDT", "FILUSDT"
        ):
            return 50
        else:
            return 20

    async def fetch_leverage_brackets(self) -> Dict[str, int]:
        """Fetches and caches max supported leverage per symbol from Binance Futures."""
        now = time.time()
        if self.leverage_brackets_cache and (now - self.brackets_cache_time < 3600):
            return self.leverage_brackets_cache

        if self.api_key and self.api_secret and self.mode in ("live", "testnet"):
            try:
                params, headers = self._sign_payload({})
                url = f"{self.base_url}/fapi/v1/leverageBracket"
                async with self._create_session() as session:
                    async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            if isinstance(data, list):
                                for item in data:
                                    s = item.get("symbol")
                                    brackets = item.get("brackets", [])
                                    if s and brackets:
                                        max_lev = max([int(b.get("initialLeverage", 20)) for b in brackets] or [20])
                                        self.leverage_brackets_cache[s.upper()] = max_lev
                                self.brackets_cache_time = now
                                logger.info(f"Loaded max leverage brackets for {len(self.leverage_brackets_cache)} symbols")
                                return self.leverage_brackets_cache
                        else:
                            text = await resp.text()
                            logger.warning(f"Could not fetch leverage brackets ({resp.status}): {text}")
            except Exception as e:
                logger.error(f"Error fetching leverage brackets: {e}")

        return self.leverage_brackets_cache

    @property
    def base_url(self) -> str:
        if self.mode == "testnet":
            return TESTNET_API_URL
        return LIVE_API_URL

    def update_credentials(self, api_key: str, api_secret: str, mode: str, paper_balance: Optional[float] = None, proxy: Optional[str] = None):
        self.api_key = api_key
        self.api_secret = api_secret
        self.mode = mode.lower()
        if paper_balance is not None:
            self.paper_balance = paper_balance
        if proxy is not None:
            self.proxy = proxy.strip()
            set_global_proxy(self.proxy)

    def _sign_payload(self, params: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = 5000
        query_string = urllib.parse.urlencode(params)
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()
        params["signature"] = signature
        headers = {
            "X-MBX-APIKEY": self.api_key,
            "Content-Type": "application/x-www-form-urlencoded"
        }
        return params, headers

    async def get_exchange_info(self, force_refresh: bool = False) -> Dict[str, Dict[str, Any]]:
        """Fetches and parses all USDT perpetual contracts and their trading filters."""
        now = time.time()
        if not force_refresh and self.symbols_cache and (now - self.cache_time < 3600):
            return self.symbols_cache

        url = f"{LIVE_API_URL}/fapi/v1/exchangeInfo"
        try:
            async with self._create_session() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status != 200:
                        logger.error(f"Failed to fetch exchange info: {resp.status}")
                        return self.symbols_cache
                    data = await resp.json()
        except Exception as e:
            logger.error(f"Error fetching exchange info: {e}")
            return self.symbols_cache

        parsed_symbols: Dict[str, Dict[str, Any]] = {}
        for s in data.get("symbols", []):
            if s.get("quoteAsset") == "USDT" and s.get("contractType") == "PERPETUAL" and s.get("status") == "TRADING":
                sym = s["symbol"]
                filters = {f["filterType"]: f for f in s.get("filters", [])}
                
                tick_size = 0.01
                if "PRICE_FILTER" in filters:
                    tick_size = float(filters["PRICE_FILTER"].get("tickSize", 0.01))

                step_size = 0.001
                min_qty = 0.001
                max_qty = 1000000.0
                if "LOT_SIZE" in filters:
                    lot = filters["LOT_SIZE"]
                    step_size = float(lot.get("stepSize", 0.001))
                    min_qty = float(lot.get("minQty", 0.001))
                    max_qty = float(lot.get("maxQty", 1000000.0))

                min_notional = 5.0
                if "MIN_NOTIONAL" in filters:
                    min_notional = float(filters["MIN_NOTIONAL"].get("notional", 5.0))

                parsed_symbols[sym] = {
                    "symbol": sym,
                    "baseAsset": s.get("baseAsset", ""),
                    "pricePrecision": s.get("pricePrecision", 2),
                    "quantityPrecision": s.get("quantityPrecision", 3),
                    "tickSize": tick_size,
                    "stepSize": step_size,
                    "minQty": min_qty,
                    "maxQty": max_qty,
                    "minNotional": min_notional,
                }

        self.symbols_cache = parsed_symbols
        self.cache_time = now
        logger.info(f"Loaded {len(parsed_symbols)} USDT perpetual symbols")

        # Pre-fetch leverage brackets if API credentials are provided
        if self.mode in ("live", "testnet") and self.api_key and self.api_secret:
            try:
                await self.fetch_leverage_brackets()
            except Exception as e:
                logger.warning(f"Failed pre-fetching leverage brackets: {e}")

        return self.symbols_cache

    async def get_klines_batch(
        self,
        symbols: List[str],
        interval: str = "15m",
        limit: int = 5,
        max_workers: int = 40
    ) -> Dict[str, List[Any]]:
        """
        Multithreaded market scanner using ThreadPoolExecutor with dedicated OS worker threads.
        Distributes all pairs across worker threads with persistent session connection pools.
        """
        def _multithreaded_worker_scan() -> Dict[str, List[Any]]:
            results: Dict[str, List[Any]] = {}
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = [pool.submit(_fetch_single_kline, sym, interval, limit) for sym in symbols]
                for f in futures:
                    sym, data = f.result()
                    if data:
                        results[sym] = data
            return results

        return await asyncio.to_thread(_multithreaded_worker_scan)

    async def get_ticker_prices(self) -> Dict[str, float]:
        """Fetch latest prices for all tickers."""
        url = f"{LIVE_API_URL}/fapi/v1/ticker/price"
        prices = {}
        try:
            async with self._create_session() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=6)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        for item in data:
                            prices[item["symbol"]] = float(item["price"])
        except Exception as e:
            logger.error(f"Error fetching ticker prices: {e}")
        return prices

    async def get_account_capital(self) -> Dict[str, Any]:
        """
        Fetches total capital, available balance, and unrealized PnL.
        Works for Live, Testnet, or Paper mode.
        """
        if self.mode == "paper":
            unrealized = sum(p.get("unrealized_pnl", 0.0) for p in self.paper_positions.values())
            return {
                "total_capital": round(self.paper_balance + unrealized, 2),
                "wallet_balance": round(self.paper_balance, 2),
                "available_balance": round(max(0.0, self.paper_balance - sum(p.get("margin", 0.0) for p in self.paper_positions.values())), 2),
                "unrealized_pnl": round(unrealized, 2),
                "mode": "paper"
            }

        # Real Live or Testnet
        if not self.api_key or not self.api_secret:
            return {
                "total_capital": 0.0,
                "wallet_balance": 0.0,
                "available_balance": 0.0,
                "unrealized_pnl": 0.0,
                "error": "API Key or Secret missing",
                "mode": self.mode
            }

        params, headers = self._sign_payload({})
        url = f"{self.base_url}/fapi/v2/account"
        try:
            async with self._create_session() as session:
                async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    data = await resp.json()
                    if resp.status == 200:
                        wallet = float(data.get("totalWalletBalance", 0.0))
                        avail = float(data.get("availableBalance", 0.0))
                        unrealized = float(data.get("totalUnrealizedProfit", 0.0))
                        return {
                            "total_capital": round(wallet + unrealized, 2),
                            "wallet_balance": round(wallet, 2),
                            "available_balance": round(avail, 2),
                            "unrealized_pnl": round(unrealized, 2),
                            "mode": self.mode
                        }
                    else:
                        logger.error(f"Binance account error: {data}")
                        return {
                            "total_capital": 0.0,
                            "wallet_balance": 0.0,
                            "available_balance": 0.0,
                            "unrealized_pnl": 0.0,
                            "error": data.get("msg", str(data)),
                            "mode": self.mode
                        }
        except Exception as e:
            logger.error(f"Exception fetching account: {e}")
            return {
                "total_capital": 0.0,
                "wallet_balance": 0.0,
                "available_balance": 0.0,
                "unrealized_pnl": 0.0,
                "error": str(e),
                "mode": self.mode
            }

    async def set_leverage(self, symbol: str, leverage: int) -> Tuple[bool, int]:
        """Sets leverage for a symbol on Binance Futures. Returns (success, actual_leverage)."""
        if self.mode == "paper":
            return True, leverage

        if not self.api_key or not self.api_secret:
            return False, leverage

        params, headers = self._sign_payload({"symbol": symbol, "leverage": leverage})
        url = f"{self.base_url}/fapi/v1/leverage"
        try:
            async with self._create_session() as session:
                async with session.post(url, headers=headers, data=params, timeout=aiohttp.ClientTimeout(total=6)) as resp:
                    data = await resp.json()
                    if resp.status == 200 and "leverage" in data:
                        actual_lev = int(data["leverage"])
                        self.leverage_brackets_cache[symbol.upper()] = actual_lev
                        return True, actual_lev
                    else:
                        logger.warning(f"Failed setting leverage {leverage} for {symbol}: {data}")
                        # Retry with fallback 20x if max was exceeded
                        if resp.status != 200 and leverage > 20:
                            retry_params, retry_headers = self._sign_payload({"symbol": symbol, "leverage": 20})
                            async with session.post(url, headers=retry_headers, data=retry_params, timeout=aiohttp.ClientTimeout(total=6)) as r2:
                                d2 = await r2.json()
                                if r2.status == 200 and "leverage" in d2:
                                    actual_lev = int(d2["leverage"])
                                    self.leverage_brackets_cache[symbol.upper()] = actual_lev
                                    return True, actual_lev
                        return False, leverage
        except Exception as e:
            logger.error(f"Failed setting leverage for {symbol}: {e}")
            return False, leverage

    async def execute_trade(
        self,
        symbol: str,
        side: str, # "LONG" or "SHORT"
        quantity: float,
        entry_price: float,
        sl_price: float,
        tp_price: float,
        leverage: Any = "auto"
    ) -> Dict[str, Any]:
        """
        Executes position entry along with SL and TP orders.
        """
        order_side = "BUY" if side == "LONG" else "SELL"
        close_side = "SELL" if side == "LONG" else "BUY"

        # Resolve leverage (auto based on max symbol support or custom)
        if str(leverage).lower() in ("auto", "0", "") or not leverage:
            actual_leverage = self.get_symbol_max_leverage(symbol)
        else:
            try:
                actual_leverage = int(leverage)
            except (ValueError, TypeError):
                actual_leverage = self.get_symbol_max_leverage(symbol)

        # 1. PAPER TRADING EXECUTION
        if self.mode == "paper":
            notional = quantity * entry_price
            margin = notional / actual_leverage if actual_leverage > 0 else notional
            if margin > self.paper_balance:
                return {"success": False, "error": "Insufficient paper balance"}

            pos_id = f"paper_{symbol}_{int(time.time())}"
            position_data = {
                "id": pos_id,
                "symbol": symbol,
                "side": side,
                "quantity": quantity,
                "entry_price": entry_price,
                "sl_price": sl_price,
                "tp_price": tp_price,
                "leverage": actual_leverage,
                "margin": round(margin, 2),
                "notional": round(notional, 2),
                "entry_time": int(time.time() * 1000),
                "current_price": entry_price,
                "unrealized_pnl": 0.0,
                "pnl_pct": 0.0,
                "status": "OPEN"
            }
            self.paper_positions[symbol] = position_data
            logger.info(f"[PAPER] Opened {side} position on {symbol} qty={quantity} entry={entry_price} SL={sl_price} TP={tp_price} lev={actual_leverage}x")
            return {"success": True, "position": position_data}

        # 2. REAL / TESTNET EXECUTION
        if not self.api_key or not self.api_secret:
            return {"success": False, "error": "Missing API Key / Secret"}

        # Set leverage first
        _, set_lev = await self.set_leverage(symbol, actual_leverage)
        actual_leverage = set_lev

        # Place MARKET entry order
        entry_payload, headers = self._sign_payload({
            "symbol": symbol,
            "side": order_side,
            "type": "MARKET",
            "quantity": str(quantity)
        })
        
        async with self._create_session() as session:
            try:
                # 1. Market Entry
                async with session.post(f"{self.base_url}/fapi/v1/order", headers=headers, data=entry_payload, timeout=aiohttp.ClientTimeout(total=8)) as r1:
                    entry_res = await r1.json()
                    if r1.status != 200:
                        return {"success": False, "error": entry_res.get("msg", str(entry_res))}
                
                # 2. Stop Loss Order
                sl_payload, headers_sl = self._sign_payload({
                    "symbol": symbol,
                    "side": close_side,
                    "type": "STOP_MARKET",
                    "stopPrice": str(sl_price),
                    "closePosition": "true"
                })
                async with session.post(f"{self.base_url}/fapi/v1/order", headers=headers_sl, data=sl_payload, timeout=aiohttp.ClientTimeout(total=8)) as r2:
                    sl_res = await r2.json()

                # 3. Take Profit Order
                tp_payload, headers_tp = self._sign_payload({
                    "symbol": symbol,
                    "side": close_side,
                    "type": "TAKE_PROFIT_MARKET",
                    "stopPrice": str(tp_price),
                    "closePosition": "true"
                })
                async with session.post(f"{self.base_url}/fapi/v1/order", headers=headers_tp, data=tp_payload, timeout=aiohttp.ClientTimeout(total=8)) as r3:
                    tp_res = await r3.json()

                return {
                    "success": True,
                    "entry_order": entry_res,
                    "sl_order": sl_res,
                    "tp_order": tp_res,
                    "leverage": actual_leverage
                }

            except Exception as e:
                logger.error(f"Error placing orders for {symbol}: {e}")
                return {"success": False, "error": str(e)}

    async def get_open_positions(self) -> List[Dict[str, Any]]:
        """Fetch list of currently open positions with live PnL."""
        if self.mode == "paper":
            return list(self.paper_positions.values())

        if not self.api_key or not self.api_secret:
            return []

        params, headers = self._sign_payload({})
        url = f"{self.base_url}/fapi/v2/positionRisk"
        try:
            async with self._create_session() as session:
                async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        active = []
                        for p in data:
                            amt = float(p.get("positionAmt", 0))
                            if abs(amt) > 0:
                                entry = float(p.get("entryPrice", 0))
                                mark = float(p.get("markPrice", 0))
                                unPnl = float(p.get("unRealizedProfit", 0))
                                active.append({
                                    "id": f"{p['symbol']}_{p.get('updateTime', 0)}",
                                    "symbol": p["symbol"],
                                    "side": "LONG" if amt > 0 else "SHORT",
                                    "quantity": abs(amt),
                                    "entry_price": entry,
                                    "current_price": mark,
                                    "leverage": int(p.get("leverage", 10)),
                                    "unrealized_pnl": round(unPnl, 2),
                                    "pnl_pct": round((unPnl / (abs(amt) * entry / int(p.get("leverage", 10)))) * 100.0, 2) if entry > 0 else 0.0,
                                    "liquidation_price": float(p.get("liquidationPrice", 0)),
                                    "status": "OPEN"
                                })
                        return active
        except Exception as e:
            logger.error(f"Error fetching open positions: {e}")
        return []

    async def close_position(self, symbol: str) -> Dict[str, Any]:
        """Closes an active position immediately at market price."""
        if self.mode == "paper":
            if symbol in self.paper_positions:
                pos = self.paper_positions.pop(symbol)
                realized = pos.get("unrealized_pnl", 0.0)
                self.paper_balance += realized
                pos["status"] = "CLOSED"
                pos["exit_price"] = pos.get("current_price", pos["entry_price"])
                pos["exit_time"] = int(time.time() * 1000)
                pos["realized_pnl"] = realized
                self.paper_history.append(pos)
                return {"success": True, "closed_position": pos}
            return {"success": False, "error": "Position not found"}

        # Real close
        positions = await self.get_open_positions()
        target = next((p for p in positions if p["symbol"] == symbol), None)
        if not target:
            return {"success": False, "error": "Position not found"}

        close_side = "SELL" if target["side"] == "LONG" else "BUY"
        params, headers = self._sign_payload({
            "symbol": symbol,
            "side": close_side,
            "type": "MARKET",
            "quantity": str(target["quantity"]),
            "reduceOnly": "true"
        })

        # Cancel remaining open orders (SL/TP)
        cancel_params, cancel_headers = self._sign_payload({"symbol": symbol})
        
        async with self._create_session() as session:
            try:
                # Cancel open orders
                await session.delete(f"{self.base_url}/fapi/v1/allOpenOrders", headers=cancel_headers, data=cancel_params)
                # Close position
                async with session.post(f"{self.base_url}/fapi/v1/order", headers=headers, data=params) as resp:
                    data = await resp.json()
                    return {"success": resp.status == 200, "result": data}
            except Exception as e:
                return {"success": False, "error": str(e)}

    def update_paper_positions(self, ticker_prices: Dict[str, float]) -> List[Dict[str, Any]]:
        """
        Updates paper positions with current market prices and executes TP/SL if touched.
        Returns list of closed events.
        """
        closed_events = []
        for symbol in list(self.paper_positions.keys()):
            pos = self.paper_positions[symbol]
            current_p = ticker_prices.get(symbol, pos["current_price"])
            pos["current_price"] = current_p
            
            entry = pos["entry_price"]
            qty = pos["quantity"]
            side = pos["side"]
            sl = pos["sl_price"]
            tp = pos["tp_price"]

            # Calculate live PnL
            if side == "LONG":
                unrealized = (current_p - entry) * qty
                hit_tp = current_p >= tp
                hit_sl = current_p <= sl
            else: # SHORT
                unrealized = (entry - current_p) * qty
                hit_tp = current_p <= tp
                hit_sl = current_p >= sl

            pos["unrealized_pnl"] = round(unrealized, 2)
            margin = pos.get("margin", 1.0)
            pos["pnl_pct"] = round((unrealized / margin) * 100.0, 2) if margin > 0 else 0.0

            # Check exit trigger
            if hit_tp or hit_sl:
                outcome = "TAKE_PROFIT" if hit_tp else "STOP_LOSS"
                exit_price = tp if hit_tp else sl
                realized = (exit_price - entry) * qty if side == "LONG" else (entry - exit_price) * qty
                
                self.paper_balance += realized
                pos["status"] = outcome
                pos["exit_price"] = exit_price
                pos["exit_time"] = int(time.time() * 1000)
                pos["realized_pnl"] = round(realized, 2)
                
                del self.paper_positions[symbol]
                self.paper_history.append(pos)
                closed_events.append({
                    "symbol": symbol,
                    "side": side,
                    "outcome": outcome,
                    "pnl": round(realized, 2),
                    "exit_price": exit_price
                })
                logger.info(f"[PAPER TRIGGER] {symbol} hit {outcome} at {exit_price} (PnL: ${realized:.2f})")

        return closed_events
