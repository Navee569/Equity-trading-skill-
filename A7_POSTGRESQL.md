# A7: optional PostgreSQL operations database

The base `compose.yaml` continues to use SQLite for local paper development. Add
`compose.postgres.yaml` to use PostgreSQL for worker status, event coordination,
state snapshots, and browser notification records. The checked paper trading
ledger remains in JSON files on the `trader_data` volume. This does not enable
live orders.

## Start a fresh PostgreSQL deployment

Create an ignored `.env` file containing a long random
`DAY_TRADER_POSTGRES_PASSWORD=...` value. The password is passed to the database
and Python services through their environment; do not commit `.env` or paste a
rendered Compose config in a public issue. Then run:

```text
docker compose -f compose.yaml -f compose.postgres.yaml config -q
docker compose -f compose.yaml -f compose.postgres.yaml build
docker compose -f compose.yaml -f compose.postgres.yaml up -d
docker compose -f compose.yaml -f compose.postgres.yaml ps
```

PostgreSQL is private to the Compose network. The `database` service checks its
connection; the frontend remains bound to localhost. The Python image installs
`psycopg` for this option. Outside Docker, install `requirements-postgres.txt`
and set a PostgreSQL URL in `DAY_TRADER_DATABASE_URL`, plus standard libpq
credentials such as `PGPASSWORD`.

## Migrate an existing SQLite deployment

Do this while all workers are stopped. Keep both backup files and the old SQLite
database until the PostgreSQL run has been checked. The migration copies every
operations table, including outstanding jobs and state snapshots, in one
transaction. It checks the source database and paper-only snapshots, requires
an empty PostgreSQL target, and leaves the SQLite source untouched. The JSON
ledger remains on the same `trader_data` volume.

```text
docker compose -f compose.yaml down
docker compose -f compose.yaml --profile tools run --rm maintenance backup --out /backup/pre-postgres.tar.gz --workers-stopped
```

Set the password in `.env`, then:

```text
docker compose -f compose.yaml -f compose.postgres.yaml up -d postgres
docker compose -f compose.yaml -f compose.postgres.yaml --profile tools run --rm --entrypoint python maintenance -m india_trader.migrate_operations --workers-stopped
docker compose -f compose.yaml -f compose.postgres.yaml up -d
docker compose -f compose.yaml -f compose.postgres.yaml ps
```

Do not run the migration twice. If any target table contains rows, it stops
without changing the target. For a fresh deployment with no old SQLite data,
skip migration.

## Back up and restore PostgreSQL mode

Stop the app before saving the JSON ledger, so its files and the database dump
represent one paused state. Back up the operations database with `pg_dump` and
the JSON ledger with a separate archive. `deploy backup` and `deploy restore`
are SQLite-only and refuse to run in PostgreSQL mode.

```text
docker compose -f compose.yaml -f compose.postgres.yaml stop frontend backend scanner committee paper notifications orchestrator database
docker compose -f compose.yaml -f compose.postgres.yaml exec -T postgres pg_dump -U daytrader -d daytrader -Fc -f /backup/operations.dump
docker compose -f compose.yaml -f compose.postgres.yaml --profile tools run --rm --entrypoint tar maintenance -czf /backup/trader-data.tar.gz -C /app trader
```

Store the two files together. To rehearse restoration, use a disposable copy of
the Compose project and fresh volumes, with the two archives in its `backups`
directory. Start only PostgreSQL, then run:

```text
docker compose -f compose.yaml -f compose.postgres.yaml up -d postgres
docker compose -f compose.yaml -f compose.postgres.yaml --profile tools run --rm --entrypoint tar maintenance -xzf /backup/trader-data.tar.gz -C /app
docker compose -f compose.yaml -f compose.postgres.yaml exec -T postgres pg_restore -U daytrader -d daytrader --clean --if-exists /backup/operations.dump
docker compose -f compose.yaml -f compose.postgres.yaml --profile tools run --rm maintenance health database
```

Inspect the paper ledger and dashboard, then start the app. Never restore over
an active paper session.

The commands above are a procedure, not an executed drill on this Windows
machine: Docker is unavailable here. PostgreSQL connectivity, migration, and
backup/restore still require a real PostgreSQL validation run.

References: [Psycopg usage](https://www.psycopg.org/psycopg3/docs/basic/usage.html),
[Compose file merge](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/),
[PostgreSQL pg_dump](https://www.postgresql.org/docs/current/app-pgdump.html).
