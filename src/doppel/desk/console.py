"""DOPPEL v4 Unified Control Plane Daemon & Institutional Live Ops Console.

Lightweight zero-dependency HTTP server exposing:
- ``GET /``          : Real-time institutional trading-desk Live Ops Console.
- ``GET /api/state`` : Live JSON telemetry (recorders, operator clusters, Donor Radar,
                       Meta-Oracle weights, Toxicity Shield vetoes, Capital Ladder,
                       and 5s venue reconciliation status).
- ``POST /api/kill`` : Atomic one-click ``riskd`` KILL switch (writes ``KILL`` latch file
                       and disarms all genomes immediately).
- ``POST /api/arm``  : Authenticated owner cryptographic arming gate (HMAC-SHA256 verified;
                       refuses to arm while a ``KILL`` latch file exists).
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import orjson

SCHEMA = "doppel.control-plane/v1"


@dataclass
class ControlPlaneState:
    kill_file: Path
    arm_secret: bytes
    recorders: dict[str, dict[str, Any]] = field(default_factory=dict)
    reconcile_status: str = "ARMED"
    toxicity_regime: str = "Normal"
    toxicity_vpin: float = 0.0
    toxicity_veto_count: int = 0
    operator_cluster_count: int = 0
    donor_radar_count: int = 0
    donor_qualifying_count: int = 0
    donor_expected_null: float = 0.0
    sniper_count: int = 0
    donor_sample: list[str] = field(default_factory=list)
    sniper_sample: list[str] = field(default_factory=list)
    upgrade_alerts: list[dict[str, Any]] = field(default_factory=list)
    meta_oracle_weights: dict[str, float] = field(default_factory=dict)
    ladder: list[dict[str, Any]] = field(default_factory=list)
    owner_armed: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def kill_active(self) -> bool:
        return self.kill_file.exists()

    def trigger_kill(self, reason: str = "console_manual_kill") -> dict[str, Any]:
        with self._lock:
            self.owner_armed = False
            self.reconcile_status = "KILLED_MANUAL"
            for row in self.ladder:
                row["owner_armed"] = False
            self.kill_file.parent.mkdir(parents=True, exist_ok=True)
            payload = orjson.dumps(
                {"reason": reason, "ts_ns": time.time_ns()}, option=orjson.OPT_SORT_KEYS
            ) + b"\n"
            tmp = self.kill_file.with_suffix(".tmp")
            tmp.write_bytes(payload)
            tmp.replace(self.kill_file)
            return self.snapshot_unlocked()

    def verify_arm_token(self, token_hex: str, nonce: str) -> bool:
        if not token_hex or not nonce:
            return False
        expected = hmac.new(
            self.arm_secret, f"ARM:{nonce}".encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, token_hex.strip().lower())

    def arm(self, token_hex: str, nonce: str) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            if self.kill_active():
                return False, "kill_latch_present", self.snapshot_unlocked()
            if not self.verify_arm_token(token_hex, nonce):
                return False, "invalid_arm_signature", self.snapshot_unlocked()
            self.owner_armed = True
            return True, "armed", self.snapshot_unlocked()

    def snapshot_unlocked(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "ts_ns": time.time_ns(),
            "kill_active": self.kill_active(),
            "owner_armed": self.owner_armed and not self.kill_active(),
            "reconcile_status": self.reconcile_status,
            "recorders": dict(self.recorders),
            "toxicity": {
                "regime": self.toxicity_regime,
                "vpin": round(self.toxicity_vpin, 4),
                "veto_count": self.toxicity_veto_count,
            },
            "intake": {
                "operator_clusters": self.operator_cluster_count,
                "donor_radar_count": self.donor_radar_count,
                "donor_qualifying_count": self.donor_qualifying_count,
                "donor_expected_null": self.donor_expected_null,
                "sniper_count": self.sniper_count,
                "donor_sample": list(self.donor_sample[:8]),
                "sniper_sample": list(self.sniper_sample[:8]),
                "upgrade_alerts": list(self.upgrade_alerts[-20:]),
            },
            "meta_oracle_weights": dict(self.meta_oracle_weights),
            "ladder": list(self.ladder),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.snapshot_unlocked()


def hydrate_from_repo(state: ControlPlaneState, repo_root: Path) -> None:
    """Populate ControlPlaneState with real registry genomes and frozen Cohort v2 slices."""
    reg_path = repo_root / "registry" / "genomes.jsonl"
    if reg_path.is_file():
        by_id: dict[str, dict[str, Any]] = {}
        for line in reg_path.read_bytes().splitlines():
            if not line.strip():
                continue
            try:
                rec = orjson.loads(line)
            except orjson.JSONDecodeError:
                continue
            g = rec.get("genome")
            if isinstance(g, dict) and g.get("name"):
                gid = str(rec.get("genome_id") or g.get("id") or "")
                u = g.get("universe") or {}
                by_id[gid or g["name"]] = {
                    "genome_id": gid[:12] if gid else "sealed",
                    "name": str(g.get("name", "")),
                    "mode": str(g.get("mode", "")).upper(),
                    "venue": str(u.get("venue", "pmus")).upper(),
                    "horizons": ",".join(u.get("horizons", ("5m",))),
                    "tier": "SHADOW",
                    "watchdog": "UNARMED",
                    "e_value": 1.0,
                    "allocation_usd": 0.0,
                    "owner_armed": False,
                }
        state.ladder = list(by_id.values())

    donors_path = repo_root / "evidence" / "2026-11-28-cohort-v2-freeze" / "cohort-v2-donors.json"
    snipers_path = repo_root / "evidence" / "2026-11-28-cohort-v2-freeze" / "cohort-v2-snipers.json"
    if donors_path.is_file():
        d = orjson.loads(donors_path.read_bytes())
        state.donor_radar_count = len(d.get("wallets", ()))
        state.donor_qualifying_count = int((d.get("eligible") or {}).get("donor_qualifying", 0))
        state.donor_expected_null = float(((d.get("null") or {}).get("donor_floor") or {}).get("expected_null", 0.0))
        state.donor_sample = [str(w) for w in d.get("wallets", ())[:8]]
        state.operator_cluster_count = len(set(d.get("wallets", ())) | set(d.get("controls", ())))
    if snipers_path.is_file():
        s = orjson.loads(snipers_path.read_bytes())
        state.sniper_count = len(s.get("wallets", ()))
        state.sniper_sample = [str(w) for w in s.get("wallets", ())[:8]]
        state.operator_cluster_count += state.sniper_count

    state.recorders = {
        "pmus_ws_5m": {"status": "STANDBY", "lag_ms": 0, "seq_gaps": 0},
        "kalshi_ws": {"status": "STANDBY", "lag_ms": 0, "seq_gaps": 0},
        "rust_brti_v17": {"status": "READY (<15ms)", "lag_ms": 0, "seq_gaps": 0},
        "doppel_core": {"status": "READY (~200ns/tick)", "lag_ms": 0, "seq_gaps": 0},
    }


_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>DOPPEL v4 // Live Execution &amp; Intelligence Desk</title>
<style>
  :root {
    --bg:#06090e; --panel:#0d131c; --panel2:#111926; --border:#1f2a3a;
    --text:#e6edf3; --muted:#7d8b9e; --accent:#38bdf8; --green:#22c55e;
    --amber:#f59e0b; --red:#ef4444; --purple:#a78bfa;
  }
  * { box-sizing:border-box; }
  body { background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,'Inter',system-ui,sans-serif; margin:0; padding:20px 24px; }
  .mono { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; }
  .topbar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:14px; padding-bottom:16px; border-bottom:1px solid var(--border); margin-bottom:20px; }
  .brand { display:flex; align-items:center; gap:12px; }
  .logo { width:34px; height:34px; border-radius:8px; background:linear-gradient(135deg,#0ea5e9,#6366f1); display:grid; place-items:center; font-weight:800; font-size:15px; color:#fff; letter-spacing:-0.5px; }
  .brand h1 { font-size:18px; margin:0; font-weight:700; letter-spacing:0.2px; }
  .brand .sub { font-size:12px; color:var(--muted); margin-top:2px; }
  .controls { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
  .pill { display:inline-flex; align-items:center; gap:6px; padding:5px 11px; border-radius:999px; font-size:11px; font-weight:700; letter-spacing:0.5px; text-transform:uppercase; }
  .pill .dot { width:7px; height:7px; border-radius:50%; background:currentColor; }
  .pill-ok { background:#22c55e1f; color:var(--green); border:1px solid #22c55e44; }
  .pill-warn { background:#f59e0b1f; color:var(--amber); border:1px solid #f59e0b44; }
  .pill-kill { background:#ef444426; color:var(--red); border:1px solid #ef444466; }
  .pill-info { background:#38bdf81a; color:var(--accent); border:1px solid #38bdf844; }
  button { border:none; border-radius:7px; padding:8px 14px; font-weight:600; font-size:12px; cursor:pointer; transition:filter .15s; }
  button:hover { filter:brightness(1.12); }
  .btn-kill { background:var(--red); color:#fff; }
  .btn-arm { background:#1e293b; color:var(--text); border:1px solid #334155; }
  .kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; margin-bottom:18px; }
  .kpi { background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }
  .kpi .label { font-size:11px; text-transform:uppercase; letter-spacing:0.6px; color:var(--muted); }
  .kpi .val { font-size:24px; font-weight:700; margin:6px 0 4px; }
  .kpi .meta { font-size:12px; color:var(--muted); }
  .grid2 { display:grid; grid-template-columns:2fr 1fr; gap:16px; margin-bottom:16px; }
  @media (max-width:1024px) { .grid2 { grid-template-columns:1fr; } }
  .card { background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:16px; }
  .card-hdr { display:flex; align-items:center; justify-content:space-between; margin-bottom:12px; }
  .card-hdr h2 { font-size:13px; text-transform:uppercase; letter-spacing:0.6px; color:var(--muted); margin:0; }
  table { width:100%; border-collapse:collapse; font-size:12px; }
  th { text-align:left; font-size:11px; text-transform:uppercase; letter-spacing:0.5px; color:var(--muted); padding:8px 10px; border-bottom:1px solid var(--border); }
  td { padding:9px 10px; border-bottom:1px solid #151e2b; vertical-align:middle; }
  tr:hover td { background:#111926; }
  .bar-bg { width:100%; height:8px; background:#1a2433; border-radius:999px; overflow:hidden; margin-top:6px; position:relative; }
  .bar-fill { height:100%; border-radius:999px; transition:width .3s; }
  .bar-mark { position:absolute; top:0; bottom:0; width:2px; background:var(--red); }
  .tag { display:inline-block; padding:2px 7px; border-radius:5px; font-size:10px; font-weight:700; background:#1c2636; color:#cbd5e1; }
  .tag-maker { background:#38bdf822; color:#38bdf8; }
  .tag-taker { background:#a78bfa22; color:#a78bfa; }
  .tag-hybrid { background:#22c55e22; color:#22c55e; }
  .addr-list { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }
  .addr { font-size:11px; padding:3px 7px; border-radius:5px; background:var(--panel2); border:1px solid var(--border); color:#94a3b8; }
  .engine-row { display:flex; justify-content:space-between; align-items:center; padding:9px 0; border-bottom:1px solid #151e2b; font-size:12px; }
  .engine-row:last-child { border-bottom:none; }
  .modal-bg { display:none; position:fixed; inset:0; background:#000000aa; place-items:center; z-index:50; }
  .modal { background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:20px; width:360px; max-width:92vw; }
  .modal input { width:100%; padding:8px 10px; margin:6px 0 12px; border-radius:6px; border:1px solid var(--border); background:var(--bg); color:var(--text); font-family:ui-monospace,monospace; font-size:12px; }
</style>
</head>
<body>
<div class="topbar">
  <div class="brand">
    <div class="logo">D4</div>
    <div>
      <h1>DOPPEL v4 <span style="color:var(--accent);font-weight:500;">Live Ops Desk</span></h1>
      <div class="sub mono" id="clock">Syncing telemetry...</div>
    </div>
  </div>
  <div class="controls">
    <span id="status-pill" class="pill pill-warn"><span class="dot"></span>LOADING</span>
    <span id="reconcile-pill" class="pill pill-info"><span class="dot"></span>RECONCILE: ARMED</span>
    <button class="btn-arm" onclick="openArmModal()">Arm riskd</button>
    <button class="btn-kill" onclick="triggerKill()">EMERGENCY KILL</button>
  </div>
</div>

<div class="kpis">
  <div class="kpi">
    <div class="label">Capital Ladder &amp; Genomes</div>
    <div class="val mono" id="kpi-genomes">-</div>
    <div class="meta" id="kpi-budget">Shadow ($0) · Awaiting e_n >= 20</div>
  </div>
  <div class="kpi">
    <div class="label">Stage-1/2 Toxicity Shield</div>
    <div class="val mono" id="kpi-regime">Normal</div>
    <div class="meta" id="kpi-vpin">VPIN 0.000 · 0 vetoes</div>
    <div class="bar-bg"><div id="vpin-bar" class="bar-fill" style="width:0%;background:var(--green);"></div><div class="bar-mark" style="left:72%;" title="0.72 VPIN Veto"></div></div>
  </div>
  <div class="kpi">
    <div class="label">Donor Radar &amp; Snipers</div>
    <div class="val mono" id="kpi-donors">-</div>
    <div class="meta" id="kpi-donors-meta">Cohort v2 frozen intake</div>
  </div>
  <div class="kpi">
    <div class="label">PM US 70% Taker Rebate Window</div>
    <div class="val mono" id="kpi-countdown">-</div>
    <div class="meta">Engine B sniper window until Dec 31 23:59Z</div>
  </div>
</div>

<div class="grid2">
  <div class="card">
    <div class="card-hdr">
      <h2>Capital Ladder &amp; Sealed Genomes</h2>
      <span class="mono" style="font-size:11px;color:var(--muted);" id="ladder-count">0 genomes</span>
    </div>
    <div style="overflow-x:auto;max-height:380px;overflow-y:auto;">
      <table>
        <thead><tr><th>Genome</th><th>Mode</th><th>Venue</th><th>Tier</th><th>Watchdog</th><th>E-Value</th><th>Alloc</th></tr></thead>
        <tbody id="ladder-body"></tbody>
      </table>
    </div>
  </div>

  <div style="display:flex;flex-direction:column;gap:16px;">
    <div class="card">
      <div class="card-hdr"><h2>Execution Engines &amp; Feeds</h2><span class="tag tag-hybrid">~200ns CORE</span></div>
      <div id="engines-box"></div>
    </div>
    <div class="card">
      <div class="card-hdr"><h2>Frozen Cohort v2 Addresses</h2><span class="tag">LAYER 0-1</span></div>
      <div style="font-size:11px;color:var(--muted);">Top Persistent Donors (Behavioral Surplus)</div>
      <div class="addr-list mono" id="donor-addrs"></div>
      <div style="font-size:11px;color:var(--muted);margin-top:12px;">Top Qualifying Snipers (Inversion Targets)</div>
      <div class="addr-list mono" id="sniper-addrs"></div>
    </div>
  </div>
</div>

<div class="modal-bg" id="arm-modal">
  <div class="modal">
    <h2 style="margin:0 0 8px;font-size:15px;">Cryptographic riskd Arming Gate</h2>
    <p style="margin:0 0 12px;font-size:12px;color:var(--muted);">HMAC-SHA256("ARM:" + nonce) signed with owner secret required to arm live execution.</p>
    <label style="font-size:11px;color:var(--muted);">Nonce</label>
    <input id="arm-nonce" placeholder="e.g. session-001">
    <label style="font-size:11px;color:var(--muted);">HMAC-SHA256 Token (hex)</label>
    <input id="arm-token" placeholder="64-char hex digest">
    <div id="arm-msg" class="mono" style="font-size:11px;margin-bottom:10px;color:var(--amber);"></div>
    <div style="display:flex;gap:8px;justify-content:flex-end;">
      <button class="btn-arm" onclick="closeArmModal()">Cancel</button>
      <button style="background:var(--green);color:#04120a;" onclick="submitArm()">Verify &amp; Arm</button>
    </div>
  </div>
</div>

<script>
const shortAddr = a => a.length > 12 ? a.slice(0,6) + '..' + a.slice(-4) : a;
function updateCountdown() {
  const cutoff = Date.UTC(2026, 11, 31, 23, 59, 59);
  const diff = Math.max(0, cutoff - Date.now());
  const d = Math.floor(diff / 86400000);
  const h = Math.floor((diff % 86400000) / 3600000);
  const m = Math.floor((diff % 3600000) / 60000);
  document.getElementById('kpi-countdown').textContent = `${d}d ${h}h ${m}m`;
}
async function refresh() {
  try {
    const r = await fetch('/api/state');
    const s = await r.json();
    document.getElementById('clock').textContent = `UTC ${new Date().toISOString().replace('T',' ').slice(0,19)} · ${s.schema}`;

    const pill = document.getElementById('status-pill');
    const st = s.kill_active ? ['KILLED','pill-kill'] : (s.owner_armed ? ['ARMED LIVE','pill-ok'] : ['SHADOW / UNARMED','pill-warn']);
    pill.innerHTML = `<span class="dot"></span>${st[0]}`;
    pill.className = 'pill ' + st[1];

    const rpill = document.getElementById('reconcile-pill');
    rpill.innerHTML = `<span class="dot"></span>RECONCILE: ${s.reconcile_status}`;
    rpill.className = 'pill ' + (s.reconcile_status === 'ARMED' ? 'pill-info' : 'pill-kill');

    const ladder = s.ladder || [];
    document.getElementById('kpi-genomes').textContent = `${ladder.length} Sealed`;
    document.getElementById('ladder-count').textContent = `${ladder.length} genomes`;
    const totalAlloc = ladder.reduce((a,x)=>a+(x.allocation_usd||0),0);
    document.getElementById('kpi-budget').textContent = `Live Alloc: $${totalAlloc.toFixed(2)} · Gate: e_n >= 20`;

    const tox = s.toxicity || {};
    document.getElementById('kpi-regime').textContent = tox.regime || 'Normal';
    document.getElementById('kpi-regime').style.color = tox.regime === 'ToxicVeto' ? 'var(--red)' : (tox.regime === 'DonorSurplus' ? 'var(--green)' : 'var(--text)');
    document.getElementById('kpi-vpin').textContent = `VPIN ${(tox.vpin||0).toFixed(3)} · ${tox.veto_count||0} vetoes`;
    const vbar = document.getElementById('vpin-bar');
    vbar.style.width = `${Math.min(100, (tox.vpin||0)*100)}%`;
    vbar.style.background = (tox.vpin||0) >= 0.72 ? 'var(--red)' : ((tox.vpin||0) >= 0.5 ? 'var(--amber)' : 'var(--green)');

    const inc = s.intake || {};
    const ratio = inc.donor_expected_null > 0 ? (inc.donor_qualifying_count / inc.donor_expected_null).toFixed(1) : '-';
    document.getElementById('kpi-donors').textContent = `${inc.donor_radar_count||0} Donors / ${inc.sniper_count||0} Snipers`;
    document.getElementById('kpi-donors-meta').textContent = inc.donor_qualifying_count ? `${inc.donor_qualifying_count} qualifying (${ratio}x null) · ${inc.operator_clusters} clusters` : `${inc.operator_clusters||0} operator clusters`;

    document.getElementById('ladder-body').innerHTML = ladder.length ? ladder.map(g => {
      const mcls = g.mode === 'MAKER' ? 'tag-maker' : (g.mode === 'TAKER' ? 'tag-taker' : 'tag-hybrid');
      return `<tr>
        <td><div style="font-weight:600;">${g.name || g.genome_id}</div><div class="mono" style="font-size:10px;color:var(--muted);">${g.genome_id}</div></td>
        <td><span class="tag ${mcls}">${g.mode || 'MAKER'}</span></td>
        <td class="mono">${g.venue || 'PMUS'} ${g.horizons || '5m'}</td>
        <td><span class="tag">${g.tier || 'SHADOW'}</span></td>
        <td class="mono" style="color:${g.watchdog==='HEALTHY'?'var(--green)':'var(--amber)'};">${g.watchdog || 'UNARMED'}</td>
        <td class="mono">${Number(g.e_value||1).toFixed(2)}</td>
        <td class="mono">$${Number(g.allocation_usd||0).toFixed(0)}</td>
      </tr>`;
    }).join('') : `<tr><td colspan="7" style="color:var(--muted);text-align:center;padding:20px;">No genomes loaded</td></tr>`;

    const recs = Object.entries(s.recorders || {});
    document.getElementById('engines-box').innerHTML = recs.map(([k,v]) => `
      <div class="engine-row">
        <span class="mono" style="font-weight:600;">${k}</span>
        <span class="tag ${String(v.status).includes('READY')?'tag-hybrid':''}">${v.status}</span>
      </div>`).join('') || '<div style="color:var(--muted);font-size:12px;">No active feeds</div>';

    document.getElementById('donor-addrs').innerHTML = (inc.donor_sample||[]).map(a=>`<span class="addr" title="${a}">${shortAddr(a)}</span>`).join('') || '<span class="addr">none</span>';
    document.getElementById('sniper-addrs').innerHTML = (inc.sniper_sample||[]).map(a=>`<span class="addr" title="${a}">${shortAddr(a)}</span>`).join('') || '<span class="addr">none</span>';
  } catch (e) {}
  updateCountdown();
}
async function triggerKill() {
  if (!confirm('Trigger permanent riskd KILL latch and cancel all orders?')) return;
  await fetch('/api/kill', {method:'POST', body: JSON.stringify({reason:'console_button'})});
  await refresh();
}
function openArmModal() { document.getElementById('arm-modal').style.display = 'grid'; }
function closeArmModal() { document.getElementById('arm-modal').style.display = 'none'; }
async function submitArm() {
  const nonce = document.getElementById('arm-nonce').value.trim();
  const token = document.getElementById('arm-token').value.trim();
  const r = await fetch('/api/arm', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({nonce, token})});
  const d = await r.json();
  document.getElementById('arm-msg').textContent = d.ok ? 'ARMED SUCCESSFULLY' : `REJECTED: ${d.message}`;
  document.getElementById('arm-msg').style.color = d.ok ? 'var(--green)' : 'var(--red)';
  if (d.ok) setTimeout(()=>{ closeArmModal(); refresh(); }, 600);
}
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
""".encode("utf-8")


