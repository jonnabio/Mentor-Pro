# Runbook: Automated Backups and G3 Database Recovery

## Overview

**Decision:** [ADR-044](../adr/ADR-044-automated-backups-and-recovery.md)
(builds on [ADR-030](../adr/ADR-030-production-provisioning-and-deployment.md)
and [ADR-033](../adr/ADR-033-repeatable-deployment-workflow.md))
**Scope:** Full 5-schema PostgreSQL database (`mentor_pro`), with explicit
non-shrinkage monitoring for **progress per objective** (`practice.*`,
`writing.*`) and the **question bank** (`generation.*`, `writing.exercise`).
**Severity:** Critical on data loss or `SHRINKAGE_ALERT`.
**Owner:** Product Owner / Primary Administrator.

Never commit backup files, GPG private keys, `rclone.conf`, or Uptime Kuma
push URLs to Git, CI, logs, or chat.

---

## 1. One-Time Setup on `macedonianserver` and Windows (Phase 2)

Complete these steps once after PO authorization to activate automated 3-2-1
backups.

### 1.1 Generate the Asymmetric GPG Backup Key (Offline on Windows)

Keep the private key **off** `macedonianserver`. Generate the keypair on your
administrator workstation and export only the public key to the server:

```powershell
# On Windows (with Gpg4win / gpg installed):
gpg --quick-generate-key "Mentor-Pro Backups <backups@mentorpro.local>" default default never
gpg --list-keys --keyid-format LONG "Mentor-Pro Backups"
# Save the private key into your password manager, then delete the temp file:
gpg --export-secret-keys --armor "<KEY_FINGERPRINT>" > mentorpro-backup-private.asc
# Export ONLY the public key for macedonianserver:
gpg --export --armor "<KEY_FINGERPRINT>" > mentorpro-backup-public.asc
scp mentorpro-backup-public.asc jonnabio@100.64.84.15:/tmp/mentorpro-backup-public.asc
```

