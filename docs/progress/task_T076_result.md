# Task T076 Result: Automated 3-2-1 Verified Backups and G3 Recovery

- **Status:** `review` (Phase 1 complete on branch
  `feat/T076-automated-backups`; Phase 2 server activation awaits PO
  authorization).
- **Decision:** [ADR-044](../adr/ADR-044-automated-backups-and-recovery.md)
- **Plan:**
  [2026-12-31-T076-backup-and-recovery-plan.md](../planning/2026-12-31-T076-backup-and-recovery-plan.md)

## Implemented

- `deploy/mentorpro_backup_ops.py`: Python standard-library backup
  orchestrator wrapping `/usr/local/lib/mentor-pro/mentorpro backup` with:
  - concurrent-write retry (up to 2 retries on
    `the data changed during the dump`);
  - explicit priority-dataset non-shrinkage checks for progress per
    objective (`practice.*`, `writing.*`), question bank (`generation.*`,
    `writing.exercise`), and curriculum baseline (`curriculum.*`);
  - public-key-only GPG encryption into
    `/var/backups/mentor-pro-encrypted/` with `.dump.gpg.sha256` and
    count-only `.verify` files;
  - server-initiated `rclone copy` cloud upload;
  - guarded retention pruning (`30` daily + `12` monthly + all
    `RELEASES`-referenced pre-deploy/pre-migration dumps +
    `pinned-backups.txt` + `.keep` markers + 7-dump safety floor +
    blocked when `SHRINKAGE_ALERT` fires);
  - disk-space threshold check (`5 GiB` and `15%` free);
  - redacted Uptime Kuma Push Monitor notifications.
- `deploy/mentorpro-backup.service` and `deploy/mentorpro-backup.timer`:
  root `systemd` oneshot unit (`UMask=0077`) and daily `03:05` timer.
- `scripts/ops/pull_backups.ps1`: Windows Tailscale SSH pull and local
  SHA-256 verification script for Copy 3.
- `docs/runbooks/database-recovery.md`: Phase 2 setup guide, alert
  response, Scenario A (logical corruption cutover), Scenario B (full host
  rebuild), and quarterly 10-minute restore drill.
- `docs/runbooks/production-deployment.md` and `docs/runbooks/README.md`:
  cross-referenced ADR-044 and `database-recovery.md`.
- `tests/app/test_deploy_backup_ops.py`: 10 offline unit tests covering
  verification parsing, shrinkage detection, 30d/12m/pinned retention,
  concurrent-write retries, GPG/rclone wiring, secret redaction, Uptime
  Kuma push alerts, and unit/script contracts.

## Regression Guard Check

- Verified against `docs/rca/regression-guards.yaml` (RCA-001 through
  RCA-012): **zero** guarded files were modified.

## Verification

- `pytest -v` on `test_deploy_backup_ops.py`, `test_deploy.py`,
  `test_deploy_report_holds.py`, `test_deploy_rollout.py`, and
  `test_deploy_migrate.py`: **272 passed, 23 skipped, 0 failed**.
- `npx.cmd markdownlint-cli2 --no-globs` on ADR-044, T076 plan,
  `database-recovery.md`, `docs/runbooks/README.md`, and this file:
  **0 issues**.
- PowerShell AST syntax check on `scripts/ops/pull_backups.ps1`:
  **`PS1_SYNTAX_OK`**.
