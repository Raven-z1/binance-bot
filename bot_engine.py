import asyncio
import logging
import time
from typing import Dict, Any, List, Optional, Callable

from binance_client import BinanceFuturesClient, get_rate_limit_remaining
from config import load_config, save_config
from strategy import analyze_candles, calculate_position_size

logger = logging.getLogger("bot_engine")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

class TradingBotEngine:
    def __init__(self):
        self.config = load_config()
        self.client = BinanceFuturesClient(
            api_key=self.config.get("api_key", ""),
            api_secret=self.config.get("api_secret", ""),
            mode=self.config.get("mode", "paper"),
            proxy=self.config.get("proxy", "")
        )
        self.client.paper_balance = self.config.get("paper_balance", 1000.0)
        
        self.is_running = False
        self.is_scanning = False
        self.last_scan_time: float = 0
        self.last_scan_duration: float = 0
        self.scanned_pairs_count: int = 0
        
        # Active detected signals from the latest scan
        self.active_signals: List[Dict[str, Any]] = []
        
        # Trade log / history (closed trades)
        self.trade_history: List[Dict[str, Any]] = []
        
        # Track live positions between ticks for exchange trigger exit detection
        self._tracked_live_positions: Dict[str, Dict[str, Any]] = {}

        # Cooldown tracker to avoid immediately re-entering the same symbol
        self.last_traded_times: Dict[str, float] = {}
        
        # Event callbacks
        self.subscribers: List[Callable[[Dict[str, Any]], Any]] = []
        
        # Background tasks
        self._scan_task: Optional[asyncio.Task] = None
        self._monitor_task: Optional[asyncio.Task] = None

    def subscribe(self, callback: Callable[[Dict[str, Any]], Any]):
        """Subscribe to engine events."""
        if callback not in self.subscribers:
            self.subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[Dict[str, Any]], Any]):
        if callback in self.subscribers:
            self.subscribers.remove(callback)

    async def broadcast(self, event_type: str, data: Any):
        """Notify all websocket subscribers."""
        payload = {"type": event_type, "data": data, "timestamp": int(time.time() * 1000)}
        for cb in list(self.subscribers):
            try:
                res = cb(payload)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as e:
                logger.error(f"Error notifying subscriber: {e}")

    def update_config(self, new_conf: Dict[str, Any]):
        self.config = save_config(new_conf)
        self.client.update_credentials(
            api_key=self.config.get("api_key", ""),
            api_secret=self.config.get("api_secret", ""),
            mode=self.config.get("mode", "paper"),
            paper_balance=self.config.get("paper_balance"),
            proxy=self.config.get("proxy", "")
        )
        logger.info(f"Updated bot config. Mode: {self.client.mode}, AutoTrade: {self.config.get('auto_trade')}")

    async def start(self):
        """Starts automated background scanning and position monitoring."""
        if self.is_running:
            return
        self.is_running = True
        logger.info("Bot Engine started")
        
        # Pre-cache exchange symbols
        await self.client.get_exchange_info()
        
        # Start background loops
        self._scan_task = asyncio.create_task(self._scan_loop())
        self._monitor_task = asyncio.create_task(self._monitor_loop())
        await self.broadcast("status_changed", await self.get_status())

    async def stop(self):
        """Pauses automated scanning and monitoring."""
        self.is_running = False
        if self._scan_task:
            self._scan_task.cancel()
            self._scan_task = None
        if self._monitor_task:
            self._monitor_task.cancel()
            self._monitor_task = None
        logger.info("Bot Engine paused")
        await self.broadcast("status_changed", await self.get_status())

    async def start_auto_trading(self, timeframe: Optional[str] = None, max_positions: Optional[int] = None) -> Dict[str, Any]:
        """Enable auto trading with specified parameters and trigger immediate scan."""
        updates: Dict[str, Any] = {"auto_trade": True}
        if timeframe:
            updates["timeframe"] = timeframe
        if max_positions:
            updates["max_open_positions"] = max(1, int(max_positions))
        
        self.update_config(updates)
        if not self.is_running:
            await self.start()
        
        logger.info(f"Auto-trading STARTED: Timeframe={self.config.get('timeframe')}, MaxPositions={self.config.get('max_open_positions')}")
        asyncio.create_task(self.run_market_scan())
        await self.broadcast("auto_trade_started", await self.get_status())
        return await self.get_status()

    async def stop_auto_trading(self) -> Dict[str, Any]:
        """Disable auto trading."""
        self.update_config({"auto_trade": False})
        logger.info("Auto-trading STOPPED")
        await self.broadcast("auto_trade_stopped", await self.get_status())
        return await self.get_status()

    async def _scan_loop(self):
        """Continuous background scanning loop."""
        while self.is_running:
            try:
                await self.run_market_scan()
            except Exception as e:
                logger.error(f"Error in scan loop: {e}", exc_info=True)
            
            interval = max(35, int(self.config.get("scan_interval_sec", 45)))
            cooldown = get_rate_limit_remaining(include_kline_pause=True)
            await asyncio.sleep(max(interval, cooldown))

    async def _monitor_loop(self):
        """Continuous position and price monitoring loop."""
        while self.is_running:
            try:
                await self.update_positions_and_pnl()
            except Exception as e:
                logger.error(f"Error in monitor loop: {e}")
            await asyncio.sleep(10.0)

    async def run_market_scan(self) -> List[Dict[str, Any]]:
        """
        Executes a scan over all USDT perpetual pairs:
        1. Fetch all USDT symbols.
        2. Fetch last 5 klines concurrently (last 2 closed candles + current open candle).
        3. Identify 2-candle body reversals (1st >= 1% body, 2nd opposite color with 1x < body <= 3x of 1st: Red->Green LONG / Green->Red SHORT).
        4. Calculate SL (last closed low/high), TP (from configured RR_RATIO), and risk-based Position Sizing.
        5. Auto-execute if auto_trade is enabled.
        """
        if self.is_scanning:
            return self.active_signals

        remaining = get_rate_limit_remaining(include_kline_pause=True)
        if remaining > 0:
            logger.warning(f"Skipping market scan: Binance rate-limit cooldown active ({remaining:.0f}s remaining).")
            return self.active_signals

        self.is_scanning = True
        t0 = time.time()
        try:
            # 1. Fetch exchange symbols and 24h ticker price changes
            symbols_meta = await self.client.get_exchange_info()
            symbols = list(symbols_meta.keys())
            self.scanned_pairs_count = len(symbols)
            tickers_24h = await self.client.get_24h_tickers()

            # 2. Fetch account capital for risk sizing
            account_data = await self.client.get_account_capital()
            capital = account_data.get("wallet_balance", 1000.0)
            if capital <= 0:
                capital = self.config.get("paper_balance", 1000.0)

            risk_pct = float(self.config.get("risk_percent", 5.0))
            rr_ratio = float(self.config.get("rr_ratio", 1.0))
            conf_lev = self.config.get("leverage", "auto")
            timeframe = self.config.get("timeframe", "5m")

            # 3. Fetch klines using dedicated multithreaded worker pool (8 workers to prevent rate-limit bursts)
            klines_map = await self.client.get_klines_batch(symbols, interval=timeframe, limit=5, max_workers=8)
            
            detected_signals: List[Dict[str, Any]] = []

            for sym, klines in klines_map.items():
                if not klines or len(klines) < 3:
                    continue

                analysis = analyze_candles(klines, rr_ratio=rr_ratio)
                if not analysis:
                    continue

                meta = symbols_meta.get(sym, {})
                if str(conf_lev).lower() in ("auto", "0", ""):
                    sym_leverage = self.client.get_symbol_max_leverage(sym)
                else:
                    try:
                        sym_leverage = int(conf_lev)
                    except (ValueError, TypeError):
                        sym_leverage = self.client.get_symbol_max_leverage(sym)

                sizing = calculate_position_size(
                    capital=capital,
                    risk_percent=risk_pct,
                    entry_price=analysis["entry_price"],
                    sl_price=analysis["sl_price"],
                    symbol_filters=meta,
                    leverage=sym_leverage,
                    rr_ratio=rr_ratio
                )

                if not sizing.get("valid", False):
                    continue

                signal_entry = {
                    "id": f"{sym}_{analysis['signal']}_{int(time.time())}",
                    "symbol": sym,
                    "signal": analysis["signal"],
                    "timeframe": timeframe,
                    "candle_range_pct": analysis.get("candle_range_pct", 0.0),
                    "first_body_pct": analysis.get("first_body_pct", 0.0),
                    "second_body_pct": analysis.get("second_body_pct", 0.0),
                    "entry_price": sizing["entry_price"],
                    "sl_price": sizing["sl_price"],
                    "tp_price": sizing["tp_price"],
                    "quantity": sizing["quantity"],
                    "notional": sizing["notional"],
                    "required_margin": sizing["required_margin"],
                    "risk_amount": sizing["risk_amount"],
                    "actual_risk_dollars": sizing["actual_risk_dollars"],
                    "actual_risk_pct": sizing["actual_risk_pct"],
                    "leverage": sym_leverage,
                    "risk_dist": analysis["risk_dist"],
                    "risk_pct": round(analysis["risk_pct"], 2),
                    "change_24h": round(tickers_24h.get(sym, 0.0), 2),
                    "mover_pct": round(abs(tickers_24h.get(sym, 0.0)), 2),
                    "colors": analysis["colors"],
                    "ratio": analysis.get("ratio", f"1:{rr_ratio:g}"),
                    "rr_ratio": rr_ratio,
                    "timestamp": int(time.time() * 1000),
                    "status": "DETECTED"
                }
                detected_signals.append(signal_entry)

            # Prioritize top movers first (largest absolute 24h price change, ignoring sign)
            detected_signals.sort(key=lambda s: s.get("mover_pct", 0.0), reverse=True)
            self.active_signals = detected_signals
            self.last_scan_duration = round(time.time() - t0, 2)
            self.last_scan_time = time.time()
            logger.info(f"Scan complete: {len(detected_signals)} signals found across {self.scanned_pairs_count} pairs in {self.last_scan_duration}s")

            # 5. Auto-execution if enabled
            if self.config.get("auto_trade", False) and detected_signals:
                await self._check_and_auto_execute(detected_signals)

            await self.broadcast("scan_completed", {
                "signals": detected_signals,
                "scan_time": self.last_scan_time,
                "duration": self.last_scan_duration,
                "total_pairs": self.scanned_pairs_count
            })

            return detected_signals

        finally:
            self.is_scanning = False

    async def _check_and_auto_execute(self, signals: List[Dict[str, Any]]):
        """Automatically executes trades for new signals if capacity allows."""
        open_positions = await self.client.get_open_positions()
        if not self.client.last_positions_fetch_ok:
            logger.warning("Skipping auto-execution because open positions could not be verified with Binance.")
            return
        open_symbols = {p["symbol"] for p in open_positions}
        max_positions = int(self.config.get("max_open_positions", 2))

        available_slots = max_positions - len(open_positions)
        if available_slots <= 0:
            return

        now = time.time()
        for sig in signals:
            if available_slots <= 0:
                break
            sym = sig["symbol"]
            if sym in open_symbols:
                continue

            # Don't re-enter the same symbol within 5 minutes
            last_traded = self.last_traded_times.get(sym, 0)
            if now - last_traded < 300:
                continue

            logger.info(f"Auto-executing trade for {sym} {sig['signal']}")
            res = await self.execute_signal(sig)
            if res.get("success", False):
                self.last_traded_times[sym] = now
                open_symbols.add(sym)
                available_slots -= 1
                sig["status"] = "EXECUTED"

    async def execute_signal(self, signal_data: Dict[str, Any]) -> Dict[str, Any]:
        """Executes a specific signal trade."""
        symbol = signal_data["symbol"]
        side = signal_data["signal"]
        qty = signal_data["quantity"]
        entry = signal_data["entry_price"]
        sl = signal_data["sl_price"]
        tp = signal_data["tp_price"]

        # Resolve leverage: prioritize signal leverage (max supported per symbol)
        sig_lev = signal_data.get("leverage")
        if not sig_lev or str(sig_lev).lower() in ("auto", "0"):
            conf_lev = self.config.get("leverage", "auto")
            if str(conf_lev).lower() in ("auto", "0", ""):
                sig_lev = self.client.get_symbol_max_leverage(symbol)
            else:
                try:
                    sig_lev = int(conf_lev)
                except (ValueError, TypeError):
                    sig_lev = self.client.get_symbol_max_leverage(symbol)

        res = await self.client.execute_trade(
            symbol=symbol,
            side=side,
            quantity=qty,
            entry_price=entry,
            sl_price=sl,
            tp_price=tp,
            leverage=sig_lev
        )

        if res.get("success", False):
            await self.broadcast("trade_executed", {
                "symbol": symbol,
                "side": side,
                "result": res
            })
            # Refresh positions
            await self.update_positions_and_pnl()
        return res

    async def close_position(self, symbol: str) -> Dict[str, Any]:
        """Manually close an open position."""
        res = await self.client.close_position(symbol)
        if res.get("success") and "closed_position" in res:
            self.trade_history.append(res["closed_position"])
        await self.update_positions_and_pnl()
        await self.broadcast("position_closed", {"symbol": symbol, "result": res})
        return res

    async def update_positions_and_pnl(self):
        """Updates prices and checks paper exits or live positions."""
        if self.client.mode == "paper" and self.client.paper_positions:
            prices = await self.client.get_ticker_prices()
            closed_events = self.client.update_paper_positions(prices)
            for event in closed_events:
                await self.broadcast("position_exit", event)
                self.trade_history.append(event)

        positions = await self.client.get_open_positions()
        capital = await self.client.get_account_capital()

        # Handle live/testnet position exit detection & order cleanup ONLY when position fetch succeeded
        if self.client.mode != "paper":
            if not self.client.last_positions_fetch_ok:
                logger.warning("Skipping live position exit detection & order cleanup because position fetch failed.")
            else:
                current_symbols = {p["symbol"] for p in positions}
                # Detect any previously tracked live positions that have closed
                for sym, prev_pos in list(self._tracked_live_positions.items()):
                    if sym not in current_symbols:
                        logger.info(f"[LIVE TRIGGER] Position on {sym} closed on Binance. Cleaning up open trigger orders...")
                        await self.client.cancel_all_open_orders(sym)
                        self.client.live_position_tpsl.pop(sym, None)
                        self.client._save_tpsl_cache()
                        
                        exit_event = {
                            "symbol": sym,
                            "side": prev_pos.get("side", ""),
                            "status": "CLOSED",
                            "entry_price": prev_pos.get("entry_price", 0),
                            "exit_price": prev_pos.get("current_price", 0),
                            "realized_pnl": prev_pos.get("unrealized_pnl", 0),
                            "pnl": prev_pos.get("unrealized_pnl", 0),
                            "exit_time": int(time.time() * 1000)
                        }
                        self.trade_history.append(exit_event)
                        await self.broadcast("position_exit", exit_event)

                self._tracked_live_positions = {p["symbol"]: p for p in positions}

                # Safety fallback: If market price touched SL or TP but trigger was missed or delayed
                for p in positions:
                    sym = p["symbol"]
                    curr_p = p.get("current_price", 0)
                    sl = p.get("sl_price", 0)
                    tp = p.get("tp_price", 0)
                    side = p.get("side", "")
                    if curr_p > 0 and sl > 0 and tp > 0:
                        should_close = False
                        reason = ""
                        if side == "LONG":
                            if curr_p <= sl:
                                should_close = True
                                reason = f"Safety SL hit ({curr_p} <= {sl})"
                            elif curr_p >= tp:
                                should_close = True
                                reason = f"Safety TP hit ({curr_p} >= {tp})"
                        elif side == "SHORT":
                            if curr_p >= sl:
                                should_close = True
                                reason = f"Safety SL hit ({curr_p} >= {sl})"
                            elif curr_p <= tp:
                                should_close = True
                                reason = f"Safety TP hit ({curr_p} <= {tp})"

                        if should_close:
                            logger.info(f"[SAFETY EXIT] {sym} {reason} - closing position now...")
                            await self.close_position(sym)
        
        await self.broadcast("market_tick", {
            "positions": positions,
            "capital": capital
        })

    async def get_status(self) -> Dict[str, Any]:
        """Full system status summary for the UI."""
        capital = await self.client.get_account_capital()
        positions = await self.client.get_open_positions()
        
        # Combine client paper history and engine history
        history = list(self.client.paper_history)
        for h in self.trade_history:
            if h not in history:
                history.append(h)

        wins = sum(1 for t in history if t.get("realized_pnl", 0) > 0)
        total_closed = len(history)
        win_rate = round((wins / total_closed * 100.0), 1) if total_closed > 0 else 0.0
        total_pnl = round(sum(t.get("realized_pnl", 0) for t in history), 2)

        return {
            "is_running": self.is_running,
            "is_scanning": self.is_scanning,
            "mode": self.client.mode,
            "auto_trade": self.config.get("auto_trade", False),
            "capital": capital,
            "positions": positions,
            "open_count": len(positions),
            "signals": self.active_signals,
            "signals_count": len(self.active_signals),
            "last_scan_duration": self.last_scan_duration,
            "last_scan_time": self.last_scan_time,
            "scanned_pairs_count": self.scanned_pairs_count,
            "stats": {
                "total_trades": total_closed,
                "wins": wins,
                "win_rate": win_rate,
                "total_pnl": total_pnl
            },
            "config": {
                "timeframe": self.config.get("timeframe", "5m"),
                "risk_percent": self.config.get("risk_percent", 5.0),
                "rr_ratio": self.config.get("rr_ratio", 1.0),
                "leverage": self.config.get("leverage", "auto"),
                "max_open_positions": self.config.get("max_open_positions", 2),
                "scan_interval_sec": self.config.get("scan_interval_sec", 30),
                "mode": self.config.get("mode", "paper"),
                "proxy": self.config.get("proxy", "")
            }
        }
