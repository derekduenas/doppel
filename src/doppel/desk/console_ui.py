"""The desk console page: one self-contained HTML document, no external resources.

Rules the script follows:
- Every number shown comes from ``/api/state``. Nothing is computed, filled in or animated without data.
- Data is inserted with ``textContent`` / DOM nodes only, never as HTML, so a journal or tape string
  cannot inject markup or script. Buttons carry data in ``data-*`` attributes, not inline handlers.
- Each panel renders inside its own try/catch: one bad value shows an error in that panel and the rest
  of the page keeps updating.
"""

from __future__ import annotations

_CSS = r"""
:root{--bg:#0b0f14;--panel:#121821;--panel2:#18202b;--line:#253041;--text:#e6edf5;--muted:#8a98ab;--dim:#5d6b7e;
--blue:#5b9cf6;--amber:#f2b84b;--green:#3fb97f;--red:#ef6461;--violet:#a68bf0;--chip:#1d2633}
@media (prefers-color-scheme: light){:root{--bg:#f4f6f9;--panel:#fff;--panel2:#f7f9fc;--line:#dde3ea;--text:#18202b;
--muted:#5b6778;--dim:#8a96a6;--chip:#eef2f7}}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--text);
font:13px/1.45 ui-sans-serif,-apple-system,"Segoe UI",Roboto,sans-serif}
.mono,td.num,.num{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-variant-numeric:tabular-nums}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 16px;
background:var(--panel);border-bottom:1px solid var(--line)}
.brand{font-weight:700;font-size:15px;letter-spacing:.2px}.brand small{color:var(--muted);font-weight:500}
.chip{display:inline-flex;align-items:center;gap:6px;padding:2px 9px;border-radius:999px;background:var(--chip);
color:var(--muted);font-size:11.5px;font-weight:600;white-space:nowrap}
.chip.ok{color:var(--green)}.chip.bad{color:var(--red)}.chip.warn{color:var(--amber)}.chip.info{color:var(--blue)}
.dot{width:7px;height:7px;border-radius:50%;background:currentColor}
.spacer{flex:1}
button{font:inherit;border-radius:7px;border:1px solid var(--line);background:var(--panel2);color:var(--text);
padding:5px 11px;cursor:pointer}button:hover{border-color:var(--muted)}
button.danger{background:#5a1d22;border-color:#7a2a30;color:#ffd9d8;font-weight:700}
button.danger.small{padding:2px 8px;font-size:11.5px;font-weight:600}
main{padding:14px 16px 40px;display:grid;gap:14px;max-width:1500px;margin:0 auto}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(440px,1fr));gap:14px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;min-width:0}
.card h2{margin:0 0 8px;font-size:12px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;color:var(--muted);
display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.card h2 .sub{text-transform:none;letter-spacing:0;font-weight:500;color:var(--dim)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}
.kpi{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:9px 11px}
.kpi .l{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.5px}
.kpi .v{font-size:20px;font-weight:700;margin-top:2px}.kpi .s{color:var(--dim);font-size:11px}
.pos{color:var(--green)}.neg{color:var(--red)}.mutedv{color:var(--muted)}
.row{display:flex;gap:14px;flex-wrap:wrap;align-items:baseline}
.big{font-size:22px;font-weight:700}
.bar{height:5px;background:var(--chip);border-radius:3px;overflow:hidden;margin:6px 0 8px}.bar>i{display:block;height:100%;background:var(--blue)}
canvas{width:100%;display:block}
table{width:100%;border-collapse:collapse}th,td{padding:5px 7px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.4px}
td.num,th.num{text-align:right}tr.sel td{background:var(--panel2)}tbody tr.click{cursor:pointer}tbody tr.click:hover td{background:var(--panel2)}
.ladder{display:grid;grid-template-columns:1fr 1fr;gap:10px}.lad{font-size:12px}
.lad div{display:flex;justify-content:space-between;position:relative;padding:1px 6px}
.lad div span{position:relative;z-index:1}.lad div i{position:absolute;inset:0 auto 0 0;opacity:.18}
.lad.b i{background:var(--green)}.lad.a i{background:var(--red)}
.note{color:var(--dim);font-size:11.5px}.err{color:var(--red);font-size:11.5px}
.scroll{overflow:auto}.ev{max-height:300px;overflow:auto;font-size:12px}
.ev div{display:grid;grid-template-columns:70px 78px 1fr;gap:8px;padding:3px 0;border-bottom:1px solid var(--line)}
.k-FILL{color:var(--blue)}.k-SETTLE{color:var(--violet)}.k-KILL,.k-ERROR{color:var(--red)}.k-RECORDER{color:var(--amber)}.k-PAPER{color:var(--green)}
#stale{display:none;background:#5a1d22;color:#ffd9d8;text-align:center;padding:4px;font-weight:700}
dialog{background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:10px;max-width:460px}
dialog::backdrop{background:#0008}input[type=text]{width:100%;padding:6px 8px;border-radius:6px;border:1px solid var(--line);
background:var(--panel2);color:var(--text);font:inherit}
.src{display:flex;flex-wrap:wrap;gap:6px}
footer{color:var(--dim);font-size:11.5px;max-width:1500px;margin:0 auto;padding:0 16px 30px}
"""

