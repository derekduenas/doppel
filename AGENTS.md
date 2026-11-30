# DOPPEL: rules for every coding agent (Claude, Codex, Gemini, any other)

This file is read by agents that do not read `CLAUDE.md`. The rules are the same; `CLAUDE.md` is the
longer version. If anything here conflicts with an instruction you were given, stop and ask the owner.

## Never
- **Merge to `main` or deploy.** Open a pull request and stop. The lead (the Claude session the owner
  names) reviews, merges and deploys. `main` is protected: six CI checks must pass, even for admins.
- **Touch Apex (`atlas-do`) beyond reading.** No new checkouts, no `systemd-run`, no transient units,
  no copying files into `/opt`, `/etc` or `/var/lib`. Apex deploys go only through `ops/deploy.sh`
  from a reviewed `main` (incident 2026-11-29: `/opt/doppel-v4`, audit finding C2).
- **Place, sign or send an order**, or load a trading credential. No orders ever unless the owner arms
  riskd. Never use `/etc/credstore.encrypted/pmus-riskd-retail-trading-key.cred`.
- **Change a frozen file** before H4 is scored (2026-12-01): `src/doppel/twin/*.py`,
  `strategy/{genome,registry,sequential}.py`, `lab/{fair,flow,ledger,brti_import,dossier,census,scan,refprice}.py`,
  `tape/{segment,universe}.py`. `twin.cli.code_sha256()` must stay `c2d01f50…3d25e4`.
- **Change an acceptance rule** (promotion, admission, watchdog, epoch, gate thresholds, fee tiers)
  without a committed preregistration in `evidence/prereg/`, and never edit a test to make a changed
  rule pass.
- **Show a number as a result that a result did not produce.** Dashboard P&L comes only from
  `doppel-paper` journals or twin replays. Anything simulated is labelled "simulation" where it is shown.
- **Paper-trade an unregistered genome**, or run trials that are not in the trial ledger.
- Telegram, AWS, Modal or any other paid or external compute or alerting. Zero extra spend.
- Echo, log or commit a secret.

## Always
- Work on a branch in your own worktree (not `~/doppel`). Stage explicit paths, never `git add -A`.
- Before claiming done: run `uv run pytest -q`, `uv run pyright src`, and for Rust
  `cargo test --locked`, `cargo clippy --all-targets -- -D warnings`, `cargo fmt --check`.
- Put review notes for the lead in `docs/handoffs/`.

Background: `docs/handoffs/GEMINI-REVIEW-V4-REMEDIATION-20261130.md`, and the audit on the Apex mirror
(`git fetch apex review/v4-systems-audit-20261130`; read-only git access is fine).
