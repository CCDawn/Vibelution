# Platform assessment and public export review

Run `python scripts/assess_platform.py` in the development environment. It uses
the existing offline fixtures for memory, retrieval, Agent permissions and
restart recovery. A failing scenario exits nonzero. A skipped model check is
reported separately. Top-five retrieval hits have explicit denominators by
query kind. Compare equivalent corpora and modes. These fixture counts do not establish general
search quality or prove that a live research run survived an upgrade.

For a real offline retrieval check, set `VIBELUTION_KNOWLEDGE_MODEL_CACHE` to
a prepared FastEmbed directory and run
`python scripts/assess_platform.py --require-semantic`. A missing model, a
skipped hybrid check or missing automatic search results will fail this check.
To allow an explicit model download, run
`python scripts/assess_platform.py --prepare-model`. This also requires the
semantic checks. With no cache variable, the downloaded model lives in a
temporary directory that is removed on exit. A configured cache is reused.
The fixture runner never indexes a user's project.

The 16-item corpus checks five terminology queries, five date or version queries
and four paraphrases. Automatic and hybrid search must find all four paraphrase
targets in the first five results. Six unrelated questions test abstention.
On a prepared index, an empty hybrid search for a Chinese question can recheck
the leading result once with a local concept prompt. It must remain first,
gain similarity and separate from competing items. Identifiers, dates with
digits, single candidates and lexical hits are excluded from this retry.
Queries never prepare the model or change the underlying index.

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
