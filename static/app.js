// Audio Synthesizer for lightweight native sounds without external assets
class SoundFX {
  constructor() {
    this.ctx = null;
    this.enabled = true;
  }
  _init() {
    if (!this.ctx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) this.ctx = new AudioCtx();
    }
  }
  beep(freq = 600, duration = 0.1, type = "sine") {
    if (!this.enabled) return;
    try {
      this._init();
      if (!this.ctx) return;
      const osc = this.ctx.createOscillator();
      const gain = this.ctx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, this.ctx.currentTime);
      gain.gain.setValueAtTime(0.08, this.ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, this.ctx.currentTime + duration);
      osc.connect(gain);
      gain.connect(this.ctx.destination);
      osc.start();
      osc.stop(this.ctx.currentTime + duration);
    } catch (e) {}
  }
  signalChime() {
    this.beep(880, 0.08, "triangle");
    setTimeout(() => this.beep(1174, 0.12, "triangle"), 90);
  }
  tradeChime() {
    this.beep(523, 0.08, "sine");
    setTimeout(() => this.beep(659, 0.08, "sine"), 80);
    setTimeout(() => this.beep(784, 0.14, "sine"), 160);
  }
}

const sfx = new SoundFX();

// State
let botState = {
  isRunning: true,
  isScanning: false,
  autoTrade: false,
  mode: "paper",
  capital: { wallet_balance: 1000.0, unrealized_pnl: 0.0 },
  signals: [],
  positions: [],
  history: [],
  config: {
    timeframe: "5m",
    risk_percent: 5.0,
    leverage: "auto",
    max_open_positions: 2,
    scan_interval_sec: 30
  }
};

let ws = null;

// DOM Elements
const elModeBadge = document.getElementById("modeBadge");
const elPowerBtn = document.getElementById("btnPower");
const elPowerText = document.getElementById("powerText");
const elBtnSound = document.getElementById("btnSound");
const elAutoSwitch = document.getElementById("autoTradeSwitch");
const elHudBalance = document.getElementById("hudBalanceVal");
const elHudPnl = document.getElementById("hudPnlBadge");
const elStatRisk = document.getElementById("statRiskVal");
const elStatLev = document.getElementById("statLevVal");
const elStatActive = document.getElementById("statActiveVal");
const elStatWin = document.getElementById("statWinVal");
const elBtnScan = document.getElementById("btnScan");
const elScanText = document.getElementById("scanText");

// Launch Controller Elements
const elAutoLaunchCard = document.getElementById("autoLaunchCard");
const elAutoStatusPill = document.getElementById("autoStatusPill");
const elAutoTfSelector = document.getElementById("autoTfSelector");
const elAutoPosSelector = document.getElementById("autoPosSelector");
const elBtnAutoLaunch = document.getElementById("btnAutoLaunch");
const elLaunchBtnIcon = document.getElementById("launchBtnIcon");
const elLaunchBtnText = document.getElementById("launchBtnText");
const elLaunchSubtext = document.getElementById("launchSubtext");
const elSummarySignalsCount = document.getElementById("summarySignalsCount");
const elSummaryTf = document.getElementById("summaryTf");

const elViewActive = document.getElementById("viewActive");
const elViewHistory = document.getElementById("viewHistory");
const elViewSettings = document.getElementById("viewSettings");
const elPositionsContainer = document.getElementById("positionsContainer");
const elHistoryContainer = document.getElementById("historyContainer");
const elPosSlotsCount = document.getElementById("posSlotsCount");
const elBadgeActive = document.getElementById("badgeActive");

// Settings Elements
const elModeSelector = document.getElementById("modeSelector");
const elInputRisk = document.getElementById("inputRisk");
const elRiskPreview = document.getElementById("riskPreview");
const elInputLev = document.getElementById("inputLev");
const elLevPreview = document.getElementById("levPreview");
const elInputMaxPos = document.getElementById("inputMaxPos");
const elMaxPosPreview = document.getElementById("maxPosPreview");
const elInputScanInt = document.getElementById("inputScanInt");
const elScanIntPreview = document.getElementById("scanIntPreview");
const elInputPaperBal = document.getElementById("inputPaperBal");
const elInputApiKey = document.getElementById("inputApiKey");
const elInputApiSecret = document.getElementById("inputApiSecret");
const elInputProxy = document.getElementById("inputProxy");
const elBtnSaveConfig = document.getElementById("btnSaveConfig");

