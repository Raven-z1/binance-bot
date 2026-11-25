import math
from typing import Dict, Any, List, Optional, Tuple

# Stop loss distance from entry price, in percent.
# Take profit uses RR_RATIO times the SL distance on the other side (1:1.3 R:R).
SL_DISTANCE_PCT = 1.0
RR_RATIO = 1.3
RR_LABEL = f"1:{RR_RATIO:g}"

# Minimum required distance (%) between entry price and the 4th closed candle's
# wick (low for LONG, high for SHORT) to filter out narrow-range setups.
MIN_WICK_DISTANCE_PCT = 1.0

def round_to_step(value: float, step: float) -> float:
    """Rounds down a value to the nearest step size."""
    if step <= 0:
        return value
    precision = max(0, int(round(-math.log10(step)))) if step < 1 else 0
    stepped = math.floor(value / step) * step
    return round(stepped, precision)

def round_to_tick(value: float, tick: float) -> float:
    """Rounds a price to the nearest tick size."""
    if tick <= 0:
        return value
    precision = max(0, int(round(-math.log10(tick)))) if tick < 1 else 0
    ticked = round(value / tick) * tick
    return round(ticked, precision)

def format_price(value: float, tick: float) -> str:
    """Formats a price to exact decimal string matching tickSize without scientific notation."""
    if tick <= 0:
        return f"{value:.8f}".rstrip("0").rstrip(".")
    precision = max(0, int(round(-math.log10(tick)))) if tick < 1 else 0
    ticked = round(value / tick) * tick
    return f"{ticked:.{precision}f}"

def format_qty(value: float, step: float) -> str:
    """Formats a quantity to exact decimal string matching stepSize without scientific notation."""
    if step <= 0:
        return f"{value:.8f}".rstrip("0").rstrip(".")
    precision = max(0, int(round(-math.log10(step)))) if step < 1 else 0
    stepped = math.floor(value / step) * step
    return f"{stepped:.{precision}f}"

def analyze_candles(klines: List[Any]) -> Optional[Dict[str, Any]]:
    """
    Analyzes kline data for the 4-candle pattern.
    Requires at least 5 candles: index -5 to -2 are the last 4 CLOSED candles,
    and index -1 is the current unclosed candle.
    
    Returns pattern analysis dict or None.
    """
    if not klines or len(klines) < 5:
        return None

    # Get last 4 CLOSED candles (excluding current opening candle at klines[-1])
    closed_candles = klines[-5:-1]
    current_candle = klines[-1]
    current_price = float(current_candle[4]) # current ticking close price

    candle_details = []
    colors = []
    
    for c in closed_candles:
        o = float(c[1])
        h = float(c[2])
        l = float(c[3])
        cl = float(c[4])
        v = float(c[5])
        c_time = int(c[6])
        
        color = "GREEN" if cl > o else ("RED" if cl < o else "DOJI")
        colors.append(color)
        candle_details.append({
            "open": o,
            "high": h,
            "low": l,
            "close": cl,
            "volume": v,
            "color": color,
            "close_time": c_time
        })

    last_closed = candle_details[-1]
    
    last_open = last_closed["open"]
    last_close = last_closed["close"]
    candle_range_pct = (abs(last_close - last_open) / last_open * 100.0) if last_open > 0 else 0.0

    entry_price = current_price

    if colors == ["GREEN", "RED", "RED", "RED"]:
        signal_side = "LONG"
        wick_dist = last_closed["high"] - entry_price
        # SL sits a fixed distance ABOVE entry
        sl_price = entry_price * (1.0 + SL_DISTANCE_PCT / 100.0)
        risk_dist = sl_price - entry_price
        tp_price = entry_price - (risk_dist * RR_RATIO)
        if tp_price <= 0:
            return None
    elif colors == ["RED", "GREEN", "GREEN", "GREEN"]:
        signal_side = "SHORT"
        wick_dist = entry_price - last_closed["low"]
        # SL sits a fixed distance BELOW entry
        sl_price = entry_price * (1.0 - SL_DISTANCE_PCT / 100.0)
        risk_dist = entry_price - sl_price
        tp_price = entry_price + (risk_dist * RR_RATIO)
    else:
        return None

    if entry_price <= 0:
        return None

    wick_dist_pct = (wick_dist / entry_price) * 100.0
    if wick_dist_pct < MIN_WICK_DISTANCE_PCT:
        return None  # Reject narrow setups: entry to 4th candle wick must be >= 1%

    risk_pct = (risk_dist / entry_price) * 100.0
    if risk_pct <= 0:
        return None  # Guard against a zero/negative SL distance

    return {
        "signal": signal_side,
        "entry_price": entry_price,
        "sl_price": sl_price,
        "tp_price": tp_price,
        "risk_dist": risk_dist,
        "risk_pct": risk_pct,
        "candle_range_pct": round(candle_range_pct, 2),
        "ratio": RR_LABEL,
        "colors": colors,
        "candle_details": candle_details,
        "last_closed_low": last_closed["low"],
        "last_closed_high": last_closed["high"]
    }

