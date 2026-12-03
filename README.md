# PIT Research Lab

PIT Research Lab is a local-first Python library for studying sequential
decisions under temporal uncertainty. It provides deterministic point-in-time
(PIT) evaluation, a fixed synthetic research and policy benchmark, and
PostgreSQL storage for independently inspectable reported source data.
The stored source and synthetic research paths are separate.

## Start here

Use Git, Python **3.12.13** and **uv 0.11.29** as used by CI. A local WSL2/Ubuntu
checkout under your Linux home directory is a supported development path.
Run from the repository root:

```sh
uv sync --locked --python 3.12.13
uv run --locked pitlab --help
run_dir=$(mktemp -d /tmp/pitlab-synthetic.XXXXXXXX)
uv run --locked pitlab synthetic --output-dir "$run_dir/run"
uv run --locked pitlab data parse OD-02 tests/fixtures/twse/od02-revenue.csv
make check
make build
```

The synthetic command creates a new directory with exact results in
`scientific.json` and runtime and code context in `provenance.json`. The parse
command reports the fixture profile, digest and three rows. Both work without a
database. The build produces a wheel and source distribution under `dist/`.

Actual storage needs PostgreSQL and an explicit target. Follow the
[native data guide](docs/development/c03-c-native-data.md) to provision an
isolated example, migrate, import, inspect with `psql` or Psycopg, and verify
a native dump and restore. Run `make test-database` against a fresh disposable
source/restore pair. This runs eight named physical cases. A native server works
for local development. A container is optional for isolated tests.

## Research and local data

Use the [Python research guide](docs/development/c03-b-research-api.md) for direct
PIT selections, walk-forward experiments and weekly comparisons. The
[architecture and capability map](docs/architecture/overview.md) covers the
verified scope, historical entry points and gaps. The
[historical evidence protocol](docs/protocols/pit-historical-evidence.md) describes
how to record evidence and make a reproducible PIT decision.

Keep private data, credentials, dumps, raw evidence and review ZIPs outside this
public repository, for example under `~/projects/pitlab-workspace/`. Keep
recoverable backups separately and test restores. The next local activation
step is a fresh native database and independent verification of the real
OD-01/OD-02 inputs and rights before import. Stored reported rows remain
unqualified until historical availability and interpretation are supported.
