# Runbook: Production Deployment on macedonianserver

## Overview

**Decision:** [ADR-030](../adr/ADR-030-production-provisioning-and-deployment.md)
**Server:** macedonianserver (`100.64.84.15`, Tailscale), `/opt/mentor-pro`
**Access:** SSH key login as `jonnabio`; compose commands with `sudo`
**Workflow:** [ADR-033](../adr/ADR-033-repeatable-deployment-workflow.md),
`deploy/mentorpro` (section 0). Sections A–K are the manual history and
one-time setup; for releases, backups and rollbacks use section 0.

Never paste passwords, `DATABASE_URL`, API keys or `docker compose config`
output into logs, commits or chat. Use the redaction commands below.

Set these shell variables first, in every server session (`DIGEST` is the
digest being deployed):

```bash
set -o pipefail
cd /opt/mentor-pro
COMPOSE="sudo docker compose -p mentor-pro -f /opt/mentor-pro/deploy/compose.yml --env-file /opt/mentor-pro/release.env"
WB=PNE-Tracker-2026-workbook.xlsx
WB_SHA=cce57db40afacdb2f6d2492c39ba9df6c1bc398941c1c7fb9cff8ec28bcc19d3
DIGEST=sha256:...   # e.g. the digest published by the main run
```

Never use `compose.deploy.yml` again: it pins the pre-T036 digest
`5d69fe6c…1137`, which must not start on the migrated database.

---

## 0. Release workflow (ADR-033)

Current state (2026-10-31 23:26 UTC): release `v2026.10.31-1` (T046),
digest
`sha256:e7dd6edb74ecbd993a2d7c8d81ef8b40e67ee98cb0c5759ce1d7617398073215`,
writing schema `current 0001`; previous `v2026.10.30-1` (`7702469e…3538`,
[release record](../progress/2026-10-31-production-release.md)).

**Privileged execution (PO and administrator, 2026-10-31).** A
root-owned copy of the tool is in `/usr/local/lib/mentor-pro/`
(`mentorpro`, `mentorpro_*.py`, `compose*.yml`), and
`/etc/sudoers.d/mentor-pro` allows only
`jonnabio ALL=(root) NOPASSWD: /usr/local/lib/mentor-pro/mentorpro`.
The agent runs releases over SSH with `sudo -n`; nobody handles a
password. Never point that rule at the `jonnabio`-writable
`/opt/mentor-pro/deploy`. When a release changes `deploy/`, the
administrator re-runs the three `sudo install` commands
(`install -o root -g root`, `755` for `mentorpro`, `644` for the rest)
before deploying. Window and authorization references (no spaces) are
recorded as given and do not prove an approval.

```bash
T="sudo -n /usr/local/lib/mentor-pro/mentorpro"
M=/opt/mentor-pro/manifests/<release>.json   # from the GitHub Release, checksum compared
W=<window ref>; A=<PO authorization ref>
```

With `T` defined like this, read `sudo $T` in the table as `$T`.
`verify-backup` and `--backup` take the dump's full path under
`/var/backups/mentor-pro/`. To install the manifest:
`gh release download <release> -p release-manifest.json`, `scp` it to
`/opt/mentor-pro/manifests/<release>.json` and compare `sha256sum`.

Previous form (interactive administrator session):

```bash
T=/opt/mentor-pro/deploy/mentorpro
M=/opt/mentor-pro/manifests/<release>.json   # from the GitHub Release, checksum compared
W=<window ref>; A=<PO authorization ref>
```

