# PIT Research Lab

PIT Research Lab provides point-in-time evidence evaluation, synthetic
walk-forward research and policy comparison, and local storage for reported
source data. Install the `pit-research-lab` distribution and import
`pit_research_lab`.

## Quick start

From the repository root with Python 3.12 and uv:

```sh
uv sync --locked --python 3.12
uv run --locked pitlab --help
uv run --locked pitlab synthetic --output-dir /tmp/pitlab-synthetic-example
uv run --locked pitlab data parse OD-02 tests/fixtures/twse/od02-revenue.csv
make check
```

Use an unused output path for the synthetic example. See the
[research API guide](docs/development/c03-b-research-api.md) for Python imports
and the exact interpretation of the outputs. The offline historical F5 viewer
retains its independent archive format.

The [native data guide](docs/development/c03-c-native-data.md) covers explicit
PostgreSQL provisioning and migrations, imports and SQL/Python inspection,
backup and restore, and recovery of historical migration code. Stored reported
data remains unqualified. Keep credentials, raw research data and dumps in
private local storage.

## Verification

`make check` runs lock checks, Ruff, mypy and non-integration pytest. It
requires no PostgreSQL service. `make build` produces a wheel and source
archive. To run physical tests, provision a fresh disposable PostgreSQL target
and run `make test-database`. GitHub runs the separate Quality and PostgreSQL
Integration jobs. See [testing conventions](docs/development/testing.md)
and [onboarding](docs/development/onboarding.md).
