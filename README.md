# sys-inspector

Modular diagnostics / health-check framework (SSH + MySQL/MariaDB), configured via YAML and `.env`.

## Structure
```
main.py                 CLI (argparse)
core/engine.py          orchestration: .env + YAML -> connections -> checks
core/config.py          YAML loading and ${VAR} / ${VAR:-default} interpolation
core/checks.py          check types (extensible registry)
core/ssh_client.py      Paramiko wrapper (keys, known_hosts, RejectPolicy)
core/ssh_tunnel.py      SSH port-forwarding to the database
core/db_client.py       PyMySQL wrapper (read-only session)
core/results_store.py   optional results database (run history)
core/notifier.py        optional ntfy notifications
config/projects/*.yaml  one file per project
```

## Setup
```bash
git clone git@github.com:damworks/sys-inspector.git
cd sys-inspector

cp .env.example .env                                            # fill in the values (never commit it)
cp config/projects/my_project.yaml config/projects/your_project.yaml  # edit: name, paths, patterns, commands

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py --project your_project --env production
```
`config/projects/*.yaml` (except `my_project.yaml`) and `.env` are gitignored: every clone needs its own copies
with real values, they are never pushed to the repo.

To use the plain `python main.py ...` form, activate the virtualenv first in that shell
(`source .venv/bin/activate`, then `python main.py ...`; `deactivate` when done).

Options: `--only ssh_disk_usage` (check type or name, repeatable), `--format json`, `--config-dir`, `--env-file`,
`--no-save-results`, `--no-notify`.
Logging goes to stderr (never mixed with the report on stdout/`--format json`): warnings and tracebacks by default,
`-v/--verbose` adds executed commands and timings, `--log-file PATH` also writes to a file.
Exit codes: `0` all OK/WARN, `1` at least one FAIL, `2` configuration error (e.g. missing variable).

## Scheduling with cron
`run_cron.sh` (in the repo root) runs one project on one or more environments, one after the other. It reads what
to run from `.env`:
```
CRON_PROJECT=my_project
CRON_ENVS="staging production"    # space-separated
CRON_LOG_RETENTION_DAYS=30         # optional: days to keep daily logs (0 = keep all, default 30)
```
The script finds the repo from its own location, so it works from any clone path without changes. It uses
`.venv/bin/python` directly, so it doesn't depend on cron's `PATH` or on an activated venv. It appends both stdout
and stderr to `log/YYYY-MM-DD.log` (gitignored), deletes daily logs older than `CRON_LOG_RETENTION_DAYS`
(other files in `log/` are left alone), and a `flock` skips the run if the previous one is still running.
A failing environment doesn't stop the next one. The script's exit code is that of the last failing run (`0` if all
succeeded, `2` if `CRON_PROJECT`/`CRON_ENVS` are missing).

```
# crontab -e  (absolute path to your clone)
30 9 * * 1-5 /path/to/sys-inspector/run_cron.sh
```
Variables set on the command line take precedence over `.env`, e.g. to run only staging without editing `.env`:
```
30 9 * * 1-5 CRON_ENVS=staging /path/to/sys-inspector/run_cron.sh
```
Run `./run_cron.sh` once by hand and check `log/` before relying on the schedule.

Notes:
- `.env` and `config/projects/<project>.yaml` must already exist on that machine (Setup above), and `run_cron.sh`
  must be executable (`chmod +x run_cron.sh`; git keeps the bit).
- Cron runs in a minimal environment, with no `ssh-agent`. Put the SSH key passphrases in `.env`
  (`*_SSH_KEY_PASSPHRASE`) or use keys without a passphrase.
- Cron does not catch up on missed runs. If the machine is off or suspended at the scheduled time, that run is
  skipped. On a laptop, use a systemd user timer with `Persistent=true` if missed runs should run at next boot.

## Docker
```bash
docker compose build
docker compose run --rm inspector --project my_project --env staging
```
`.env` is injected as environment variables; `config/` and `~/.ssh` are mounted read-only (`~/.ssh` at the same
absolute path as on the host, so `*_SSH_KEY_PATH` and `SSH_KNOWN_HOSTS` in `.env` must be absolute host paths,
e.g. `/home/you/.ssh/id_ed25519`; `~` is not expanded to your home inside the container).
Variables already present in the environment (CI, `docker run -e`) take precedence over `.env`.

## Storing results
Every run can optionally be persisted to a central MariaDB/MySQL database (two tables: `inspection_runs` one row
per run, `inspection_results` one row per check). This is fully opt-in and separate from the per-project database
that checks read from.

Enable it by setting `RESULTS_DB_HOST` (and `RESULTS_DB_PORT/NAME/USER/PASSWORD`) in `.env`; leave `RESULTS_DB_HOST`
empty/unset to disable it (nothing is saved, no connection is attempted). Pass `--no-save-results` to skip saving for
a single run regardless of configuration. Schema is created automatically on first connection. Saving failures never
change the check exit code: a warning is printed to stderr and the process still exits based on check results only.

Timestamps (`started_at`, `finished_at`) are stored in **UTC**. Tools like phpMyAdmin display them as-is,
so the values will appear offset from local time (e.g. −1 h for `Europe/Rome` in winter).
To read them in local time:
```sql
SELECT id, project, environment, overall_status,
       CONVERT_TZ(started_at,  '+00:00', '+01:00') AS started_at_local,
       CONVERT_TZ(finished_at, '+00:00', '+01:00') AS finished_at_local
FROM inspection_runs
ORDER BY started_at DESC;
```
When building a dashboard, convert UTC to the user's local timezone in the presentation layer.

