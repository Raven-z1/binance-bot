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
from strategy import format_price, format_qty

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

# Global thread-safe rate-limit state shared across worker threads and async loops
_rate_limit_lock = threading.Lock()
_rate_limit_until: float = 0.0
_kline_pause_until: float = 0.0
_last_rate_limit_log: float = 0.0

def _parse_retry_after(header_val: Optional[str], default_sec: float) -> float:
    if header_val:
        try:
            return max(float(header_val), 1.0)
        except (ValueError, TypeError):
            pass
    return default_sec

def _set_rate_limit_cooldown(retry_after: Optional[str] = None, default_sec: float = 45.0, status_code: int = 429) -> float:
    """Sets a global cooldown after receiving HTTP 429/418 from Binance."""
    global _rate_limit_until, _kline_pause_until, _last_rate_limit_log
    wait_sec = _parse_retry_after(retry_after, default_sec)
    if status_code == 418:
        wait_sec = max(wait_sec, 120.0)
    now = time.time()
    target = now + wait_sec
    with _rate_limit_lock:
        if target > _rate_limit_until:
            _rate_limit_until = target
        if target > _kline_pause_until:
            _kline_pause_until = target
        should_log = (now - _last_rate_limit_log) >= 5.0
        if should_log:
            _last_rate_limit_log = now
    if should_log:
        logger.warning(f"Binance rate limit hit (HTTP {status_code}). Pausing polling requests for {wait_sec:.0f}s.")
    return wait_sec

def _update_used_weight(headers: Any):
    """Proactively pauses heavy kline scans when 1-minute IP weight approaches Binance's 2400 limit."""
    global _kline_pause_until, _last_rate_limit_log
    if not headers:
        return
    raw = headers.get("X-MBX-USED-WEIGHT-1M") or headers.get("x-mbx-used-weight-1m")
    if not raw:
        return
    try:
        used = int(raw)
    except (ValueError, TypeError):
        return
    if used >= 1900:
        now = time.time()
        # Pause heavy kline scans until the current 1m window rolls over
        wait_sec = min(35.0, max(5.0, 62.0 - (now % 60)))
        target = now + wait_sec
        with _rate_limit_lock:
            if target > _kline_pause_until:
                _kline_pause_until = target
            should_log = (now - _last_rate_limit_log) >= 10.0
            if should_log:
                _last_rate_limit_log = now
        if should_log:
            logger.warning(f"Binance 1m API weight at {used}/2400; pausing kline scans for {wait_sec:.0f}s to avoid 429.")

def get_rate_limit_remaining(include_kline_pause: bool = False) -> float:
    """Returns seconds remaining in global rate-limit cooldown (0.0 if clear)."""
    now = time.time()
    with _rate_limit_lock:
        until = max(_rate_limit_until, _kline_pause_until) if include_kline_pause else _rate_limit_until
        return max(0.0, until - now)