| Purpose | Command | Pass |
| --- | --- | --- |
| What runs | `sudo $T status` | `STATUS HEALTHY` |
| Service check (read only) | `$T smoke` | `SMOKE PASS (9/9)` |
| Backup | `sudo $T backup` | `BACKUP OK <dump> sha256:<…>` |
| Re-check a dump | `sudo $T verify-backup <dump>` | `VERIFY OK <dump>` |
| Compatibility | `sudo $T preflight "$M"` | `PREFLIGHT OK` |
| Deploy, same schema | `sudo $T deploy "$M" --backup <dump> --window "$W" --authorization "$A"` | `DEPLOY OK` |
| Application rollback, same schema | `sudo $T rollback --backup <dump> --window "$W" --authorization "$A"` | `ROLLBACK OK` |
| Release with a migration | `maintenance start`, `backup`, `rehearse "$M" <dump>`, `migrate "$M" --backup <dump>` (each with `--window "$W" --authorization "$A"`) | `MIGRATE OK` |
| Close a window without migrating | `sudo $T maintenance end --window "$W" --authorization "$A"` | `MAINTENANCE ENDED` |

Stop on any other result and report it; do not retry or repair without
a PO decision. Never `docker compose down -v`.

**Recovery boundary.** Production runs on schema `0001`. An application
rollback to an image older than T036 (anything before `v2026.10.30-1`,
including `5d69fe6c…1137`) is prohibited. After a failed `migrate`
`apply`, or any loss of the database, app and tutor stay stopped and
there is no automatic restore or rollback: the PO decides, within 10
minutes, on the G3 restore (ADR-030 section 6: restore into a new
database, never over the live one). The protected pre-migration backup is
`/var/backups/mentor-pro/mentor_pro_2026-10-31_170927.dump` (sha256
`a8e923b9…c664`); keep it.

**Report holds (T072, ADR-038 D6).** `preflight`, `deploy` and `rollback`
refuse an image without the label `io.mentorpro.capability.report-holds=1`
while any student report is open, and print `report holds BLOCKED`.
Releases from T072 on carry the label; every earlier image lacks it. An
unrecognised label value, or an open-report count PostgreSQL cannot
answer, also refuses. While switching to an image without the label, new
student reports wait, and any still waiting at the end is rolled back
(the student can report again). A refused rollback is recorded as `REFUSED` in
RELEASES; nothing changes. There is no override flag. Safe recovery, in
order, each a PO decision:

1. Stay on, or redeploy, a release that carries the label (any release
   from T072 on). Report holds stay enforced.
2. If the fault needs an older image, the tutor first resolves the open
   reports in "Reportes de estudiantes" (Mantener or Cuarentena): a
   quarantine stays effective in every image, a retain releases the
   question deliberately. The script never clears reports or changes
   verdicts; then rerun `rollback`.
3. If the database cannot be read, restore service per ADR-030 section 6;
   do not bypass the count.

Count open reports read-only:
`docker exec -i mentor-pro-postgres-1 psql -U mentor_pro_admin -d mentor_pro -X -c "SELECT count(*) FROM generation.question_report WHERE status = 'open'"`.

**Retention and scheduled backups (ADR-044, amends ADR-033).** Daily
restore-verified backups run via `mentorpro-backup.timer` (`03:05` local
time) with priority-table non-shrinkage checks, GPG-encrypted off-site copies
(cloud + Tailscale pull), and Uptime Kuma Push alerts. Retention keeps the
last 30 daily dumps, 12 monthly dumps, and every pre-deploy/pre-migration
dump referenced in `/opt/mentor-pro/RELEASES` or
`/etc/mentor-pro/pinned-backups.txt` (including
`mentor_pro_2026-10-31_170927.dump`). Disk alerts trigger below 5 GB or 15%
free. For setup, alert response, and step-by-step G3 database recovery, see
[Database Recovery Runbook](./database-recovery.md).

**Obsolete on the server (remove later, only with separate
authorization):** `compose.deploy.yml` and its copies `.bak`,
`.pre-adr030`, `.pre-wifi`, `.pre-t033`, `.pre-tutor`;
`/opt/mentor-pro/baseline/`; `deploy/__pycache__/`; the images
`486dcc0a…` and `4ab51ff3…`. Keep `5d69fe6c…` only as evidence; it must
not run.