_HTML_BODY = r"""
<div id="stale">NO DATA FOR <span id="staleS">?</span> s: the page is showing old values</div>
<header>
  <div class="brand">DOPPEL desk <small>BTC up/down · PM US</small></div>
  <span class="chip info" title="No order path exists in this console; paper runtimes have no network and no credentials">PAPER ONLY · no orders</span>
  <span id="feedChip" class="chip">connecting</span>
  <span id="freezeChip" class="chip">freeze ?</span>
  <span id="commitChip" class="chip mono">commit ?</span>
  <span class="spacer"></span>
  <span id="clock" class="chip mono">UTC --:--:--</span>
  <button id="killAll" class="danger" title="Write the global kill file every paper runtime watches">Halt all paper</button>
</header>
<main>
  <section class="card"><h2>System health <span class="sub">recorder sources from status.json · per stream, not per unit</span></h2>
    <div id="health" class="src"></div><div id="healthNote" class="note" style="margin-top:6px"></div></section>

  <section class="grid2">
    <div class="card" id="w5"></div>
    <div class="card" id="w15"></div>
  </section>

  <section class="card"><h2>BRTI <span class="sub">received one-second values, last 15 min · dashed lines: indicative strikes</span></h2>
    <div class="row"><span id="brtiLast" class="big mono">–</span><span id="brtiAge" class="note"></span></div>
    <canvas id="brtiChart" height="150"></canvas></section>

  <section class="card"><h2>Paper desk <span class="sub">frozen twin fill model on the live tape · not real fills · P&amp;L = sum of settled windows</span></h2>
    <div id="paperKpis" class="kpis"></div>
    <div class="scroll" style="margin-top:10px"><table><thead><tr>
      <th>Runtime</th><th>Registry</th><th>State</th><th class="num">Realized $</th><th class="num">Fills</th>
      <th class="num">Traded / settled</th><th class="num">Win</th><th class="num">Fees $</th><th class="num">Inventory</th>
      <th class="num">Resting</th><th class="num">Last cycle</th><th>Journal</th><th></th></tr></thead>
      <tbody id="rtBody"></tbody></table></div>
    <div id="paperNote" class="note" style="margin-top:6px"></div>
  </section>

  <section class="grid2">
    <div class="card"><h2>Runtime detail <span id="detName" class="sub">select a runtime</span></h2>
      <canvas id="pnlChart" height="170"></canvas><div id="detMeta" class="note" style="margin:6px 0"></div>
      <div class="scroll"><table><thead><tr><th>Time</th><th>Window</th><th>Role</th><th>Side</th>
        <th class="num">Px</th><th class="num">Qty</th><th class="num">Fee $</th><th class="num">Inv</th></tr></thead>
        <tbody id="detFills"></tbody></table></div></div>
    <div class="card"><h2>Settled windows &amp; risk <span class="sub">selected runtime</span></h2>
      <div class="scroll"><table><thead><tr><th>Window</th><th class="num">Fills</th><th class="num">Net $</th>
        <th class="num">Strike</th><th class="num">Settle</th><th>Outcome</th></tr></thead><tbody id="detSettles"></tbody></table></div>
      <div id="detRisk" class="note" style="margin-top:8px"></div></div>
  </section>

  <section class="card"><h2>Events <span class="sub">derived from journals and the recorder status</span></h2><div id="events" class="ev"></div></section>
  <div id="pageErr" class="err"></div>
</main>
<footer>
  Market data: what the recorder received (PM US WebSocket books, Kalshi REST books, BRTI). Strikes for live windows are
  indicative (mean of the 60 received BRTI seconds before the open); settled strikes come from the paper journals.
  Kalshi KXBTC15M is shown beside the PM US 15m window that closes at the same instant: a comparison of two different
  contracts, never a locked pair. Paper results: each runtime is a <span class="mono">doppel-paper</span> process with no
  network and no credentials, running a sealed genome through the frozen twin engine; every journal line is hash-chained
  and verified here as it is read.
</footer>
<dialog id="killDlg"><form method="dialog">
  <h3 style="margin-top:0">Halt <span id="killWhat"></span>?</h3>
  <p class="note">Writes a kill file that the paper runtime(s) watch. Each runtime cancels its paper quotes, settles open
  windows and stops. A halt is permanent for that journal; restarting means a new journal (an ops step).</p>
  <label class="note">Reason<input id="killReason" type="text" value="halted from console" maxlength="200"></label>
  <div class="row" style="justify-content:flex-end;margin-top:12px"><button value="cancel">Cancel</button>
  <button id="killGo" class="danger" value="go">Halt</button></div>
  <div id="killMsg" class="note"></div></form></dialog>
"""

