# Native PostgreSQL data management

PostgreSQL 16 or newer, Psycopg, and the ordinary client tools are sufficient.
Use a fresh research database with a dedicated owner and a non-superuser research
login. A database comment identifies its intended use. The API also checks the
actual database name, login and PostgreSQL listening port. Supply a connection
only to the intended server. The expected database port is the server port, which
can differ from a forwarded client port. The DSN or connection object identifies
the endpoint. Two servers can legitimately share the same role, database name,
server port and purpose comment.

## Create an isolated synthetic target

Run from the repository root after `uv sync --locked --python 3.12`. This example
requires native `initdb`, `pg_ctl`, `psql`, `pg_dump`, and `pg_restore` on PATH.
On Ubuntu these tools may be in the installed version directory under
`/usr/lib/postgresql`. Choose an unused port and a fresh temporary directory.
Keep the admin and writer passwords in the private passfile, using PostgreSQL
passfile escaping for backslashes and colons. These values are local examples
intended only for this disposable cluster. Run the blocks in the same shell.
Stop if startup or a data-directory check fails.

```bash
set -eu
umask 077
scratch=$(mktemp -d)
port=55439
printf '%s\n' 'synthetic-admin-example' > "$scratch/admin-password"
initdb -D "$scratch/cluster" -U pitadmin --auth-host=scram-sha-256 \
  --auth-local=trust --pwfile="$scratch/admin-password"
pg_ctl -D "$scratch/cluster" -l "$scratch/cluster.log" \
  -o "-p $port -h 127.0.0.1 -k $scratch" -w start
unset PGHOSTADDR PGSERVICE PGSERVICEFILE PGOPTIONS PGPASSWORD
export PGPASSFILE="$scratch/pgpass"
printf '127.0.0.1:%s:*:pitadmin:synthetic-admin-example\n' "$port" > "$PGPASSFILE"
printf '127.0.0.1:%s:*:pitlab_writer:synthetic-writer-example\n' "$port" >> "$PGPASSFILE"
endpoint="host=127.0.0.1 hostaddr=127.0.0.1 port=$port"
control="$endpoint user=pitadmin dbname=postgres"
admin="$endpoint user=pitadmin dbname=pitlab_demo"
writer="$endpoint user=pitlab_writer dbname=pitlab_demo"
test "$(psql -X "$control" -At -v ON_ERROR_STOP=1 -c 'SHOW data_directory')" = "$scratch/cluster"
psql -X "$control" -v ON_ERROR_STOP=1 <<'SQL'
CREATE DATABASE pitlab_demo;
CREATE DATABASE pitlab_demo_restore;
COMMENT ON DATABASE pitlab_demo IS 'PIT Research Lab native data';
COMMENT ON DATABASE pitlab_demo_restore IS 'PIT Research Lab native data';
CREATE ROLE pitlab_writer LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB PASSWORD 'synthetic-writer-example';
REVOKE ALL ON DATABASE pitlab_demo, pitlab_demo_restore FROM PUBLIC;
GRANT CONNECT ON DATABASE pitlab_demo, pitlab_demo_restore TO pitlab_writer;
SQL

PITLAB_DSN="$admin" uv run --locked pitlab data migrate \
  --database pitlab_demo --role pitadmin --server-port "$port"
psql -X "$admin" -v ON_ERROR_STOP=1 <<'SQL'
GRANT USAGE ON SCHEMA pitlab TO pitlab_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA pitlab TO pitlab_writer;
GRANT INSERT ON pitlab.source_artifact, pitlab.source_snapshot,
    pitlab.reported_version, pitlab.source_row TO pitlab_writer;
SQL
```

For a separate reader, create another login with only CONNECT, schema USAGE
and table SELECT. Grant each login only the roles and databases it needs.
The ordinary writer has INSERT and SELECT, with no UPDATE/DELETE privileges.

## Parse, import and inspect fixtures