## A. Pre-flight (read-only)

```bash
cd /opt/mentor-pro
docker ps --format '{{.Names}} {{.ID}} {{.Status}}' | tee /tmp/pre-containers.txt
systemctl is-active smbd nmbd | tee /tmp/pre-samba.txt
$COMPOSE exec -T postgres \
  psql -U mentor_pro_admin -d mentor_pro -c '\dn' \
  -c "SELECT count(*) AS curriculum_tables FROM information_schema.tables WHERE table_schema='curriculum'"
```

Record the schemas that already exist. If `curriculum` already has a
`source_document` row for `PNE2026-SUM-v1.0`, the import below must report
`unchanged`; anything else is a stop.

## B. Backup

Superseded by `mentorpro backup` (section 0, restore-checked). History only.

```bash
sudo install -d -m 700 -o root -g root /var/backups/mentor-pro
DUMP=/var/backups/mentor-pro/mentor_pro_$(date +%F_%H%M%S).dump
$COMPOSE exec -T postgres pg_dump -U mentor_pro_admin -d mentor_pro -Fc </dev/null \
  | sudo sh -c "umask 077 && cat > $DUMP" \
  && sudo test -s "$DUMP" \
  && sudo chmod 600 "$DUMP" \
  && sudo cat "$DUMP" | $COMPOSE exec -T postgres pg_restore --list >/dev/null \
  && echo "BACKUP OK $DUMP" || echo "BACKUP FAILED - STOP"
sudo ls -l "$DUMP"
```

**Gate:** continue only after `BACKUP OK`. With `pipefail`, a failed
`pg_dump` fails the pipeline; the file must be non-empty, `0600`, and
readable by `pg_restore --list`.

## C. Secrets (once)

Move the values already in `compose.deploy.yml` (do not change them).
First look at what exists; never overwrite a file without reading it:

```bash
sudo ls -la /etc/mentor-pro/ 2>/dev/null || echo "no /etc/mentor-pro yet"
for f in /etc/mentor-pro/app.env /etc/mentor-pro/postgres.env; do
  sudo test -f "$f" && { echo "$f exists, keys:"; sudo sed -E 's/=.*/=<set>/' "$f"; }
done
ls -la /opt/mentor-pro/
```

Then:

```bash
sudo install -d -m 700 -o root -g root /etc/mentor-pro
sudo cp -n compose.deploy.yml compose.deploy.yml.pre-adr030   # -n: never overwrite
sudoedit /etc/mentor-pro/postgres.env   # add POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB
sudoedit /etc/mentor-pro/app.env        # add/keep DATABASE_URL, OPENROUTER_API_KEY, ...
for f in /etc/mentor-pro/*.env compose.deploy.yml.pre-adr030 compose.deploy.yml.bak; do
  sudo test -f "$f" && sudo chown root:root "$f" && sudo chmod 600 "$f"
done
```

`sudoedit` keeps existing content; add only the missing keys. The
`.pre-adr030` and `.bak` copies contain the old inline secrets: root-only
`0600`, deleted after the deployment is verified.

After editing the compose file (below), prove the credentials still work
before going further:

```bash
$COMPOSE run --rm --no-deps app python -c \
  "import psycopg; from curriculum import db; psycopg.connect(db.database_url()).close(); print('DB OK')"
```

**Gate:** continue only after `DB OK`. Otherwise restore
`compose.deploy.yml.pre-adr030` and stop.

Target `compose.deploy.yml` (no secret values, no `${…}`):

