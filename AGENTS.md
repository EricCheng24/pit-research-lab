# Working in PIT Research Lab

Build a local, inspectable research library for leakage-resistant sequential
decisions. Preserve original evidence, historical versions, uncertainty and
exact scientific behavior. This file is project guidance. Permissions and
isolation come from the runtime, OS, GitHub rules and PostgreSQL roles.

- Use `pit_research_lab.pit.evaluation` and `domain` for typed PIT evaluation,
  `research.panel`, `evaluation.walk_forward` and `evaluation.policy_comparison`
  for the fixed synthetic path, and `data.twse` and `data.postgres` for reported
  source data. `pitlab` exposes the common entry points. The historical F2/F5/F6
  diagnostics and receipts have their own replay contracts.
- Work within the user's task and the canonical checkout. Prefer direct Python,
  SQL and native tools. Use `uv sync --locked --python 3.12.13`, `make check`,
  and `make build`. Run the scoped checks a change calls for and identify real
  execution, simulations, collection, failures and skips separately.
- Before database writes, verify the explicit connection and intended database,
  role and schema. Test with newly allocated isolated targets. Use native
  transactions and role grants. Preserve report, observation and actual ingest
  times as separate facts. Keep unknown publication and availability unknown.
  Restore backups into a separate target and independently compare the data.
- Keep real raw data, credentials, private notes/evidence and dumps under a
  private workspace outside Git. Share code, docs and authorized synthetic
  fixtures. Check the proposed Git range before publishing.
- Keep edits and Git operations scoped. Verify branch and ancestry before
  integration. Preserve team changes and required reviews/checks. For a
  requested handoff, put a concise Result.md and review ZIP in the private
  handoff directory. Identify separate independent review by actual coverage.