_JS = r"""
(() => {
'use strict';
let S = null, lastAt = 0, selected = null, killScope = null;
const $ = id => document.getElementById(id);
const el = (tag, attrs, ...kids) => { const n = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) { if (v == null) continue;
    if (k === 'class') n.className = v; else if (k === 'text') n.textContent = v; else n.setAttribute(k, v); }
  for (const c of kids) if (c != null) n.append(c instanceof Node ? c : document.createTextNode(String(c))); return n; };
const clear = n => { while (n.firstChild) n.removeChild(n.firstChild); return n; };
const fin = v => typeof v === 'number' && isFinite(v);
const usd = v => fin(v) ? (v < 0 ? '−$' : '$') + Math.abs(v).toFixed(2) : '–';
const cls = v => fin(v) ? (v > 0 ? 'pos' : v < 0 ? 'neg' : 'mutedv') : 'mutedv';
const pct = p => fin(p) ? (p * 100).toFixed(1) + '¢' : '–';
const hms = s => fin(s) ? new Date(s * 1000).toISOString().slice(11, 19) : '–';
const age = s => fin(s) ? (s < 60 ? s.toFixed(1) + ' s' : (s / 60).toFixed(1) + ' min') : '–';
const mmss = s => fin(s) ? `${Math.floor(Math.max(0, s) / 60)}:${String(Math.floor(Math.max(0, s) % 60)).padStart(2, '0')}` : '–';
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const errs = {};
function panel(name, fn) { try { fn(); delete errs[name]; } catch (e) { errs[name] = name + ': ' + e.message; }
  $('pageErr').textContent = Object.values(errs).join(' · '); }

// ---------------------------------------------------------------- canvas line chart
function chart(cv, series, opt) {
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth || 600, h = +cv.getAttribute('height') || 150;
  if (cv.width !== Math.round(w * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
  const c = cv.getContext('2d'); c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, w, h);
  c.font = '10.5px ui-monospace,Menlo,monospace'; c.fillStyle = css('--dim');
  const pts = series.flatMap(s => s.pts).filter(p => fin(p[0]) && fin(p[1]));
  if (pts.length < 2) { c.fillText(opt.empty || 'no data yet', 8, h / 2); return; }
  let x0 = Math.min(...pts.map(p => p[0])), x1 = Math.max(...pts.map(p => p[0]));
  if (fin(opt.xmin)) x0 = opt.xmin; if (fin(opt.xmax)) x1 = opt.xmax;
  const ys = pts.map(p => p[1]).concat((opt.hlines || []).filter(l => fin(l.y)).map(l => l.y));
  let y0 = Math.min(...ys), y1 = Math.max(...ys); if (opt.zero) { y0 = Math.min(y0, 0); y1 = Math.max(y1, 0); }
  const pad = (y1 - y0) * 0.08 || Math.abs(y1) * 0.001 || 1; y0 -= pad; y1 += pad;
  const L = 62, R = 8, T = 8, B = 18, X = x => L + (w - L - R) * (x - x0) / ((x1 - x0) || 1), Y = y => T + (h - T - B) * (1 - (y - y0) / ((y1 - y0) || 1));
  c.strokeStyle = css('--line'); c.lineWidth = 1;
  for (let i = 0; i <= 3; i++) { const yv = y0 + (y1 - y0) * i / 3, yy = Y(yv); c.beginPath(); c.moveTo(L, yy); c.lineTo(w - R, yy); c.stroke();
    c.fillText(opt.fmt ? opt.fmt(yv) : yv.toFixed(2), 4, yy + 3); }
  if (opt.zero && y0 < 0 && y1 > 0) { c.strokeStyle = css('--muted'); c.setLineDash([2, 3]); c.beginPath(); c.moveTo(L, Y(0)); c.lineTo(w - R, Y(0)); c.stroke(); c.setLineDash([]); }
  for (const l of opt.hlines || []) if (fin(l.y)) { c.strokeStyle = l.color; c.setLineDash([5, 4]); c.beginPath(); c.moveTo(L, Y(l.y)); c.lineTo(w - R, Y(l.y)); c.stroke(); c.setLineDash([]);
    c.fillStyle = l.color; c.fillText(l.label, w - R - c.measureText(l.label).width, Y(l.y) - 3); }
  c.fillStyle = css('--dim'); c.fillText(opt.xfmt ? opt.xfmt(x0) : '', L, h - 4);
  const xr = opt.xfmt ? opt.xfmt(x1) : ''; c.fillText(xr, w - R - c.measureText(xr).width, h - 4);
  for (const s of series) { const p = s.pts.filter(q => fin(q[0]) && fin(q[1])); if (p.length < 1) continue;
    c.strokeStyle = s.color; c.lineWidth = s.width || 1.6; c.beginPath();
    p.forEach((q, i) => { const xx = X(q[0]), yy = Y(q[1]); if (i === 0) c.moveTo(xx, yy); else if (s.step) { c.lineTo(xx, Y(p[i - 1][1])); c.lineTo(xx, yy); } else c.lineTo(xx, yy); });
    c.stroke(); }
}

// ---------------------------------------------------------------- panels
function header() {
  const fresh = (Date.now() / 1000) - (S.now_s || 0);
  const f = $('feedChip'); const live = fresh < 5;
  f.className = 'chip ' + (live ? 'ok' : 'bad'); clear(f).append(el('span', {class: 'dot'}), live ? 'LIVE DATA' : 'STALE');
  const fz = S.freeze || {}, fc = $('freezeChip');
  fc.className = 'chip ' + (fz.ok ? 'ok' : 'bad');
  fc.textContent = fz.ok ? 'evaluator ' + String(fz.actual).slice(0, 8) + ' = registry' : 'evaluator hash ≠ registry';
  fc.title = 'computed by the console at start: ' + (fz.actual || fz.error || '?') + '\nbound in registry: ' + (fz.bound || []).join(', ');
  $('commitChip').textContent = 'commit ' + (S.deployed_commit ? S.deployed_commit.slice(0, 8) : 'unknown');
}

function health() {
  const m = S.market, box = clear($('health'));
  if (!m) { box.append(el('span', {class: 'chip warn', text: 'no tape configured'})); return; }
  const src = m.recorder.sources || {}; let down = 0;
  for (const [name, v] of Object.entries(src)) { if (!v.connected) down++;
    box.append(el('span', {class: 'chip ' + (v.connected ? 'ok' : 'bad'), title: (v.last_error || 'ok') + '\nmsgs ' + v.msgs + ' · errors ' + v.errors},
      el('span', {class: 'dot'}), name)); }
  const p = S.paper.totals;
  $('healthNote').textContent = `${Object.keys(src).length} sources, ${down} down · status file ${age(m.recorder.status_age_s)} old · ` +
    `BRTI ${age(m.brti.age_s)} old · paper runtimes ${p.running} running / ${p.runtimes} · console tick ${S.tick_cpu_ms} ms CPU` +
    (m.feed_errors.length ? ' · feed error: ' + m.feed_errors[m.feed_errors.length - 1].error : '');
}

function windowCard(node, w) {
  clear(node);
  const now = Date.now() / 1000, tte = w.end - now, n = w.end - w.start, b = w.book;
  node.append(el('h2', null, `${w.horizon} window`, el('span', {class: 'sub mono', text: w.slug})));
  const brti = S.market.brti.last, st = w.strike_indicative;
  node.append(el('div', {class: 'row'},
    el('span', {class: 'big mono', text: mmss(tte)}), el('span', {class: 'note', text: 'to close ' + hms(w.end) + ' UTC'}),
    el('span', {class: 'note', text: 'indicative strike ' + (fin(st) ? '$' + st.toFixed(2) : `pending (${w.strike_seconds}/60 s)`)}),
    fin(st) && fin(brti) ? el('span', {class: 'mono ' + cls(brti - st), text: `BRTI ${brti >= st ? '+' : '−'}$${Math.abs(brti - st).toFixed(2)} vs strike`}) : null));
  const bar = el('div', {class: 'bar'}, el('i')); bar.firstChild.style.width = Math.min(100, 100 * (1 - tte / n)) + '%'; node.append(bar);
  if (!b) { node.append(el('div', {class: 'note', text: 'no PM US WebSocket book received for this window yet'})); }
  else {
    node.append(el('div', {class: 'row'},
      el('span', {class: 'mono'}, 'PM US Up ', el('b', {class: 'pos', text: pct(b.best_bid)}), ' / ', el('b', {class: 'neg', text: pct(b.best_ask)})),
      el('span', {class: 'note', text: 'mid ' + pct(b.mid) + ' · last trade ' + pct(b.last_trade_px) + ' · book ' + age(w.book_age_s) + ' old' + (b.open ? '' : ' · CLOSED')})));
    const cv = el('canvas', {height: '120'}); node.append(cv);
    chart(cv, [{pts: w.mids, color: css('--blue')}], {xmin: 0, xmax: n, fmt: v => v.toFixed(0) + '¢', xfmt: x => '+' + Math.round(x) + 's', empty: 'mid history starts when this window\'s first book arrives'});
    const lad = (rows, kind) => { const box = el('div', {class: 'lad ' + kind}); const mx = Math.max(1, ...rows.map(r => r[1]));
      for (const [px, q] of rows.slice(0, 5)) { const i = el('i'); i.style.width = (100 * q / mx) + '%';
        box.append(el('div', null, i, el('span', {class: 'mono', text: pct(px)}), el('span', {class: 'mono', text: q.toFixed(0)}))); }
      if (!rows.length) box.append(el('div', {class: 'note', text: 'empty'})); return box; };
    node.append(el('div', {class: 'ladder'}, lad(b.bids, 'b'), lad(b.asks, 'a')));
  }
  if (w.horizon === '15m') {
    const k = w.kalshi;
    node.append(el('div', {class: 'note', style: 'margin-top:8px'}, k
      ? el('span', null, 'Kalshi ', el('span', {class: 'mono', text: k.ticker}), ` Yes ${pct(k.best_bid)} / ${pct(k.best_ask)} · ${age(k.age_s)} old · closes the same instant. Different contract and venue: comparison only.`)
      : 'Kalshi: no KXBTC15M book received for the market closing at ' + hms(w.end) + ' UTC'));
  }
  const pr = (w.prints || []).slice(-6).reverse();
  if (pr.length) node.append(el('div', {class: 'note mono', style: 'margin-top:6px'}, 'prints: ' + pr.map(p => `${p.side === 'buy' ? '▲' : '▼'}${pct(p.px)}×${p.qty}`).join('  ')));
}

function market() {
  if (!S.market) return;
  windowCard($('w5'), S.market.windows[0]); windowCard($('w15'), S.market.windows[1]);
  const b = S.market.brti;
  $('brtiLast').textContent = fin(b.last) ? '$' + b.last.toFixed(2) : '–';
  $('brtiAge').textContent = 'last second received ' + age(b.age_s) + ' ago';
  chart($('brtiChart'), [{pts: b.series, color: css('--blue')}],
    {fmt: v => '$' + v.toFixed(0), xfmt: hms, hlines: S.market.windows.map(w => ({y: w.strike_indicative, color: css('--amber'), label: w.horizon + ' strike'}))});
}

function paperDesk() {
  const P = S.paper, t = P.totals, k = clear($('paperKpis'));
  const kpi = (l, v, s, c) => el('div', {class: 'kpi'}, el('div', {class: 'l', text: l}), el('div', {class: 'v ' + (c || ''), text: v}), el('div', {class: 's', text: s || ''}));
  k.append(kpi('Realized (paper)', usd(t.realized_usd), 'sum of settled windows', cls(t.realized_usd)),
    kpi('Runtimes', `${t.running} / ${t.runtimes}`, `${t.halted} halted · ${t.unregistered} unregistered`, t.unregistered ? 'neg' : ''),
    kpi('Fills', String(t.fills), 'twin fill model'), kpi('Settled windows', String(t.settled_windows), ''), kpi('Fees (paper)', usd(t.fees_usd), ''));
  const tb = clear($('rtBody'));
  for (const v of P.runtimes) {
    const stc = {RUNNING: 'ok', HALTED: 'warn', STALLED: 'bad', JOURNAL_BROKEN: 'bad', STARTING: 'info'}[v.state] || '';
    const inv = Object.values(v.inventory || {}).reduce((a, b) => a + b, 0);
    const reg = v.registered ? el('span', {class: 'chip ok', title: `seq ${v.registry.seq} · eval ${v.registry.eval_start} → ${v.registry.eval_end}`, text: v.registry.family})
                             : el('span', {class: 'chip bad', title: 'not in registry/genomes.jsonl: not a counted trial', text: 'UNREGISTERED'});
    const kill = v.state === 'RUNNING' ? el('button', {class: 'danger small', 'data-kill': v.name, text: 'Halt'}) : null;
    const win = v.traded_windows ? (100 * v.winning_windows / v.traded_windows).toFixed(0) + '%' : '–';
    const tr = el('tr', {class: 'click' + (selected === v.name ? ' sel' : ''), 'data-rt': v.name},
      el('td', null, el('b', {text: v.name}), el('div', {class: 'note mono', text: `${v.mode || '?'} · ${(v.horizons || []).join(',')} · ${String(v.genome_id || '').slice(0, 10)}`})),
      el('td', null, reg),
      el('td', null, el('span', {class: 'chip ' + stc, text: v.state + (v.halted ? ' · ' + v.halted : '') + (v.kill_seen ? ' · kill confirmed' : '')})),
      el('td', {class: 'num ' + cls(v.realized_usd), text: usd(v.realized_usd)}), el('td', {class: 'num', text: v.n_fills}),
      el('td', {class: 'num', text: `${v.traded_windows} / ${v.settled_windows}`}), el('td', {class: 'num', text: win}),
      el('td', {class: 'num', text: usd(v.fees_usd)}), el('td', {class: 'num', text: inv ? inv.toFixed(1) : '0'}),
      el('td', {class: 'num', text: (v.resting || []).length}), el('td', {class: 'num', text: age(v.last_cycle_age_s)}),
      el('td', {class: v.chain_error ? 'err' : 'note', title: 'head ' + v.journal_head, text: v.chain_error || `✓ ${v.journal_lines} lines`}),
      el('td', null, kill));
    tb.append(tr);
  }
  if (!P.runtimes.length) tb.append(el('tr', null, el('td', {colspan: '13', class: 'note', text: 'no paper journals under ' + P.root})));
  $('paperNote').textContent = S.kill.all_active ? 'ALL.KILL is present in the control directory: every paper runtime that reads it halts.' : '';
  if (!selected && P.runtimes.length) selected = P.runtimes[0].name;
}

function detail() {
  const v = S.paper.runtimes.find(r => r.name === selected);
  if (!v) { $('detName').textContent = 'select a runtime'; return; }
  $('detName').textContent = v.name;
  chart($('pnlChart'), [{pts: v.curve, color: css('--violet'), step: true}], {zero: true, fmt: v2 => '$' + v2.toFixed(2), xfmt: hms, empty: 'no settled windows yet'});
  $('detMeta').textContent = `opening ${v.opening} · latency ${v.latency_ms} ms · max loss/day $${v.max_loss_per_day} · max inventory ${v.max_inventory} · ` +
    `${v.decisions} decisions · acks ${JSON.stringify(v.ack_counts)} · top skips ${JSON.stringify(v.skips)} · code ${v.code_sha256} · admission ${v.admission}`;
  const fb = clear($('detFills'));
  for (const f of v.fills) fb.append(el('tr', null, el('td', {class: 'mono', text: hms(f.t / 1e9)}), el('td', {class: 'mono', text: String(f.slug || '').slice(-16)}),
    el('td', {text: f.role}), el('td', {class: f.side === 'buy' ? 'pos' : 'neg', text: f.side}), el('td', {class: 'num', text: pct(f.px)}),
    el('td', {class: 'num', text: f.qty}), el('td', {class: 'num', text: usd(f.fee)}), el('td', {class: 'num', text: f.inv})));
  if (!v.fills.length) fb.append(el('tr', null, el('td', {colspan: '8', class: 'note', text: 'no fills yet'})));
  const sb = clear($('detSettles'));
  for (const s of v.recent_settles) sb.append(el('tr', null, el('td', {class: 'mono', text: String(s.slug || '').slice(-16)}), el('td', {class: 'num', text: s.n_fills}),
    el('td', {class: 'num ' + cls(s.net_usd), text: s.status === 'unsettled_worst_case' ? 'worst ' + usd(s.net_usd) : usd(s.net_usd)}),
    el('td', {class: 'num', text: fin(s.ptb) ? s.ptb.toFixed(2) : '–'}), el('td', {class: 'num', text: fin(s.settle) ? s.settle.toFixed(2) : '–'}),
    el('td', {text: s.outcome === 1 ? 'Up' : s.outcome === 0 ? 'Down' : '–'})));
  $('detRisk').textContent = v.risk.length ? 'risk: ' + v.risk.map(r => `${hms(r.t / 1e9)} ${r.event}${r.why ? ' (' + r.why + ')' : ''}${fin(r.day_worst_case_net_usd) ? ' worst ' + usd(r.day_worst_case_net_usd) : ''}`).join(' · ') : 'no risk events';
}

function events() {
  const box = clear($('events'));
  for (const e of S.events) box.append(el('div', null, el('span', {class: 'mono note', text: hms(e.t)}), el('b', {class: 'k-' + e.kind, text: e.kind}), el('span', {text: e.msg})));
  if (!S.events.length) box.append(el('div', {class: 'note', text: 'no events since the console started'}));
}

function render() { if (!S) return; panel('header', header); panel('health', health); panel('market', market); panel('paper', paperDesk); panel('detail', detail); panel('events', events); }

// ---------------------------------------------------------------- data + controls
function onData(txt) { S = JSON.parse(txt); lastAt = Date.now(); render(); }
function connect() { const es = new EventSource('/api/stream'); es.onmessage = ev => { try { onData(ev.data); } catch (e) { $('pageErr').textContent = 'bad frame: ' + e.message; } };
  es.onerror = () => { es.close(); setTimeout(connect, 2000); }; }
setInterval(() => { $('clock').textContent = 'UTC ' + new Date().toISOString().slice(11, 19);
  const gap = (Date.now() - lastAt) / 1000; $('stale').style.display = lastAt && gap > 5 ? 'block' : 'none'; $('staleS').textContent = gap.toFixed(0);
  if (S && S.market) { panel('market', market); } }, 1000);
document.addEventListener('click', e => {
  const k = e.target.closest('[data-kill]'); if (k) { e.stopPropagation(); askKill(k.getAttribute('data-kill')); return; }
  const r = e.target.closest('[data-rt]'); if (r) { selected = r.getAttribute('data-rt'); render(); } });
$('killAll').addEventListener('click', () => askKill('all'));
function askKill(scope) { killScope = scope; $('killWhat').textContent = scope === 'all' ? 'ALL paper runtimes' : scope; $('killMsg').textContent = ''; $('killDlg').showModal(); }
$('killGo').addEventListener('click', async ev => { ev.preventDefault();
  try { const r = await fetch('/api/kill', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Doppel-Desk': 'kill'},
      body: JSON.stringify({scope: killScope, reason: $('killReason').value})});
    const d = await r.json(); $('killMsg').textContent = r.ok ? `Kill file written (${d.file}). Watch the State column: each runtime confirms in its own journal.` : 'Refused: ' + d.error;
    if (r.ok) setTimeout(() => $('killDlg').close(), 2500);
  } catch (e) { $('killMsg').textContent = 'Request failed: ' + e.message; } });
fetch('/api/state').then(r => r.text()).then(onData).catch(() => {}); connect();
})();
"""


def page(nonce: str) -> bytes:
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'><title>DOPPEL desk · paper</title>"
            f"<style>{_CSS}</style></head><body>{_HTML_BODY}<script nonce=\"{nonce}\">{_JS}</script></body></html>").encode()