```bash
base=tests/fixtures/twse
uv run --locked pitlab data parse OD-01 "$base/od01-issuer.csv"
uv run --locked pitlab data parse OD-02 "$base/od02-revenue.csv"
test "$(psql -X "$control" -At -v ON_ERROR_STOP=1 -c 'SHOW data_directory')" = "$scratch/cluster"
export PITLAB_DSN="$writer"
uv run --locked pitlab data import OD-01 "$base/od01-issuer.csv" \
  --database pitlab_demo --role pitlab_writer --server-port "$port" \
  --scope SYNTHETIC --source od01-issuer.csv --occurrence 701078ae-3cb0-46f6-a01d-67e329e32e70
uv run --locked pitlab data import OD-02 "$base/od02-revenue.csv" \
  --database pitlab_demo --role pitlab_writer --server-port "$port" \
  --scope SYNTHETIC --source od02-revenue.csv --occurrence 701078ae-3cb0-46f6-a01d-67e329e32e71
psql -X "$writer" -v ON_ERROR_STOP=1 <<'SQL'
SELECT profile, row_count, digest, observed_at, ingest_at FROM pitlab.source_snapshot;
SELECT issuer_code, period_start, period_end, reported_amount, amount_state, report_date,
       ordinal, first_line, last_line, qualification, available_at
FROM pitlab.source_row JOIN pitlab.reported_version USING
    (version_id, profile, source_scope, issuer_code, period_key)
WHERE profile = 'OD-02' ORDER BY ordinal;
SQL
uv run --locked python - <<'PY'
import os
import psycopg
with psycopg.connect(os.environ["PITLAB_DSN"]) as conn:
    for row in conn.execute(
        "SELECT issuer_code, reported_amount, amount_state "
        "FROM pitlab.reported_version WHERE profile = %s ORDER BY issuer_code",
        ("OD-02",),
    ):
        print(row)
PY
```

Direct Python uses `parse_snapshot(profile, raw_bytes)` from `data.twse`
and `import_snapshot(connection, Target(...), snapshot, Occurrence(...))`
from `data.postgres`. Connections must be idle on entry. Reuse the same UUID
and arguments to retry the same occurrence. After connection loss, reconnect
and run `reconcile` with all the same import arguments or call
`reconcile_snapshot`. A matching committed snapshot returns
`ALREADY_PRESENT`. An absent snapshot can be retried with the same UUID.
A conflict requires inspection. A distinct observation gets a new UUID and
can share the same raw bytes and reported versions.

Raw bytes, metadata and row bindings commit together. The raw artifact's
key is the SHA-256 of the exact BOM and source bytes. A snapshot records
its source profile/scope, locator and occurrence UUID. Each row records
its ordinal, inclusive physical line span, all original fields and a
reported version. A logical measurement is the profile, scope, issuer and
economic month for revenue, or the issuer within the OD-01 profile and
scope. The version key adds projected content. Its report date and
delivery metadata belong to the source occurrence. Changed content yields
a preserved second version, with no inferred relationship to the first.
A new independent observation is distinct from a retry.

The parser refuses the entire snapshot on malformed rows or duplicate
measurements. The historical header, UTF-8 BOM, length limits, exact
integers and ROC/Gregorian dates are retained. A blank reported amount
has explicit `MISSING` state and SQL NULL. That is distinct from a
signed integer zero and from invalid amount text, which rejects the
snapshot. OD-02 fiscal semantics remain `AS_REPORTED_UNRESOLVED`.
The row report date, half-open economic month, optional supplied
observation time plus reference, and actual ingest time are separate.
Publication and availability remain NULL. A digest establishes byte
identity. Rights for externally supplied TWSE files remain unverified
and rows stay unqualified. Use the importer to ensure completeness and
byte-to-row bindings. A privileged direct SQL session, or manual INSERTs
made outside the importer, can bypass the application checks. Read rows
as claims with source evidence, with no as-of default or agent admission.

## Backup, restore and physical tests