// Toast
function showToast(msg) {
  const toast = document.getElementById("toast");
  const toastMsg = document.getElementById("toastMsg");
  toastMsg.textContent = msg;
  toast.classList.add("show");
  setTimeout(() => toast.classList.remove("show"), 2400);
}

// Navigation Tabs (Active Dashboard, Logs, Config)
document.querySelectorAll(".nav-item").forEach(item => {
  item.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach(i => i.classList.remove("active"));
    item.classList.add("active");

    const tab = item.dataset.tab;
    elViewActive.classList.toggle("active", tab === "Active");
    elViewHistory.classList.toggle("active", tab === "History");
    elViewSettings.classList.toggle("active", tab === "Settings");

    if (elAutoLaunchCard) {
      elAutoLaunchCard.style.display = (tab === "Active") ? "block" : "none";
    }
    window.scrollTo({ top: 0, behavior: "smooth" });

    if (tab === "History") loadHistory();
    if (navigator.vibrate) navigator.vibrate(20);
  });
});

// Sound Toggle
elBtnSound.addEventListener("click", () => {
  sfx.enabled = !sfx.enabled;
  elBtnSound.classList.toggle("active", sfx.enabled);
  showToast(sfx.enabled ? "Alert sounds ON" : "Alert sounds MUTED");
});

// Power Button (Start / Pause Bot)
elPowerBtn.addEventListener("click", async () => {
  try {
    const res = await fetch("/api/toggle_bot", { method: "POST" });
    const data = await res.json();
    botState.isRunning = data.is_running;
    updatePowerUI();
    showToast(botState.isRunning ? "Bot Engine RUNNING" : "Bot Engine PAUSED");
  } catch (e) {
    showToast("Error toggling bot");
  }
});

function updatePowerUI() {
  if (botState.isRunning) {
    elPowerBtn.className = "btn-power running";
    elPowerText.textContent = "LIVE";
  } else {
    elPowerBtn.className = "btn-power paused";
    elPowerText.textContent = "PAUSED";
  }
}

// Auto Trade Switch
elAutoSwitch.addEventListener("change", async () => {
  if (elAutoSwitch.checked) {
    await startAutoWithCurrentSettings();
  } else {
    await stopAutoTrading();
  }
});

// Auto-Launch Card Event Handlers
let selectedTf = "5m";
let selectedPos = 2;

elAutoTfSelector.querySelectorAll(".pill-opt").forEach(pill => {
  pill.addEventListener("click", async () => {
    selectedTf = pill.dataset.tf;
    elAutoTfSelector.querySelectorAll(".pill-opt").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    updateLaunchSubtext();

    if (botState.autoTrade) {
      // Apply immediately while running
      await startAutoWithCurrentSettings();
    } else {
      botState.config.timeframe = selectedTf;
      triggerScan();
    }
  });
});

elAutoPosSelector.querySelectorAll(".pill-opt").forEach(pill => {
  pill.addEventListener("click", async () => {
    selectedPos = parseInt(pill.dataset.pos);
    elAutoPosSelector.querySelectorAll(".pill-opt").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    updateLaunchSubtext();

    if (botState.autoTrade) {
      await startAutoWithCurrentSettings();
    }
  });
});

elBtnAutoLaunch.addEventListener("click", async () => {
  if (navigator.vibrate) navigator.vibrate(40);
  if (botState.autoTrade) {
    await stopAutoTrading();
  } else {
    await startAutoWithCurrentSettings();
  }
});

async function startAutoWithCurrentSettings() {
  try {
    const res = await fetch("/api/start_auto", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        timeframe: selectedTf,
        max_open_positions: selectedPos
      })
    });
    const data = await res.json();
    if (res.ok) {
      botState.autoTrade = true;
      botState.config.timeframe = selectedTf;
      botState.config.max_open_positions = selectedPos;
      sfx.tradeChime();
      updateAutoPilotUI();
      showToast(`⚡ Auto-Trade STARTED on ${selectedTf} (Max ${selectedPos} Pos)`);
    }
  } catch (e) {
    showToast("Failed to start auto trading");
  }
}