```yaml
name: mentor-pro

services:
  app:
    image: ghcr.io/jonnabio/mentor-pro@sha256:<digest>  # literal value, no ${}
    restart: unless-stopped
    env_file:
      - /etc/mentor-pro/app.env
    environment:
      CURRICULUM_BASELINE: PNE2026-SUM-v1.0
      MENTOR_PRO_DEV_ENDPOINTS: "false"
    ports:
      - "127.0.0.1:8080:8000"
      - "192.168.50.229:8080:8000"   # house Wi-Fi only (ADR-030 section 10)
    depends_on:
      postgres:
        condition: service_healthy

  postgres:
    image: postgres:17.6
    restart: unless-stopped
    env_file:
      - /etc/mentor-pro/postgres.env
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U mentor_pro_admin -d mentor_pro"]
      interval: 10s
      timeout: 5s
      retries: 10

volumes:
  postgres_data:
```

Check that no secret remains in the file (expect no output):

```bash
grep -inE 'password|postgres(ql)?://|api_key|token' compose.deploy.yml
```

Do not recreate `postgres` for this change unless needed; if Compose
recreates it, the volume and password are kept (the password is read only
when a volume is first initialized).

## D. Workbook transfer and checksum

On Windows (PowerShell), from the folder holding the workbook:

```powershell
ssh jonnabio@100.64.84.15 "install -d -m 700 /opt/mentor-pro/baseline"
scp .\PNE-Tracker-2026-workbook.xlsx jonnabio@100.64.84.15:/opt/mentor-pro/baseline/
```

On the server:

```bash
chmod 600 "/opt/mentor-pro/baseline/$WB"
echo "$WB_SHA  /opt/mentor-pro/baseline/$WB" | sha256sum -c -
```

**Stop** unless the output is `…: OK`. Delete the copied file, keep the
database as it is, and check the source workbook on Windows.

## E. Import (one-time, idempotent)

```bash
$COMPOSE pull app
run_import() {
  $COMPOSE run --rm --no-deps -v /opt/mentor-pro/baseline:/baseline:ro app \
    python -m curriculum.importer --workbook "/baseline/$WB" --version PNE2026-SUM-v1.0
}
run_import    # expect "status": "imported" (or "unchanged" if already present)
run_import    # expect "status": "unchanged"
```

`"status": "failed"` stops the deployment; the importer wrote nothing.
Keep the JSON output (it holds counts and checksums, no secrets).

## F. Start and verify

Superseded by `mentorpro deploy` and `smoke` (section 0). The Wi-Fi
publication notes below still apply.

```bash
docker rm -f mentor-pro-preview 2>/dev/null
$COMPOSE up -d app
for p in / /api/subjects /api/dashboard /api/writing/levels; do
  printf '%s ' "$p"; curl -s -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8080$p"
done
docker inspect mentor-pro-app-1 --format '{{.Config.Image}}'   # must show @$DIGEST
$COMPOSE restart app            # then repeat the curl loop
$COMPOSE up -d --force-recreate app  # repeat loop + counts
```

Curriculum counts (before and after recreation must match):

```bash
$COMPOSE exec -T postgres psql -U mentor_pro_admin -d mentor_pro \
  -c "SELECT (SELECT count(*) FROM curriculum.assertion) AS assertions, (SELECT count(*) FROM curriculum.evidence) AS evidences"
```

Other services unchanged:

```bash
docker ps --format '{{.Names}} {{.ID}} {{.Status}}' | grep -v '^mentor-pro' ; grep -v '^mentor-pro' /tmp/pre-containers.txt
systemctl is-active smbd nmbd
```

Browser: any device on the house Wi-Fi opens `http://192.168.50.229:8080/`
or `http://macedonianserver.local:8080/` (ADR-030 section 10). The SSH
tunnel (`ssh -N -L 8080:127.0.0.1:8080 jonnabio@100.64.84.15`, then
`http://127.0.0.1:8080/`) remains for administrators away from home.

Wi-Fi publication (once), then confirm the bindings:

```bash
echo 'net.ipv4.ip_nonlocal_bind=1' | sudo tee /etc/sysctl.d/99-mentor-pro.conf
sudo sysctl --system | grep ip_nonlocal_bind
$COMPOSE up -d app
docker port mentor-pro-app-1   # 127.0.0.1:8080 and 192.168.50.229:8080 only
```

