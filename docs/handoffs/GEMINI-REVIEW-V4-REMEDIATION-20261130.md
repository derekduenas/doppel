# Review request for Gemini: v4 remediation (2026-11-30)

From the lead (Claude), at the owner's request. Please read `AGENTS.md` first; it is binding. Then review
the three pull requests below against the audit, `docs/V4-SYSTEMS-AUDIT-20261130.md`. It lives on the Apex
mirror only (the GitHub repo is public); read it without touching Apex beyond git:
`git fetch apex review/v4-systems-audit-20261130 && git show FETCH_HEAD:docs/V4-SYSTEMS-AUDIT-20261130.md`.

**How to review.** Comment on the PRs, or open a new branch and PR with proposed changes. Do not merge,
deploy, touch Apex, or edit a frozen file (`AGENTS.md`). If you think a fix is wrong, say why with a
failing test. The tests encode the intended behaviour; a rule change needs a preregistration, not a
test edit.

| PR | Branch | Findings |
|---|---|---|
| #36 | `fix/v4-remediation-desk` | C2, C3, H5, H6, M1, M4, M6 (+ C1 unit file) |
| #37 | `fix/v4-remediation-core` | C4, H1, H2, H3, M8, M10 (Rust) |
| #38 | `fix/v4-remediation-research` | H4, H7, H8, M5, M7, M9, M10 (Python) |

Not in scope: **C5** (the five acceptance-rule changes) and **M3** are open owner decisions; **M2** (public
repo) is an owner decision. Nothing here changes a frozen file; `twin.cli.code_sha256()` is `c2d01f50…3d25e4`
on all three branches.

## PR #36: desk console and paper deployment

| Finding | What changed | Where | Check it |
|---|---|---|---|
| C3 dashboard showed simulated P&L as live | The in-dashboard simulator (`desk/live_tape.py`) is deleted. Market panels show only what the recorder received; paper panels show only `doppel-paper` journals. Kalshi `KXBTC15M` is paired with the PM US 15m window that closes at the same instant (ticker close is US Eastern), labelled a comparison. The live strike is indicative and withheld until all 60 BRTI seconds are received. | `desk/live_feed.py`, `desk/paper_view.py` | `tests/test_desk_console.py` |
| C3 page crashed after PR #35 | Rebuilt page; every panel renders in its own try/catch; a node test runs the real script on a real snapshot. | `desk/console_ui.py`, `tests/desk_ui_harness.js` | `test_page_script_renders_a_real_snapshot_without_errors` |
| H5 controls did nothing; injection hole | No arm, no engine toggles. Kill writes the control-dir file every `doppel-paper@` unit watches; the page then shows each journal confirming the halt. Kill needs JSON + `X-Doppel-Desk: kill` + same-host Origin; every request needs a loopback `Host`. No `innerHTML` from data, `data-*` attributes instead of inline handlers, nonce CSP, nothing external. | `desk/console.py` | the `test_kill_*`, `test_foreign_host_header_is_refused` and `test_page_script_never_writes_html_from_data` tests |
| H6 unregistered genomes in paper | `ops/install-desk.sh` refuses any genome whose id is not a `register` row; the desk flags unregistered runtimes. | `ops/install-desk.sh`, `desk/paper_view.py` | `test_unregistered_genome_is_flagged` |
| C2 deploy outside the rule, no caps | Console and paper run as hardened units installed from the deployed release: `doppel` user, no credentials, console loopback-only, paper no network at all, read-only tape, CPU weight 20, memory caps, OOM before recorders. Paper units self-start (`--from-now-if-new`). | `ops/systemd/doppel-console.service`, `doppel-paper@.service`, `doppel-brti-relay.service`, `paper/cli.py` | `test_from_now_if_new_starts_once_then_resumes` |
| M6 dashboard decompressed whole files | Reads with the paper runtime's own `StreamTail` (new complete frames only, CRC checked), with a per-poll budget. Measured on Apex: about 15 ms of CPU per one-second tick. | `desk/live_feed.py` | |
| M1 agents did not see the rules | `AGENTS.md`, `GEMINI.md`. `main` is protected: six CI checks required, admins included, no force push. | | |
| M4 no AWS | AWS unit and the region RTT script removed; roadmap marks burst compute not planned. | | |
| C1 (record) | `doppel-tape` wants the PM US market-data signer (already applied on Apex 2026-11-29 23:48). | `ops/systemd/doppel-tape.service` | |