async function stopAutoTrading() {
  try {
    const res = await fetch("/api/stop_auto", { method: "POST" });
    const data = await res.json();
    if (res.ok) {
      botState.autoTrade = false;
      updateAutoPilotUI();
      showToast("Auto-Trading PAUSED");
    }
  } catch (e) {
    showToast("Failed to stop auto trading");
  }
}

function updateLaunchSubtext() {
  if (botState.autoTrade) {
    const openCount = botState.positions.length;
    elLaunchSubtext.textContent = `Running • ${openCount}/${selectedPos} positions filled • Scanning ${selectedTf}`;
  } else {
    elLaunchSubtext.textContent = `Auto scans 520+ pairs on ${selectedTf} • Max ${selectedPos} positions • 5% risk`;
  }
  if (elSummaryTf) elSummaryTf.textContent = selectedTf;
}

function updateAutoPilotUI() {
  elAutoSwitch.checked = botState.autoTrade;
  if (botState.autoTrade) {
    elAutoLaunchCard.classList.add("active-running");
    elAutoStatusPill.className = "launch-status-pill active";
    elAutoStatusPill.textContent = "ACTIVE";
    elBtnAutoLaunch.className = "btn-launch stop";
    elLaunchBtnIcon.textContent = "⏸";
    elLaunchBtnText.textContent = "STOP AUTO TRADING";
  } else {
    elAutoLaunchCard.classList.remove("active-running");
    elAutoStatusPill.className = "launch-status-pill off";
    elAutoStatusPill.textContent = "OFF";
    elBtnAutoLaunch.className = "btn-launch start";
    elLaunchBtnIcon.textContent = "🚀";
    elLaunchBtnText.textContent = "START AUTO TRADING";
  }
  updateLaunchSubtext();
}

// Manual Scan Button
elBtnScan.addEventListener("click", () => triggerScan());

async function triggerScan() {
  if (botState.isScanning) return;
  botState.isScanning = true;
  elBtnScan.classList.add("scanning");
  elScanText.textContent = "SCANNING";
  try {
    const res = await fetch("/api/scan", { method: "POST" });
    const data = await res.json();
    if (data.signals && data.signals.length > 0) {
      sfx.signalChime();
    }
    showToast(`Scan complete: ${data.count} signals (${data.duration}s)`);
  } catch (e) {
    showToast("Scan failed");
  } finally {
    botState.isScanning = false;
    elBtnScan.classList.remove("scanning");
    elScanText.textContent = "SCAN";
  }
}

// Settings Form Handlers
elInputRisk.addEventListener("input", (e) => {
  elRiskPreview.textContent = `${parseFloat(e.target.value).toFixed(1)}%`;
});

elInputLev.addEventListener("input", (e) => {
  const v = parseInt(e.target.value);
  elLevPreview.textContent = (v === 0) ? "Auto (Max)" : `${v}x`;
});

elInputMaxPos.addEventListener("input", (e) => {
  elMaxPosPreview.textContent = e.target.value;
});

elInputScanInt.addEventListener("input", (e) => {
  elScanIntPreview.textContent = `${e.target.value}s`;
});

elModeSelector.querySelectorAll(".mode-opt").forEach(opt => {
  opt.addEventListener("click", () => {
    elModeSelector.querySelectorAll(".mode-opt").forEach(o => o.classList.remove("active"));
    opt.classList.add("active");
  });
});

elBtnSaveConfig.addEventListener("click", async () => {
  const selectedMode = elModeSelector.querySelector(".mode-opt.active").dataset.mode;
  const rawLev = parseInt(elInputLev.value);
  const newConfig = {
    mode: selectedMode,
    risk_percent: parseFloat(elInputRisk.value),
    leverage: (rawLev === 0 || isNaN(rawLev)) ? "auto" : rawLev,
    max_open_positions: parseInt(elInputMaxPos.value),
    scan_interval_sec: parseInt(elInputScanInt.value),
    paper_balance: parseFloat(elInputPaperBal.value) || 1000.0,
    api_key: elInputApiKey.value.trim(),
    api_secret: elInputApiSecret.value.trim(),
    proxy: elInputProxy ? elInputProxy.value.trim() : "",
    timeframe: botState.config.timeframe,
    auto_trade: botState.autoTrade
  };

  try {
    const res = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(newConfig)
    });
    if (res.ok) {
      showToast("Settings saved successfully!");
      updateModeBadge(selectedMode);
    } else {
      showToast("Error saving settings");
    }
  } catch (e) {
    showToast("Failed to save settings");
  }
});