After a server reboot, check `curl -I http://192.168.50.229:8080/` from
another Wi-Fi device.

Record the release:

```bash
echo "$(date -Is) $DIGEST <git-commit> $(whoami) <result>" >> /opt/mentor-pro/RELEASES
```

## G. Rollback

Superseded by `mentorpro rollback` (section 0). The commands below edit
`compose.deploy.yml` and are **prohibited**: they would start a pre-T036
image on the migrated database.

```bash
PREVIOUS_DIGEST=sha256:...   # from /opt/mentor-pro/RELEASES
sudo sed -i "s#mentor-pro@sha256:[0-9a-f]*#mentor-pro@$PREVIOUS_DIGEST#" compose.deploy.yml
$COMPOSE up -d app
```

**Limit:** this rolls back the application only. It is safe only when the
earlier image is compatible with the current database (true while schema
changes are additive). Database rollback is a separate, deliberate
operation: follow the ADR of the release that changed the schema, or
restore the dump from section B with `pg_restore` into a new database after
a review. Never restore over the live database as part of an app rollback.

## H. Writing exercise bank (administrative, repeatable)

Provisions the approved (eligible, ADR-027) Producción escrita exercises
from the local database (ADR-030 section 7) with `python -m app.writing.bank`
(T032). Never run at startup or from a student page. The bundle carries
exercises, editorial revisions, tutor-only references, the accepted
generation attempt, eligibility history, independent validations and the
usage rows that name generator and reviewer (RCA-004). Quarantined
exercises, drafts, submissions and evaluations are never exported.

Requires an image that contains `app/writing/bank.py` (T032 or later).

On Windows (local database):

```powershell
.venv/Scripts/python.exe -m app.writing.bank inventory
.venv/Scripts/python.exe -m app.writing.bank export --out writing-bank.json
scp writing-bank.json jonnabio@100.64.84.15:/tmp/writing-bank.json
```

On the server (after section B gives `BACKUP OK`):

```bash
# owner uid 1000 = the container user `mentor` (like the workbook); root-owned fails with Permission denied
sudo install -m 600 -o 1000 -g 1000 /tmp/writing-bank.json /opt/mentor-pro/baseline/writing-bank.json
rm /tmp/writing-bank.json
bank() {
  $COMPOSE run --rm --no-deps -T -v /opt/mentor-pro/baseline:/baseline:ro app     python -m app.writing.bank "$@" </dev/null
}
bank inventory                                    # before: expect 0 eligible
bank import /baseline/writing-bank.json --dry-run # expect imported 11, rejected []
bank import /baseline/writing-bank.json           # expect imported 11
bank import /baseline/writing-bank.json           # expect imported [], unchanged 11
bank inventory                                    # L1 3, L2 3, L3 3, L4 2; quarantined []
curl -s http://127.0.0.1:8080/api/writing/levels | grep -o '"exercise_count":[0-9]*'
```

**Gates:** stop on any `rejected` entry (exit code 1) or
`student_records_untouched: false`. The import is one transaction: a
failure writes nothing. Existing exercises are never overwritten; a
different record with the same id is rejected. Keep the printed report
(no secrets, no student data).

**Rollback:** imported exercises have no student work at first. Before any
student has used them, restore is not needed; afterwards they must stay
(submissions reference them). Never delete exercises by hand; restore the
section B dump into a new database for review if the import must be
undone.

## I. Diagnostics without credentials

```bash
docker logs --tail 100 mentor-pro-app-1 2>&1 | sed -E 's#(postgres(ql)?://)[^@ ]*@#\1<redacted>@#g'
$COMPOSE ps
sudo sed -E 's/=.*/=<set>/' /etc/mentor-pro/app.env    # which keys exist, never values
```

