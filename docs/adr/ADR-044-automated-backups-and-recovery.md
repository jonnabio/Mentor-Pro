# ADR-044: Automated Verified Backups, Off-Site 3-2-1 Sync, and G3 Recovery

> **Status:** Accepted (PO, 2026-12-31, task T076).
> **Date:** 2026-12-31
> **Builds on:** ADR-030 (provisioning and deployment), ADR-033 (repeatable
> deployment workflow).
> **Amends:** ADR-033 decision 6 and R8 (retention policy and disk threshold),
> and clarifies ADR-033 R4 for encrypted off-site backups.

## Context

`deploy/mentorpro backup` (ADR-033 increment I2) produces full five-schema
`pg_dump -Fc` archives and verifies every dump by restoring it into a
disposable PostgreSQL 17.6 container and comparing per-table fingerprints.
Two critical data-protection gaps remain:

1. Backups run only manually before deployments. Between releases, student
   progress per objective (`practice.*`, `writing.*`) and the question bank
   (`generation.*`, `writing.exercise`) accumulate without automated daily
   capture.
2. All dumps reside in `/var/backups/mentor-pro/` on `macedonianserver`, the
   same host and disk as the live `postgres_data` volume. A host or disk
   failure would lose both live data and all backups together.
3. ADR-030 section 6 defines the G3 restore principle (restore into a new
   database, never over the live one), but no step-by-step recovery runbook
   or automated non-shrinkage alert exists.

## Decision

1. **Daily verified backups via `systemd` timer.**
   A root `systemd` timer (`mentorpro-backup.timer`, daily at `03:05` local
   time, offset from replenishment's `:17 */3` cron) invokes
   `deploy/mentorpro_backup_ops.py run`, which wraps the existing
   `/usr/local/lib/mentor-pro/mentorpro backup`. It retries up to twice
   (60 s backoff) only when `mentorpro backup` aborts due to a concurrent
   live write (`the data changed during the dump`).
2. **Priority-dataset non-shrinkage guard.**
   After `BACKUP OK`, `mentorpro_backup_ops.py` parses `table <name> <count>`
   entries from the new `.verify` record and compares them against the most
   recent prior `BACKUP OK` record across twelve protected tables:
   - Progress per objective: `practice.session`, `practice.item`,
     `practice.answer`, `writing.submission`, `writing.student_attempt`.
   - Question bank: `generation.question_attempt`,
     `generation.bank_batch_item`, `generation.bank_item_review`,
     `generation.question_report`, `writing.exercise`.
   - Curriculum baseline: `curriculum.assertion`, `curriculum.evidence`.

   If any protected table count decreases, the new dump is preserved as
   evidence, retention pruning is blocked, `SHRINKAGE_ALERT` is logged, and
   monitoring receives a failure status. Deliberate PO-approved maintenance
   may acknowledge a one-time drop with `--ack-shrinkage <ref>`.
3. **Asymmetric GPG encryption for off-site copies (clarifies ADR-033 R4).**
   Raw `.dump` archives stay exclusively in `/var/backups/mentor-pro/`
   (`root:root`, `0700`/`0600`). `macedonianserver` stores only the GPG
   **public** key; the private decryption key stays offline in the
   administrator's password manager. Each verified dump is encrypted into
   `/var/backups/mentor-pro-encrypted/` (`root:jonnabio`, `0750`/`0640`) as
   `<dump>.gpg`, `<dump>.gpg.sha256`, and count-only `<dump>.verify`. No
   backup file is ever committed to Git, CI, logs, or chat.
4. **3-2-1 off-site distribution (dual independent copies).**
   - **Copy 1 (server):** `/var/backups/mentor-pro/` (raw, `0600`) plus
     `/var/backups/mentor-pro-encrypted/` (ciphertext, `0640`).
   - **Copy 2 (cloud, server-initiated):** `rclone copy` using root-only
     `/etc/mentor-pro/rclone.conf` (`0600`) pushes `.dump.gpg`, `.sha256`,
     and `.verify` to a private Google Drive folder (`drive.file`
     least-privilege scope so `rclone` can access only files it creates)
     after each `BACKUP OK`.
   - **Copy 3 (Windows workstation, Tailscale pull):**
     `scripts/ops/pull_backups.ps1` pulls `/var/backups/mentor-pro-encrypted/`
     over Tailscale SSH as `jonnabio` (no `sudo`) and verifies every
     `.dump.gpg.sha256` locally.
5. **Guarded retention rotation (amends ADR-033 decision 6 and R8).**
   Among routine `BACKUP OK` dumps, keep the newest dump from each of the
   last **30 distinct UTC days** and the newest dump from each of the last
   **12 distinct UTC months**. Permanently pin (never delete):
   - every dump whose SHA-256 appears in `/opt/mentor-pro/RELEASES`
     (`backup_sha256=…`), preserving all pre-deploy and pre-migration dumps;
   - every dump listed in `/etc/mentor-pro/pinned-backups.txt` (including
     `mentor_pro_2026-10-31_170927.dump`) or carrying a `<dump>.keep` marker;
   - the newest `BACKUP OK` dump.

   Pruning refuses to run when the current backup failed, when a shrinkage
   alert is active, or when fewer than 7 verified dumps would remain.
   Disk-space warning threshold: alert below **5 GB** free or **15%** free on
   `/var/backups/mentor-pro`.
6. **Monitoring via Uptime Kuma Push Monitor.**
   The Push URL lives in root-only `/etc/mentor-pro/backup.env` (`0600`) and
   is redacted from all logs. The runner pings `status=up` only when backup,
   restore verification, non-shrinkage check, encryption, cloud upload, and
   disk check all pass; otherwise it pings `status=down` with a redacted
   reason code. A 24-hour heartbeat catches silent scheduler failures.
7. **G3 disaster recovery runbook.**
   `docs/runbooks/database-recovery.md` documents step-by-step recovery for
   logical corruption (restore into a new database, verify priority counts,
   PO-approved rename swap) and full host loss (rebuild from secrets, pinned
   image digest, and offline-decrypted off-site dump), plus a quarterly
   10-minute restore drill.

## Consequences

- Zero modifications to RCA-001 through RCA-012 guarded files (including
  `deploy/mentorpro_deploy.py` and `deploy/mentorpro`).
- No expansion of `/etc/sudoers.d/mentor-pro`: the `systemd` unit runs as
  root, and the Windows Tailscale pull reads only ciphertext as `jonnabio`.
- Secrets stay isolated in root-only `/etc/mentor-pro/backup.env` and
  `/etc/mentor-pro/rclone.conf`, and the GPG private key never touches the
  server.
- Server activation (installing `rclone`, importing the public GPG key,
  enabling `mentorpro-backup.timer`, and creating the Uptime Kuma monitor)
  remains an explicit administrator / PO-authorized step.
