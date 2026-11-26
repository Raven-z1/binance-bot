import json
import logging
import math
import os
from typing import Dict, Any, Optional

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logger = logging.getLogger("config")

CONFIG_FILE = os.environ.get("CONFIG_PATH", "config.json")

DEFAULT_CONFIG: Dict[str, Any] = {
    "api_key": "",
    "api_secret": "",
    "mode": "paper",            # "paper" | "testnet" | "live"
    "timeframe": "5m",          # Default 5m
    "risk_percent": 5.0,        # 5% risk of total capital per trade
    "rr_ratio": 1.0,            # Risk/Reward ratio (e.g. 1.0 = 1:1, 2.0 = 1:2)
    "leverage": "auto",         # Auto based on max supported per symbol (e.g. BTC 125x, ETH 100x)
    "auto_trade": False,        # If true, bot automatically executes on new signals
    "max_open_positions": 2,    # Default 2 concurrent open positions
    "scan_interval_sec": 45,    # Seconds between automated scans (balanced for Binance rate limits)
    "paper_balance": 1000.0,    # Simulated starting capital (USDT)
    "sound_alerts": True,
    "proxy": "",                # HTTP / HTTPS / SOCKS5 proxy URL
}

def _parse_rr_ratio(value: Any) -> Optional[float]:
    """Parse an RR ratio from a number or 'risk:reward' string (e.g. '2.0' or '1:2')."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        if ":" in raw:
            parts = raw.split(":")
            if len(parts) != 2:
                return None
            risk_part = float(parts[0].strip())
            reward_part = float(parts[1].strip())
            if risk_part <= 0 or reward_part <= 0:
                return None
            parsed = reward_part / risk_part
        else:
            parsed = float(raw)
        if not math.isfinite(parsed) or parsed <= 0:
            return None
        return parsed
    except (ValueError, TypeError):
        return None

def _apply_env_overrides(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Override configuration values with environment variables if present."""
    # API credentials
    if os.environ.get("BINANCE_API_KEY"):
        cfg["api_key"] = os.environ["BINANCE_API_KEY"]
    elif os.environ.get("API_KEY"):
        cfg["api_key"] = os.environ["API_KEY"]

    if os.environ.get("BINANCE_API_SECRET"):
        cfg["api_secret"] = os.environ["BINANCE_API_SECRET"]
    elif os.environ.get("API_SECRET"):
        cfg["api_secret"] = os.environ["API_SECRET"]

    # Bot mode: paper / testnet / live
    mode = os.environ.get("BOT_MODE") or os.environ.get("BINANCE_MODE") or os.environ.get("MODE")
    if mode:
        cfg["mode"] = mode.lower()

    # Timeframe
    timeframe = os.environ.get("TIMEFRAME")
    if timeframe:
        cfg["timeframe"] = timeframe

    # Risk percent
    if "RISK_PERCENT" in os.environ:
        try:
            cfg["risk_percent"] = float(os.environ["RISK_PERCENT"])
        except ValueError:
            pass

    # Risk/Reward ratio (e.g. 1.0, 2.0, or "1:2")
    rr_env = os.environ.get("RR_RATIO") or os.environ.get("RISK_REWARD_RATIO")
    if rr_env is not None:
        parsed_rr = _parse_rr_ratio(rr_env)
        if parsed_rr is not None:
            cfg["rr_ratio"] = parsed_rr

    # Leverage (auto or integer)
    if "LEVERAGE" in os.environ:
        lev_val = str(os.environ["LEVERAGE"]).strip()
        if lev_val.lower() == "auto":
            cfg["leverage"] = "auto"
        else:
            try:
                cfg["leverage"] = int(lev_val)
            except ValueError:
                cfg["leverage"] = "auto"

    # Auto trade
    if "AUTO_TRADE" in os.environ:
        cfg["auto_trade"] = os.environ["AUTO_TRADE"].strip().lower() in ("true", "1", "yes", "on")

    # Max open positions
    if "MAX_OPEN_POSITIONS" in os.environ:
        try:
            cfg["max_open_positions"] = int(os.environ["MAX_OPEN_POSITIONS"])
        except ValueError:
            pass

    # Scan interval sec
    if "SCAN_INTERVAL_SEC" in os.environ:
        try:
            cfg["scan_interval_sec"] = int(os.environ["SCAN_INTERVAL_SEC"])
        except ValueError:
            pass

    # Paper balance
    if "PAPER_BALANCE" in os.environ:
        try:
            cfg["paper_balance"] = float(os.environ["PAPER_BALANCE"])
        except ValueError:
            pass

    # Sound alerts
    if "SOUND_ALERTS" in os.environ:
        cfg["sound_alerts"] = os.environ["SOUND_ALERTS"].strip().lower() in ("true", "1", "yes", "on")

    # Proxy URL (HTTP/HTTPS/SOCKS5)
    proxy = os.environ.get("BINANCE_PROXY") or os.environ.get("PROXY_URL") or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    if proxy:
        cfg["proxy"] = proxy.strip()

    normalized_rr = _parse_rr_ratio(cfg.get("rr_ratio"))
    cfg["rr_ratio"] = normalized_rr if normalized_rr is not None else DEFAULT_CONFIG["rr_ratio"]

    return cfg

def load_config() -> Dict[str, Any]:
    """Load configuration from config.json (if present) and merge with environment variables."""
    config = DEFAULT_CONFIG.copy()
    config_file = os.environ.get("CONFIG_PATH", CONFIG_FILE)
    if os.path.exists(config_file):
        try:
            with open(config_file, "r") as f:
                user_conf = json.load(f)
                config.update(user_conf)
        except Exception as e:
            logger.warning(f"Could not parse {config_file}: {e}")
    # Environment variables take precedence if provided
    config = _apply_env_overrides(config)
    return config

def save_config(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Save configuration to config.json and update current configuration."""
    current = load_config()
    filtered = {k: v for k, v in config_data.items() if k not in ("api_key", "api_secret") or v}
    current.update(filtered)
    current = _apply_env_overrides(current)
    config_file = os.environ.get("CONFIG_PATH", CONFIG_FILE)
    try:
        to_save = {k: v for k, v in current.items() if k not in ("api_key", "api_secret")}
        with open(config_file, "w") as f:
            json.dump(to_save, f, indent=2)
    except Exception as e:
        logger.warning(f"Could not persist config to {config_file}: {e}")
    return current