On `macedonianserver` (import only the public key into root's GPG keyring):

```bash
sudo gpg --import /tmp/mentorpro-backup-public.asc
sudo gpg --list-keys --keyid-format LONG
rm /tmp/mentorpro-backup-public.asc
```

### 1.2 Configure Cloud Off-Site Storage (Google Drive via `rclone`)

Install `rclone` on `macedonianserver` and create a root-only Google Drive
remote using the least-privilege `drive.file` scope (grants access **only**
to files created by `rclone`, never to other files in your Google Drive):

```bash
sudo apt-get update && sudo apt-get install -y rclone
rclone config
```

In the `rclone config` wizard:

1. `n` (New remote) -> name: `mentorpro-cloud`
2. Storage type: `drive` (Google Drive)
3. `client_id` / `client_secret`: press Enter (defaults)
4. `scope`: choose **`3` (`drive.file` — access only to files created by
   rclone)**
5. `service_account_file`: press Enter (blank)
6. Edit advanced config? `n`
7. Use web browser to automatically authenticate? **`n`** (headless server).
   Copy the `rclone authorize "drive" ...` command printed by the server,
   run it on your Windows PC to sign in to Google in your browser, and paste
   the resulting token back into `macedonianserver`.
8. Configure as Shared Drive (Team Drive)? `n` -> Confirm `y` -> Quit `q`.

Move the config into root-only `/etc/mentor-pro/rclone.conf`, create the
dedicated backup folder, and verify connectivity:

```bash
sudo install -d -m 700 -o root -g root /etc/mentor-pro
sudo install -m 600 -o root -g root ~/.config/rclone/rclone.conf /etc/mentor-pro/rclone.conf
rm -f ~/.config/rclone/rclone.conf
sudo rclone mkdir --config /etc/mentor-pro/rclone.conf mentorpro-cloud:Mentor-Pro-Backups
sudo rclone lsd --config /etc/mentor-pro/rclone.conf mentorpro-cloud:Mentor-Pro-Backups
```

### 1.3 Create Uptime Kuma Push Monitor and `/etc/mentor-pro/backup.env`

In Uptime Kuma (`https://macedonianserver.tailb0ac04.ts.net/`):

1. Create a **Push** monitor named `Mentor-Pro Daily Backup`.
2. Set Heartbeat Interval to `86400` seconds (24 hours) and Retries to `1`
   (alert if missed or DOWN).
3. Copy the Push URL (without query parameters) into
   `/etc/mentor-pro/backup.env`.

On `macedonianserver`:

```bash
sudo install -d -m 700 -o root -g root /etc/mentor-pro /var/log/mentor-pro
sudo install -d -m 750 -o root -g jonnabio /var/backups/mentor-pro-encrypted
sudo tee /etc/mentor-pro/pinned-backups.txt >/dev/null <<'EOF'
# Permanently protected dumps (ADR-033 / ADR-044)
mentor_pro_2026-10-31_170927.dump
EOF
sudo chmod 600 /etc/mentor-pro/pinned-backups.txt

sudo tee /etc/mentor-pro/backup.env >/dev/null <<'EOF'
MENTORPRO_BACKUP_GPG_RECIPIENT=<KEY_FINGERPRINT>
MENTORPRO_BACKUP_RCLONE_REMOTE=mentorpro-cloud:Mentor-Pro-Backups
MENTORPRO_BACKUP_KUMA_PUSH_URL=https://macedonianserver.tailb0ac04.ts.net/api/push/<TOKEN>
MENTORPRO_BACKUP_ENCRYPTED_GROUP=jonnabio
EOF
sudo chmod 600 /etc/mentor-pro/backup.env
```

### 1.4 Install Helper and Enable Daily `systemd` Timer

```bash
cd /opt/mentor-pro
sudo install -o root -g root -m 644 deploy/mentorpro_backup_ops.py /usr/local/lib/mentor-pro/mentorpro_backup_ops.py
sudo install -o root -g root -m 644 deploy/mentorpro-backup.service /etc/systemd/system/mentorpro-backup.service
sudo install -o root -g root -m 644 deploy/mentorpro-backup.timer /etc/systemd/system/mentorpro-backup.timer
sudo systemctl daemon-reload

# Validate config and preview retention before enabling:
sudo bash -c 'set -a; source /etc/mentor-pro/backup.env; set +a; python3 /usr/local/lib/mentor-pro/mentorpro_backup_ops.py check-config'
sudo python3 /usr/local/lib/mentor-pro/mentorpro_backup_ops.py prune --dry-run

# Enable timer and run one immediate test:
sudo systemctl enable --now mentorpro-backup.timer
sudo systemctl start mentorpro-backup.service
sudo tail -n 10 /var/log/mentor-pro/backup-ops.log
systemctl list-timers mentorpro-backup.timer
```

### 1.5 Schedule Windows Tailscale Pull (Copy 3)

On your Windows workstation, test the pull script first, then register a daily
Task Scheduler task:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\Users\jonna\Github\Mentor-Pro\scripts\ops\pull_backups.ps1"
```

Verify `%USERPROFILE%\Backups\Mentor-Pro\pull-backups.log` reports
`RESULT=OK`. Optionally configure a second Uptime Kuma Push Monitor (7-day
heartbeat) and pass its URL via user environment variable
`MENTORPRO_PULL_KUMA_PUSH_URL`.

### 1.6 Secrets Backup (One-Time and After Changes)

Store copies of `/etc/mentor-pro/postgres.env`, `/etc/mentor-pro/app.env`,
`/etc/mentor-pro/tutor.env`, `/etc/mentor-pro/backup.env`, and
`/opt/mentor-pro/release.env` in your password manager (separate from the
backup archives).

---

## 2. Responding to Alerts

### `SHRINKAGE_ALERT`

Triggered when any protected table in **progress per objective**, **question
bank**, or **curriculum baseline** drops in row count relative to the previous
verified backup. The runner keeps the new dump as evidence and **blocks
pruning** so intact older dumps cannot be rotated out.

1. Check `/var/log/mentor-pro/backup-ops.log` to see which table(s) dropped.
2. Run a read-only check on the live database and compare with the previous
   `.verify` file.
3. If the drop was **accidental or unexpected**, follow **Scenario A** below
   to restore from the last intact backup.
4. If the drop was an **authorized maintenance action**, acknowledge it once:

```bash
sudo bash -c 'set -a; source /etc/mentor-pro/backup.env; set +a; python3 /usr/local/lib/mentor-pro/mentorpro_backup_ops.py run --ack-shrinkage PO-REF-YYYY-MM-DD'
```

### `BACKUP_FAILED`, `ENCRYPT_FAILED`, `UPLOAD_FAILED`, or `DISK_LOW`

1. Inspect `sudo journalctl -u mentorpro-backup.service -n 50 --no-pager` and
   `sudo tail -n 20 /var/log/mentor-pro/backup-ops.log`.
2. For `UPLOAD_FAILED`, verify network connectivity and `rclone` OAuth token
   expiry (`sudo rclone lsd --config /etc/mentor-pro/rclone.conf mentorpro-cloud:`).
3. For `DISK_LOW`, inspect `df -h /var/backups/mentor-pro` and review pinned
   dumps before manually archiving or freeing space.

---

## 3. G3 Disaster Recovery Procedures

**Hard rule (ADR-030 section 6):** Never restore over the live `mentor_pro`
database directly. Always restore into a **new** database, verify priority
counts, and cut over only with explicit PO authorization.

### Scenario A: Logical Corruption or Accidental Data Loss on `macedonianserver`

1. **Freeze application writes** (leaves PostgreSQL running):

   ```bash
   T="sudo -n /usr/local/lib/mentor-pro/mentorpro"
   W="G3-RESTORE-$(date -u +%Y%m%d%H%M)"
   A="<PO-AUTHORIZATION-REF>"
   $T maintenance start --window "$W" --authorization "$A"
   ```

2. **Capture a forensic dump of the broken database** (never destroy evidence):

   ```bash
   sudo docker exec mentor-pro-postgres-1 pg_dump -U mentor_pro_admin -d mentor_pro -Fc \
     | sudo sh -c 'umask 077 && cat > /var/backups/mentor-pro/forensic_pre_restore_$(date +%Y-%m-%d_%H%M%S).dump'
   ```

3. **Select and verify the target backup** (if pulling from off-site, decrypt
   `.dump.gpg` offline first with `gpg --decrypt` and verify its SHA-256
   matches `<dump>.verify`):

   ```bash
   TARGET=/var/backups/mentor-pro/mentor_pro_<YYYY-MM-DD_HHMMSS>.dump
   $T verify-backup "$TARGET"   # must print VERIFY OK
   ```

4. **Restore into a fresh database (`mentor_pro_restore`):**

   ```bash
   sudo docker exec -i mentor-pro-postgres-1 psql -U mentor_pro_admin -d postgres -v ON_ERROR_STOP=1 \
     -c "DROP DATABASE IF EXISTS mentor_pro_restore;" \
     -c "CREATE DATABASE mentor_pro_restore OWNER mentor_pro_admin;"
   sudo sh -c "cat '$TARGET'" | sudo docker exec -i mentor-pro-postgres-1 \
     pg_restore --exit-on-error --single-transaction --no-owner --no-privileges \
     -U mentor_pro_admin -d mentor_pro_restore
   ```

5. **Verify priority datasets in `mentor_pro_restore` (read-only):**

   ```bash
   sudo docker exec -i mentor-pro-postgres-1 psql -U mentor_pro_admin -d mentor_pro_restore -X -v ON_ERROR_STOP=1 <<'SQL'
   BEGIN READ ONLY;
   SELECT 'practice.session' AS tbl, count(*) FROM practice.session
   UNION ALL SELECT 'practice.item', count(*) FROM practice.item
   UNION ALL SELECT 'practice.answer', count(*) FROM practice.answer
   UNION ALL SELECT 'writing.submission', count(*) FROM writing.submission
   UNION ALL SELECT 'generation.question_attempt', count(*) FROM generation.question_attempt
   UNION ALL SELECT 'generation.bank_batch_item', count(*) FROM generation.bank_batch_item
   UNION ALL SELECT 'generation.bank_item_review', count(*) FROM generation.bank_item_review
   UNION ALL SELECT 'generation.question_report', count(*) FROM generation.question_report
   UNION ALL SELECT 'writing.exercise', count(*) FROM writing.exercise
   UNION ALL SELECT 'curriculum.assertion', count(*) FROM curriculum.assertion
   UNION ALL SELECT 'curriculum.evidence', count(*) FROM curriculum.evidence;
   SELECT migration_id FROM writing.schema_migration ORDER BY migration_id;
   COMMIT;
   SQL
   ```

   Compare counts against `$TARGET.verify`. Confirm PO approval before swap.

6. **Cut over by renaming (non-destructive — preserves the old DB):**

   ```bash
   STAMP=$(date -u +%Y%m%d%H%M%S)
   sudo docker exec -i mentor-pro-postgres-1 psql -U mentor_pro_admin -d postgres -v ON_ERROR_STOP=1 <<SQL
   SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'mentor_pro' AND pid <> pg_backend_pid();
   ALTER DATABASE mentor_pro RENAME TO mentor_pro_pre_restore_${STAMP};
   ALTER DATABASE mentor_pro_restore RENAME TO mentor_pro;
   SQL
   ```

7. **Restart services and verify:**

   ```bash
   $T maintenance end --window "$W" --authorization "$A"
   $T status   # expect STATUS HEALTHY
   $T smoke    # expect SMOKE PASS (13/13)
   ```

   Drop `mentor_pro_pre_restore_<STAMP>` only after PO confirms production
   acceptance.

### Scenario B: Full Host or Disk Loss (Rebuild on a New Server)

1. Provision a Linux host with Docker, Docker Compose plugin, and Tailscale.
2. Restore `/etc/mentor-pro/{postgres,app,tutor,backup}.env` and
   `/opt/mentor-pro/release.env` (`0600`, `root:root`) from your password
   manager, and clone `Mentor-Pro` (or copy `deploy/`).
3. On your administrator workstation, decrypt the latest off-site `.dump.gpg`
   using your offline GPG private key and confirm its SHA-256 equals the
   `sha256` line in `<dump>.verify`:

   ```powershell
   gpg --decrypt --output mentor_pro_recovered.dump mentor_pro_YYYY-MM-DD_HHMMSS.dump.gpg
   (Get-FileHash mentor_pro_recovered.dump -Algorithm SHA256).Hash.ToLower()
   ```

4. Transfer `mentor_pro_recovered.dump` over Tailscale (`scp`) to the new host.
5. Start **only** PostgreSQL first:

   ```bash
   sudo docker compose -p mentor-pro -f /usr/local/lib/mentor-pro/compose.yml \
     --env-file /opt/mentor-pro/release.env up -d postgres
   ```

6. Restore the verified dump into `mentor_pro`:

   ```bash
   cat mentor_pro_recovered.dump | sudo docker exec -i mentor-pro-postgres-1 \
     pg_restore --exit-on-error --single-transaction --no-owner --no-privileges \
     -U mentor_pro_admin -d mentor_pro
   ```

7. Verify priority table counts (Step 5 of Scenario A), then start `app` and
   `tutor` at the pinned digest from `release.env` and run `mentorpro status`
   and `mentorpro smoke`.
8. Re-enable `mentorpro-backup.timer` and `mentorpro-replenish` crontab.

---

## 4. Quarterly 10-Minute Restore Drill

Once per quarter, prove that the offline private key and off-site backups
actually decrypt and restore cleanly without touching production:

1. Pick the latest `.dump.gpg` from your Windows PC (`%USERPROFILE%\Backups\Mentor-Pro`)
   or cloud storage.
2. Decrypt it on your workstation with your private GPG key and confirm
   `Get-FileHash -Algorithm SHA256` matches the `sha256` line in `.verify`.
3. Securely delete the decrypted temporary `.dump` file on Windows after
   checking the hash (or copy it to a throwaway test host and run
   `mentorpro verify-backup`).
4. Confirm Uptime Kuma shows green history and no `SHRINKAGE_ALERT` lines
   appear in `/var/log/mentor-pro/backup-ops.log`.

---

## Related

- [Production Deployment Runbook](./production-deployment.md)
- [ADR-044: Automated Verified Backups and G3 Recovery](../adr/ADR-044-automated-backups-and-recovery.md)
- [ADR-033: Repeatable Deployment Workflow](../adr/ADR-033-repeatable-deployment-workflow.md)