Do not share `docker compose config`, `docker inspect` (`.Config.Env`) or
`env` output: they contain the secrets.

## J. Tutor service (ADR-031)

The student service (`app`) never holds the tutor token. A separate
`tutor` service runs `python -m app.tutor_main` (tutor routes only) from
the same digest, published on the server's loopback only. It refuses to
start without a token of at least 32 characters or with an allowed-hosts
value that is not a list of exact IP addresses.

Pre-checks (read-only):

```bash
sudo sed -E 's/=.*/=<set>/' /etc/mentor-pro/app.env | grep -c MENTOR_PRO_TUTOR   # expect 0
GW=$(docker network inspect mentor-pro_default --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}')
echo "$GW"                                                                        # 172.19.0.1 on 2026-10-27
docker ps -q | xargs docker inspect --format '{{.Name}} {{.HostConfig.NetworkMode}}' | grep -w host  # expect none
```

**Stop** if `app.env` holds a tutor key (remove it first) or a container
uses host networking (it could reach `127.0.0.1:8081` as the gateway; it
would still need the token, but the design assumes none).

Token file (once; the token is never printed, logged or committed):

```bash
sudo sh -c "umask 077 && { printf 'MENTOR_PRO_TUTOR_TOKEN=%s\n' \"\$(openssl rand -hex 24)\"; \
  printf 'MENTOR_PRO_TUTOR_ALLOWED_HOSTS=%s\n' '$GW'; } > /etc/mentor-pro/tutor.env"
sudo chmod 600 /etc/mentor-pro/tutor.env && sudo sed -E 's/=.*/=<set>/' /etc/mentor-pro/tutor.env
```

The parent reads the token once with `sudo cat /etc/mentor-pro/tutor.env`
over SSH and keeps it in a password manager.

Add to `compose.deploy.yml` (same digest as `app`):

```yaml
  tutor:
    image: ghcr.io/jonnabio/mentor-pro@sha256:<digest>  # same literal as app
    command: ["python", "-m", "app.tutor_main"]
    restart: unless-stopped
    env_file:
      - /etc/mentor-pro/app.env     # database settings; no tutor key
      - /etc/mentor-pro/tutor.env   # token and allowed hosts (tutor only)
    environment:
      MENTOR_PRO_DEV_ENDPOINTS: "false"
    ports:
      - "127.0.0.1:8081:8000"       # never the Wi-Fi or wired address
    depends_on:
      postgres:
        condition: service_healthy
```

Start and verify:

```bash
$COMPOSE up -d tutor
docker port mentor-pro-tutor-1                       # 127.0.0.1:8081 only
for p in /api/tutor/queue /tutor; do printf '%s ' "$p"; curl -s -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8081$p"; done
                                                     # /api/tutor/queue 403 (no token), /tutor 200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/tutor/queue   # 404: student service
docker logs --tail 5 mentor-pro-tutor-1 2>&1 | grep -c "$GW"                     # requests come from the gateway
```

From another device on the house Wi-Fi: `http://192.168.50.229:8081/`
must be refused and `http://192.168.50.229:8080/api/tutor/queue` must
answer 404.

