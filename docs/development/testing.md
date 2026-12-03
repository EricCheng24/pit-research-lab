# Testing conventions

Run `make check` for the lock, lint, formatting, strict type check and offline
pytest suite. Use `uv run --locked pytest -q -m 'not integration'` to run only
those tests. `make format` rewrites formatting. `make build` checks packaging.

Run `make test-database` only after provisioning a fresh isolated PostgreSQL
pair as shown in the [native data guide](c03-c-native-data.md). The Makefile
selects all eight required node IDs and checks their exact executed results.
Unavailable targets, missing or skipped cases, and failures fail that command. Fixture connection and mutation occur during execution only.
`make test-all` also runs the offline suite. Tests never provision Docker or
modify an existing development database.

Use authored synthetic fixtures and independent expectations. Preserve source
identity, exact calculations, temporal cutoffs, and negative paths. Outputs
belong in temporary directories. Collection and fault injection findings should
be labeled separately from observed database effects.