function updateModeBadge(mode) {
  elModeBadge.className = `mode-badge mode-${mode}`;
  elModeBadge.textContent = mode.toUpperCase();
}

// Render HUD
function updateHUD(capital, stats) {
  if (capital) {
    const wallet = capital.wallet_balance || 0;
    const unPnl = capital.unrealized_pnl || 0;
    elHudBalance.textContent = `$${wallet.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    
    const sign = unPnl >= 0 ? "+" : "-";
    elHudPnl.textContent = `${sign}$${Math.abs(unPnl).toFixed(2)}`;
    elHudPnl.className = `hud-pnl ${unPnl >= 0 ? 'pnl-pos' : 'pnl-neg'}`;
  }

  elStatRisk.textContent = `${botState.config.risk_percent || 5.0}%`;
  const levDisplay = (botState.config.leverage === "auto" || botState.config.leverage == 0)
    ? "Auto (Max)"
    : `${botState.config.leverage}x`;
  elStatLev.textContent = levDisplay;
  elStatActive.textContent = botState.positions.length;
  
  if (stats) {
    elStatWin.textContent = `${stats.win_rate || 0}%`;
    const histTrades = document.getElementById("histTradesVal");
    const histWins = document.getElementById("histWinsVal");
    const histRate = document.getElementById("histRateVal");
    const histPnl = document.getElementById("histPnlVal");
    if (histTrades) histTrades.textContent = stats.total_trades || 0;
    if (histWins) histWins.textContent = stats.wins || 0;
    if (histRate) histRate.textContent = `${stats.win_rate || 0}%`;
    if (histPnl) {
      const pnl = stats.total_pnl || 0;
      histPnl.textContent = `${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)}`;
      histPnl.style.color = pnl >= 0 ? 'var(--green)' : 'var(--red)';
    }
  }

  // Update positions badge
  if (botState.positions.length > 0) {
    elBadgeActive.style.display = "block";
    elBadgeActive.textContent = botState.positions.length;
  } else {
    elBadgeActive.style.display = "none";
  }
}

// 4-Candle Pattern Glyph Generator
function renderCandleGlyphs(colors) {
  return colors.map(c => `
    <div class="candle-bar ${c.toLowerCase()}">
      <div class="candle-wick"></div>
      <div class="candle-body"></div>
    </div>
  `).join("");
}

// Render Signals
function renderSignals(signals) {
  // Update botState and persist to localStorage
  botState.signals = signals;
  localStorage.setItem('signals', JSON.stringify(signals));
  botState.signals = signals || [];
  if (elSummarySignalsCount) elSummarySignalsCount.textContent = botState.signals.length;
  if (elSummaryTf) elSummaryTf.textContent = botState.config.timeframe || selectedTf;
  updateLaunchSubtext();

  const container = document.getElementById("signalsContainer");
  if (!container) return;

  if (!signals || signals.length === 0) {
    container.innerHTML = `
      <div class="empty-state">
        <svg class="empty-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <circle cx="12" cy="12" r="10"></circle>
          <path d="m16 12-4-4-4 4M12 8v8"></path>
        </svg>
        <div class="empty-title">No Matching Patterns</div>
        <div class="empty-desc">Waiting for R-G-G-G or G-R-R-R on ${botState.config.timeframe}</div>
      </div>
    `;
    return;
  }

  container.innerHTML = signals.map(s => {
    const isLong = s.signal === "LONG";
    const sideClass = isLong ? "badge-long" : "badge-short";
    const patternLabel = isLong ? "R-G-G-G (LONG)" : "G-R-R-R (SHORT)";
    
    return `
      <div class="signal-card" data-symbol="${s.symbol}">
        <div class="card-top">
          <div class="card-symbol-group">
            <span class="card-symbol">${s.symbol}</span>
            <span class="card-tf">${s.timeframe}</span>
          </div>
          <span class="badge-side ${sideClass}">
            ${isLong ? '▲ LONG' : '▼ SHORT'}
          </span>
        </div>

        <div class="candle-visualizer">
          <div class="candle-glyph-group">
            ${renderCandleGlyphs(s.colors)}
          </div>
          <span class="pattern-tag">${patternLabel}</span>
        </div>

        <div class="price-grid">
          <div class="price-item">
            <div class="price-lbl">ENTRY</div>
            <div class="price-val">$${formatPrice(s.entry_price)}</div>
          </div>
          <div class="price-item">
            <div class="price-lbl">SL (LAST ${isLong ? 'LOW' : 'HIGH'})</div>
            <div class="price-val sl">$${formatPrice(s.sl_price)}</div>
          </div>
          <div class="price-item">
            <div class="price-lbl">TP (1:1)</div>
            <div class="price-val tp">$${formatPrice(s.tp_price)}</div>
          </div>
        </div>

        <div class="card-bottom">
          <div class="risk-summary">
            Qty: <span class="risk-hl">${s.quantity}</span> | 
            Lev: <span class="risk-hl">${s.leverage || 'Auto'}x</span> | 
            Risk: <span class="risk-hl">$${s.actual_risk_dollars}</span> (${s.actual_risk_pct}%)
          </div>
          <button class="btn-trade ${s.status === 'EXECUTED' ? 'executed' : ''}" 
                  onclick="executeSignalTrade('${s.symbol}')"
                  ${s.status === 'EXECUTED' ? 'disabled' : ''}>
            ${s.status === 'EXECUTED' ? 'EXECUTED' : '⚡ TRADE'}
          </button>
        </div>
      </div>
    `;
  }).join("");
}

// Execute Trade Handler
window.executeSignalTrade = async function(symbol) {
  const sig = botState.signals.find(s => s.symbol === symbol);
  if (!sig) return;

  if (navigator.vibrate) navigator.vibrate(40);
  try {
    const res = await fetch("/api/trade", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        symbol: sig.symbol,
        signal: sig.signal,
        quantity: sig.quantity,
        entry_price: sig.entry_price,
        sl_price: sig.sl_price,
        tp_price: sig.tp_price,
        leverage: sig.leverage || "auto"
      })
    });
    const data = await res.json();
    if (res.ok && data.success) {
      sfx.tradeChime();
      sig.status = "EXECUTED";
      renderSignals(botState.signals);
      showToast(`Executed ${sig.signal} on ${symbol}!`);
    } else {
      showToast(data.detail || "Trade failed");
    }
  } catch (e) {
    showToast("Execution error");
  }
};

// Render Active Positions
function renderPositions(positions) {
  botState.positions = positions || [];
  if (elPosSlotsCount) {
    elPosSlotsCount.textContent = `${botState.positions.length} / ${botState.config.max_open_positions || selectedPos}`;
  }
  updateLaunchSubtext();

  if (!positions || positions.length === 0) {
    elPositionsContainer.innerHTML = `
      <div class="empty-state">
        <svg class="empty-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"></polygon>
        </svg>
        <div class="empty-title">No Open Positions</div>
        <div class="empty-desc">Auto-pilot is active: scanning 520+ pairs (multithreaded) for patterns with last candle range ≥ 1%</div>
      </div>
    `;
    return;
  }

  elPositionsContainer.innerHTML = positions.map(p => {
    const isLong = p.side === "LONG";
    const pnl = p.unrealized_pnl || 0;
    const pnlPct = p.pnl_pct || 0;
    const isPos = pnl >= 0;

    // SL/TP Progress Marker
    let markerLeft = 50;
    if (p.sl_price && p.tp_price && p.current_price) {
      const min = Math.min(p.sl_price, p.tp_price);
      const max = Math.max(p.sl_price, p.tp_price);
      if (max > min) {
        markerLeft = Math.max(0, Math.min(100, ((p.current_price - min) / (max - min)) * 100));
      }
    }

    return `
      <div class="position-card">
        <div class="pos-header">
          <div>
            <div style="display:flex; align-items:center; gap:6px;">
              <span class="card-symbol">${p.symbol}</span>
              <span class="badge-side ${isLong ? 'badge-long' : 'badge-short'}">${p.side} ${p.leverage}x</span>
            </div>
            <div style="font-size:11px; color:var(--text-muted); margin-top:3px;">
              Qty: ${p.quantity} | Margin: $${p.margin || (p.notional / p.leverage).toFixed(2)}
            </div>
          </div>
          <div class="pos-pnl">
            <div class="pos-pnl-val" style="color: ${isPos ? 'var(--green)' : 'var(--red)'};">
              ${isPos ? '+' : ''}$${pnl.toFixed(2)}
            </div>
            <div class="pos-pnl-pct" style="color: ${isPos ? 'var(--green)' : 'var(--red)'};">
              ${isPos ? '+' : ''}${pnlPct.toFixed(2)}%
            </div>
          </div>
        </div>

        <div class="price-grid" style="margin-bottom:0;">
          <div class="price-item">
            <div class="price-lbl">ENTRY</div>
            <div class="price-val">$${formatPrice(p.entry_price)}</div>
          </div>
          <div class="price-item">
            <div class="price-lbl">MARK</div>
            <div class="price-val">$${formatPrice(p.current_price)}</div>
          </div>
          <div class="price-item">
            <div class="price-lbl">${isLong ? 'TP' : 'SL'}</div>
            <div class="price-val ${isLong ? 'tp' : 'sl'}">$${formatPrice(p.tp_price || p.entry_price)}</div>
          </div>
        </div>

        <div class="bracket-bar">
          <div class="bracket-marker" style="left: ${markerLeft}%;"></div>
        </div>

        <div class="pos-footer">
          <div style="font-size:10px; color:var(--text-muted);">
            SL: $${formatPrice(p.sl_price || 0)} | TP: $${formatPrice(p.tp_price || 0)}
          </div>
          <button class="btn-close" onclick="closePosition('${p.symbol}')">CLOSE</button>
        </div>
      </div>
    `;
  }).join("");
}

// Close Position Handler
window.closePosition = async function(symbol) {
  if (navigator.vibrate) navigator.vibrate(30);
  try {
    const res = await fetch("/api/close", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol })
    });
    const data = await res.json();
    if (res.ok && data.success) {
      showToast(`Closed ${symbol} position`);
    } else {
      showToast("Failed to close");
    }
  } catch (e) {
    showToast("Error closing position");
  }
};

// Load and Render History
async function loadHistory() {
  try {
    const res = await fetch("/api/history");
    const history = await res.json();
    renderHistory(history);
  } catch (e) {}
}

function renderHistory(items) {
  if (!items || items.length === 0) {
    elHistoryContainer.innerHTML = `
      <div class="empty-state">
        <svg class="empty-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <circle cx="12" cy="12" r="10"></circle>
          <polyline points="12 6 12 12 16 14"></polyline>
        </svg>
        <div class="empty-title">No Closed Trades Yet</div>
        <div class="empty-desc">Completed trades and realized PnL will appear here</div>
      </div>
    `;
    return;
  }

  elHistoryContainer.innerHTML = items.slice().reverse().map(h => {
    const pnl = h.realized_pnl || h.pnl || 0;
    const isWin = pnl > 0;
    return `
      <div class="history-item">
        <div>
          <div style="display:flex; align-items:center; gap:6px;">
            <span style="font-weight:800; font-size:13px; color:#fff;">${h.symbol}</span>
            <span class="badge-side ${h.side === 'LONG' ? 'badge-long' : 'badge-short'}" style="padding:1px 6px; font-size:9px;">
              ${h.side}
            </span>
          </div>
          <div style="font-size:10px; color:var(--text-muted); margin-top:2px;">
            Exit: $${formatPrice(h.exit_price || 0)} (${h.status || h.outcome || 'CLOSED'})
          </div>
        </div>
        <div style="text-align:right;">
          <div style="font-size:14px; font-weight:800; color: ${isWin ? 'var(--green)' : 'var(--red)'};">
            ${isWin ? '+' : ''}$${pnl.toFixed(2)}
          </div>
        </div>
      </div>
    `;
  }).join("");
}

function formatPrice(val) {
  if (!val && val !== 0) return "-";
  if (val >= 100) return val.toFixed(2);
  if (val >= 1) return val.toFixed(4);
  return val.toFixed(6);
}

// WebSocket Connection
function connectWebSocket() {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${protocol}//${window.location.host}/ws`;
  
  ws = new WebSocket(wsUrl);

  ws.onopen = () => {
    console.log("WebSocket connected");
  };

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      handleWsMessage(msg);
    } catch (e) {}
  };

  ws.onclose = () => {
    setTimeout(connectWebSocket, 2000);
  };
}

