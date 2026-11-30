"""Institutional 60 FPS HTML5 Canvas + SSE UI for the DOPPEL v4 Live Ops Command Center."""

from __future__ import annotations

COMMAND_CENTER_HTML: bytes = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>DOPPEL v4 // Institutional Command Center</title>
<style>
  :root {
    --bg:#05080d; --bg2:#090f18; --panel:#0c131f; --panel2:#111a2a; --border:#1c283b; --border2:#26364f;
    --text:#e6edf6; --muted:#7b8ba3; --dim:#4c5b73; --cyan:#38bdf8; --emerald:#10b981;
    --amber:#f59e0b; --red:#ef4444; --purple:#a78bfa;
  }
  * { box-sizing:border-box; }
  html, body { margin:0; padding:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,'Inter',system-ui,sans-serif; font-size:12px; -webkit-font-smoothing:antialiased; }
  body.halted-chrome { box-shadow: inset 0 0 0 4px var(--red); }
  .mono { font-family:ui-monospace,SFMono-Regular,'SF Mono',Menlo,monospace; font-variant-numeric:tabular-nums; }
  .wrap { max-width:1680px; margin:0 auto; padding:14px 18px 24px; }

  /* Stale Data Watermark */
  #stale-banner { display:none; position:fixed; inset:0; pointer-events:none; z-index:90; place-items:center; background:#05080d88; backdrop-filter:blur(1px); }
  #stale-banner span { font-size:42px; font-weight:800; letter-spacing:8px; color:#f59e0b88; border:2px solid #f59e0b66; padding:14px 32px; border-radius:10px; }

  /* Top Cockpit Strip */
  .topbar { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px; padding:10px 14px; background:var(--panel); border:1px solid var(--border); border-radius:10px; margin-bottom:14px; }
  .brand { display:flex; align-items:center; gap:11px; }
  .logo { width:34px; height:34px; border-radius:8px; background:linear-gradient(135deg,#0ea5e9,#6366f1); display:grid; place-items:center; font-weight:800; font-size:14px; color:#fff; box-shadow:0 0 18px #38bdf833; }
  .brand-title { font-size:15px; font-weight:700; letter-spacing:0.3px; display:flex; align-items:center; gap:8px; }
  .brand-sub { font-size:11px; color:var(--muted); margin-top:2px; display:flex; align-items:center; gap:10px; }
  .pulse { width:7px; height:7px; border-radius:50%; background:var(--emerald); display:inline-block; box-shadow:0 0 8px var(--emerald); animation:pulse 1.8s infinite; }
  @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:.35} }

  .controls { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .pill { display:inline-flex; align-items:center; gap:6px; padding:5px 10px; border-radius:999px; font-size:10.5px; font-weight:700; letter-spacing:0.5px; text-transform:uppercase; }
  .pill-ok { background:#10b9811c; color:var(--emerald); border:1px solid #10b98144; }
  .pill-warn { background:#f59e0b1c; color:var(--amber); border:1px solid #f59e0b44; }
  .pill-kill { background:#ef444426; color:var(--red); border:1px solid #ef444466; }
  .pill-cyan { background:#38bdf818; color:var(--cyan); border:1px solid #38bdf844; }
  .pill-purple { background:#a78bfa1a; color:var(--purple); border:1px solid #a78bfa44; }

  .btn { border:1px solid var(--border2); background:var(--panel2); color:var(--text); border-radius:7px; padding:7px 12px; font-size:11.5px; font-weight:600; cursor:pointer; display:inline-flex; align-items:center; gap:6px; transition:all .12s; }
  .btn:hover { border-color:var(--cyan); color:#fff; }
  .kbd { font-size:10px; padding:1px 5px; border-radius:4px; background:#05080d; border:1px solid var(--border2); color:var(--muted); }

  /* Hold-to-Kill Fitts's Law Button */
  .kill-btn { position:relative; overflow:hidden; border:1px solid #ef444488; background:#3b0d12; color:#fecaca; border-radius:7px; padding:7px 14px; font-size:11.5px; font-weight:800; letter-spacing:0.4px; cursor:pointer; user-select:none; }
  .kill-btn .fill { position:absolute; inset:0; width:0%; background:var(--red); transition:none; z-index:0; }
  .kill-btn span { position:relative; z-index:1; }

  /* KPI Strip */
  .kpis { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:12px; margin-bottom:14px; }
  @media (max-width:1200px) { .kpis { grid-template-columns:repeat(2,minmax(0,1fr)); } }
  .kpi { background:var(--panel); border:1px solid var(--border); border-radius:9px; padding:12px 14px; contain:layout style paint; }
  .kpi .lbl { font-size:10px; text-transform:uppercase; letter-spacing:0.7px; color:var(--muted); display:flex; justify-content:space-between; }
  .kpi .val { font-size:21px; font-weight:700; margin:5px 0 3px; letter-spacing:-0.3px; }
  .kpi .sub { font-size:11px; color:var(--muted); }
  .bar-bg { width:100%; height:6px; background:#151f2e; border-radius:999px; overflow:hidden; margin-top:7px; position:relative; }
  .bar-fill { height:100%; border-radius:999px; }
  .bar-mark { position:absolute; top:0; bottom:0; width:2px; background:var(--red); }

  /* Canvas Grid */
  .charts-row { display:grid; grid-template-columns:1.45fr 1fr; gap:14px; margin-bottom:14px; }
  .charts-row2 { display:grid; grid-template-columns:1fr 1fr 1fr; gap:14px; margin-bottom:14px; }
  @media (max-width:1150px) { .charts-row, .charts-row2 { grid-template-columns:1fr; } }

  .card { background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:13px 15px; contain:layout style paint; }
  .card-hdr { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:10px; }
  .card-hdr h2 { margin:0; font-size:11.5px; text-transform:uppercase; letter-spacing:0.7px; color:var(--muted); font-weight:700; }
  .legend { display:flex; gap:10px; font-size:10.5px; color:var(--muted); align-items:center; flex-wrap:wrap; }
  .ldot { width:8px; height:8px; border-radius:2px; display:inline-block; margin-right:4px; }
  canvas { width:100%; display:block; border-radius:6px; background:var(--bg2); border:1px solid #141e2d; }

  /* Engine Circuit Breaker Cards */
  .eng-list { display:flex; flex-direction:column; gap:9px; }
  .eng { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:10px 12px; background:var(--bg2); border:1px solid var(--border); border-radius:8px; }
  .eng .ename { font-weight:700; font-size:12px; }
  .eng .edesc { font-size:10.5px; color:var(--muted); margin-top:2px; }
  .switch { position:relative; width:38px; height:20px; border-radius:999px; background:#1e293b; border:1px solid var(--border2); cursor:pointer; flex-shrink:0; transition:background .15s; }
  .switch.on { background:#10b98144; border-color:var(--emerald); }
  .switch::after { content:''; position:absolute; top:2px; left:2px; width:14px; height:14px; border-radius:50%; background:#94a3b8; transition:transform .15s, background .15s; }
  .switch.on::after { transform:translateX(18px); background:var(--emerald); }

  /* Bottom Grid: Ladder + Exception Stream */
  .bottom-grid { display:grid; grid-template-columns:1.55fr 1fr; gap:14px; }
  @media (max-width:1150px) { .bottom-grid { grid-template-columns:1fr; } }
  table { width:100%; border-collapse:collapse; font-size:11.5px; }
  th { text-align:left; font-size:10px; text-transform:uppercase; letter-spacing:0.6px; color:var(--muted); padding:7px 8px; border-bottom:1px solid var(--border); position:sticky; top:0; background:var(--panel); }
  td { padding:7px 8px; border-bottom:1px solid #131c29; }
  tr:hover td { background:var(--panel2); }
  .tag { display:inline-block; padding:2px 6px; border-radius:4px; font-size:10px; font-weight:700; background:#192334; color:#cbd5e1; }
  .tag-maker { background:#38bdf822; color:var(--cyan); }
  .tag-taker { background:#a78bfa22; color:var(--purple); }
  .tag-hybrid { background:#10b98122; color:var(--emerald); }
  .tag-demoted { background:#ef444422; color:var(--red); }
  .mini-btn { padding:3px 7px; font-size:10px; border-radius:4px; border:1px solid var(--border2); background:var(--bg2); color:var(--muted); cursor:pointer; }
  .mini-btn:hover { color:#fff; border-color:var(--amber); }

  /* Exception Stream */
  .tabs { display:flex; gap:4px; }
  .tab { padding:3px 8px; border-radius:5px; font-size:10px; font-weight:700; color:var(--muted); background:transparent; border:1px solid transparent; cursor:pointer; }
  .tab.active { background:var(--panel2); color:var(--text); border-color:var(--border2); }
  .ev-log { max-height:310px; overflow-y:auto; display:flex; flex-direction:column; gap:5px; }
  .ev-row { display:grid; grid-template-columns:64px 62px 1fr; gap:8px; padding:6px 8px; border-radius:6px; background:var(--bg2); border-left:2px solid var(--border2); font-size:11px; }
  .ev-row.VETO { border-left-color:var(--amber); }
  .ev-row.KILL { border-left-color:var(--red); background:#2a0d12; }
  .ev-row.FILL { border-left-color:var(--emerald); }
  .ev-row.RECONCILE { border-left-color:var(--cyan); }
  .ev-row.ENGINE { border-left-color:var(--purple); }

  /* Modals */
  .modal-bg { display:none; position:fixed; inset:0; background:#02050acc; backdrop-filter:blur(3px); place-items:center; z-index:100; }
  .modal { background:var(--panel); border:1px solid var(--border2); border-radius:12px; padding:18px; width:420px; max-width:92vw; box-shadow:0 24px 60px #000000aa; }
  .modal input { width:100%; padding:8px 10px; margin:6px 0 12px; border-radius:6px; border:1px solid var(--border2); background:var(--bg); color:var(--text); font-family:ui-monospace,monospace; font-size:12px; }
  .cmd-item { padding:8px 10px; border-radius:6px; cursor:pointer; display:flex; justify-content:space-between; align-items:center; }
  .cmd-item:hover { background:var(--panel2); }
  .ticker-strip { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; padding:8px 14px; margin-bottom:12px; background:linear-gradient(90deg,#0c1322,#0f172a,#0c1322); border:1px solid var(--border2); border-radius:9px; font-size:11.5px; }
  .tk-group { display:flex; align-items:center; gap:14px; flex-wrap:wrap; }
  .tk-item { display:flex; align-items:center; gap:6px; }
  .tk-lbl { color:var(--dim); font-size:10px; text-transform:uppercase; letter-spacing:0.06em; }
  .tk-val { font-weight:700; color:var(--text); }
  .led { width:7px; height:7px; border-radius:50%; display:inline-block; }
  .led-on { background:var(--emerald); box-shadow:0 0 8px var(--emerald); }
  .led-off { background:var(--red); box-shadow:0 0 8px var(--red); }
  .tte-wrap { width:84px; height:5px; background:#1e293b; border-radius:99px; overflow:hidden; display:inline-block; vertical-align:middle; margin-left:4px; }
  .tte-fill { height:100%; background:var(--cyan); transition:width 0.3s linear; }
  tr.strat-row { cursor:pointer; transition:background 0.12s; }
  tr.strat-row:hover { background:#111c33; }
  tr.strat-row.selected { background:#0e2439; outline:1px solid var(--cyan); }
  #hover-hud { position:fixed; pointer-events:none; display:none; z-index:999; background:rgba(7,11,20,0.94); border:1px solid var(--cyan); border-radius:7px; padding:6px 10px; font-size:11px; color:var(--text); box-shadow:0 10px 30px #00000099; }
</style>
</head>
<body>
<div id="stale-banner"><span class="mono">STALE TELEMETRY &gt; 3s</span></div>
<div id="hover-hud" class="mono"></div>

<div class="wrap">
  <div class="topbar">
    <div class="brand">
      <div class="logo mono">D4</div>
      <div>
        <div class="brand-title">
          DOPPEL v4 <span style="color:var(--cyan);font-weight:500;">Command Center</span>
          <span id="feed-mode-pill" class="pill pill-purple">CONNECTING</span>
        </div>
        <div class="brand-sub mono">
          <span><span class="pulse" id="hb-dot"></span> <span id="clock">UTC --:--:--</span></span>
          <span id="stream-rtt">SSE: -- ms</span>
          <span>v1 Hash: <span style="color:var(--emerald);">c2d01f50 OK</span></span>
        </div>
      </div>
    </div>
    <div class="controls">
      <span id="status-pill" class="pill pill-warn">SHADOW / UNARMED</span>
      <span id="reconcile-pill" class="pill pill-cyan">5s RECONCILE: ARMED</span>
      <button class="btn" id="audio-btn" onclick="toggleAudio()" title="Toggle desk audio chimes">Audio: OFF</button>
      <button class="btn" style="border-color:var(--purple);color:var(--purple);" onclick="openSimModal()" title="Open isolated Monte Carlo profit & stress simulator">Sim Lab</button>
      <button class="btn" onclick="exportCsv()" title="Export fills & P&L to CSV">Export CSV</button>
      <button class="btn" onclick="openCmd()">Commands <span class="kbd mono">⌘K</span></button>
      <button class="btn" onclick="openArmModal()">Arm riskd</button>
      <button class="kill-btn" id="kill-btn" title="Hold 300ms or press Shift+K">
        <div class="fill" id="kill-fill"></div>
        <span id="kill-label">HOLD TO KILL (Shift+K)</span>
      </button>
    </div>
  </div>

  <!-- Live Market & APEX Recorder Ticker Strip -->
  <div class="ticker-strip mono">
    <div class="tk-group">
      <div class="tk-item"><span class="tk-lbl">BTC BRTI</span><span class="tk-val" id="tk-brti">--</span><span id="tk-brti-delta" style="font-size:10.5px;color:var(--muted);">--</span></div>
      <div class="tk-item"><span class="tk-lbl">5m Window</span><span class="tk-val" id="tk-tte">--:--</span><span class="tte-wrap"><span id="tk-tte-bar" class="tte-fill" style="width:0%;"></span></span></div>
      <div class="tk-item"><span class="tk-lbl">PM US</span><span class="tk-val" id="tk-pmus">-- / --c</span></div>
      <div class="tk-item"><span class="tk-lbl">Kalshi</span><span class="tk-val" style="color:var(--purple);" id="tk-kalshi">--c</span></div>
      <div class="tk-item"><span class="tk-lbl">P* Fair</span><span class="tk-val" style="color:var(--cyan);" id="tk-pstar">--c</span></div>
      <div class="tk-item"><span class="tk-lbl">S6 Lock</span><span class="tk-val" id="tk-s6">--c</span></div>
    </div>
    <div class="tk-group" id="tk-recorders" style="font-size:10.5px;color:var(--muted);">Recorders: awaiting status...</div>
  </div>

  <div class="kpis">
    <div class="kpi">
      <div class="lbl"><span>Total Net P&amp;L</span><span class="mono" id="kpi-winrate">Win --%</span></div>
      <div class="val mono" id="kpi-pnl">$0.00</div>
      <div class="sub mono" id="kpi-pnl-sub">Real $0 · Unr $0 · LR $0</div>
    </div>
    <div class="kpi">
      <div class="lbl"><span>Toxicity Shield</span><span class="mono" id="kpi-vetoes">0 vetoes</span></div>
      <div class="val mono" id="kpi-regime">Normal</div>
      <div class="sub mono" id="kpi-vpin">VPIN 0.000 · SSM +0.00c</div>
      <div class="bar-bg"><div id="vpin-bar" class="bar-fill" style="width:0%;background:var(--emerald);"></div><div class="bar-mark" style="left:72%;"></div></div>
    </div>
    <div class="kpi">
      <div class="lbl"><span>Donor Radar</span><span class="mono" style="color:var(--emerald);" id="kpi-donor-mult">10.2x NULL</span></div>
      <div class="val mono" id="kpi-donors">-</div>
      <div class="sub mono" id="kpi-donors-sub">Cohort v2 frozen intake</div>
    </div>
    <div class="kpi">
      <div class="lbl"><span>Core Latency (p99)</span><span class="mono" style="color:var(--cyan);">RUST ZERO-ALLOC</span></div>
      <div class="val mono" id="kpi-lat">-</div>
      <div class="sub mono" id="kpi-lat-sub">FairSpine + SSM + Engine A/B/C</div>
    </div>
    <div class="kpi">
      <div class="lbl"><span>PM US 70% Rebate</span><span class="mono" style="color:var(--amber);">DEC 31 CLIFF</span></div>
      <div class="val mono" id="kpi-countdown">-</div>
      <div class="sub mono" id="kpi-s6">S6 Arb Spread: -- c</div>
    </div>
  </div>

  <!-- Live Signal-to-OMS Frontier Intelligence Pipeline Visualizer -->
  <div class="card" style="margin-bottom:14px;">
    <div class="card-hdr">
      <h2>Frontier Signal-to-OMS Neural Pipeline <span class="mono" style="font-size:10.5px;color:var(--cyan);margin-left:8px;" id="pipe-adapt-badge">ADAPTIVE SPREAD: +0.0c (1.0x)</span></h2>
      <div class="legend mono">
        <span><span class="ldot" style="background:#38bdf8;"></span>Market Tick</span>
        <span><span class="ldot" style="background:#10b981;"></span>Order / Fill Pulse</span>
        <span><span class="ldot" style="background:#ef4444;"></span>Toxicity Veto</span>
        <span><span class="ldot" style="background:#f59e0b;"></span>S6 Lock Arb</span>
      </div>
    </div>
    <canvas id="cv-pipe" height="118"></canvas>
  </div>

  <!-- Row 0: Cumulative Equity Curve & Per-Engine P&L Attribution + Live Open Orders / Recent Fills Blotter -->
  <div class="charts-row" style="margin-bottom:14px;">
    <div class="card">
      <div class="card-hdr">
        <h2>Live Cumulative P&amp;L &amp; Engine Attribution ($)</h2>
        <div class="legend mono">
          <span><span class="ldot" style="background:#10b981;"></span>Total Net</span>
          <span><span class="ldot" style="background:#38bdf8;"></span>Engine A (Maker)</span>
          <span><span class="ldot" style="background:#a78bfa;"></span>Engine B (Taker)</span>
          <span><span class="ldot" style="background:#f59e0b;"></span>Engine C (S6)</span>
        </div>
      </div>
      <canvas id="cv-pnl" height="195"></canvas>
    </div>
    <div class="card">
      <div class="card-hdr">
        <h2>Live Orders &amp; Fills Blotter</h2>
        <div class="tabs" id="blotter-tabs">
          <button class="tab active" onclick="setBlotterTab('orders',this)">OPEN ORDERS (<span id="open-ord-cnt">0</span>)</button>
          <button class="tab" onclick="setBlotterTab('fills',this)">RECENT FILLS (<span id="fills-cnt">0</span>)</button>
        </div>
      </div>
      <div style="overflow-x:auto;max-height:195px;overflow-y:auto;">
        <table id="blotter-table"></table>
      </div>
    </div>
  </div>

  <!-- Row 1: Fair-Value Corridor + Post-Fill Markout Curve -->
  <div class="charts-row">
    <div class="card">
      <div class="card-hdr">
        <h2>Fair-Value Spine (P*) vs PM US Book &amp; Kalshi Lead</h2>
        <div class="legend mono">
          <span><span class="ldot" style="background:#38bdf8;"></span>P* Fair</span>
          <span><span class="ldot" style="background:#a78bfa;"></span>Kalshi Lead</span>
          <span><span class="ldot" style="background:#64748b;"></span>PM US Bid/Ask</span>
          <span><span class="ldot" style="background:#10b98166;"></span>&ge;2c Edge Zone</span>
        </div>
      </div>
      <canvas id="cv-fair" height="220"></canvas>
    </div>
    <div class="card">
      <div class="card-hdr">
        <h2>Post-Fill Markout Curve (-2s to +60s)</h2>
        <div class="legend mono">
          <span><span class="ldot" style="background:#10b981;"></span>DOPPEL</span>
          <span><span class="ldot" style="background:#38bdf8;"></span>Snipers</span>
          <span><span class="ldot" style="background:#ef4444;"></span>Donors</span>
        </div>
      </div>
      <canvas id="cv-markout" height="220"></canvas>
    </div>
  </div>

  <!-- Row 2: Dual-Venue L2 Depth + Latency Histogram + Granular Engine Circuit Breakers -->
  <div class="charts-row2">
    <div class="card">
      <div class="card-hdr">
        <h2>Dual-Venue L2 Depth (PM US vs Kalshi)</h2>
        <span class="mono" style="font-size:11px;color:var(--emerald);" id="s6-badge">S6 Lock: --c</span>
      </div>
      <canvas id="cv-l2" height="190"></canvas>
    </div>
    <div class="card">
      <div class="card-hdr">
        <h2>Execution Core Latency Histogram</h2>
        <span class="mono" style="font-size:10.5px;color:var(--muted);" id="lat-stats">p50: -- · p99: --</span>
      </div>
      <canvas id="cv-lat" height="190"></canvas>
    </div>
    <div class="card">
      <div class="card-hdr">
        <h2>Granular Engine Circuit Breakers</h2>
        <span class="tag tag-hybrid">INDEPENDENT</span>
      </div>
      <div class="eng-list" id="eng-list"></div>
    </div>
  </div>

  <!-- Row 3: Capital Ladder Table + Filterable Live Exception & Audit Stream -->
  <div class="bottom-grid">
    <div class="card">
      <div class="card-hdr">
        <h2>Founded Edges Leaderboard &amp; Capital Ladder <span id="strat-filter-badge" class="mono" style="font-size:10.5px;color:var(--cyan);margin-left:8px;"></span></h2>
        <input id="genome-filter" placeholder="Filter genome / mode..." style="background:var(--bg2);border:1px solid var(--border2);color:var(--text);padding:4px 8px;border-radius:5px;font-size:11px;width:180px;">
      </div>
      <div style="overflow-x:auto;max-height:310px;overflow-y:auto;">
        <table>
          <thead><tr><th>Strategy / Edge</th><th>Mode</th><th>Tier</th><th>Inv</th><th>Fills (Win%)</th><th>Realized P&amp;L</th><th>Unrealized</th><th>Fees / LR</th><th>PF / MaxDD</th><th>Control</th></tr></thead>
          <tbody id="ladder-body"></tbody>
        </table>
      </div>
    </div>
    <div class="card">
      <div class="card-hdr">
        <h2>Live Exception &amp; Audit Tape</h2>
        <div class="tabs" id="ev-tabs">
          <button class="tab active" onclick="setEvFilter('ALL',this)">ALL</button>
          <button class="tab" onclick="setEvFilter('VETO',this)">VETO</button>
          <button class="tab" onclick="setEvFilter('FILL',this)">FILL</button>
          <button class="tab" onclick="setEvFilter('RECONCILE',this)">REC</button>
          <button class="tab" onclick="setEvFilter('KILL',this)">KILL</button>
        </div>
      </div>
      <div class="ev-log mono" id="ev-log"></div>
    </div>
  </div>
</div>

<!-- Arm Modal -->
<div class="modal-bg" id="arm-modal" onclick="if(event.target===this)closeArmModal()">
  <div class="modal">
    <h2 style="margin:0 0 6px;font-size:14px;">Cryptographic riskd Arming Gate</h2>
    <p style="margin:0 0 12px;font-size:11.5px;color:var(--muted);">HMAC-SHA256("ARM:" + nonce) required to arm live execution.</p>
    <label style="font-size:10.5px;color:var(--muted);">Nonce</label>
    <input id="arm-nonce" placeholder="e.g. desk-001">
    <label style="font-size:10.5px;color:var(--muted);">HMAC-SHA256 Token (hex)</label>
    <input id="arm-token" placeholder="64-char hex digest">
    <div id="arm-msg" class="mono" style="font-size:11px;margin-bottom:10px;color:var(--amber);"></div>
    <div style="display:flex;gap:8px;justify-content:flex-end;">
      <button class="btn" onclick="closeArmModal()">Cancel</button>
      <button class="btn" style="background:var(--emerald);color:#04120a;border-color:var(--emerald);" onclick="submitArm()">Verify &amp; Arm</button>
    </div>
  </div>
</div>

<!-- Command Palette (Cmd+K) -->
<div class="modal-bg" id="cmd-modal" onclick="if(event.target===this)closeCmd()">
  <div class="modal">
    <input id="cmd-input" placeholder="Type a command (toggle engine, arm, kill, filter)..." oninput="renderCmds()">
    <div id="cmd-list" style="display:flex;flex-direction:column;gap:4px;max-height:260px;overflow-y:auto;"></div>
  </div>
</div>

<!-- Isolated Frontier Monte Carlo Profit & Stress Simulator (Zero Contamination of Live P&L) -->
<div class="modal-bg" id="sim-modal" onclick="if(event.target===this)closeSimModal()">
  <div class="modal" style="width:680px;max-width:95vw;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
      <div>
        <h2 style="margin:0;font-size:14px;">Frontier What-If Monte Carlo Simulator <span class="pill pill-purple" style="margin-left:8px;">SIMULATION SANDBOX · ISOLATED</span></h2>
        <div style="font-size:11px;color:var(--muted);margin-top:2px;">500-window p10/p50/p90 equity fan projection · Never touches real live P&amp;L or orders.</div>
      </div>
      <button class="btn" onclick="closeSimModal()">Close</button>
    </div>
    <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:10px;" class="mono">
      <div><label style="font-size:10px;color:var(--muted);">Capital ($)</label><input id="sim-cap" type="range" min="1000" max="50000" step="1000" value="10000" oninput="runSimLab()"><div id="sim-cap-v" style="font-size:11px;color:var(--cyan);">$10,000</div></div>
      <div><label style="font-size:10px;color:var(--muted);">PM US Fee Coef</label><input id="sim-fee" type="range" min="0.02085" max="0.0695" step="0.005" value="0.02085" oninput="runSimLab()"><div id="sim-fee-v" style="font-size:11px;color:var(--emerald);">0.02085 (Rebated)</div></div>
      <div><label style="font-size:10px;color:var(--muted);">Maker Spread (c)</label><input id="sim-spr" type="range" min="1.0" max="3.5" step="0.25" value="2.0" oninput="runSimLab()"><div id="sim-spr-v" style="font-size:11px;color:var(--text);">2.00c</div></div>
      <div><label style="font-size:10px;color:var(--muted);">Adverse Shock (c)</label><input id="sim-tox" type="range" min="0.0" max="2.5" step="0.25" value="0.5" oninput="runSimLab()"><div id="sim-tox-v" style="font-size:11px;color:var(--amber);">0.50c</div></div>
    </div>
    <canvas id="cv-sim" height="210" style="margin-bottom:8px;"></canvas>
    <div id="sim-stats" class="mono" style="display:flex;justify-content:space-between;font-size:11.5px;padding:8px 10px;background:var(--bg2);border-radius:6px;border:1px solid var(--border);"></div>
  </div>
</div>

<script>
let S = null;
let lastFrameAt = Date.now();
let evFilter = 'ALL';
let blotterTab = 'orders';
let rafDirty = false;

function fmtUsd(v) {
  const n = Number(v || 0);
  return `${n >= 0 ? '+' : '-'}$${Math.abs(n).toFixed(2)}`;
}
function pnlColor(v) { return Number(v||0) > 0 ? 'var(--emerald)' : (Number(v||0) < 0 ? 'var(--red)' : 'var(--muted)'); }

function drawPnlCanvas(series) {
  const { ctx, w, h } = prepCanvas('cv-pnl');
  if (!series || series.length < 2) return;
  const pad = { l: 46, r: 12, t: 14, b: 20 };
  const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
  let lo = -1, hi = 1;
  for (const pt of series) {
    lo = Math.min(lo, pt.total, pt.engine_a, pt.engine_b, pt.engine_c);
    hi = Math.max(hi, pt.total, pt.engine_a, pt.engine_b, pt.engine_c);
  }
  const span = Math.max(2, hi - lo);
  lo -= span * 0.12; hi += span * 0.12;
  const y = v => pad.t + ph * (1 - (v - lo) / (hi - lo));
  const x = i => pad.l + (pw * i) / (series.length - 1);

  ctx.strokeStyle = '#1f2d42'; ctx.setLineDash([4, 3]);
  ctx.beginPath(); ctx.moveTo(pad.l, y(0)); ctx.lineTo(w - pad.r, y(0)); ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle = '#64748b'; ctx.font = '10px ui-monospace,monospace';
  ctx.fillText(fmtUsd(hi), 4, pad.t + 8);
  ctx.fillText('$0.00', 4, y(0) + 3);
  ctx.fillText(fmtUsd(lo), 4, h - pad.b);

  // Shaded area under Total Net P&L
  const last = series[series.length - 1];
  ctx.fillStyle = last.total >= 0 ? '#10b9811c' : '#ef44441c';
  ctx.beginPath();
  ctx.moveTo(x(0), y(0));
  series.forEach((pt, i) => ctx.lineTo(x(i), y(pt.total)));
  ctx.lineTo(x(series.length - 1), y(0));
  ctx.closePath(); ctx.fill();

  const line = (key, color, lw) => {
    ctx.strokeStyle = color; ctx.lineWidth = lw; ctx.beginPath();
    series.forEach((pt, i) => i ? ctx.lineTo(x(i), y(pt[key])) : ctx.moveTo(x(i), y(pt[key])));
    ctx.stroke();
  };
  line('engine_c', '#f59e0b', 1.3);
  line('engine_b', '#a78bfa', 1.4);
  line('engine_a', '#38bdf8', 1.5);
  line('total', last.total >= 0 ? '#10b981' : '#ef4444', 2.4);
}

function prepCanvas(id) {
  const cv = document.getElementById(id);
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth || 400;
  const h = parseInt(cv.getAttribute('height'), 10) || 200;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
  }
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}

function drawFairCanvas(series) {
  const { ctx, w, h } = prepCanvas('cv-fair');
  const pad = { l: 38, r: 12, t: 14, b: 22 };
  const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
  if (!series || series.length < 2) return;
  let lo = 100, hi = 0;
  for (const pt of series) {
    lo = Math.min(lo, pt.bid_c, pt.p_star_c, pt.kalshi_c);
    hi = Math.max(hi, pt.ask_c, pt.p_star_c, pt.kalshi_c);
  }
  lo = Math.max(1, Math.floor(lo - 1.5));
  hi = Math.min(99, Math.ceil(hi + 1.5));
  const y = v => pad.t + ph * (1 - (v - lo) / Math.max(1, hi - lo));
  const x = i => pad.l + (pw * i) / (series.length - 1);

  // Grid lines
  ctx.strokeStyle = '#141e2e'; ctx.lineWidth = 1; ctx.fillStyle = '#64748b'; ctx.font = '10px ui-monospace,monospace';
  for (let k = 0; k <= 4; k++) {
    const val = lo + ((hi - lo) * k) / 4;
    const yy = y(val);
    ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke();
    ctx.fillText(val.toFixed(1) + 'c', 4, yy + 3);
  }

  // Highlight >= 2c E24 Edge zones
  for (let i = 1; i < series.length; i++) {
    if (Math.abs(series[i].edge_c) >= 2.0) {
      ctx.fillStyle = '#10b9811f';
      ctx.fillRect(x(i - 1), pad.t, x(i) - x(i - 1), ph);
    }
  }

  // PM US Bid/Ask Corridor
  ctx.fillStyle = '#64748b26';
  ctx.beginPath();
  series.forEach((pt, i) => i ? ctx.lineTo(x(i), y(pt.ask_c)) : ctx.moveTo(x(i), y(pt.ask_c)));
  for (let i = series.length - 1; i >= 0; i--) ctx.lineTo(x(i), y(series[i].bid_c));
  ctx.closePath(); ctx.fill();

  const line = (key, color, width) => {
    ctx.strokeStyle = color; ctx.lineWidth = width; ctx.beginPath();
    series.forEach((pt, i) => i ? ctx.lineTo(x(i), y(pt[key])) : ctx.moveTo(x(i), y(pt[key])));
    ctx.stroke();
  };
  line('kalshi_c', '#a78bfa', 1.4);
  line('p_star_c', '#38bdf8', 2.2);

  const last = series[series.length - 1];
  ctx.fillStyle = '#38bdf8';
  ctx.fillText(`P* ${last.p_star_c.toFixed(2)}c  Edge ${last.edge_c >= 0 ? '+' : ''}${last.edge_c.toFixed(2)}c`, pad.l + 6, pad.t + 12);
}

function drawMarkoutCanvas(mk) {
  const { ctx, w, h } = prepCanvas('cv-markout');
  if (!mk || !mk.labels) return;
  const pad = { l: 38, r: 14, t: 16, b: 24 };
  const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
  const all = [...mk.doppel, ...mk.snipers, ...mk.donors];
  const lo = Math.min(-3.0, ...all) - 0.5;
  const hi = Math.max(3.0, ...all) + 0.5;
  const y = v => pad.t + ph * (1 - (v - lo) / (hi - lo));
  const x = i => pad.l + (pw * i) / (mk.labels.length - 1);

  // Zero line
  ctx.strokeStyle = '#334155'; ctx.setLineDash([4, 3]);
  ctx.beginPath(); ctx.moveTo(pad.l, y(0)); ctx.lineTo(w - pad.r, y(0)); ctx.stroke();
  ctx.setLineDash([]);

  ctx.fillStyle = '#64748b'; ctx.font = '10px ui-monospace,monospace';
  mk.labels.forEach((lbl, i) => ctx.fillText(lbl, x(i) - 10, h - 7));
  ctx.fillText(hi.toFixed(1) + 'c', 4, pad.t + 8);
  ctx.fillText('0.0c', 4, y(0) + 3);
  ctx.fillText(lo.toFixed(1) + 'c', 4, h - pad.b);

  const curve = (vals, color, lw) => {
    ctx.strokeStyle = color; ctx.lineWidth = lw; ctx.beginPath();
    vals.forEach((v, i) => i ? ctx.lineTo(x(i), y(v)) : ctx.moveTo(x(i), y(v)));
    ctx.stroke();
    vals.forEach((v, i) => { ctx.fillStyle = color; ctx.beginPath(); ctx.arc(x(i), y(v), 2.8, 0, Math.PI * 2); ctx.fill(); });
  };
  curve(mk.donors, '#ef4444', 1.6);
  curve(mk.snipers, '#38bdf8', 1.6);
  curve(mk.doppel, '#10b981', 2.4);
}

function drawL2Canvas(l2) {
  const { ctx, w, h } = prepCanvas('cv-l2');
  if (!l2) return;
  const rows = 5;
  const rowH = (h - 28) / rows;
  const midX = w / 2;
  const maxQ = Math.max(100, ...l2.pmus_bids.map(r => r[1]), ...l2.pmus_asks.map(r => r[1]), ...l2.kalshi_bids.map(r => r[1]), ...l2.kalshi_asks.map(r => r[1]));
  ctx.font = '10.5px ui-monospace,monospace';
  ctx.fillStyle = '#64748b';
  ctx.fillText('PM US BIDS / KALSHI', 8, 14);
  ctx.fillText('PM US ASKS / KALSHI', midX + 8, 14);

  for (let i = 0; i < rows; i++) {
    const yy = 22 + i * rowH;
    const pb = l2.pmus_bids[i] || [0, 0], pa = l2.pmus_asks[i] || [0, 0];
    const kb = l2.kalshi_bids[i] || [0, 0], ka = l2.kalshi_asks[i] || [0, 0];
    const bw = ((midX - 16) * pb[1]) / maxQ;
    const aw = ((midX - 16) * pa[1]) / maxQ;
    ctx.fillStyle = '#10b98133'; ctx.fillRect(midX - 6 - bw, yy + 2, bw, rowH - 6);
    ctx.fillStyle = '#ef444433'; ctx.fillRect(midX + 6, yy + 2, aw, rowH - 6);
    ctx.fillStyle = '#e2e8f0';
    ctx.fillText(`${pb[0].toFixed(0)}c (${pb[1].toFixed(0)}) · K:${kb[0].toFixed(0)}c`, 10, yy + rowH - 8);
    ctx.fillText(`${pa[0].toFixed(0)}c (${pa[1].toFixed(0)}) · K:${ka[0].toFixed(0)}c`, midX + 12, yy + rowH - 8);
  }
}

function drawLatCanvas(hist) {
  const { ctx, w, h } = prepCanvas('cv-lat');
  if (!hist || !hist.buckets) return;
  const pad = { l: 12, r: 12, t: 18, b: 26 };
  const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
  const maxC = Math.max(1, ...hist.buckets.map(b => b.count));
  const bw = pw / hist.buckets.length;
  ctx.font = '9.5px ui-monospace,monospace';
  hist.buckets.forEach((b, i) => {
    const bh = (ph * b.count) / maxC;
    const xx = pad.l + i * bw + 3;
    const yy = pad.t + ph - bh;
    ctx.fillStyle = i < 4 ? '#10b981cc' : (i < 6 ? '#f59e0bcc' : '#ef4444cc');
    ctx.fillRect(xx, yy, bw - 6, bh);
    ctx.fillStyle = '#64748b';
    ctx.fillText(b.label, xx, h - 8);
  });
}

let audioOn = false, audioCtx = null, lastFillCount = 0, selectedStrat = null;
function toggleAudio() {
  audioOn = !audioOn;
  document.getElementById('audio-btn').textContent = audioOn ? 'Audio: ON' : 'Audio: OFF';
  if (audioOn && !audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) audioCtx = new AC();
  }
  if (audioOn) playTone(660, 0.06, 0.04);
}
function playTone(freq, dur, vol) {
  if (!audioOn || !audioCtx) return;
  try {
    const o = audioCtx.createOscillator(), g = audioCtx.createGain();
    o.type = 'sine'; o.frequency.value = freq;
    g.gain.value = vol; g.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + dur);
    o.connect(g); g.connect(audioCtx.destination); o.start(); o.stop(audioCtx.currentTime + dur);
  } catch (_) {}
}
function selectStrat(name) {
  selectedStrat = (selectedStrat === name) ? null : name;
  document.getElementById('strat-filter-badge').textContent = selectedStrat ? `[FILTERED: ${selectedStrat} · click to clear]` : '';
  rafDirty = true;
}
function exportCsv() {
  if (!S || !S.telemetry) return;
  const fills = S.telemetry.recent_fills || [];
  const header = 'time,strategy,engine,venue,side,price_c,qty,fee_usd,markout_2s_c,net_pnl_usd\n';
  const rows = fills.map(f => [f.time,f.strategy,f.engine,f.venue,f.side,f.price_c,f.qty,f.fee_usd,f.markout_2s_c,f.net_pnl_usd].join(',')).join('\n');
  const blob = new Blob([header + rows], {type:'text/csv'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `doppel-v4-fills-${new Date().toISOString().slice(0,19).replace(/:/g,'-')}.csv`;
  a.click();
}

function escHtml(v) {
  return String(v == null ? '' : v).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function renderFrame() {
  const stale = Date.now() - lastFrameAt > 3000;
  document.getElementById('stale-banner').style.display = stale ? 'grid' : 'none';
  if (!S) return;
  if (!rafDirty) return;
  rafDirty = false;

  // Live Market & APEX Recorder Ticker Strip
  const mkt = (S.telemetry && S.telemetry.market) || {};
  if (mkt.brti_usd > 0) {
    document.getElementById('tk-brti').textContent = `$${Number(mkt.brti_usd).toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2})}`;
    const dUsd = mkt.ptb_usd > 0 ? (mkt.brti_usd - mkt.ptb_usd) : 0;
    const dEl = document.getElementById('tk-brti-delta');
    dEl.textContent = `${dUsd >= 0 ? '+' : ''}$${dUsd.toFixed(2)} vs PTB`;
    dEl.style.color = dUsd >= 0 ? 'var(--emerald)' : 'var(--red)';
    const tte = Math.max(0, Number(mkt.tte_s || 0));
    const mm = Math.floor(tte / 60), ss = Math.floor(tte % 60);
    document.getElementById('tk-tte').textContent = `${String(mm).padStart(2,'0')}:${String(ss).padStart(2,'0')}${tte <= 40 ? ' 3x' : ''}`;
    const tbar = document.getElementById('tk-tte-bar');
    tbar.style.width = `${Math.min(100, ((300 - tte) / 300) * 100)}%`;
    tbar.style.background = tte <= 40 ? 'var(--emerald)' : (tte <= 60 ? 'var(--amber)' : 'var(--cyan)');
    document.getElementById('tk-pmus').textContent = `${Number(mkt.pmus_bid_c||0).toFixed(1)} / ${Number(mkt.pmus_ask_c||0).toFixed(1)}c`;
    document.getElementById('tk-kalshi').textContent = `${Number(mkt.kalshi_mid_c||0).toFixed(1)}c`;
    document.getElementById('tk-pstar').textContent = `${Number(mkt.fair_up_c||0).toFixed(1)}c`;
    const s6v = Number(mkt.s6_arb_lock_c || 0);
    const s6El = document.getElementById('tk-s6');
    s6El.textContent = `${s6v >= 0 ? '+' : ''}${s6v.toFixed(2)}c`;
    s6El.style.color = s6v >= 1.0 ? 'var(--emerald)' : 'var(--muted)';
    const adaptEl = document.getElementById('pipe-adapt-badge');
    if (adaptEl) {
      const sp = Number(mkt.maker_adaptive_spread_c || 0), sc = Number(mkt.maker_size_scale || 1);
      adaptEl.textContent = `ADAPTIVE SPREAD: +${sp.toFixed(2)}c (${sc.toFixed(2)}x)`;
      adaptEl.style.color = sp > 0 ? 'var(--amber)' : 'var(--cyan)';
    }
  }
  const recs = S.recorders || {};
  const recKeys = Object.keys(recs);
  if (recKeys.length) {
    document.getElementById('tk-recorders').innerHTML = recKeys.map(k => {
      const r = recs[k] || {};
      const ok = r.connected === true || r.status === 'SHADOW_LIVE';
      const age = r.age_s != null ? `${Number(r.age_s).toFixed(1)}s` : (ok ? 'LIVE' : 'OFF');
      return `<span title="${escHtml(r.last_error || 'OK')}"><span class="led ${ok ? 'led-on' : 'led-off'}"></span> ${escHtml(k)} <span style="color:var(--dim);">${escHtml(age)}</span></span>`;
    }).join('');
  }

  document.body.classList.toggle('halted-chrome', !!S.kill_active);
  document.getElementById('clock').textContent = `UTC ${new Date().toISOString().replace('T',' ').slice(0,19)}`;
  const fpill = document.getElementById('feed-mode-pill');
  fpill.textContent = S.demo_mode ? 'SIMULATED FEED' : 'LIVE STREAM';
  fpill.className = 'pill ' + (S.demo_mode ? 'pill-purple' : 'pill-ok');

  const sp = document.getElementById('status-pill');
  const st = S.kill_active ? ['HALTED: DUAL-VENUE DELETE SENT','pill-kill'] : (S.owner_armed ? ['ARMED LIVE','pill-ok'] : ['SHADOW / UNARMED','pill-warn']);
  sp.textContent = st[0]; sp.className = 'pill ' + st[1];

  const rp = document.getElementById('reconcile-pill');
  rp.textContent = `5s RECONCILE: ${S.reconcile_status}`;
  rp.className = 'pill ' + (S.reconcile_status === 'ARMED' ? 'pill-cyan' : 'pill-kill');

  const ladder = S.ladder || [];
  const tel = S.telemetry || {};
  const ps = tel.pnl_summary || {};
  const pnlEl = document.getElementById('kpi-pnl');
  pnlEl.textContent = fmtUsd(ps.total_net_usd || 0);
  pnlEl.style.color = pnlColor(ps.total_net_usd || 0);
  document.getElementById('kpi-winrate').textContent = `Win ${Number(ps.win_rate_pct||0).toFixed(1)}% (${ps.total_fills||0})`;
  document.getElementById('kpi-pnl-sub').textContent = `Real ${fmtUsd(ps.realized_usd)} · Unr ${fmtUsd(ps.unrealized_usd)} · LR +$${Number(ps.liquidity_rewards_usd||0).toFixed(2)}`;

  const tox = S.toxicity || {};
  document.getElementById('kpi-regime').textContent = tox.regime || 'Normal';
  document.getElementById('kpi-regime').style.color = tox.regime === 'ToxicVeto' ? 'var(--red)' : (tox.regime === 'DonorSurplus' ? 'var(--emerald)' : 'var(--text)');
  document.getElementById('kpi-vetoes').textContent = `${tox.veto_count||0} vetoes`;
  document.getElementById('kpi-vpin').textContent = `VPIN ${(tox.vpin||0).toFixed(3)} · SSM ${(tox.ssm_2s_c||0)>=0?'+':''}${(tox.ssm_2s_c||0).toFixed(2)}c`;
  const vbar = document.getElementById('vpin-bar');
  vbar.style.width = `${Math.min(100, (tox.vpin||0)*100)}%`;
  vbar.style.background = (tox.vpin||0)>=0.72 ? 'var(--red)' : ((tox.vpin||0)>=0.5 ? 'var(--amber)' : 'var(--emerald)');

  const inc = S.intake || {};
  const mult = inc.donor_expected_null > 0 ? (inc.donor_qualifying_count / inc.donor_expected_null).toFixed(1) : '-';
  document.getElementById('kpi-donor-mult').textContent = `${mult}x NULL`;
  document.getElementById('kpi-donors').textContent = `${inc.donor_radar_count||0} / ${inc.sniper_count||0}`;
  document.getElementById('kpi-donors-sub').textContent = `${inc.donor_qualifying_count||0} qual donors · ${inc.operator_clusters||0} clusters`;

  const lh = tel.latency_hist || {};
  document.getElementById('kpi-lat').textContent = lh.p99_ns != null ? `${lh.p99_ns} ns` : 'UNMEASURED';
  document.getElementById('lat-stats').textContent = lh.p99_ns != null ? `p50: ${lh.p50_ns}ns · p95: ${lh.p95_ns}ns · p99: ${lh.p99_ns}ns` : 'p50: -- · p95: -- · p99: --';

  const cutoff = Date.UTC(2026, 11, 31, 23, 59, 59);
  const diff = Math.max(0, cutoff - Date.now());
  document.getElementById('kpi-countdown').textContent = `${Math.floor(diff/86400000)}d ${Math.floor((diff%86400000)/3600000)}h ${Math.floor((diff%3600000)/60000)}m`;
  const s6c = tel.l2_book ? tel.l2_book.s6_arb_lock_c : 0;
  document.getElementById('kpi-s6').textContent = `S6 Arb Lock: ${s6c>=0?'+':''}${Number(s6c||0).toFixed(2)}c`;
  document.getElementById('s6-badge').textContent = `S6 Lock: ${s6c>=0?'+':''}${Number(s6c||0).toFixed(2)}c`;

  drawPnlCanvas(tel.pnl_series);
  drawFairCanvas(tel.fair_series);
  drawMarkoutCanvas(tel.markout_curve);
  drawL2Canvas(tel.l2_book);
  drawLatCanvas(lh);

  const allOrders = tel.open_orders || [];
  const allFills = tel.recent_fills || [];
  if (allFills.length > lastFillCount && lastFillCount > 0) {
    playTone(allFills[0].net_pnl_usd >= 0 ? 880 : 330, 0.08, 0.04);
  }
  lastFillCount = allFills.length;
  const openOrders = selectedStrat ? allOrders.filter(o => o.strategy === selectedStrat) : allOrders;
  const recentFills = selectedStrat ? allFills.filter(f => f.strategy === selectedStrat) : allFills;
  document.getElementById('open-ord-cnt').textContent = openOrders.length;
  document.getElementById('fills-cnt').textContent = recentFills.length;
  const btbl = document.getElementById('blotter-table');
  if (blotterTab === 'orders') {
    btbl.innerHTML = `<thead><tr><th>Order ID</th><th>Strategy</th><th>Side</th><th>Px</th><th>Qty</th><th>Edge</th><th>Flags</th></tr></thead><tbody>` +
      (openOrders.length ? openOrders.map(o => `<tr>
        <td class="mono" style="color:var(--muted);">${escHtml(o.order_id)}</td>
        <td style="font-weight:600;">${escHtml(o.strategy)}</td>
        <td class="mono" style="color:${String(o.side||'').includes('BUY')?'var(--emerald)':'var(--red)'};font-weight:700;">${escHtml(o.side)}</td>
        <td class="mono">${Number(o.price_c).toFixed(1)}c</td>
        <td class="mono">${Number(o.qty)}</td>
        <td class="mono" style="color:var(--emerald);">+${Number(o.edge_c).toFixed(1)}c</td>
        <td><span class="tag tag-hybrid">${o.post_only?'POST-ONLY':'IOC'}</span></td>
      </tr>`).join('') : `<tr><td colspan="7" style="color:var(--dim);text-align:center;padding:18px;">No working orders (ToxicVeto / Killed / Paused)</td></tr>`) + `</tbody>`;
  } else {
    btbl.innerHTML = `<thead><tr><th>Time</th><th>Strategy</th><th>Engine</th><th>Side</th><th>Px</th><th>Qty</th><th>+2s Mk</th><th>Net P&amp;L</th></tr></thead><tbody>` +
      (recentFills.length ? recentFills.map(f => `<tr>
        <td class="mono" style="color:var(--dim);">${escHtml(f.time)}</td>
        <td style="font-weight:600;">${escHtml(f.strategy)}</td>
        <td><span class="tag">${escHtml(f.engine)}</span></td>
        <td class="mono" style="color:${String(f.side||'').includes('BUY')?'var(--emerald)':'var(--red)'};">${escHtml(f.side)}</td>
        <td class="mono">${Number(f.price_c).toFixed(1)}c</td>
        <td class="mono">${Number(f.qty)}</td>
        <td class="mono" style="color:${pnlColor(f.markout_2s_c)};">${f.markout_2s_c>=0?'+':''}${Number(f.markout_2s_c).toFixed(2)}c</td>
        <td class="mono" style="color:${pnlColor(f.net_pnl_usd)};font-weight:700;">${fmtUsd(f.net_pnl_usd)}</td>
      </tr>`).join('') : `<tr><td colspan="8" style="color:var(--dim);text-align:center;padding:18px;">No fills recorded yet</td></tr>`) + `</tbody>`;
  }

  const engs = S.engines || {};
  const engMeta = [
    ['engine_b', 'Engine B · Taker Sniper', 'Sub-80ms Kalshi/BRTI lead-lag (70% rebate)'],
    ['engine_a', 'Engine A · >=2c Maker + LR', '0%-fee passive quotes + Liquidity Rewards'],
    ['engine_c', 'Engine C · S6 Locked Arb', 'Rest PM US + instant Kalshi WS $1 lock'],
  ];
  document.getElementById('eng-list').innerHTML = engMeta.map(([k, title, desc]) => {
    const on = !!engs[k];
    return `<div class="eng"><div><div class="ename">${title}</div><div class="edesc">${desc}</div></div><div class="switch ${on?'on':''}" onclick="toggleEngine('${k}',${!on})"></div></div>`;
  }).join('');

  const q = (document.getElementById('genome-filter').value || '').toLowerCase();
  const rows = ladder.filter(g => !q || (g.name||'').toLowerCase().includes(q) || (g.mode||'').toLowerCase().includes(q));
  document.getElementById('ladder-body').innerHTML = rows.map(g => {
    const mcls = g.mode==='MAKER'?'tag-maker':(g.mode==='TAKER'?'tag-taker':'tag-hybrid');
    const tcls = g.tier==='DEMOTED'?'tag-demoted':'';
    const fills = Number(g.fills||0), wins = Number(g.wins||0);
    const wr = fills ? ((100*wins)/fills).toFixed(0)+'%' : '-';
    const inv = Number(g.inv||0);
    const rpnl = Number(g.realized_pnl_usd||0), upnl = Number(g.unrealized_pnl_usd||0);
    const fees = Number(g.fees_usd||0), lr = Number(g.lr_usd||0);
    const pf = Number(g.profit_factor||0), mdd = Number(g.max_dd_usd||0);
    const sel = selectedStrat === g.name ? 'selected' : '';
    return `<tr class="strat-row ${sel}" onclick="selectStrat('${escHtml(g.name)}')">
      <td><div style="font-weight:600;">${escHtml(g.name)}</div><div class="mono" style="font-size:10px;color:var(--dim);">${escHtml(g.genome_id)} · ${escHtml(g.venue)} ${escHtml(g.horizons)}</div></td>
      <td><span class="tag ${mcls}">${escHtml(g.mode)}</span></td>
      <td><span class="tag ${tcls}">${escHtml(g.tier)}</span></td>
      <td class="mono" style="color:${inv>0?'var(--emerald)':(inv<0?'var(--red)':'var(--muted)')};">${inv>0?'+':''}${inv}</td>
      <td class="mono">${fills} (${wr})</td>
      <td class="mono" style="color:${pnlColor(rpnl)};font-weight:700;">${fmtUsd(rpnl)}</td>
      <td class="mono" style="color:${pnlColor(upnl)};">${fmtUsd(upnl)}</td>
      <td class="mono" style="color:var(--muted);">-$${fees.toFixed(2)} / +$${lr.toFixed(2)}</td>
      <td class="mono" style="color:var(--muted);">${pf > 0 ? pf.toFixed(2)+'x' : '-'} / $${mdd.toFixed(0)}</td>
      <td><button class="mini-btn" onclick="event.stopPropagation();genomeAction('${escHtml(g.genome_id)}','demote')">Demote</button></td>
    </tr>`;
  }).join('');

  const evs = (S.events || []).filter(e => evFilter === 'ALL' || e.kind === evFilter).slice().reverse();
  document.getElementById('ev-log').innerHTML = evs.map(e => `
    <div class="ev-row ${escHtml(e.kind)}">
      <span style="color:var(--dim);">${escHtml(e.time)}</span>
      <span style="font-weight:700;">${escHtml(e.kind)}</span>
      <span>${escHtml(e.msg)}</span>
    </div>`).join('') || '<div style="color:var(--dim);padding:12px;">Awaiting events...</div>';
}

// Frontier Signal-to-OMS Particle Visualizer + Isolated Monte Carlo Sim Lab
const pipeParticles = [];
let pipeTickPhase = 0;
function spawnParticle(lane, color) {
  pipeParticles.push({ lane, t: 0, speed: 0.018 + Math.random() * 0.012, color });
  if (pipeParticles.length > 48) pipeParticles.shift();
}
function drawPipelineCanvas() {
  const cv = document.getElementById('cv-pipe');
  if (!cv) return;
  const { ctx, W, H } = prepCanvas(cv);
  ctx.clearRect(0, 0, W, H);
  const cols = [
    { x: W * 0.08, y: H * 0.50, title: 'LIVE FEEDS', sub: 'BRTI · PMUS · Kalshi', col: '#38bdf8' },
    { x: W * 0.28, y: H * 0.50, title: 'P* FAIR SPINE', sub: 'Logit Fusion + 60s Q', col: '#38bdf8' },
    { x: W * 0.50, y: H * 0.50, title: 'TOXICITY SHIELD', sub: (S && S.toxicity ? S.toxicity.regime : 'Normal'), col: (S && S.toxicity && S.toxicity.regime === 'ToxicVeto') ? '#ef4444' : '#10b981' },
    { x: W * 0.72, y: H * 0.28, title: 'ENG A · MAKER', sub: (S && S.engines && S.engines.engine_a) ? 'ACTIVE' : 'PAUSED', col: '#38bdf8' },
    { x: W * 0.72, y: H * 0.52, title: 'ENG B · PREDATOR', sub: (S && S.engines && S.engines.engine_b) ? 'ACTIVE' : 'PAUSED', col: '#a78bfa' },
    { x: W * 0.72, y: H * 0.76, title: 'ENG C · S6 ARB', sub: (S && S.engines && S.engines.engine_c) ? 'ACTIVE' : 'PAUSED', col: '#f59e0b' },
    { x: W * 0.92, y: H * 0.50, title: 'DUAL-VENUE OMS', sub: (S && S.kill_active) ? 'KILLED' : 'SHADOW / LIVE', col: (S && S.kill_active) ? '#ef4444' : '#10b981' },
  ];
  const edges = [[0,1],[1,2],[2,3],[2,4],[2,5],[3,6],[4,6],[5,6]];
  ctx.strokeStyle = '#1e293b'; ctx.lineWidth = 1.6;
  edges.forEach(([a,b]) => {
    ctx.beginPath(); ctx.moveTo(cols[a].x, cols[a].y); ctx.lineTo(cols[b].x, cols[b].y); ctx.stroke();
  });
  pipeTickPhase++;
  if (S && !S.kill_active && pipeTickPhase % 14 === 0) {
    spawnParticle(0, '#38bdf8');
    spawnParticle(1, '#38bdf8');
    const tox = S.toxicity && S.toxicity.regime === 'ToxicVeto';
    if (tox) spawnParticle(2, '#ef4444');
    else {
      if (S.engines && S.engines.engine_a) spawnParticle(2, '#10b981');
      if (S.engines && S.engines.engine_b) spawnParticle(3, '#a78bfa');
      if (S.engines && S.engines.engine_c) spawnParticle(4, '#f59e0b');
    }
  }
  for (let i = pipeParticles.length - 1; i >= 0; i--) {
    const p = pipeParticles[i];
    p.t += p.speed;
    if (p.t >= 1) {
      if (p.lane >= 2 && p.lane <= 4 && p.color !== '#ef4444') spawnParticle(p.lane + 3, p.color);
      pipeParticles.splice(i, 1);
      continue;
    }
    const [a, b] = edges[p.lane % edges.length];
    const x = cols[a].x + (cols[b].x - cols[a].x) * p.t;
    const y = cols[a].y + (cols[b].y - cols[a].y) * p.t;
    ctx.fillStyle = p.color;
    ctx.beginPath(); ctx.arc(x, y, 3.2, 0, Math.PI * 2); ctx.fill();
  }
  cols.forEach(n => {
    const bw = 114, bh = 30;
    ctx.fillStyle = '#0c1322'; ctx.strokeStyle = n.col; ctx.lineWidth = 1.2;
    ctx.beginPath(); ctx.roundRect(n.x - bw/2, n.y - bh/2, bw, bh, 6); ctx.fill(); ctx.stroke();
    ctx.fillStyle = '#e2e8f0'; ctx.font = 'bold 9.5px ui-monospace,monospace'; ctx.textAlign = 'center';
    ctx.fillText(n.title, n.x, n.y - 2);
    ctx.fillStyle = n.col; ctx.font = '9px ui-monospace,monospace';
    ctx.fillText(n.sub, n.x, n.y + 10);
  });
  ctx.textAlign = 'left';
}
function openSimModal() { document.getElementById('sim-modal').style.display = 'grid'; runSimLab(); }
function closeSimModal() { document.getElementById('sim-modal').style.display = 'none'; }
function runSimLab() {
  const cap = Number(document.getElementById('sim-cap').value);
  const fee = Number(document.getElementById('sim-fee').value);
  const spr = Number(document.getElementById('sim-spr').value);
  const tox = Number(document.getElementById('sim-tox').value);
  document.getElementById('sim-cap-v').textContent = `$${cap.toLocaleString()}`;
  document.getElementById('sim-fee-v').textContent = `${fee.toFixed(5)} ${fee <= 0.025 ? '(Rebated)' : '(Post-Dec31)'}`;
  document.getElementById('sim-spr-v').textContent = `${spr.toFixed(2)}c`;
  document.getElementById('sim-tox-v').textContent = `${tox.toFixed(2)}c`;
  const steps = 60, nPaths = 120;
  const edgeC = Math.max(-1.5, (spr * 0.65 + 1.1) - (fee * 25.0) - tox * 0.75);
  const qty = Math.min(250, Math.max(10, Math.floor(cap / 200)));
  const paths = [];
  let seed = 1337;
  const rnd = () => { seed = (seed * 1664525 + 1013904223) % 4294967296; return seed / 4294967296; };
  for (let p = 0; p < nPaths; p++) {
    let eq = 0; const arr = [0];
    for (let s = 1; s <= steps; s++) {
      const z = (rnd() + rnd() + rnd() - 1.5) * 2.0;
      eq += ((edgeC + z * 2.8) / 100.0) * qty;
      arr.push(eq);
    }
    paths.push(arr);
  }
  const qAt = (idx, q) => { const vs = paths.map(a => a[idx]).sort((a,b) => a - b); return vs[Math.floor(q * (vs.length - 1))]; };
  const p10 = [], p50 = [], p90 = [];
  for (let s = 0; s <= steps; s++) { p10.push(qAt(s, 0.1)); p50.push(qAt(s, 0.5)); p90.push(qAt(s, 0.9)); }
  const { ctx, W, H } = prepCanvas(document.getElementById('cv-sim'));
  ctx.clearRect(0, 0, W, H);
  const lo = Math.min(...p10, -5), hi = Math.max(...p90, 10), pad = { l: 48, r: 14, t: 12, b: 22 };
  const gx = i => pad.l + (i / steps) * (W - pad.l - pad.r);
  const gy = v => H - pad.b - ((v - lo) / Math.max(1, hi - lo)) * (H - pad.t - pad.b);
  ctx.fillStyle = 'rgba(16,185,129,0.13)';
  ctx.beginPath();
  p90.forEach((v, i) => i ? ctx.lineTo(gx(i), gy(v)) : ctx.moveTo(gx(i), gy(v)));
  for (let i = steps; i >= 0; i--) ctx.lineTo(gx(i), gy(p10[i]));
  ctx.closePath(); ctx.fill();
  const drawL = (arr, col, lw) => { ctx.strokeStyle = col; ctx.lineWidth = lw; ctx.beginPath(); arr.forEach((v,i)=>i?ctx.lineTo(gx(i),gy(v)):ctx.moveTo(gx(i),gy(v))); ctx.stroke(); };
  drawL(p90, '#10b98188', 1.2); drawL(p10, '#ef444488', 1.2); drawL(p50, '#10b981', 2.4);
  const end50 = p50[steps], end10 = p10[steps], end90 = p90[steps];
  document.getElementById('sim-stats').innerHTML =
    `<span>Est Edge/Fill: <b style="color:${edgeC>=0?'var(--emerald)':'var(--red)'}">${edgeC>=0?'+':''}${edgeC.toFixed(2)}c</b></span>` +
    `<span>p10: <b style="color:var(--red)">${fmtUsd(end10)}</b></span>` +
    `<span>p50 (500w): <b style="color:var(--emerald)">${fmtUsd(end50)}</b></span>` +
    `<span>p90: <b style="color:var(--cyan)">${fmtUsd(end90)}</b></span>` +
    `<span>30d Proj (p50): <b style="color:var(--emerald)">${fmtUsd(end50 * 14.4)}</b></span>`;
}

function loop() { renderFrame(); drawPipelineCanvas(); requestAnimationFrame(loop); }
requestAnimationFrame(loop);

function connectSSE() {
  const es = new EventSource('/api/stream');
  es.onmessage = ev => {
    const t0 = performance.now();
    S = JSON.parse(ev.data);
    lastFrameAt = Date.now();
    rafDirty = true;
    document.getElementById('stream-rtt').textContent = `SSE: ${(performance.now() - t0).toFixed(1)}ms parse`;
  };
  es.onerror = () => { es.close(); setTimeout(connectSSE, 1500); };
}
connectSSE();

// Hold-to-Kill (300ms)
let killTimer = null;
const kbtn = document.getElementById('kill-btn');
const kfill = document.getElementById('kill-fill');
async function fireKill(reason) {
  await fetch('/api/kill', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({reason})});
}
function startHold() {
  kfill.style.transition = 'width 300ms linear'; kfill.style.width = '100%';
  killTimer = setTimeout(() => { fireKill('hold_to_kill_300ms'); resetHold(); }, 300);
}
function resetHold() {
  clearTimeout(killTimer); kfill.style.transition = 'none'; kfill.style.width = '0%';
}
kbtn.addEventListener('mousedown', startHold);
kbtn.addEventListener('mouseup', resetHold);
kbtn.addEventListener('mouseleave', resetHold);

async function toggleEngine(engine, enabled) {
  await fetch('/api/engine/toggle', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({engine, enabled})});
}
async function genomeAction(genome_id, action) {
  await fetch('/api/genome/action', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({genome_id, action})});
}
function setEvFilter(f, btn) {
  evFilter = f;
  document.querySelectorAll('#ev-tabs .tab').forEach(b => b.classList.remove('active'));
  btn.classList.add('active'); rafDirty = true;
}
function setBlotterTab(tab, btn) {
  blotterTab = tab;
  document.querySelectorAll('#blotter-tabs .tab').forEach(b => b.classList.remove('active'));
  btn.classList.add('active'); rafDirty = true;
}
function openArmModal() { document.getElementById('arm-modal').style.display = 'grid'; }
function closeArmModal() { document.getElementById('arm-modal').style.display = 'none'; }
async function submitArm() {
  const nonce = document.getElementById('arm-nonce').value.trim();
  const token = document.getElementById('arm-token').value.trim();
  const r = await fetch('/api/arm', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({nonce, token})});
  const d = await r.json();
  document.getElementById('arm-msg').textContent = d.ok ? 'ARMED SUCCESSFULLY' : `REJECTED: ${d.message}`;
  document.getElementById('arm-msg').style.color = d.ok ? 'var(--emerald)' : 'var(--red)';
  if (d.ok) setTimeout(closeArmModal, 500);
}

// Command Palette (Cmd+K / Shift+K)
const CMDS = [
  ['Toggle Engine B (Taker Sniper)', () => toggleEngine('engine_b', !(S && S.engines && S.engines.engine_b))],
  ['Toggle Engine A (>=2c Maker + LR)', () => toggleEngine('engine_a', !(S && S.engines && S.engines.engine_a))],
  ['Toggle Engine C (S6 Locked Arb)', () => toggleEngine('engine_c', !(S && S.engines && S.engines.engine_c))],
  ['Open riskd Cryptographic Arming Gate', () => { closeCmd(); openArmModal(); }],
  ['EMERGENCY KILL (Dual-Venue DELETE)', () => { closeCmd(); fireKill('command_palette_kill'); }],
];
function openCmd() { document.getElementById('cmd-modal').style.display = 'grid'; document.getElementById('cmd-input').focus(); renderCmds(); }
function closeCmd() { document.getElementById('cmd-modal').style.display = 'none'; }
function renderCmds() {
  const q = (document.getElementById('cmd-input').value || '').toLowerCase();
  document.getElementById('cmd-list').innerHTML = CMDS
    .map((c, idx) => [c, idx])
    .filter(([c]) => c[0].toLowerCase().includes(q))
    .map(([c, idx]) =>
      `<div class="cmd-item" onclick="CMDS[${idx}][1]();closeCmd();"><span>${escHtml(c[0])}</span><span class="kbd mono">ENTER</span></div>`
    ).join('');
}
document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openCmd(); }
  if (e.shiftKey && e.key === 'K' && document.activeElement.tagName !== 'INPUT') { e.preventDefault(); fireKill('hotkey_shift_k'); }
  if (e.key === 'Escape') { closeCmd(); closeArmModal(); }
});
document.getElementById('genome-filter').addEventListener('input', () => { rafDirty = true; });

// Interactive Hover Crosshair HUD for P&L and Fair-Value Canvas charts
(function bindHoverHud() {
  const hud = document.getElementById('hover-hud');
  function attach(id, fmtFn) {
    const cv = document.getElementById(id);
    if (!cv) return;
    cv.addEventListener('mousemove', e => {
      if (!S || !S.telemetry) return;
      const rect = cv.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (e.clientX - rect.left) / Math.max(1, rect.width)));
      const text = fmtFn(frac);
      if (!text) { hud.style.display = 'none'; return; }
      hud.textContent = text;
      hud.style.display = 'block';
      hud.style.left = Math.min(window.innerWidth - 260, e.clientX + 14) + 'px';
      hud.style.top = Math.max(10, e.clientY - 34) + 'px';
    });
    cv.addEventListener('mouseleave', () => { hud.style.display = 'none'; });
  }
  attach('cv-pnl', frac => {
    const s = S.telemetry.pnl_series || [];
    if (!s.length) return '';
    const d = s[Math.min(s.length - 1, Math.floor(frac * s.length))];
    return `Total ${fmtUsd(d.total)} | Maker ${fmtUsd(d.engine_a)} | Taker ${fmtUsd(d.engine_b)} | S6 ${fmtUsd(d.engine_c)}`;
  });
  attach('cv-fair', frac => {
    const s = S.telemetry.fair_series || [];
    if (!s.length) return '';
    const d = s[Math.min(s.length - 1, Math.floor(frac * s.length))];
    return `P* ${Number(d.p_star_c).toFixed(2)}c | Kalshi ${Number(d.kalshi_c).toFixed(1)}c | PM US ${Number(d.bid_c).toFixed(1)}/${Number(d.ask_c).toFixed(1)}c | Edge ${Number(d.edge_c).toFixed(2)}c`;
  });
})();
</script>
</body>
</html>
""".encode("utf-8")