Tutor use (from the parent's computer):

```bash
ssh -N -L 8081:127.0.0.1:8081 jonnabio@100.64.84.15
# then open http://127.0.0.1:8081/tutor and enter the token
```

### J.1 Tutor over HTTPS (Tailscale Serve, ADR-031 amendment T058)

One time, by the administrator, **before** deploying a release whose
smoke test includes the Tailscale checks. Port 443 (Uptime Kuma) must
stay as it is.

```bash
tailscale serve status --json        # before: note the :443 entry; expect no :8443 and no AllowFunnel
```

**Stop** if `:8443` already exists with another target or any
`AllowFunnel` entry is present.

```bash
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8081
tailscale serve status               # :443 / -> 127.0.0.1:3001 unchanged; :8443 / -> 127.0.0.1:8081; tailnet only
tailscale funnel status              # no Funnel
curl -s -o /dev/null -w '%{http_code}
' https://macedonianserver.tailb0ac04.ts.net:8443/tutor             # 200
curl -s -o /dev/null -w '%{http_code}
' https://macedonianserver.tailb0ac04.ts.net:8443/api/tutor/queue   # 403
curl -s -o /dev/null -w '%{http_code}
' https://macedonianserver.tailb0ac04.ts.net/                       # Uptime Kuma
sudo -n /usr/local/lib/mentor-pro/mentorpro smoke                                                        # SMOKE PASS (13/13)
```

Undo: `sudo tailscale serve --https=8443 off` (port 443 is untouched).

Tutor use: on a device signed in to the tailnet, open
`https://macedonianserver.tailb0ac04.ts.net:8443/tutor` and enter the
token. Never enable Funnel for this port.

A refused start exits 78 (`tutor configuration rejected: …`); a token of 1–15
characters currently exits 1 with `ValueError` from the student module
import (still refused; T035). A start failure with `TutorConfigurationError` means the token or the
allowed hosts are wrong; fix `tutor.env` (never widen it to a range). If
the compose network is recreated, recheck the gateway: a wrong address
answers 403 to everything. `docker compose stop tutor` disables review
without affecting students.

## K. Writing schema migration 0001 (T036, ADR-032) — done

Applied in production on 2026-10-31 with `mentorpro migrate` (window
`stepE-2026-10-31`, `MIGRATE OK`, 1 attempt-1 record, all writing
records kept, downtime 0.5 min); see section 0 and the
[release record](../progress/2026-10-31-production-release.md).

Never start a pre-T036 image on the migrated database: it recreates
`uq_submission_exercise`, and draft saves and new submissions fail
(ADR-032). If it happened, the new image refuses to start with "run
`python -m app.writing.migrate repair`"; that command drops only the
recreated index (separate PO decision).

## L. Question bank seeding and review (T047, ADR-034)

**Not authorized on production.** Running any command below against the
production database needs a separate PO authorization (and an image that
contains `app/practice/seed_bank.py`). The commands are the same locally
and in the container; locally use `.venv/Scripts/python.exe`.

```bash
seed() { python -m app.practice.seed_bank "$@"; }
seed run --subject matematicas --max-calls 20   # adopt, then generate gaps; resumable
seed report --subject matematicas               # inventory, coverage, readiness (add --cells)
seed review-sample --subject matematicas --out review.json
# the tutor fills "verdict" (approved | quarantined) and "reason" per question
seed review-record --subject matematicas --decisions review.json
seed quarantine --request-id req-... --reason wrong_key
```

**Exit codes:** 0 done; 1 refused (nothing changed by that step);
3 `SEED BUSY` (another run holds the subject, try later); 4 `LOCK LOST`
(the run stopped; rerun). Rerunning is always safe: it fills only gaps.

**Gates:** stop on exit 1 or 4. `run` never raises the daily budget; a
stop at `run_call_limit` or `daily_budget` leaves the batch `open`.
Generated questions reach practices only after `review-record` reports
`review_status: passed`. On `failed`, stop and investigate. The review file
holds question text; delete it after recording. Standard output holds
counts and identifiers only.

### L.1 Inventory and replenishment (T061, T062, ADR-036)

Candidate generation within the free limits is authorized by
PO-QUESTION-BANK-PHASE-B-2026-11-09. Approval stays with the tutor.

```bash
rep() { docker exec mentor-pro-app-1 python -m app.practice.replenish "$@"; }
rep inventory                                   # eligible, pending review, quarantined, rejected per subject
rep assess                                      # snapshot for the tutor page; opens/closes requests; no LLM
rep run --subject matematicas --max-calls 20    # free models only, shared daily budget; resumable
rep requests --subject matematicas              # pending requests (add --all for closed ones)
seed() { docker exec mentor-pro-app-1 python -m app.practice.seed_bank "$@"; }
seed item-review-sample --subject matematicas --out /tmp/review.json   # copy out, give to the tutor
# the tutor fills verdict (approved | quarantined) and reason; copy the file back in, then:
seed item-review-record --subject matematicas --decisions /tmp/review.json
```

**Gates:**

- Stop on exit 1 or 4.
- A `run` stop on `daily_budget`, `provider_rate_limited` or `run_call_limit`
  leaves the requests open; rerun on a later day.
- Never record a verdict on the tutor's behalf.
- Delete review files after recording.

The policy settings are optional, in `/etc/mentor-pro/app.env`:
`MENTOR_PRO_REPLENISH_MIN_ANSWERED`, `MENTOR_PRO_REPLENISH_MASTERY`,
`MENTOR_PRO_REPLENISH_LOW_INVENTORY` and `MENTOR_PRO_REPLENISH_MAX_BATCH`.
The rate-limit cooldown is `OPENROUTER_RATE_LIMIT_COOLDOWN_S`.

**Quiz sizes (T063):** permit them per subject, for example
`MENTOR_PRO_BANK_ONLY_SUBJECTS=matematicas:5,10,15,20,25,30`. The student
UI still offers only the sizes the bank composes for each choice, so
permitting a size that the inventory cannot serve yet is safe.

## M. Scheduled replenishment (T066, ADR-036 amendment)

`A="docker exec mentor-pro-app-1 python -m app.practice.replenish"`.

| Step | Command | Expected |
| --- | --- | --- |
| Install the wrapper (once) | `install -m 700 -D deploy/mentorpro-replenish-tick.sh ~/mentor-pro-review/bin/mentorpro-replenish-tick.sh` | file present, mode 700 |
| Check before activation | `~/mentor-pro-review/bin/mentorpro-replenish-tick.sh --check` | `CHECK_OK`, exit 0 (creates the log directory, mode 700) |
| Install the timer (once) | `crontab -l \| cat - deploy/mentorpro-replenish.cron \| crontab -` | `crontab -l` shows the `mentorpro-replenish` line |
| Enable (administrator) | add `MENTOR_PRO_REPLENISH_SCHEDULE=on` to `/etc/mentor-pro/app.env`, then the force-recreate command | `$A schedule-status` shows `"enabled": true` |
| Status | `$A schedule-status` | recent ticks, `consecutive_failures` |
| Pause / resume | `$A pause --reason <text>` / `$A resume` | next tick `skipped: paused` |
| One tick by hand | `$A tick` | `TICK OK`, `TICK SKIPPED` or `TICK FAILED` (exit 5) |

- The log is `~/mentor-pro-review/runs/replenish-tick.log` (mode 600), one
  `RESULT=` line per tick: `OK` and `SKIPPED` (exit 0) are normal;
  `TICK_FAILED` (5), `ERROR` (tick exit code), `CONTAINER_MISSING` (20),
  `DOCKER_ERROR` (21) and `LOG_ERROR` (22, to cron mail) need attention.
  Failures append up to 20 indented output lines; secrets are redacted. Two or more `consecutive_failures`: pause, then read the `error`
  in `schedule-status`.
- Candidates stay held until the tutor reviews them (section L). Pause
  when the review backlog grows; a tick generates nothing for a cell whose
  candidates still await review.
- Paid generation is never used by a tick.
- T067: `$A coverage [--subject S]` shows, from the real composer, which
  sizes compose, what each missing size lacks and the generation order;
  `$A yield [--subject S] [--days N]` shows seeder attempts, accepted,
  rejected, unavailable and rejection codes per objective and difficulty.
  `MENTOR_PRO_REPLENISH_OBJECTIVE_CALLS` (default 5) caps one objective
  per pass.