def calculate_position_size(
    capital: float,
    risk_percent: float,
    entry_price: float,
    sl_price: float,
    symbol_filters: Dict[str, Any],
    leverage: int = 10
) -> Dict[str, Any]:
    """
    Calculates position size based on 5% capital risk formula:
    Risk Amount = Capital * (risk_percent / 100)
    Risk per unit = abs(entry - SL)
    Base Qty = Risk Amount / Risk per unit
    
    Adjusts for stepSize, minQty, maxQty, minNotional, and max account leverage.
    """
    step_size = float(symbol_filters.get("stepSize", 0.001))
    tick_size = float(symbol_filters.get("tickSize", 0.01))
    min_qty = float(symbol_filters.get("minQty", 0.001))
    max_qty = float(symbol_filters.get("maxQty", 1000000.0))
    min_notional = float(symbol_filters.get("minNotional", 5.0))

    risk_per_unit = abs(entry_price - sl_price)
    if risk_per_unit <= 0 or capital <= 0 or entry_price <= 0:
        return {"valid": False, "error": "Invalid price or capital"}

    # 5. Risk Amount = 5% of total capital
    risk_amount = capital * (risk_percent / 100.0)
    raw_qty = risk_amount / risk_per_unit

    # Safety limit: required margin must not exceed capital * 0.95
    # Required Margin = (qty * entry_price) / leverage
    max_notional_by_margin = capital * leverage * 0.95
    max_qty_by_margin = max_notional_by_margin / entry_price
    
    target_qty = min(raw_qty, max_qty_by_margin)
    target_qty = min(target_qty, max_qty)

    # Round down to stepSize
    final_qty = round_to_step(target_qty, step_size)
    formatted_sl = round_to_tick(sl_price, tick_size)
    # Recompute TP based on formatted SL for exact RR_RATIO (1:1.3) match
    exact_risk_dist = abs(entry_price - formatted_sl)
    if entry_price > formatted_sl: # LONG
        formatted_tp = round_to_tick(entry_price + exact_risk_dist * RR_RATIO, tick_size)
    else: # SHORT
        formatted_tp = round_to_tick(entry_price - exact_risk_dist * RR_RATIO, tick_size)

    if formatted_tp <= 0:
        return {"valid": False, "error": "Invalid take profit price"}

    notional = final_qty * entry_price
    required_margin = notional / leverage if leverage > 0 else notional
    actual_risk_dollars = final_qty * exact_risk_dist
    actual_risk_pct = (actual_risk_dollars / capital) * 100.0 if capital > 0 else 0.0

    if final_qty < min_qty:
        return {
            "valid": False,
            "error": f"Quantity {final_qty} is below minQty {min_qty}. Capital too small or SL too wide."
        }

    if notional < min_notional:
        return {
            "valid": False,
            "error": f"Order notional ${notional:.2f} is below minNotional ${min_notional:.2f}."
        }

    return {
        "valid": True,
        "quantity": final_qty,
        "entry_price": round_to_tick(entry_price, tick_size),
        "sl_price": formatted_sl,
        "tp_price": formatted_tp,
        "notional": round(notional, 2),
        "required_margin": round(required_margin, 2),
        "risk_amount": round(risk_amount, 2),
        "actual_risk_dollars": round(actual_risk_dollars, 2),
        "actual_risk_pct": round(actual_risk_pct, 2),
        "leverage": leverage
    }
