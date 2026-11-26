import math
from typing import Dict, Any, List, Optional, Tuple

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

def analyze_candles(klines: List[Any], rr_ratio: float = 1.0, max_body_ratio: float = 3.0) -> Optional[Dict[str, Any]]:
    """
    Analyzes kline data for the 2-candle body reversal pattern.
    Requires at least 3 candles: index -3 and -2 are the last 2 CLOSED candles,
    and index -1 is the current unclosed candle.

    - LONG: 1st closed candle is RED with body >= 1% of its open, and 2nd closed
      candle is GREEN with body larger than 1st and <= max_body_ratio * 1st (default 3x).
      SL = 2nd candle low.
    - SHORT: 1st closed candle is GREEN with body >= 1% of its open, and 2nd closed
      candle is RED with body larger than 1st and <= max_body_ratio * 1st (default 3x).
      SL = 2nd candle high.
    - TP is calculated from entry-to-SL distance multiplied by rr_ratio.

    Returns pattern analysis dict or None.
    """
    if not klines or len(klines) < 3:
        return None
    if not math.isfinite(rr_ratio) or rr_ratio <= 0:
        rr_ratio = 1.0

    # Get last 2 CLOSED candles (excluding current opening candle at klines[-1])
    closed_candles = klines[-3:-1]
    current_candle = klines[-1]
    current_price = float(current_candle[4])  # current ticking close price
    if not math.isfinite(current_price) or current_price <= 0:
        return None

    candle_details = []
    colors = []

    for c in closed_candles:
        o = float(c[1])
        h = float(c[2])
        l = float(c[3])
        cl = float(c[4])
        v = float(c[5])
        c_time = int(c[6])

        if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(l) and math.isfinite(cl)):
            return None
        if o <= 0 or h <= 0 or l <= 0 or cl <= 0:
            return None

        color = "GREEN" if cl > o else ("RED" if cl < o else "DOJI")
        body_size = abs(cl - o)
        body_pct = (body_size / o) * 100.0
        colors.append(color)
        candle_details.append({
            "open": o,
            "high": h,
            "low": l,
            "close": cl,
            "volume": v,
            "color": color,
            "body_size": body_size,
            "body_pct": body_pct,
            "close_time": c_time
        })

    first_candle = candle_details[0]
    last_closed = candle_details[1]

    # 1st closed candle must have at least 1% body size
    if first_candle["body_pct"] + 1e-9 < 1.0:
        return None

    # 2nd closed candle body must be > 1st closed candle body and <= max_body_ratio * 1st body (default 3x)
    rel_tol = 1e-12 * max(first_candle["open"], last_closed["open"])
    if last_closed["body_size"] <= first_candle["body_size"] + rel_tol:
        return None
    if math.isfinite(max_body_ratio) and max_body_ratio > 1.0:
        if last_closed["body_size"] > (first_candle["body_size"] * max_body_ratio) + rel_tol:
            return None

    entry_price = current_price

    if colors == ["RED", "GREEN"]:
        signal_side = "LONG"
        sl_price = last_closed["low"]
        risk_dist = entry_price - sl_price
        if risk_dist <= 0:
            return None  # Price at or below SL
        tp_price = entry_price + (risk_dist * rr_ratio)
    elif colors == ["GREEN", "RED"]:
        signal_side = "SHORT"
        sl_price = last_closed["high"]
        risk_dist = sl_price - entry_price
        if risk_dist <= 0:
            return None  # Price at or above SL
        tp_price = entry_price - (risk_dist * rr_ratio)
        if tp_price <= 0:
            return None
    else:
        return None

    risk_pct = (risk_dist / entry_price) * 100.0

    return {
        "signal": signal_side,
        "entry_price": entry_price,
        "sl_price": sl_price,
        "tp_price": tp_price,
        "risk_dist": risk_dist,
        "risk_pct": risk_pct,
        "candle_range_pct": round(first_candle["body_pct"], 2),
        "first_body_pct": round(first_candle["body_pct"], 2),
        "second_body_pct": round(last_closed["body_pct"], 2),
        "ratio": f"1:{rr_ratio:g}",
        "rr_ratio": rr_ratio,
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
    leverage: int = 10,
    rr_ratio: float = 1.0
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

    if not math.isfinite(rr_ratio) or rr_ratio <= 0:
        rr_ratio = 1.0

    # Round down to stepSize
    final_qty = round_to_step(target_qty, step_size)
    formatted_entry = round_to_tick(entry_price, tick_size)
    formatted_sl = round_to_tick(sl_price, tick_size)
    # Recompute TP based on formatted SL for exact RR ratio match
    exact_risk_dist = abs(formatted_entry - formatted_sl)
    if exact_risk_dist <= 0:
        return {"valid": False, "error": "SL too close to entry price after tick rounding."}
    reward_dist = exact_risk_dist * rr_ratio
    if formatted_entry > formatted_sl: # LONG
        formatted_tp = round_to_tick(formatted_entry + reward_dist, tick_size)
        if formatted_tp <= formatted_entry:
            return {"valid": False, "error": "Calculated TP is not above entry price."}
    else: # SHORT
        formatted_tp = round_to_tick(formatted_entry - reward_dist, tick_size)
        if formatted_tp <= 0 or formatted_tp >= formatted_entry:
            return {"valid": False, "error": "Calculated TP price is <= 0 or not below entry."}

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
        "entry_price": formatted_entry,
        "sl_price": formatted_sl,
        "tp_price": formatted_tp,
        "notional": round(notional, 2),
        "required_margin": round(required_margin, 2),
        "risk_amount": round(risk_amount, 2),
        "actual_risk_dollars": round(actual_risk_dollars, 2),
        "actual_risk_pct": round(actual_risk_pct, 2),
        "leverage": leverage
    }