function handleWsMessage(msg) {
  switch (msg.type) {
    case "init":
      applyInitialStatus(msg.data);
      break;
    case "status_changed":
      botState.isRunning = msg.data.is_running;
      updatePowerUI();
      break;
    case "scan_completed":
      renderSignals(msg.data.signals || []);
      updateHUD(botState.capital, botState.stats);
      break;
    case "market_tick":
      if (msg.data.capital) botState.capital = msg.data.capital;
      renderPositions(msg.data.positions || []);
      updateHUD(msg.data.capital, botState.stats);
      break;
    case "trade_executed":
      sfx.tradeChime();
      showToast(`Trade placed for ${msg.data.symbol}!`);
      break;
    case "position_exit":
      showToast(`${msg.data.symbol} hit ${msg.data.outcome} ($${msg.data.pnl})`);
      break;
    case "config_updated":
      botState.config = msg.data;
      botState.autoTrade = msg.data.auto_trade;
      updateAutoPilotUI();
      updateModeBadge(msg.data.mode);
      break;
    case "auto_trade_started":
      botState.autoTrade = true;
      botState.config = msg.data.config;
      updateAutoPilotUI();
      break;
    case "auto_trade_stopped":
      botState.autoTrade = false;
      botState.config = msg.data.config;
      updateAutoPilotUI();
      break;
  }
}

