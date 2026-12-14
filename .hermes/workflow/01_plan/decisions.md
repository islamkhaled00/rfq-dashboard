# Decisions — RC.1 parallel delivery

1. **Parallel workstreams in isolated worktrees, disjoint `owns`.** Two writers on `worker.js` or
   `server.py` would silently clobber; only the orchestrator merges into `v19`.
2. **Test lifecycle: fixtures before the Worker; CLI access while it runs is a hard error.** The
   intermittent failures were CLI/workerd contention over one SQLite file, not security defects.
   Enforced at runtime by `_worker_active`, not by convention.
3. **Runtime credential rotation goes through the Worker API**, not by editing `token_jti`; this
   tests the real path and removes the second writer.
4. **Negative security assertions are single-shot**; bounded retries exist only for confirmed
   transient lock conditions on fixture writes.
5. **Three verification levels** (targeted → unit acceptance → integrated acceptance); expensive
   suites run only against a frozen revision. Re-running green suites cost the project weeks.
6. **Historical failures are preserved verbatim** in `qa/gate-final*.log`, `qa/lifecycle-check*.log`
   and `qa/rc1-b1-root-cause.md`; no evidence is rewritten to look green.
7. **Existing stack stands**: Python bridge, existing JS dashboard and Neumorphism UI, SQLite, Worker
   + D1 gateway, 55 MCP tools. No Rust, no redesign, no database replacement.
8. **Preservation is non-vacuous**: migration assertions check record identities, states and values
   (not just equal counts), with negative controls proving each check detects tampering.