```bash
test "$(psql -X "$control" -At -v ON_ERROR_STOP=1 -c 'SHOW data_directory')" = "$scratch/cluster"
dest="$endpoint user=pitadmin dbname=pitlab_demo_restore"
pg_dump --format=custom --file="$scratch/synthetic.dump" --dbname="$admin"
pg_restore --single-transaction --exit-on-error --no-owner --no-acl \
  --dbname="$dest" "$scratch/synthetic.dump"
psql -X "$dest" -v ON_ERROR_STOP=1 <<'SQL'
SELECT count(*) AS artifacts,
       bool_and(digest = encode(sha256(raw), 'hex')) AS raw_verified
FROM pitlab.source_artifact;
SELECT count(*) AS occurrences FROM pitlab.source_snapshot;
SELECT count(*) AS versions FROM pitlab.reported_version;
SELECT count(*) AS rows FROM pitlab.source_row;
GRANT USAGE ON SCHEMA pitlab TO pitlab_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA pitlab TO pitlab_writer;
GRANT INSERT ON pitlab.source_artifact, pitlab.source_snapshot,
    pitlab.reported_version, pitlab.source_row TO pitlab_writer;
SQL
PITLAB_DSN="$endpoint user=pitlab_writer dbname=pitlab_demo_restore" \
  uv run --locked pitlab data import OD-02 "$base/od02-revenue.csv" \
    --database pitlab_demo_restore --role pitlab_writer --server-port "$port" \
    --scope SYNTHETIC --source od02-revenue.csv --occurrence 701078ae-3cb0-46f6-a01d-67e329e32e71
```

Keep backups private. The raw bytes are in the dump under the same database
snapshot as the references. A PostgreSQL backup preserves database state.
Historical PIT eligibility still requires evidence and qualification.

For tests, allocate another fresh pair in the isolated cluster. Test data
and roles persist in that cluster until you dispose of it. Use a different
pair or fresh cluster per run.

```bash
PITLAB_TEST_DSN="host=127.0.0.1 port=$port user=pitadmin dbname=pitlab_test_demo"
test "$(psql -X "$control" -At -v ON_ERROR_STOP=1 -c 'SHOW data_directory')" = "$scratch/cluster"
psql -X "$control" -v ON_ERROR_STOP=1 <<'SQL'
CREATE DATABASE pitlab_test_demo;
CREATE DATABASE pitlab_test_demo_restore;
COMMENT ON DATABASE pitlab_test_demo IS 'PIT Research Lab disposable test';
COMMENT ON DATABASE pitlab_test_demo_restore IS 'PIT Research Lab disposable test';
SQL
export PITLAB_TEST_DSN
make test-database
pg_ctl -D "$scratch/cluster" -w stop
```

The test fixture requires a loopback DSN, an explicit `pitlab_test_…` database
and its empty `_restore` counterpart with the disposable comment. Use an
admin login only for this disposable cluster. It verifies both targets,
provisions native roles and runs actual transactions. Use client tools
compatible with the test server's major version. After the run, dispose of
the task-created scratch directory once its cluster is stopped.

## Migration boundaries and C04

The active path is the packaged `native_v1.sql` applied explicitly by
`pitlab data migrate`. A migration rerun checks the current schema version.
The initial migration refuses an incompatible nonempty database. It does
not install an Alembic stamp, and importing never applies DDL.

The former empty Alembic baseline `f13_empty_baseline`, separate D1 lineage
`d1_001_foundation`, and their tools can be recovered at accepted B
`136a92d5f7060b1c4f30db74770599dc84f63b52` under `migrations/`.
The unaccepted D2A candidate `566b7f748b135e93eb99080b81d3e69a56569829` has its
own unreconciled integration and restore failure. The native schema does
not upgrade those lineages. Retain existing D1 data and use a new database
for C04. The old `make db-*`, Doctor, and F4 custom backup commands are
retired in this checkout.

In C04, create the local PostgreSQL database and roles, pin the actual OD-01
and OD-02 input bytes and record evidence and rights before invoking the
parser. Reconcile actual accepted row counts and independent SQL values,
inspect conflicts and temporal/financial metadata, and bring only supported
claims to a later qualification step. Keep real data in private storage.