function applyInitialStatus(data) {
  botState.isRunning = data.is_running;
  botState.mode = data.mode;
  botState.autoTrade = data.auto_trade;
  botState.capital = data.capital;
  botState.stats = data.stats;
  botState.config = data.config;

  selectedTf = data.config.timeframe || "5m";
  selectedPos = data.config.max_open_positions || 2;

  updatePowerUI();
  updateModeBadge(data.mode);
  
  // Highlight Auto Launch Pills
  if (elAutoTfSelector) {
    elAutoTfSelector.querySelectorAll(".pill-opt").forEach(p => {
      p.classList.toggle("active", p.dataset.tf === selectedTf);
    });
  }
  if (elAutoPosSelector) {
    elAutoPosSelector.querySelectorAll(".pill-opt").forEach(p => {
      p.classList.toggle("active", parseInt(p.dataset.pos) === selectedPos);
    });
  }

  updateAutoPilotUI();

  // Populate settings form
  elInputRisk.value = data.config.risk_percent || 5;
  elRiskPreview.textContent = `${data.config.risk_percent || 5}%`;
  const isAutoLev = (data.config.leverage === "auto" || data.config.leverage == 0);
  elInputLev.value = isAutoLev ? 0 : data.config.leverage;
  elLevPreview.textContent = isAutoLev ? "Auto (Max)" : `${data.config.leverage}x`;
  elInputMaxPos.value = data.config.max_open_positions || 2;
  elMaxPosPreview.textContent = data.config.max_open_positions || 2;
  elInputScanInt.value = data.config.scan_interval_sec || 30;
  elScanIntPreview.textContent = `${data.config.scan_interval_sec || 30}s`;
  if (elInputProxy && data.config && data.config.proxy) {
    elInputProxy.value = data.config.proxy;
  }

  elModeSelector.querySelectorAll(".mode-opt").forEach(o => {
    o.classList.toggle("active", o.dataset.mode === data.mode);
  });

  updateHUD(data.capital, data.stats);
  renderSignals(data.signals || []);
  renderPositions(data.positions || []);
}

// Initial fetch
async function initApp() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    applyInitialStatus(data);
  } catch (e) {}
  connectWebSocket();
}

// Merge stored signals from previous session to preserve TP/SL across reload
function mergeStoredSignals(fetched) {
  try {
    const stored = JSON.parse(localStorage.getItem('signals') || '[]');
    const map = new Map(stored.map(s => [s.symbol, s]));
    return fetched.map(sig => {
      const storedSig = map.get(sig.symbol);
      if (storedSig && storedSig.tp_price && storedSig.sl_price) {
        // Preserve TP/SL if present in stored version
        sig.tp_price = storedSig.tp_price;
        sig.sl_price = storedSig.sl_price;
      }
      return sig;
    });
  } catch (_) { return fetched; }
}

async function initApp() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    // Preserve TP/SL from previous page load
    if (data.signals) data.signals = mergeStoredSignals(data.signals);
    applyInitialStatus(data);
  } catch (e) {}
  connectWebSocket();
}

window.addEventListener("DOMContentLoaded", initApp);