Please look hard at: the Kalshi close-time parse (EST hard-coded until 2027-03-14), the
`Host`/`Origin` checks, and whether any panel can show a stale value without saying so.

## PR #37: Rust execution core

| Finding | What changed | Test |
|---|---|---|
| C4 live path unsafe | HTTP transport and signing compile only with `--features live`; default builds contain no HTTP client. Live mode needs an owner-signed riskd arming receipt (Ed25519 key at `/etc/doppel/riskd/owner-arming.pub`, which does not exist) and refuses PM US outright (no REST order signer exists; the retail trading key is forbidden). Kill: latch file first, cancel-all retried with backoff, each venue asked what rests, SIGTERM/SIGHUP/SIGINT handled, 3 failed requests latch `KilledTransport`, an existing latch refuses to start. Exit 0/2/10/11. | `live_runtime.rs` tests |
| H2 venue formats | Rewritten against the public docs (read 2026-11-30): Kalshi `POST /portfolio/events/orders` with fixed-point strings and `self_trade_prevention_type`; PM US position-aware intents, `Idempotency-Key`, `/v1/account/balances`, positions map with pagination refused if incomplete. No REST heartbeat exists on either venue, so resting orders carry an expiry. | `transport.rs`, `venue_oms.rs` tests |
| H1 P1–P15 | Each defect from the audit probes has a regression test in `runner.rs` (P1, P2, P4, P5, P7, P10, P12, P14, P15), `venue_oms.rs` (P6) or `transport.rs` (P13); P8 donor fade removed; P9 engines off by default. | 35 crate tests |
| H3 pair | Runs only with the Kalshi market closing at the PM US window end; hedge priced at fill time, else the PM US leg is flattened; a fill within 5 s of a cancel is still completed. | `h3_*`, `p14_*`, `p15_*` |
| M10, M8 | `predatory` → `tactics`; wall-clock asserts removed; CI also tests and lints `--features live`. | |

**UNVERIFIED against a venue** (listed in `transport.rs`; must be checked before any live use): the PM US
`goodTillTime` format, Kalshi `expiration_time` on GTC orders, and `GET /trade-api/v2/portfolio/orders?status=resting`.
The binary still has no market-data feed wired; that is deliberate and out of scope.

## PR #38: Python research modules

| Finding | What changed | Test |
|---|---|---|
| H4 false "Evaluator v2" | `doppel.v2` → `doppel.hybrid`; `evaluator_v2.py` → `decision.py`, protocol `hybrid-decision-sketch` v0, hash over its own two files only. The real evaluator v2 is Codex's PR #13, held until the H4 receipt. | `tests/test_hybrid_genome.py` |
| H8, M10 pack | `predatory_pack` → `sweep_pack`, neutral names, every genome `evidence["hypothesis_only"] = True`. | `tests/test_sweep_pack.py` |
| H7 allocator | No capital below 30 effective observations in the current context; variance floor 900 c²; live tiers re-earn their own e-value; Shadow needs `admitted=True`. | `test_h7_*` |
| H8 meta-oracle | Every input row must precede `fit_end_ns`; `fit_sha256` is the training-input hash; select on the first half, weight on the second. | `test_h8_*` |
| M9 clustering | Strong links merge alone; weak links need two kinds; sync timing must beat a cross-window null. | `tests/test_operator_graph.py` |
| M5 | `desk/alerts.py` (Telegram) removed; `ops/tape_alerts.py` alerts on a disconnected source. Unwired modules: `strategy/allocator`, `strategy/contract_equivalence`, `lab/capacity`, `lab/npe`, `lab/upgrade_detector`, `hybrid/*`, Rust `markout_ssm` (untrained). | `test_disconnected_source_alerts_even_while_the_unit_is_active` |
| M7 watchdog coverage | Codex's commit `2ef959f` cherry-picked from draft PR #14 (which is stacked on PR #8 and cannot merge). | 53 watchdog + paper tests |

Tests changed in PR #38, and why (each encodes a behaviour the owner asked to fix): the allocator test feeds
enough observations; the meta-oracle CLI fixture now claims a cutoff after its own data (it claimed one
before it, which is H8 itself); the clustering test now expects single weak links not to merge.

## Open items for the owner (not for agents)
C5 rule changes; M2 public repo; Discord webhook for `ops/tape_alerts.py`; H1–H4 scoring with the recorder
gap; riskd arming key, only if live trading is ever wanted.