To run the database locally via Docker:
```bash
docker compose up -d results-db
docker compose run --rm inspector --project my_project --env staging
```
`results-db` is a MariaDB container with a named volume (`results-db-data`) for persistence. The `inspector` service
reaches it over the Compose network (`results-db:3306`); local/venv runs reach it via the host-published port
(`RESULTS_DB_PORT`, default `3307`, to avoid clashing with a local MySQL/MariaDB install on `3306`).

If `results-db` is unreachable (stopped, wrong host/port, bad credentials) nothing crashes: the check results are
still printed/exit-coded normally, and a line is printed to **stderr** only, e.g.:
```
Warning: could not save results: Results DB connection failed: (2003, "Can't connect to MySQL server on ...")
```
This means a cron job must redirect stderr to a log file (see `run_cron.sh` above) to actually notice it.

### Browsing the data
Connect with a MySQL/MariaDB client, either from the host (via the published port, default `3307`):
```bash
mysql -h 127.0.0.1 -P 3307 -u sys_inspector -p sys_inspector
```
or from inside the container (no local client needed):
```bash
docker compose exec results-db mariadb -u sys_inspector -p sys_inspector
```

`inspection_runs` has **one row per run** (aggregated `ok_count`/`warn_count`/`fail_count`);
`inspection_results` has **one row per individual check** of that run, linked by `run_id`.

Recent runs:
```sql
SELECT id, project, environment, host, overall_status, started_at
FROM inspection_runs
ORDER BY started_at DESC
LIMIT 20;
```

Per-check detail of a run (join):
```sql
SELECT r.project, r.environment, r.started_at,
       res.check_name, res.check_type, res.status, res.summary
FROM inspection_runs r
JOIN inspection_results res ON res.run_id = r.id
WHERE r.id = 3
ORDER BY res.id;
```

Full history, one row per check, most recent first:
```sql
SELECT r.project, r.environment, r.started_at, res.check_name, res.status, res.summary
FROM inspection_runs r
JOIN inspection_results res ON res.run_id = r.id
ORDER BY r.started_at DESC, res.id;
```

## Notifications (ntfy)
At the end of a run a summary can be sent to [ntfy](https://ntfy.sh): title `project / environment: STATUS`, the
OK/WARN/FAIL counts and one line per non-OK check. Priority and tag follow the overall status (FAIL = high).
It is opt-in per project, in `config/projects/<project>.yaml`:
```yaml
notifications:
  ntfy:
    enabled: true
    topic: ${MY_PROJECT_NTFY_TOPIC}
    min_status: WARN     # send when the run is at least: OK (always) | WARN | FAIL
```
An environment can override any of these keys with its own `notifications.ntfy` block (e.g. `min_status: FAIL`
only for staging). Server and token come from `.env` (`NTFY_URL`, default `https://ntfy.sh`, and `NTFY_TOKEN`,
optional, for protected topics or a self-hosted server), and can also be set per project with `server` / `token`.

Use **one topic per project** and subscribe to it from the ntfy app (web, Android, iOS): the topic is created on the
first message, nothing to register. On `ntfy.sh` topics are public, anyone who knows the name can read them, so
use a hard-to-guess suffix (e.g. `my_project-sysinsp-<16 random chars>`) and keep it in `.env`.

Pass `--no-notify` to skip it for a single run. Like the results database, a failure to send never changes the exit
code: a `Warning: could not send notification: ...` line is printed to stderr (so it ends up in the cron log).

## Available checks
| type | main parameters |
|---|---|
| `ssh_disk_usage` | `paths` (relative to `ssh.workdir`), `top` → `du -h --max-depth=1 <path> \| sort -hr` |
| `console_command` | `command`, `expect_exit_code`, `fail_if_contains`, `warn_if_contains` |
| `supervisor_status` | `config` (default `~/etc/supervisor/supervisord.conf`), `timeout` (seconds, default 30) → `supervisorctl -c <config> status`, FAIL if any worker is not `RUNNING` |
| `db_table_analysis` | `pattern` (LIKE), `must_exist`, `exact_count`, `warn_total_mb`, `fail_total_mb` |

New check: subclass `Check` in `core/checks.py` and decorate it with `@register`.

## SSH tunnel to the DB
With `database.tunnel: true` (in the YAML, typically `${STAGING_DB_TUNNEL:-true}`) the database is reached through the
environment's SSH connection (Paramiko port-forwarding on an ephemeral local port of 127.0.0.1, no extra dependencies).
`database.host`/`port` are the ones **as seen from the SSH server** (e.g. `127.0.0.1` if MySQL runs on that server, or the DB's internal host).
With `tunnel: false` (default) the connection is direct. Requires the environment's `ssh` section.

## Security
- No secrets in YAML files: only `${VAR}` references; missing variables cause an explicit error.
- SSH host key is verified (`known_hosts`); use `strict_host_key: false` for testing only.
- Paths and commands are quoted with `shlex` (no shell injection from config).
- DB: `READ ONLY` session, parameterized queries; use a DB user with read-only privileges.
- InnoDB `TABLE_ROWS` is an estimate (shown as `~` in the output); use `exact_count: true` for the real count.
