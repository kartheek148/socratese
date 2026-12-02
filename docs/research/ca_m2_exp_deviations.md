# CA-M2-EXP — deviation log

The protocol file ([ca_m2_exp_protocol.md](./ca_m2_exp_protocol.md)) is pinned by its SHA-256 (`c1672fb2…06b0`, commit `941d943`) and is part of every run's configuration hash, so it is **not edited after registration**. Deviations are recorded here with the reason and the decision that approved them.

| # | When | Deviation | Reason / decision |
|---|---|---|---|
| D1 | during validation of `enumerate_aggregate` | The 50 M token cap was exceeded: ledger 51.8 M. | The meter reserved 50 k tokens per run before each batch; guidance runs on large workspaces cost about 190 k, so one 24-run batch overshot. Meter error. Fixed: reserve is now 200 k tokens per run (test added). The user raised the cap to **80 M** (decision recorded in the session). |
| D2 | same | `enumerate_aggregate` applied to ≈ 86 tasks (344 B/N runs), not the ≈ 25 estimated. | The aggregate cue (`total`, `how many`, `number of`, `each`…) matches far more questions than the 15 DISCOVERY tasks the miner counted; the estimate used the DISCOVERY count only. |
