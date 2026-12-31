# T076 Implementation Plan: Automated Verified Backups and G3 Recovery

Status: approved by PO 2026-12-31.
Decision: [ADR-044](../adr/ADR-044-automated-backups-and-recovery.md).

## Goal

Protect Mentor-Pro's two priority datasets — **progress per objective**
(`practice.*`, `writing.*`) and the **question bank** (`generation.*`,
`writing.exercise`) — against accidental data loss, logical corruption, and
host/disk failure through an automated 3-2-1 backup workflow and a tested G3
recovery runbook.

## Rules (PO approved 2026-12-31)

- Full PostgreSQL `pg_dump -Fc` via existing `deploy/mentorpro backup`
  (all 5 schemas, disposable-container restore verification), plus explicit
  row-count and non-shrinkage alerts across the 12 protected tables.
- Dual off-site copies: GPG public-key-encrypted cloud upload (`rclone`)
  from `macedonianserver` and Tailscale SSH pull to the Windows workstation
  with SHA-256 verification.
- Alerting via Uptime Kuma Push Monitor (24-hour heartbeat; push URL kept in
  root-only `/etc/mentor-pro/backup.env`, redacted in logs).
- Guarded retention rotation: 30 daily + 12 monthly + all pre-deploy and
  pre-migration dumps permanently pinned (`/opt/mentor-pro/RELEASES` and
  `/etc/mentor-pro/pinned-backups.txt`); disk alert below 5 GB or 15% free.

## Changes

- `docs/adr/ADR-044-automated-backups-and-recovery.md` (new): architecture
  decision amending ADR-033 retention and clarifying off-site encryption.
- `deploy/mentorpro_backup_ops.py` (new): Python stdlib backup runner,
  priority-table non-shrinkage checker, GPG public-key encrypter, `rclone`
  uploader, guarded retention pruner (`--dry-run` supported), disk-space
  checker, and Uptime Kuma Push notifier.
- `deploy/mentorpro-backup.service` and `deploy/mentorpro-backup.timer`
  (new): root `systemd` service and daily `03:05` timer.
- `scripts/ops/pull_backups.ps1` (new): Windows Tailscale pull and SHA-256
  verification script for Windows Task Scheduler.
- `docs/runbooks/database-recovery.md` (new): G3 disaster recovery runbook
  (logical corruption cutover, full host rebuild, GPG/rclone/Kuma setup,
  and quarterly restore drill).
- `docs/runbooks/production-deployment.md` and `docs/runbooks/README.md`:
  cross-reference ADR-044 and `database-recovery.md`.
- `tests/app/test_deploy_backup_ops.py` (new): offline unit tests covering
  retry, priority non-shrinkage alerts, 30d/12m/pinned retention, GPG and
  rclone wiring, Uptime Kuma push notifications, secret redaction, and disk
  thresholds.

## Guards

No RCA-001 through RCA-012 guarded files are modified (`deploy/mentorpro`,
`deploy/mentorpro_deploy.py`, `scripts/release/release.py`, `app/**`, and
`.github/workflows/ci.yml` remain untouched).

## Verify

Run `pytest tests/app/test_deploy_backup_ops.py`, full deploy tests,
`.ace/scripts/verify.sh`, and `markdownlint-cli2` on all new/modified docs.
Server activation follows separate PO/administrator execution in Phase 2.
