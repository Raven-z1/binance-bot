import asyncio
import json
import logging
import os
from typing import Dict, Any, List, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from bot_engine import TradingBotEngine
from config import load_config, save_config

logger = logging.getLogger("api")

app = FastAPI(title="Binance USD-M Trading Bot")

# Enable CORS for external & mobile access
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global Bot Engine
engine = TradingBotEngine()

# Connected WebSockets
active_websockets: List[WebSocket] = []

class StartAutoRequest(BaseModel):
    timeframe: str = "5m"
    max_open_positions: int = 2

class ConfigUpdateRequest(BaseModel):
    api_key: Optional[str] = None
    api_secret: Optional[str] = None
    mode: str = "paper"
    timeframe: str = "5m"
    risk_percent: float = 5.0
    rr_ratio: Optional[float] = None
    leverage: Any = "auto"
    auto_trade: bool = False
    max_open_positions: int = 2
    scan_interval_sec: int = 30
    paper_balance: float = 1000.0
    proxy: str = ""

class TradeExecuteRequest(BaseModel):
    symbol: str
    signal: str
    quantity: float
    entry_price: float
    sl_price: float
    tp_price: float
    leverage: Any = "auto"

class ClosePositionRequest(BaseModel):
    symbol: str

# Broadcast engine events to WebSockets
async def ws_broadcaster(event_data: Dict[str, Any]):
    dead_sockets = []
    text = json.dumps(event_data)
    for ws in active_websockets:
        try:
            await ws.send_text(text)
        except Exception:
            dead_sockets.append(ws)
    for ws in dead_sockets:
        if ws in active_websockets:
            active_websockets.remove(ws)

engine.subscribe(ws_broadcaster)

@app.on_event("startup")
async def startup_event():
    logger.info("Initializing Bot Engine on server start...")
    # Start bot engine automatically
    await engine.start()

@app.on_event("shutdown")
async def shutdown_event():
    await engine.stop()

@app.get("/api/status")
async def get_status():
    return await engine.get_status()

@app.post("/api/scan")
async def trigger_scan():
    signals = await engine.run_market_scan()
    return {
        "success": True,
        "count": len(signals),
        "duration": engine.last_scan_duration,
        "signals": signals
    }

@app.get("/health")
async def health_check():
    return {
        "status": "ok",
        "is_running": engine.is_running,
        "auto_trade": engine.config.get("auto_trade", False)
    }

@app.post("/api/start_auto")
async def start_auto(req: StartAutoRequest):
    res = await engine.start_auto_trading(timeframe=req.timeframe, max_positions=req.max_open_positions)
    return {"success": True, "status": res}

@app.post("/api/stop_auto")
async def stop_auto():
    res = await engine.stop_auto_trading()
    return {"success": True, "status": res}

@app.post("/api/toggle_bot")
async def toggle_bot():
    if engine.is_running:
        await engine.stop()
    else:
        await engine.start()
    return {"is_running": engine.is_running}

@app.post("/api/toggle_auto")
async def toggle_auto():
    new_auto = not engine.config.get("auto_trade", False)
    engine.update_config({"auto_trade": new_auto})
    await engine.broadcast("config_updated", engine.config)
    return {"auto_trade": new_auto}

@app.post("/api/trade")
async def execute_trade(req: TradeExecuteRequest):
    res = await engine.execute_signal(req.dict())
    if not res.get("success", False):
        raise HTTPException(status_code=400, detail=res.get("error", "Failed to execute trade"))
    return res

@app.post("/api/close")
async def close_position(req: ClosePositionRequest):
    res = await engine.close_position(req.symbol)
    if not res.get("success", False):
        raise HTTPException(status_code=400, detail=res.get("error", "Failed to close position"))
    return res

@app.post("/api/config")
async def update_settings(req: ConfigUpdateRequest):
    update_data = {k: v for k, v in req.dict().items() if v is not None}
    engine.update_config(update_data)
    await engine.broadcast("config_updated", engine.config)
    return {"success": True, "config": engine.config}

@app.get("/api/history")
async def get_history():
    history = list(engine.client.paper_history)
    for h in engine.trade_history:
        if h not in history:
            history.append(h)
    return history

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    active_websockets.append(websocket)
    # Send initial status snapshot
    try:
        init_status = await engine.get_status()
        await websocket.send_text(json.dumps({"type": "init", "data": init_status}))
        while True:
            # Keep socket alive and listen for ping/client messages
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        if websocket in active_websockets:
            active_websockets.remove(websocket)
    except Exception:
        if websocket in active_websockets:
            active_websockets.remove(websocket)

# Static file serving
static_dir = os.path.join(os.path.dirname(__file__), "static")
if not os.path.exists(static_dir):
    os.makedirs(static_dir, exist_ok=True)

app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.get("/")
async def serve_index():
    index_file = os.path.join(static_dir, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return HTMLResponse("<h1>Binance USD-M Bot UI Loading...</h1>")

if __name__ == "__main__":
    import uvicorn
    try:
        port = int(os.environ.get("PORT", 8000))
    except (ValueError, TypeError):
        port = 8000
    host = os.environ.get("HOST", "0.0.0.0")
    uvicorn.run("app:app", host=host, port=port)
