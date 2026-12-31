"""Automated backup operations, priority-table shrinkage guard, GPG encryption,
cloud upload, guarded retention pruning, and Uptime Kuma alerting (T076, ADR-044).

Standard library only (runs on the server with system python3 alongside
`deploy/mentorpro`). Never prints secrets, tokens, push URLs, or student data.

Subcommands:
    mentorpro_backup_ops.py run [--skip-encrypt] [--skip-upload] [--skip-prune]
                                [--ack-shrinkage <ref>]
    mentorpro_backup_ops.py check-shrinkage
    mentorpro_backup_ops.py prune [--dry-run]
    mentorpro_backup_ops.py check-config
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

try:
    import grp
except ImportError:  # Windows (local tests)
    grp = None

PROGRESS_TABLES: tuple[str, ...] = (
    "practice.session",
    "practice.item",
    "practice.answer",
    "writing.submission",
    "writing.student_attempt",
)
BANK_TABLES: tuple[str, ...] = (
    "generation.question_attempt",
    "generation.bank_batch_item",
    "generation.bank_item_review",
    "generation.question_report",
    "writing.exercise",
)
CURRICULUM_TABLES: tuple[str, ...] = (
    "curriculum.assertion",
    "curriculum.evidence",
)
PROTECTED_TABLES: tuple[str, ...] = PROGRESS_TABLES + BANK_TABLES + CURRICULUM_TABLES

DEFAULT_DAILY_KEEP = 30
DEFAULT_MONTHLY_KEEP = 12
DEFAULT_MIN_VERIFIED_FLOOR = 7
DEFAULT_MIN_FREE_BYTES = 5 * 1024 * 1024 * 1024  # 5 GiB
DEFAULT_MIN_FREE_PCT = 15.0
DEFAULT_RETRY_COUNT = 2
DEFAULT_RETRY_DELAY_S = 60
CONCURRENT_WRITE_MARKER = "the data changed during the dump"

BACKUP_OK_RE = re.compile(r"^BACKUP OK\s+(\S+)\s+sha256:([0-9a-f]{64})\s*$", re.MULTILINE)
GPG_RECIPIENT_RE = re.compile(r"^[A-Za-z0-9_.@+-]{4,128}$")
DUMP_STAMP_RE = re.compile(r"mentor_pro_(\d{4}-\d{2}-\d{2})_(\d{6})\.dump$")
REF_RE = re.compile(r"^[\w.:/#@+-]{1,120}$")


class BackupOpsError(Exception):
    """Operational failure in backup orchestration; details are safe to log."""


@dataclasses.dataclass(frozen=True)
class BackupConfig:
    mentorpro_bin: Path
    backup_dir: Path
    encrypted_dir: Path
    releases_file: Path
    pinned_file: Path
    log_file: Path
    gpg_bin: str
    gpg_recipient: str
    rclone_bin: str
    rclone_config: Path
    rclone_remote: str
    kuma_push_url: str
    daily_keep: int = DEFAULT_DAILY_KEEP
    monthly_keep: int = DEFAULT_MONTHLY_KEEP
    min_verified_floor: int = DEFAULT_MIN_VERIFIED_FLOOR
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES
    min_free_pct: float = DEFAULT_MIN_FREE_PCT
    retry_count: int = DEFAULT_RETRY_COUNT
    retry_delay_s: int = DEFAULT_RETRY_DELAY_S
    encrypted_group: str = "jonnabio"


@dataclasses.dataclass(frozen=True)
class BackupRecord:
    dump_path: Path
    verify_path: Path
    created_at: datetime | None
    sha256: str
    result: str
    is_ok: bool
    tables: dict[str, int]

    @property
    def name(self) -> str:
        return self.dump_path.name


@dataclasses.dataclass(frozen=True)
class ShrinkageFinding:
    table: str
    previous_count: int
    current_count: int


@dataclasses.dataclass(frozen=True)
class RetentionPlan:
    keep: tuple[BackupRecord, ...]
    prune: tuple[BackupRecord, ...]
    reasons: dict[str, str]
    blocked_reason: str = ""


@dataclasses.dataclass(frozen=True)
class EncryptedArtifacts:
    gpg_path: Path
    sha256_path: Path
    verify_path: Path
    gpg_sha256: str


@dataclasses.dataclass(frozen=True)
class DiskStatus:
    free_bytes: int
    total_bytes: int
    free_pct: float
    ok: bool


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def load_config() -> BackupConfig:
    return BackupConfig(
        mentorpro_bin=Path(_env("MENTORPRO_BIN", "/usr/local/lib/mentor-pro/mentorpro")),
        backup_dir=Path(_env("MENTORPRO_BACKUPS", "/var/backups/mentor-pro")),
        encrypted_dir=Path(_env("MENTORPRO_ENCRYPTED_BACKUPS", "/var/backups/mentor-pro-encrypted")),
        releases_file=Path(_env("MENTORPRO_RELEASES", "/opt/mentor-pro/RELEASES")),
        pinned_file=Path(_env("MENTORPRO_PINNED_BACKUPS", "/etc/mentor-pro/pinned-backups.txt")),
        log_file=Path(_env("MENTORPRO_BACKUP_LOG", "/var/log/mentor-pro/backup-ops.log")),
        gpg_bin=_env("MENTORPRO_GPG", "gpg"),
        gpg_recipient=_env("MENTORPRO_BACKUP_GPG_RECIPIENT", ""),
        rclone_bin=_env("MENTORPRO_RCLONE", "rclone"),
        rclone_config=Path(_env("MENTORPRO_RCLONE_CONFIG", "/etc/mentor-pro/rclone.conf")),
        rclone_remote=_env("MENTORPRO_BACKUP_RCLONE_REMOTE", ""),
        kuma_push_url=_env("MENTORPRO_BACKUP_KUMA_PUSH_URL", ""),
        daily_keep=int(_env("MENTORPRO_BACKUP_DAILY_KEEP", str(DEFAULT_DAILY_KEEP))),
        monthly_keep=int(_env("MENTORPRO_BACKUP_MONTHLY_KEEP", str(DEFAULT_MONTHLY_KEEP))),
        min_verified_floor=int(_env("MENTORPRO_BACKUP_MIN_FLOOR", str(DEFAULT_MIN_VERIFIED_FLOOR))),
        min_free_bytes=int(_env("MENTORPRO_BACKUP_MIN_FREE_BYTES", str(DEFAULT_MIN_FREE_BYTES))),
        min_free_pct=float(_env("MENTORPRO_BACKUP_MIN_FREE_PCT", str(DEFAULT_MIN_FREE_PCT))),
        retry_count=int(_env("MENTORPRO_BACKUP_RETRIES", str(DEFAULT_RETRY_COUNT))),
        retry_delay_s=int(_env("MENTORPRO_BACKUP_RETRY_DELAY_S", str(DEFAULT_RETRY_DELAY_S))),
        encrypted_group=_env("MENTORPRO_BACKUP_ENCRYPTED_GROUP", "jonnabio"),
    )


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact(text: str) -> str:
    """Remove tokens, credentials, URL passwords, and Uptime Kuma push secrets."""
    cleaned = re.sub(r"(/api/push/)[^\s?&\"']+", r"\1[REDACTED]", text)
    cleaned = re.sub(r"(Bearer|Token)\s+[A-Za-z0-9._~+/=-]+", r"\1 [REDACTED]", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(://[^:/@\s]+):[^@\s]+@", r"\1:[REDACTED]@", cleaned)
    cleaned = re.sub(
        r"([A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|AUTH)[A-Za-z0-9_]*)"
        r"(\s*[:=]\s*)[^\s\"',}]+",
        r"\1\2[REDACTED]",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "[REDACTED]", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def append_log(log_file: Path, message: str) -> None:
    """Append one UTC-timestamped, redacted line to the backup log."""
    line = f"{utc_now_iso()} {redact(message)}\n"
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(line)
        if os.name == "posix":
            os.chmod(log_file, 0o600)
    except OSError:
        pass
    print(line, end="")


def _parse_iso_utc(value: str) -> datetime | None:
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _stamp_from_filename(name: str) -> datetime | None:
    match = DUMP_STAMP_RE.search(name)
    if not match:
        return None
    try:
        return datetime.strptime(f"{match.group(1)}T{match.group(2)}", "%Y-%m-%dT%H%M%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def parse_verify_record(dump_path: Path) -> BackupRecord:
    """Parse `<dump>.verify` written by `deploy/mentorpro backup`."""
    verify_path = Path(f"{dump_path}.verify")
    created_at = _stamp_from_filename(dump_path.name)
    sha256 = ""
    result = "MISSING"
    tables: dict[str, int] = {}
    reverify_failed = False

    if verify_path.is_file():
        result = "INCOMPLETE"
        try:
            lines = verify_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for raw in lines:
            key, _, rest = raw.partition(" ")
            if key == "created":
                parsed = _parse_iso_utc(rest)
                if parsed is not None:
                    created_at = parsed
            elif key == "sha256":
                sha256 = rest.strip()
            elif key == "result":
                result = rest.strip()
            elif key == "reverified":
                if "FAILED" in rest:
                    reverify_failed = True
            elif key == "table":
                parts = rest.split()
                if len(parts) == 2 and parts[1].isdigit():
                    tables[parts[0]] = int(parts[1])

    is_ok = result == "BACKUP OK" and bool(sha256) and not reverify_failed
    return BackupRecord(
        dump_path=dump_path,
        verify_path=verify_path,
        created_at=created_at,
        sha256=sha256,
        result=result,
        is_ok=is_ok,
        tables=tables,
    )


def list_backup_records(backup_dir: Path) -> list[BackupRecord]:
    """Return all `.dump` files in `backup_dir`, ordered newest first."""
    if not backup_dir.is_dir():
        return []
    records = [parse_verify_record(p) for p in backup_dir.glob("*.dump") if p.is_file()]
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    records.sort(key=lambda r: (r.created_at or epoch, r.name), reverse=True)
    return records


def detect_shrinkage(
    current: BackupRecord,
    previous: BackupRecord | None,
    protected_tables: Iterable[str] = PROTECTED_TABLES,
) -> list[ShrinkageFinding]:
    """Detect any row-count decrease across protected progress, bank, and curriculum tables."""
    if previous is None:
        return []
    findings: list[ShrinkageFinding] = []
    for table in protected_tables:
        prev_count = previous.tables.get(table)
        if prev_count is None or prev_count == 0:
            continue
        curr_count = current.tables.get(table, 0)
        if curr_count < prev_count:
            findings.append(ShrinkageFinding(table=table, previous_count=prev_count, current_count=curr_count))
    return findings


def format_priority_summary(record: BackupRecord) -> str:
    """Format count-only telemetry for progress per objective and question bank tables."""
    t = record.tables
    return (
        f"progress_sessions={t.get('practice.session', 0)} "
        f"progress_items={t.get('practice.item', 0)} "
        f"progress_answers={t.get('practice.answer', 0)} "
        f"writing_subs={t.get('writing.submission', 0)} "
        f"bank_attempts={t.get('generation.question_attempt', 0)} "
        f"bank_items={t.get('generation.bank_batch_item', 0)} "
        f"bank_reviews={t.get('generation.bank_item_review', 0)} "
        f"bank_reports={t.get('generation.question_report', 0)} "
        f"writing_exercises={t.get('writing.exercise', 0)}"
    )


def load_pinned_identifiers(releases_file: Path, pinned_file: Path) -> tuple[set[str], set[str]]:
    """Collect backup SHA-256s referenced in RELEASES and explicit filenames from pinned-backups.txt."""
    pinned_shas: set[str] = set()
    pinned_names: set[str] = set()

    if releases_file.is_file():
        try:
            for line in releases_file.read_text(encoding="utf-8").splitlines():
                for field in line.split("\t"):
                    if field.startswith("backup_sha256="):
                        sha = field.split("=", 1)[1].strip()
                        if re.fullmatch(r"[0-9a-f]{64}", sha):
                            pinned_shas.add(sha)
        except OSError:
            pass

    if pinned_file.is_file():
        try:
            for raw in pinned_file.read_text(encoding="utf-8").splitlines():
                entry = raw.split("#", 1)[0].strip()
                if entry:
                    pinned_names.add(Path(entry).name)
        except OSError:
            pass

    return pinned_shas, pinned_names


def plan_retention(
    records: list[BackupRecord],
    pinned_shas: set[str],
    pinned_names: set[str],
    daily_keep: int = DEFAULT_DAILY_KEEP,
    monthly_keep: int = DEFAULT_MONTHLY_KEEP,
    min_floor: int = DEFAULT_MIN_VERIFIED_FLOOR,
) -> RetentionPlan:
    """Compute which backups to keep and which routine backups can be pruned.

    Preserves all pinned dumps (RELEASES pre-deploy/pre-migration hashes,
    pinned-backups.txt entries, and `.keep` sidecar markers), the newest
    verified dump, the newest verified dump per day for the last `daily_keep`
    distinct UTC days, and per month for the last `monthly_keep` distinct UTC
    months. Refuses to prune if total verified dumps are at or below `min_floor`.
    """
    ok_records = [r for r in records if r.is_ok]
    if len(ok_records) <= min_floor:
        reasons = {r.name: "floor_protected" for r in records}
        return RetentionPlan(
            keep=tuple(records),
            prune=(),
            reasons=reasons,
            blocked_reason=f"only {len(ok_records)} verified dump(s) present (floor {min_floor})",
        )

    reasons: dict[str, str] = {}
    seen_days: set[str] = set()
    seen_months: set[str] = set()

    for idx, rec in enumerate(ok_records):
        tags: list[str] = []
        if idx == 0:
            tags.append("newest")
        if rec.sha256 in pinned_shas:
            tags.append("pinned_release")
        if rec.name in pinned_names or Path(f"{rec.dump_path}.keep").exists():
            tags.append("pinned_manual")

        if rec.created_at is not None:
            day_key = rec.created_at.strftime("%Y-%m-%d")
            month_key = rec.created_at.strftime("%Y-%m")
            if day_key not in seen_days and len(seen_days) < daily_keep:
                seen_days.add(day_key)
                tags.append(f"daily:{day_key}")
            if month_key not in seen_months and len(seen_months) < monthly_keep:
                seen_months.add(month_key)
                tags.append(f"monthly:{month_key}")
        else:
            tags.append("unparsed_timestamp")

        if tags:
            reasons[rec.name] = ",".join(tags)

    # Guarantee safety floor of verified dumps even if daily_keep/monthly_keep are configured low.
    kept_ok = [r for r in ok_records if r.name in reasons]
    if len(kept_ok) < min_floor:
        for rec in ok_records:
            if rec.name not in reasons:
                reasons[rec.name] = "floor_guard"
                kept_ok.append(rec)
                if len(kept_ok) >= min_floor:
                    break

    # Failed dumps are never deleted automatically unless they are older than the newest OK dump
    # and not manually pinned; keep failed dumps from the last 7 days as diagnostics.
    keep_list: list[BackupRecord] = []
    prune_list: list[BackupRecord] = []
    for rec in records:
        if rec.is_ok:
            if rec.name in reasons:
                keep_list.append(rec)
            else:
                prune_list.append(rec)
        else:
            if rec.name in pinned_names or Path(f"{rec.dump_path}.keep").exists():
                reasons[rec.name] = "pinned_manual"
                keep_list.append(rec)
            else:
                reasons[rec.name] = "failed_retained_for_inspection"
                keep_list.append(rec)

    return RetentionPlan(keep=tuple(keep_list), prune=tuple(prune_list), reasons=reasons)


def _safe_unlink(path: Path, expected_parent: Path) -> bool:
    resolved_parent = expected_parent.resolve()
    if not path.exists():
        return False
    if path.resolve().parent != resolved_parent:
        raise BackupOpsError(f"refused to delete path outside {expected_parent}: {path.name}")
    path.unlink()
    return True


def execute_prune(plan: RetentionPlan, backup_dir: Path, encrypted_dir: Path, dry_run: bool = False) -> int:
    """Delete pruned raw dumps, their `.verify` records, and matching encrypted staging files."""
    if plan.blocked_reason:
        return 0
    removed = 0
    for rec in plan.prune:
        if dry_run:
            removed += 1
            continue
        if _safe_unlink(rec.dump_path, backup_dir):
            removed += 1
        _safe_unlink(rec.verify_path, backup_dir)
        if encrypted_dir.is_dir():
            for suffix in (".gpg", ".gpg.sha256", ".verify"):
                _safe_unlink(encrypted_dir / f"{rec.name}{suffix}", encrypted_dir)
    return removed


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _set_staging_permissions(path: Path, group_name: str, is_dir: bool = False) -> None:
    if os.name != "posix":
        return
    os.chmod(path, 0o750 if is_dir else 0o640)
    if group_name and grp is not None:
        try:
            gid = grp.getgrnam(group_name).gr_gid
            os.chown(path, -1, gid)
        except (KeyError, PermissionError, OSError):
            pass


def encrypt_backup(dump_path: Path, verify_path: Path, cfg: BackupConfig) -> EncryptedArtifacts:
    """Encrypt a verified dump with the public GPG key into `cfg.encrypted_dir`."""
    if not cfg.gpg_recipient or not GPG_RECIPIENT_RE.fullmatch(cfg.gpg_recipient):
        raise BackupOpsError("MENTORPRO_BACKUP_GPG_RECIPIENT is missing or invalid")
    if not dump_path.is_file() or not verify_path.is_file():
        raise BackupOpsError(f"missing dump or verify file for encryption: {dump_path.name}")

    cfg.encrypted_dir.mkdir(parents=True, exist_ok=True)
    _set_staging_permissions(cfg.encrypted_dir, cfg.encrypted_group, is_dir=True)

    gpg_target = cfg.encrypted_dir / f"{dump_path.name}.gpg"
    gpg_tmp = cfg.encrypted_dir / f".{dump_path.name}.gpg.tmp"
    sha_target = cfg.encrypted_dir / f"{dump_path.name}.gpg.sha256"
    verify_target = cfg.encrypted_dir / verify_path.name

    cmd = [
        cfg.gpg_bin,
        "--batch",
        "--yes",
        "--trust-model",
        "always",
        "--no-symkey-cache",
        "--encrypt",
        "--recipient",
        cfg.gpg_recipient,
        "--output",
        str(gpg_tmp),
        str(dump_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackupOpsError(f"gpg failed to start: {redact(str(exc))}") from None
    if proc.returncode != 0 or not gpg_tmp.is_file() or gpg_tmp.stat().st_size == 0:
        if gpg_tmp.exists():
            gpg_tmp.unlink(missing_ok=True)
        detail = redact(proc.stderr or proc.stdout or f"exit {proc.returncode}")[:200]
        raise BackupOpsError(f"gpg encryption failed: {detail}")

    os.replace(gpg_tmp, gpg_target)
    gpg_sha = _sha256_file(gpg_target)
    sha_target.write_text(f"{gpg_sha}  {gpg_target.name}\n", encoding="utf-8")
    shutil.copy2(verify_path, verify_target)

    for artifact in (gpg_target, sha_target, verify_target):
        _set_staging_permissions(artifact, cfg.encrypted_group, is_dir=False)

    return EncryptedArtifacts(
        gpg_path=gpg_target,
        sha256_path=sha_target,
        verify_path=verify_target,
        gpg_sha256=gpg_sha,
    )


def upload_encrypted(artifacts: EncryptedArtifacts, cfg: BackupConfig) -> None:
    """Push encrypted dump, ciphertext checksum, and `.verify` metadata via `rclone copy`."""
    if not cfg.rclone_remote:
        raise BackupOpsError("MENTORPRO_BACKUP_RCLONE_REMOTE is not configured")
    if not cfg.rclone_config.is_file():
        raise BackupOpsError(f"rclone config not found: {cfg.rclone_config}")

    for item in (artifacts.gpg_path, artifacts.sha256_path, artifacts.verify_path):
        cmd = [
            cfg.rclone_bin,
            "copy",
            "--config",
            str(cfg.rclone_config),
            "--checksum",
            str(item),
            cfg.rclone_remote,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackupOpsError(f"rclone failed to start: {redact(str(exc))}") from None
        if proc.returncode != 0:
            detail = redact(proc.stderr or proc.stdout or f"exit {proc.returncode}")[:200]
            raise BackupOpsError(f"rclone copy failed for {item.name}: {detail}")


def check_disk_space(path: Path, min_free_bytes: int, min_free_pct: float) -> DiskStatus:
    """Check free space on the backup filesystem against byte and percentage floors."""
    target = path if path.exists() else path.parent
    usage = shutil.disk_usage(target)
    free_pct = (usage.free / usage.total * 100.0) if usage.total > 0 else 0.0
    ok = usage.free >= min_free_bytes and free_pct >= min_free_pct
    return DiskStatus(free_bytes=usage.free, total_bytes=usage.total, free_pct=round(free_pct, 1), ok=ok)


def notify_kuma(
    push_url: str,
    status: str,
    msg: str,
    ping_ms: int | None = None,
    opener: Callable[..., object] = urllib.request.urlopen,
) -> tuple[bool, str]:
    """Send a heartbeat to Uptime Kuma Push Monitor; never exposes the push token."""
    if not push_url:
        return True, "disabled"
    parsed = urllib.parse.urlsplit(push_url)
    query = dict(urllib.parse.parse_qsl(parsed.query))
    query["status"] = status
    query["msg"] = redact(msg)[:220]
    if ping_ms is not None:
        query["ping"] = str(max(0, int(ping_ms)))
    full_url = urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query), "")
    )
    try:
        req = urllib.request.Request(full_url, method="GET")
        with opener(req, timeout=15) as resp:
            code = getattr(resp, "status", 200)
            return (200 <= code < 300), f"http_{code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"push_error:{redact(str(exc))[:120]}"


def run_mentorpro_backup(
    cfg: BackupConfig,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[Path, Path, int]:
    """Invoke `mentorpro backup`, retrying only on transient concurrent live writes."""
    attempts = 0
    max_attempts = 1 + max(0, cfg.retry_count)
    last_detail = ""
    while attempts < max_attempts:
        attempts += 1
        try:
            proc = subprocess.run(
                [str(cfg.mentorpro_bin), "backup"],
                capture_output=True,
                text=True,
                timeout=900,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackupOpsError(f"mentorpro backup failed to run: {redact(str(exc))}") from None

        combined = f"{proc.stdout}\n{proc.stderr}"
        match = BACKUP_OK_RE.search(proc.stdout)
        if proc.returncode == 0 and match:
            dump_path = Path(match.group(1))
            return dump_path, Path(f"{dump_path}.verify"), attempts

        last_detail = redact(combined)[:240]
        if CONCURRENT_WRITE_MARKER in combined and attempts < max_attempts:
            sleep_fn(cfg.retry_delay_s)
            continue
        break

    raise BackupOpsError(f"mentorpro backup failed after {attempts} attempt(s): {last_detail}")


def _find_previous_ok(records: list[BackupRecord], current_name: str) -> BackupRecord | None:
    for rec in records:
        if rec.is_ok and rec.name != current_name:
            return rec
    return None


def cmd_run(args: argparse.Namespace, cfg: BackupConfig) -> int:
    started = time.monotonic()
    if args.ack_shrinkage and not REF_RE.fullmatch(args.ack_shrinkage):
        append_log(cfg.log_file, "RESULT=CONFIG_ERROR invalid --ack-shrinkage reference")
        return 2

    issues: list[str] = []
    shrinkage_active = False

    try:
        dump_path, verify_path, attempts = run_mentorpro_backup(cfg)
    except BackupOpsError as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        msg = f"RESULT=BACKUP_FAILED {exc}"
        append_log(cfg.log_file, msg)
        notify_kuma(cfg.kuma_push_url, "down", msg, elapsed_ms)
        return 1

    current = parse_verify_record(dump_path)
    records = list_backup_records(cfg.backup_dir)
    previous = _find_previous_ok(records, current.name)
    findings = detect_shrinkage(current, previous)
    summary = format_priority_summary(current)

    if findings:
        detail = ",".join(f"{f.table}:{f.previous_count}->{f.current_count}" for f in findings)
        if args.ack_shrinkage:
            append_log(
                cfg.log_file,
                f"SHRINKAGE_ACKNOWLEDGED ref={args.ack_shrinkage} dump={current.name} changes={detail}",
            )
        else:
            shrinkage_active = True
            issues.append(f"SHRINKAGE_ALERT({detail})")
            append_log(cfg.log_file, f"SHRINKAGE_ALERT dump={current.name} changes={detail}")

    encrypted: EncryptedArtifacts | None = None
    if not args.skip_encrypt:
        try:
            encrypted = encrypt_backup(dump_path, verify_path, cfg)
        except BackupOpsError as exc:
            issues.append(f"ENCRYPT_FAILED({exc})")

    if not args.skip_upload and not args.skip_encrypt and encrypted is not None:
        if cfg.rclone_remote:
            try:
                upload_encrypted(encrypted, cfg)
            except BackupOpsError as exc:
                issues.append(f"UPLOAD_FAILED({exc})")

    pruned_count = 0
    if not args.skip_prune and not shrinkage_active and not issues:
        pinned_shas, pinned_names = load_pinned_identifiers(cfg.releases_file, cfg.pinned_file)
        plan = plan_retention(
            records,
            pinned_shas=pinned_shas,
            pinned_names=pinned_names,
            daily_keep=cfg.daily_keep,
            monthly_keep=cfg.monthly_keep,
            min_floor=cfg.min_verified_floor,
        )
        pruned_count = execute_prune(plan, cfg.backup_dir, cfg.encrypted_dir, dry_run=False)

    disk = check_disk_space(cfg.backup_dir, cfg.min_free_bytes, cfg.min_free_pct)
    if not disk.ok:
        free_gb = disk.free_bytes / (1024**3)
        issues.append(f"DISK_LOW(free={free_gb:.1f}GiB,{disk.free_pct}%)")

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if issues:
        reason = "; ".join(issues)
        msg = f"RESULT=ALERT dump={current.name} attempts={attempts} issues={reason} {summary}"
        append_log(cfg.log_file, msg)
        notify_kuma(cfg.kuma_push_url, "down", msg, elapsed_ms)
        return 1

    cloud_state = "uploaded" if (encrypted and cfg.rclone_remote and not args.skip_upload) else "skipped"
    msg = (
        f"RESULT=OK dump={current.name} attempts={attempts} cloud={cloud_state} "
        f"pruned={pruned_count} free_pct={disk.free_pct} {summary}"
    )
    append_log(cfg.log_file, msg)
    ok, kuma_note = notify_kuma(cfg.kuma_push_url, "up", msg, elapsed_ms)
    if not ok:
        append_log(cfg.log_file, f"KUMA_WARN {kuma_note}")
    return 0


def cmd_check_shrinkage(cfg: BackupConfig) -> int:
    records = [r for r in list_backup_records(cfg.backup_dir) if r.is_ok]
    if not records:
        print("NO_VERIFIED_BACKUPS")
        return 1
    current = records[0]
    previous = records[1] if len(records) > 1 else None
    findings = detect_shrinkage(current, previous)
    print(f"latest={current.name} previous={previous.name if previous else 'none'} {format_priority_summary(current)}")
    if findings:
        for f in findings:
            print(f"SHRINKAGE {f.table} {f.previous_count} -> {f.current_count}")
        return 1
    print("SHRINKAGE_CHECK OK")
    return 0


def cmd_prune(args: argparse.Namespace, cfg: BackupConfig) -> int:
    records = list_backup_records(cfg.backup_dir)
    pinned_shas, pinned_names = load_pinned_identifiers(cfg.releases_file, cfg.pinned_file)
    plan = plan_retention(
        records,
        pinned_shas=pinned_shas,
        pinned_names=pinned_names,
        daily_keep=cfg.daily_keep,
        monthly_keep=cfg.monthly_keep,
        min_floor=cfg.min_verified_floor,
    )
    if plan.blocked_reason:
        print(f"PRUNE BLOCKED: {plan.blocked_reason}")
        return 0
    for rec in plan.keep:
        print(f"KEEP  {rec.name} ({plan.reasons.get(rec.name, 'kept')})")
    for rec in plan.prune:
        tag = "WOULD_PRUNE" if args.dry_run else "PRUNE"
        print(f"{tag} {rec.name}")
    removed = execute_prune(plan, cfg.backup_dir, cfg.encrypted_dir, dry_run=args.dry_run)
    verb = "would_prune" if args.dry_run else "pruned"
    print(f"PRUNE OK keep={len(plan.keep)} {verb}={removed}")
    return 0


def cmd_check_config(cfg: BackupConfig) -> int:
    problems: list[str] = []
    if not cfg.mentorpro_bin.is_file():
        problems.append(f"mentorpro not found: {cfg.mentorpro_bin}")
    if not shutil.which(cfg.gpg_bin):
        problems.append(f"gpg binary not found: {cfg.gpg_bin}")
    if not cfg.gpg_recipient:
        problems.append("MENTORPRO_BACKUP_GPG_RECIPIENT not set")
    elif shutil.which(cfg.gpg_bin):
        probe = subprocess.run([cfg.gpg_bin, "--list-keys", cfg.gpg_recipient], capture_output=True, text=True)
        if probe.returncode != 0:
            problems.append("GPG public key not found in keyring for configured recipient")
    if cfg.rclone_remote:
        if not shutil.which(cfg.rclone_bin):
            problems.append(f"rclone binary not found: {cfg.rclone_bin}")
        if not cfg.rclone_config.is_file():
            problems.append(f"rclone config missing: {cfg.rclone_config}")
    disk = check_disk_space(cfg.backup_dir, cfg.min_free_bytes, cfg.min_free_pct)
    if not disk.ok:
        problems.append(f"disk free below threshold ({disk.free_pct}%)")

    kuma_set = "set" if cfg.kuma_push_url else "unset"
    remote_set = cfg.rclone_remote or "unset"
    print(
        f"config backup_dir={cfg.backup_dir} encrypted_dir={cfg.encrypted_dir} "
        f"rclone_remote={remote_set} kuma={kuma_set} free_pct={disk.free_pct}"
    )
    if problems:
        for problem in problems:
            print(f"PROBLEM {problem}")
        return 1
    print("CHECK_CONFIG OK")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mentor-Pro automated backup operations (ADR-044).")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Take verified backup, check shrinkage, encrypt, upload, prune, notify.")
    run_p.add_argument("--skip-encrypt", action="store_true", help="Skip GPG encryption (and cloud upload).")
    run_p.add_argument("--skip-upload", action="store_true", help="Skip rclone cloud upload.")
    run_p.add_argument("--skip-prune", action="store_true", help="Skip retention pruning.")
    run_p.add_argument("--ack-shrinkage", default="", help="PO authorization ref for a deliberate row decrease.")

    sub.add_parser("check-shrinkage", help="Compare the two latest verified backups for protected table drops.")

    prune_p = sub.add_parser("prune", help="Apply 30d/12m/pinned retention policy.")
    prune_p.add_argument("--dry-run", action="store_true", help="Report what would be kept or pruned without deleting.")

    sub.add_parser("check-config", help="Validate backup tools, GPG public key, rclone config, and disk space.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config()
    if args.command == "run":
        return cmd_run(args, cfg)
    if args.command == "check-shrinkage":
        return cmd_check_shrinkage(cfg)
    if args.command == "prune":
        return cmd_prune(args, cfg)
    if args.command == "check-config":
        return cmd_check_config(cfg)
    return 2


if __name__ == "__main__":
    sys.exit(main())
