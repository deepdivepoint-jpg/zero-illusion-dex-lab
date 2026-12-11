# Change history

## 0.2.0 · 2026-12-11

Wallet filters now intersect. NO_MATCH and INSUFFICIENT_DATA replace unsupported clean verdicts. Residual fields use unexplained and the decomposition includes reserve_guard_gap_usd. Mixed candle resolution and unmatched baseline values can be null. Use coverage and unresolved_exits alongside every result.

### Audit commits

- fc0e945  chore: preserve audited MVP and original capture before remediation
- 9a2ed7d  fix(autopsy): intersect identifiers, report misses and leave residual cost unattributed (T1, T5)
- f296364  fix(replay): fund positions, price both CPMM legs and separate depth, delay and guard effects (T2–T4)
- f372727  fix(ui): escape external metadata, restrict browser execution and bundle local styles (S1)
- 31fb071  fix(release): verify source and bundle hashes, scan staged blobs and history, publish captures atomically (G1, G2)
- 7273eda  test(replay): enforce as-of invariance and verify RPC sample integrity before attribution

The release also pins the demo dependencies, bundles Tailwind 3.4.17 styles and documents the limits of the evidence. Use git log for subsequent changes.

Clean-install check found ambiguous package discovery. The editable installer now selects only the application package.
