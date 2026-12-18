## Unreleased

- perf: allow stale-serve while running for lightweight session detail readback (`include_secondary=false`) so an expired snapshot returns immediately and one background rebuild catches up instead of a synchronous full projection; heavy and idle reads keep exact rebuild semantics.
