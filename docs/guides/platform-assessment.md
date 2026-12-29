# Platform assessment and public export review

Run `python scripts/assess_platform.py` in the development environment. It uses
the existing offline fixtures for memory, retrieval, Agent permissions and
restart recovery. A failing scenario exits nonzero. A skipped model check is
reported separately. Top-five retrieval hits have explicit denominators by
query kind. Compare equivalent corpora and modes. These counts do not score a
live model or establish that a real research run survived an upgrade.

Before an authorized public export, prepare a single reviewed commit with the
public tip as its only parent. Prepare an independent list of reviewed repository
paths, one per line, outside the checkout. From the root run
`python scripts/check_public_candidate.py <public-tip> <candidate> --reviewed <path-list>`.
The command only inspects local Git objects. It checks ancestry, version
projections and the exact file list, rejects unsupported file types and flags
common sensitive additions without printing them. Inspect all changed content,
including release notes, manually. Pattern checks cannot prove confidentiality.
This check neither publishes nor grants permission to publish. Private development
history and its version sequence must stay separate from the public branch.