def _get_worker_session() -> requests.Session:
    """Returns a thread-local requests.Session with dedicated connection pool and proxy."""
    if not hasattr(_thread_local, "session"):
        s = requests.Session()
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=30,
            pool_maxsize=30,
            max_retries=0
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
    if get_rate_limit_remaining(include_kline_pause=True) > 0:
        return sym, None
    s = _get_worker_session()
    try:
        url = f"{LIVE_API_URL}/fapi/v1/klines?symbol={sym}&interval={interval}&limit={limit}"
        resp = s.get(url, timeout=4)
        _update_used_weight(resp.headers)
        if resp.status_code == 200:
            time.sleep(0.015)
            return sym, resp.json()
        elif resp.status_code in (429, 418):
            _set_rate_limit_cooldown(
                resp.headers.get("Retry-After"),
                default_sec=45.0 if resp.status_code == 429 else 120.0,
                status_code=resp.status_code
            )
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

        # Position mode cache (True = Dual Side / Hedge Mode, False = One-Way Mode)
        self._dual_side_position: Optional[bool] = None
        self._dual_side_cache_time: float = 0

        # Live position TP/SL cache (symbol -> {"sl_price": float, "tp_price": float})
        self.live_position_tpsl: Dict[str, Dict[str, float]] = self._load_tpsl_cache()

        # Account capital cache (to prevent hitting rate limits on account polling)
        self._account_capital_cache: Dict[str, Any] = {}
        self._account_capital_time: float = 0
        self._account_capital_lock = asyncio.Lock()

        # Open positions cache & fetch health flag (prevents false exit detection on 429/errors)
        self._open_positions_cache: List[Dict[str, Any]] = []
        self._open_positions_time: float = 0
        self._open_positions_lock = asyncio.Lock()
        self.last_positions_fetch_ok: bool = True

        # 24h tickers cache (40 weight per call)
        self._tickers_24h_cache: Dict[str, float] = {}
        self._tickers_24h_time: float = 0

        # Timestamp tracker for order queries per symbol
        self._algo_orders_queried_time: Dict[str, float] = {}

    def _record_response_headers(self, resp: aiohttp.ClientResponse):
        """Updates shared rate-limit tracking from any Binance HTTP response."""
        _update_used_weight(resp.headers)
        if resp.status in (429, 418):
            _set_rate_limit_cooldown(
                resp.headers.get("Retry-After"),
                default_sec=45.0 if resp.status == 429 else 120.0,
                status_code=resp.status
            )

    _TPSL_CACHE_FILE = os.path.join(os.path.dirname(__file__), ".tpsl_cache.json")

    def _load_tpsl_cache(self) -> Dict[str, Dict[str, float]]:
        """Load persisted TP/SL cache from disk (survives server restarts)."""
        try:
            if os.path.exists(self._TPSL_CACHE_FILE):
                with open(self._TPSL_CACHE_FILE, "r") as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def _save_tpsl_cache(self):
        """Persist TP/SL cache to disk."""
        try:
            with open(self._TPSL_CACHE_FILE, "w") as f:
                json.dump(self.live_position_tpsl, f)
        except Exception:
            pass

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
        target_key = api_key if api_key else self.api_key
        target_secret = api_secret if api_secret else self.api_secret
        target_mode = mode.lower() if mode else self.mode
        creds_changed = (target_key != self.api_key or target_secret != self.api_secret or target_mode != self.mode)
        self.api_key = target_key
        self.api_secret = target_secret
        self.mode = target_mode
        if creds_changed:
            self._dual_side_position = None
            self._dual_side_cache_time = 0
            self.live_position_tpsl = {}
            self._account_capital_cache = {}
            self._account_capital_time = 0
            self._open_positions_cache = []
            self._open_positions_time = 0
            self.last_positions_fetch_ok = False
            self._save_tpsl_cache()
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
        limit: int = 499,
        max_workers: int = 8
    ) -> Dict[str, List[Any]]:
        """
        Multithreaded market scanner using ThreadPoolExecutor with dedicated OS worker threads.
        Distributes all pairs across worker threads with persistent session connection pools.
        """
        if get_rate_limit_remaining(include_kline_pause=True) > 0:
            return {}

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
                    self._record_response_headers(resp)
                    if resp.status == 200:
                        data = await resp.json()
                        for item in data:
                            prices[item["symbol"]] = float(item["price"])
        except Exception as e:
            logger.error(f"Error fetching ticker prices: {e}")
        return prices

    async def get_24h_tickers(self) -> Dict[str, float]:
        """Fetch 24h price change percentage for all tickers (cached 20s to save 40 weight/call)."""
        now = time.time()
        if self._tickers_24h_cache and (now - self._tickers_24h_time < 20):
            return self._tickers_24h_cache

        if get_rate_limit_remaining(include_kline_pause=True) > 0 and self._tickers_24h_cache:
            return self._tickers_24h_cache

        url = f"{LIVE_API_URL}/fapi/v1/ticker/24hr"
        changes: Dict[str, float] = {}
        try:
            async with self._create_session() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    self._record_response_headers(resp)
                    if resp.status == 200:
                        data = await resp.json()
                        for item in data:
                            try:
                                changes[item["symbol"]] = float(item.get("priceChangePercent", 0.0))
                            except (ValueError, TypeError):
                                pass
                        self._tickers_24h_cache = changes
                        self._tickers_24h_time = now
                        return changes
                    elif self._tickers_24h_cache:
                        return self._tickers_24h_cache
        except Exception as e:
            logger.error(f"Error fetching 24h tickers: {e}")
            if self._tickers_24h_cache:
                return self._tickers_24h_cache
        return changes

    async def get_account_capital(self, force: bool = False) -> Dict[str, Any]:
        """
        Fetches total capital, available balance, and unrealized PnL.
        Works for Live, Testnet, or Paper mode. Caches for 25 seconds to prevent rate limits.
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

        async with self._account_capital_lock:
            now = time.time()
            if not force and self._account_capital_cache and (now - self._account_capital_time < 25):
                return self._account_capital_cache

            # Respect global 429/418 cooldown when cached data is available
            if not force and get_rate_limit_remaining() > 0 and self._account_capital_cache:
                return self._account_capital_cache

            params, headers = self._sign_payload({})
            url = f"{self.base_url}/fapi/v2/account"
            try:
                async with self._create_session() as session:
                    async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                        self._record_response_headers(resp)
                        data = await resp.json(content_type=None)
                        if resp.status == 200:
                            wallet = float(data.get("totalWalletBalance", 0.0))
                            avail = float(data.get("availableBalance", 0.0))
                            unrealized = float(data.get("totalUnrealizedProfit", 0.0))
                            res = {
                                "total_capital": round(wallet + unrealized, 2),
                                "wallet_balance": round(wallet, 2),
                                "available_balance": round(avail, 2),
                                "unrealized_pnl": round(unrealized, 2),
                                "mode": self.mode
                            }
                            self._account_capital_cache = res
                            self._account_capital_time = now
                            return res
                        else:
                            if self._account_capital_cache:
                                # Advance cache timestamp so monitor loop doesn't retry every 5s during rate limits
                                self._account_capital_time = now
                                logger.warning(f"Binance account fetch returned status {resp.status}, using cached data.")
                                return self._account_capital_cache
                            logger.error(f"Binance account error: {data}")
                            return {
                                "total_capital": 0.0,
                                "wallet_balance": 0.0,
                                "available_balance": 0.0,
                                "unrealized_pnl": 0.0,
                                "error": data.get("msg", str(data)) if isinstance(data, dict) else str(data),
                                "mode": self.mode
                            }
            except Exception as e:
                if self._account_capital_cache:
                    self._account_capital_time = now
                    return self._account_capital_cache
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

    async def get_position_mode(self) -> bool:
        """
        Returns True if Dual-Side (Hedge Mode) is active on Binance, False for One-Way mode.
        Caches the result for 5 minutes.
        """
        if self.mode == "paper" or not self.api_key or not self.api_secret:
            return False

        now = time.time()
        if self._dual_side_position is not None and (now - self._dual_side_cache_time < 300):
            return self._dual_side_position

        params, headers = self._sign_payload({})
        url = f"{self.base_url}/fapi/v1/positionSide/dual"
        try:
            async with self._create_session() as session:
                async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        self._dual_side_position = bool(data.get("dualSidePosition", False))
                        self._dual_side_cache_time = now
                        logger.info(f"Binance Futures Position Mode: {'Hedge (Dual-Side)' if self._dual_side_position else 'One-Way'}")
                        return self._dual_side_position
                    else:
                        err_text = await resp.text()
                        logger.warning(f"Could not verify position mode (HTTP {resp.status}): {err_text}")
        except Exception as e:
            logger.error(f"Error checking position mode: {e}")

        if self._dual_side_position is None:
            self._dual_side_position = False
        return self._dual_side_position

    async def get_open_orders(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Fetches active open orders (including exchange SL/TP trigger orders) from Binance."""
        if self.mode == "paper" or not self.api_key or not self.api_secret:
            return []

        req_params: Dict[str, Any] = {}
        if symbol:
            req_params["symbol"] = symbol
        params, headers = self._sign_payload(req_params)
        url = f"{self.base_url}/fapi/v1/openOrders"
        try:
            async with self._create_session() as session:
                async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    self._record_response_headers(resp)
                    if resp.status == 200:
                        return await resp.json()
                    else:
                        err = await resp.text()
                        logger.warning(f"Failed to fetch open orders (HTTP {resp.status}): {err}")
        except Exception as e:
            logger.error(f"Error fetching open orders: {e}")
        return []

    async def get_open_algo_orders(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Fetches active open algo/conditional orders (SL/TP) from Binance."""
        if self.mode == "paper" or not self.api_key or not self.api_secret:
            return []

        req_params: Dict[str, Any] = {}
        if symbol:
            req_params["symbol"] = symbol
        params, headers = self._sign_payload(req_params)
        url = f"{self.base_url}/fapi/v1/openAlgoOrders"
        try:
            async with self._create_session() as session:
                async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    self._record_response_headers(resp)
                    if resp.status == 200:
                        data = await resp.json()
                        if isinstance(data, list):
                            return data
                        elif isinstance(data, dict):
                            return data.get("orders", data.get("algoOrders", []))
                    else:
                        err = await resp.text()
                        logger.warning(f"Failed to fetch open algo orders (HTTP {resp.status}): {err}")
        except Exception as e:
            logger.error(f"Error fetching open algo orders: {e}")
        return []

    async def cancel_all_open_orders(self, symbol: str) -> bool:
        """Cancels all active open orders AND open algo/conditional orders (SL/TP) for a symbol on Binance."""
        if self.mode == "paper" or not self.api_key or not self.api_secret:
            return True
        params, headers = self._sign_payload({"symbol": symbol})

        async with self._create_session() as session:
            # 1. Cancel open algo orders (TP/SL)
            try:
                algo_url = f"{self.base_url}/fapi/v1/algoOpenOrders"
                async with session.delete(algo_url, headers=headers, data=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    if resp.status == 200:
                        logger.info(f"Successfully cancelled open algo orders on Binance for {symbol}")
                    else:
                        err = await resp.text()
                        logger.warning(f"Failed to cancel open algo orders for {symbol} (HTTP {resp.status}): {err}")
            except Exception as e:
                logger.error(f"Error canceling open algo orders for {symbol}: {e}")

            # 2. Cancel regular open orders
            try:
                reg_url = f"{self.base_url}/fapi/v1/allOpenOrders"
                async with session.delete(reg_url, headers=headers, data=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    return resp.status == 200
            except Exception as e:
                logger.error(f"Error canceling regular open orders for {symbol}: {e}")
                return False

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
        Executes position entry along with Exchange-level SL (STOP_MARKET) and TP (TAKE_PROFIT_MARKET) orders.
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

        # Fetch symbol metadata for precise tick/step formatting
        meta = self.symbols_cache.get(symbol, {})
        tick_size = float(meta.get("tickSize", 0.01))
        step_size = float(meta.get("stepSize", 0.001))

        str_qty = format_qty(quantity, step_size)
        str_sl = format_price(sl_price, tick_size)
        str_tp = format_price(tp_price, tick_size)

        # Check Position Mode (Hedge Mode vs One-Way Mode)
        is_dual = await self.get_position_mode()
        pos_side = ("LONG" if side == "LONG" else "SHORT") if is_dual else "BOTH"

        # 1. Market Entry Order
        entry_params: Dict[str, Any] = {
            "symbol": symbol,
            "side": order_side,
            "type": "MARKET",
            "quantity": str_qty
        }
        if is_dual:
            entry_params["positionSide"] = pos_side

        entry_payload, headers = self._sign_payload(entry_params)

        async with self._create_session() as session:
            try:
                # Place Market Entry
                async with session.post(f"{self.base_url}/fapi/v1/order", headers=headers, data=entry_payload, timeout=aiohttp.ClientTimeout(total=8)) as r1:
                    entry_res = await r1.json()
                    if r1.status != 200:
                        err_msg = entry_res.get("msg", str(entry_res))
                        logger.error(f"Entry order failed for {symbol}: {err_msg}")
                        return {"success": False, "error": f"Entry order failed: {err_msg}"}

                logger.info(f"[EXCHANGE] Market entry filled for {symbol} {side} qty={str_qty}")

                # 2. Place Exchange Stop Loss Order via Algo Order API
                sl_algo_params: Dict[str, Any] = {
                    "symbol": symbol,
                    "side": close_side,
                    "algoType": "CONDITIONAL",
                    "type": "STOP_MARKET",
                    "triggerPrice": str_sl,
                    "closePosition": "true",
                    "workingType": "MARK_PRICE"
                }
                if is_dual:
                    sl_algo_params["positionSide"] = pos_side

                sl_payload, headers_sl = self._sign_payload(sl_algo_params)
                async with session.post(f"{self.base_url}/fapi/v1/algoOrder", headers=headers_sl, data=sl_payload, timeout=aiohttp.ClientTimeout(total=8)) as r2:
                    sl_res = await r2.json()
                    if r2.status != 200:
                        logger.warning(f"Algo STOP_MARKET (closePosition) failed for {symbol}: {sl_res.get('msg', str(sl_res))}. Retrying with reduceOnly fallback...")
                        sl_fb_params: Dict[str, Any] = {
                            "symbol": symbol,
                            "side": close_side,
                            "algoType": "CONDITIONAL",
                            "type": "STOP_MARKET",
                            "triggerPrice": str_sl,
                            "quantity": str_qty,
                            "workingType": "MARK_PRICE"
                        }
                        if is_dual:
                            sl_fb_params["positionSide"] = pos_side
                        else:
                            sl_fb_params["reduceOnly"] = "true"
                        sl_fb_payload, headers_sl_fb = self._sign_payload(sl_fb_params)
                        async with session.post(f"{self.base_url}/fapi/v1/algoOrder", headers=headers_sl_fb, data=sl_fb_payload, timeout=aiohttp.ClientTimeout(total=8)) as r2_fb:
                            sl_res = await r2_fb.json()
                            if r2_fb.status != 200:
                                logger.error(f"Stop Loss algo order failed on exchange for {symbol}: {sl_res.get('msg', str(sl_res))}")
                            else:
                                logger.info(f"[EXCHANGE ALGO] Stop Loss placed (reduceOnly) on {symbol} at {str_sl}")
                    else:
                        logger.info(f"[EXCHANGE ALGO] Stop Loss placed (closePosition) on {symbol} at {str_sl}")

                # 3. Place Exchange Take Profit Order via Algo Order API
                tp_algo_params: Dict[str, Any] = {
                    "symbol": symbol,
                    "side": close_side,
                    "algoType": "CONDITIONAL",
                    "type": "TAKE_PROFIT_MARKET",
                    "triggerPrice": str_tp,
                    "closePosition": "true",
                    "workingType": "MARK_PRICE"
                }
                if is_dual:
                    tp_algo_params["positionSide"] = pos_side

                tp_payload, headers_tp = self._sign_payload(tp_algo_params)
                async with session.post(f"{self.base_url}/fapi/v1/algoOrder", headers=headers_tp, data=tp_payload, timeout=aiohttp.ClientTimeout(total=8)) as r3:
                    tp_res = await r3.json()
                    if r3.status != 200:
                        logger.warning(f"Algo TAKE_PROFIT_MARKET (closePosition) failed for {symbol}: {tp_res.get('msg', str(tp_res))}. Retrying with reduceOnly fallback...")
                        tp_fb_params: Dict[str, Any] = {
                            "symbol": symbol,
                            "side": close_side,
                            "algoType": "CONDITIONAL",
                            "type": "TAKE_PROFIT_MARKET",
                            "triggerPrice": str_tp,
                            "quantity": str_qty,
                            "workingType": "MARK_PRICE"
                        }
                        if is_dual:
                            tp_fb_params["positionSide"] = pos_side
                        else:
                            tp_fb_params["reduceOnly"] = "true"
                        tp_fb_payload, headers_tp_fb = self._sign_payload(tp_fb_params)
                        async with session.post(f"{self.base_url}/fapi/v1/algoOrder", headers=headers_tp_fb, data=tp_fb_payload, timeout=aiohttp.ClientTimeout(total=8)) as r3_fb:
                            tp_res = await r3_fb.json()
                            if r3_fb.status != 200:
                                logger.error(f"Take Profit algo order failed on exchange for {symbol}: {tp_res.get('msg', str(tp_res))}")
                            else:
                                logger.info(f"[EXCHANGE ALGO] Take Profit placed (reduceOnly) on {symbol} at {str_tp}")
                    else:
                        logger.info(f"[EXCHANGE ALGO] Take Profit placed (closePosition) on {symbol} at {str_tp}")

                # Cache target SL/TP values for immediate UI rendering
                self.live_position_tpsl[symbol] = {
                    "sl_price": float(str_sl),
                    "tp_price": float(str_tp)
                }
                self._save_tpsl_cache()
                self._open_positions_time = 0
                self._account_capital_time = 0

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

    async def get_open_positions(self, force: bool = False) -> List[Dict[str, Any]]:
        """
        Fetch list of currently open positions with live PnL and active exchange SL/TP.
        Sets `self.last_positions_fetch_ok` so callers never mistake a 429/network error for 0 open positions.
        """
        if self.mode == "paper":
            self.last_positions_fetch_ok = True
            return list(self.paper_positions.values())

        if not self.api_key or not self.api_secret:
            self.last_positions_fetch_ok = False
            return []

        async with self._open_positions_lock:
            now = time.time()
            if not force and self._open_positions_time > 0 and (now - self._open_positions_time < 8):
                self.last_positions_fetch_ok = True
                return list(self._open_positions_cache)

            if not force and get_rate_limit_remaining() > 0:
                self.last_positions_fetch_ok = False
                return list(self._open_positions_cache)

            params, headers = self._sign_payload({})
            url = f"{self.base_url}/fapi/v2/positionRisk"
            try:
                async with self._create_session() as session:
                    async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                        self._record_response_headers(resp)
                        if resp.status == 200:
                            data = await resp.json()
                            active_data = [p for p in data if abs(float(p.get("positionAmt", 0))) > 0]
                            if not active_data:
                                self._open_positions_cache = []
                                self._open_positions_time = now
                                self.last_positions_fetch_ok = True
                                return []

                            active = []
                            for p in active_data:
                                amt = float(p.get("positionAmt", 0))
                                sym = p["symbol"]
                                entry = float(p.get("entryPrice", 0))
                                mark = float(p.get("markPrice", 0))
                                unPnl = float(p.get("unRealizedProfit", 0))
                                lev = int(p.get("leverage", 10))
                                side = "LONG" if amt > 0 else "SHORT"

                                cached_tpsl = self.live_position_tpsl.get(sym, {})
                                sl_price = cached_tpsl.get("sl_price", 0.0)
                                tp_price = cached_tpsl.get("tp_price", 0.0)

                                # Only fetch open algo orders if missing SL/TP or every 30s for this specific symbol (weight 1)
                                last_query = self._algo_orders_queried_time.get(sym, 0)
                                if (sl_price <= 0 or tp_price <= 0 or (now - last_query > 30)) and get_rate_limit_remaining() == 0:
                                    self._algo_orders_queried_time[sym] = now
                                    try:
                                        sym_orders = await self.get_open_algo_orders(symbol=sym)
                                        for o in sym_orders:
                                            o_type = str(o.get("orderType") or o.get("type") or "").upper()
                                            trigger_p = float(o.get("triggerPrice") or o.get("stopPrice") or 0)
                                            if trigger_p <= 0:
                                                continue

                                            if "STOP" in o_type:
                                                sl_price = trigger_p
                                            elif "TAKE_PROFIT" in o_type:
                                                tp_price = trigger_p
                                            else:
                                                if side == "LONG":
                                                    if trigger_p < entry and sl_price == 0:
                                                        sl_price = trigger_p
                                                    elif trigger_p > entry and tp_price == 0:
                                                        tp_price = trigger_p
                                                else:
                                                    if trigger_p > entry and sl_price == 0:
                                                        sl_price = trigger_p
                                                    elif trigger_p < entry and tp_price == 0:
                                                        tp_price = trigger_p
                                    except Exception as e:
                                        logger.warning(f"Could not fetch algo orders for {sym}: {e}")

                                    # Fallback: also check regular open orders for SL/TP
                                    if (sl_price <= 0 or tp_price <= 0) and get_rate_limit_remaining() == 0:
                                        try:
                                            reg_orders = await self.get_open_orders(symbol=sym)
                                            for o in reg_orders:
                                                o_type = str(o.get("type") or "").upper()
                                                trigger_p = float(o.get("stopPrice") or 0)
                                                if trigger_p <= 0:
                                                    continue
                                                if "STOP" in o_type and sl_price <= 0:
                                                    sl_price = trigger_p
                                                elif "TAKE_PROFIT" in o_type and tp_price <= 0:
                                                    tp_price = trigger_p
                                        except Exception as e:
                                            logger.warning(f"Could not fetch regular orders for {sym}: {e}")

                                if sl_price > 0 or tp_price > 0:
                                    self.live_position_tpsl[sym] = {
                                        "sl_price": sl_price,
                                        "tp_price": tp_price
                                    }
                                    self._save_tpsl_cache()

                                margin_val = (abs(amt) * entry / lev) if lev > 0 else (abs(amt) * entry)
                                pnl_pct = round((unPnl / margin_val) * 100.0, 2) if margin_val > 0 else 0.0

                                active.append({
                                    "id": f"{sym}_{p.get('updateTime', 0)}",
                                    "symbol": sym,
                                    "side": side,
                                    "quantity": abs(amt),
                                    "entry_price": entry,
                                    "current_price": mark,
                                    "sl_price": sl_price,
                                    "tp_price": tp_price,
                                    "leverage": lev,
                                    "unrealized_pnl": round(unPnl, 2),
                                    "pnl_pct": pnl_pct,
                                    "liquidation_price": float(p.get("liquidationPrice", 0)),
                                    "status": "OPEN"
                                })
                            self._open_positions_cache = active
                            self._open_positions_time = now
                            self.last_positions_fetch_ok = True
                            return list(active)
                        else:
                            err_text = await resp.text()
                            logger.warning(f"Binance positionRisk returned HTTP {resp.status}, keeping cached positions: {err_text}")
                            self.last_positions_fetch_ok = False
                            return list(self._open_positions_cache)
            except Exception as e:
                logger.error(f"Error fetching open positions: {e}")
                self.last_positions_fetch_ok = False
            return list(self._open_positions_cache)

    async def close_position(self, symbol: str) -> Dict[str, Any]:
        """Closes an active position immediately at market price and cancels all open trigger orders."""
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

        # Real close - require confirmed position list so rate limits/errors never wipe SL/TP
        positions = await self.get_open_positions(force=True)
        if not self.last_positions_fetch_ok:
            return {"success": False, "error": "Could not verify open positions on Binance (rate limited or network error); orders preserved."}

        target = next((p for p in positions if p["symbol"] == symbol), None)
        if not target:
            # Position is confirmed absent on Binance; cancel any stray open trigger orders
            await self.cancel_all_open_orders(symbol)
            self.live_position_tpsl.pop(symbol, None)
            self._save_tpsl_cache()
            return {"success": False, "error": "Position not found"}

        close_side = "SELL" if target["side"] == "LONG" else "BUY"
        is_dual = await self.get_position_mode()

        meta = self.symbols_cache.get(symbol, {})
        step_size = float(meta.get("stepSize", 0.001))
        str_qty = format_qty(target["quantity"], step_size)

        # 1. Cancel remaining open orders (SL/TP) on Binance first
        await self.cancel_all_open_orders(symbol)

        # 2. Market close order
        close_params: Dict[str, Any] = {
            "symbol": symbol,
            "side": close_side,
            "type": "MARKET",
            "quantity": str_qty
        }
        if is_dual:
            close_params["positionSide"] = target["side"]
        else:
            close_params["reduceOnly"] = "true"

        params, headers = self._sign_payload(close_params)
        async with self._create_session() as session:
            try:
                async with session.post(f"{self.base_url}/fapi/v1/order", headers=headers, data=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    self._record_response_headers(resp)
                    data = await resp.json(content_type=None)
                    self._open_positions_time = 0
                    self._account_capital_time = 0
                    if resp.status == 200:
                        self.live_position_tpsl.pop(symbol, None)
                        self._save_tpsl_cache()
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