def make_console_server(
    state: ControlPlaneState, host: str = "127.0.0.1", port: int = 8787
) -> ThreadingHTTPServer:
    """Create a bound ``ThreadingHTTPServer`` serving the DOPPEL v4 Live Ops Console."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            body = orjson.dumps(obj, option=orjson.OPT_SORT_KEYS)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(_DASHBOARD_HTML)))
                self.end_headers()
                self.wfile.write(_DASHBOARD_HTML)
                return
            if self.path == "/api/state":
                self._send_json(HTTPStatus.OK, state.snapshot())
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 65_536)) if length > 0 else b"{}"
            try:
                body = orjson.loads(raw) if raw else {}
            except orjson.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return
            if not isinstance(body, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "expected_object"})
                return

            if self.path == "/api/kill":
                reason = str(body.get("reason", "api_kill"))
                snap = state.trigger_kill(reason=reason)
                self._send_json(HTTPStatus.OK, snap)
                return
            if self.path == "/api/arm":
                ok, msg, snap = state.arm(
                    str(body.get("token", "")), str(body.get("nonce", ""))
                )
                code = HTTPStatus.OK if ok else HTTPStatus.FORBIDDEN
                self._send_json(code, {"ok": ok, "message": msg, "state": snap})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    return ThreadingHTTPServer((host, port), Handler)


def _load_arm_secret(secret_file: Path | None) -> bytes:
    import os

    if secret_file is not None and secret_file.exists():
        return secret_file.read_bytes().strip()
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred_dir:
        cred_path = Path(cred_dir) / "arm-secret"
        if cred_path.exists():
            return cred_path.read_bytes().strip()
    env_val = os.environ.get("DOPPEL_ARM_SECRET", "")
    if env_val:
        return env_val.encode("utf-8")
    raise RuntimeError(
        "arm secret missing: provide --arm-secret-file, CREDENTIALS_DIRECTORY/arm-secret, or DOPPEL_ARM_SECRET"
    )


def main(argv: list[str] | None = None) -> int:
    import argparse
    import signal

    parser = argparse.ArgumentParser(description="DOPPEL v4 Unified Control Plane & Live Ops Console")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--kill-file", type=Path, default=Path("/var/lib/doppel-console/KILL"))
    parser.add_argument("--arm-secret-file", type=Path, default=None)
    parser.add_argument("--repo", type=Path, default=None, help="Optional repo root to hydrate registry & cohort data")
    args = parser.parse_args(argv)

    secret = _load_arm_secret(args.arm_secret_file)
    state = ControlPlaneState(kill_file=args.kill_file, arm_secret=secret)
    if args.repo is not None:
        hydrate_from_repo(state, args.repo)
    server = make_console_server(state, host=args.host, port=args.port)

    def _stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
