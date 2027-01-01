"""Offline unit tests for automated backup ops, shrinkage guard, encryption,
cloud upload, retention pruning, and Uptime Kuma alerting (T076, ADR-044).
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "deploy"))

import mentorpro_backup_ops as ops  # noqa: E402

BASE_TABLES = {
    "curriculum.assertion": 98,
    "curriculum.evidence": 344,
    "practice.session": 49,
    "practice.item": 134,
    "practice.answer": 76,
    "writing.submission": 4,
    "writing.student_attempt": 4,
    "writing.exercise": 11,
    "generation.question_attempt": 2082,
    "generation.bank_batch_item": 399,
    "generation.bank_item_review": 92,
    "generation.question_report": 3,
}


def make_dump(
    backup_dir: Path,
    when: datetime,
    *,
    tables: dict[str, int] | None = None,
    result: str = "BACKUP OK",
    reverify_line: str = "",
    payload: bytes | None = None,
) -> tuple[Path, Path, str]:
    backup_dir.mkdir(parents=True, exist_ok=True)
    name = f"mentor_pro_{when.strftime('%Y-%m-%d_%H%M%S')}.dump"
    dump = backup_dir / name
    data = payload if payload is not None else f"synthetic-dump-{name}".encode("utf-8")
    dump.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()

    verify = backup_dir / f"{name}.verify"
    lines = [
        f"dump {name}",
        f"created {when.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "operator root",
        "schemas curriculum practice generation llm writing",
        "database mentor_pro",
        "schema_state current 0001",
        f"bytes {len(data)}",
        f"sha256 {sha}",
    ]
    tbls = BASE_TABLES if tables is None else tables
    lines.append(f"tables {len(tbls)}")
    lines.append(f"rows {sum(tbls.values())}")
    lines.append(f"fingerprint {'a' * 64}")
    for k, v in sorted(tbls.items()):
        lines.append(f"table {k} {v}")
    lines.append(f"result {result}")
    if reverify_line:
        lines.append(reverify_line)
    verify.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dump, verify, sha


def make_cfg(tmp_path: Path, **overrides) -> ops.BackupConfig:
    rclone_cfg = tmp_path / "rclone.conf"
    rclone_cfg.write_text("[mentorpro-cloud]\ntype = local\n", encoding="utf-8")
    base = dict(
        mentorpro_bin=tmp_path / "mentorpro",
        backup_dir=tmp_path / "backups",
        encrypted_dir=tmp_path / "encrypted",
        releases_file=tmp_path / "RELEASES",
        pinned_file=tmp_path / "pinned-backups.txt",
        log_file=tmp_path / "logs" / "backup-ops.log",
        gpg_bin="gpg",
        gpg_recipient="DEADBEEF12345678",
        rclone_bin="rclone",
        rclone_config=rclone_cfg,
        rclone_remote="mentorpro-cloud:Mentor-Pro-Backups",
        kuma_push_url="https://kuma.example/api/push/SuperSecretPushToken999",
        daily_keep=30,
        monthly_keep=12,
        min_verified_floor=7,
        min_free_bytes=1,
        min_free_pct=0.0,
        retry_count=2,
        retry_delay_s=0,
        encrypted_group="",
    )
    base.update(overrides)
    return ops.BackupConfig(**base)


def test_parse_verify_record_and_reverify_failure(tmp_path):
    when = datetime(2026, 12, 31, 3, 5, 0, tzinfo=timezone.utc)
    dump, _, sha = make_dump(tmp_path, when)
    rec = ops.parse_verify_record(dump)
    assert rec.is_ok is True
    assert rec.sha256 == sha
    assert rec.tables["practice.answer"] == 76
    assert rec.tables["generation.bank_item_review"] == 92

    bad_dump, _, _ = make_dump(
        tmp_path,
        when + timedelta(seconds=1),
        reverify_line="reverified 2026-12-31T04:00:00Z FAILED checksum",
    )
    bad_rec = ops.parse_verify_record(bad_dump)
    assert bad_rec.is_ok is False


def test_detect_shrinkage_on_progress_and_question_bank(tmp_path):
    t1 = datetime(2026, 12, 30, 3, 5, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 31, 3, 5, 0, tzinfo=timezone.utc)
    d1, _, _ = make_dump(tmp_path, t1, tables=dict(BASE_TABLES))

    grown = dict(BASE_TABLES, **{"practice.answer": 85, "generation.question_attempt": 2100})
    d2, _, _ = make_dump(tmp_path, t2, tables=grown)
    assert ops.detect_shrinkage(ops.parse_verify_record(d2), ops.parse_verify_record(d1)) == []

    shrunk = dict(BASE_TABLES, **{"practice.answer": 70, "generation.bank_item_review": 80})
    d3, _, _ = make_dump(tmp_path, t2 + timedelta(hours=1), tables=shrunk)
    findings = ops.detect_shrinkage(ops.parse_verify_record(d3), ops.parse_verify_record(d1))
    assert [(f.table, f.previous_count, f.current_count) for f in findings] == [
        ("practice.answer", 76, 70),
        ("generation.bank_item_review", 92, 80),
    ]


def test_retention_keeps_30_daily_12_monthly_and_all_pinned(tmp_path):
    backup_dir = tmp_path / "backups"
    enc_dir = tmp_path / "encrypted"
    enc_dir.mkdir()

    # 1) One very old pre-migration dump (pinned via pinned-backups.txt)
    old_premig = datetime(2025, 1, 15, 17, 9, 27, tzinfo=timezone.utc)
    premig_dump, _, _ = make_dump(backup_dir, old_premig)

    # 2) One very old pre-deploy dump (pinned via RELEASES backup_sha256)
    old_deploy = datetime(2025, 2, 10, 10, 0, 0, tzinfo=timezone.utc)
    deploy_dump, _, deploy_sha = make_dump(backup_dir, old_deploy)

    # 3) 14 monthly dumps (one per month, older than 30 days)
    monthly_dumps = []
    for m_offset in range(2, 16):
        year = 2026 - (m_offset // 12)
        month = ((12 - (m_offset % 12) - 1) % 12) + 1
        dt = datetime(year, month, 15, 3, 5, 0, tzinfo=timezone.utc)
        d, _, _ = make_dump(backup_dir, dt)
        monthly_dumps.append(d)

    # 4) Two dumps on the same recent day (only newest should be kept in daily tier)
    same_day_early, _, _ = make_dump(backup_dir, datetime(2026, 12, 30, 1, 0, 0, tzinfo=timezone.utc))
    same_day_late, _, _ = make_dump(backup_dir, datetime(2026, 12, 30, 3, 5, 0, tzinfo=timezone.utc))

    # 5) 30 distinct daily dumps up to 2026-12-31
    for day in range(1, 31):
        dt = datetime(2026, 12, day, 3, 5, 0, tzinfo=timezone.utc)
        if dt.day != 30:
            make_dump(backup_dir, dt)
    newest_dump, _, _ = make_dump(backup_dir, datetime(2026, 12, 31, 3, 5, 0, tzinfo=timezone.utc))

    # Populate encrypted artifacts for the early duplicate to verify cleanup mirrors there too
    for suffix in (".gpg", ".gpg.sha256", ".verify"):
        (enc_dir / f"{same_day_early.name}{suffix}").write_text("enc", encoding="utf-8")

    releases_file = tmp_path / "RELEASES"
    releases_file.write_text(
        f"mentorpro\ttime=2025-02-10T10:05:00Z\tresult=OK\tbackup_sha256={deploy_sha}\n",
        encoding="utf-8",
    )
    pinned_file = tmp_path / "pinned-backups.txt"
    pinned_file.write_text(f"# pre-migration\n{premig_dump.name}\n", encoding="utf-8")

    records = ops.list_backup_records(backup_dir)
    pinned_shas, pinned_names = ops.load_pinned_identifiers(releases_file, pinned_file)
    plan = ops.plan_retention(records, pinned_shas, pinned_names, daily_keep=30, monthly_keep=12, min_floor=7)

    kept_names = {r.name for r in plan.keep}
    pruned_names = {r.name for r in plan.prune}

    assert plan.blocked_reason == ""
    assert newest_dump.name in kept_names
    assert premig_dump.name in kept_names
    assert deploy_dump.name in kept_names
    assert same_day_late.name in kept_names
    assert same_day_early.name in pruned_names
    # Oldest months beyond 12 distinct months are pruned (unless pinned)
    assert len(pruned_names) >= 3

    # Dry-run leaves everything on disk
    dry_count = ops.execute_prune(plan, backup_dir, enc_dir, dry_run=True)
    assert dry_count == len(plan.prune)
    assert same_day_early.exists()
    assert (enc_dir / f"{same_day_early.name}.gpg").exists()

    # Real prune removes raw + encrypted for pruned items only
    real_count = ops.execute_prune(plan, backup_dir, enc_dir, dry_run=False)
    assert real_count == len(plan.prune)
    assert not same_day_early.exists()
    assert not (enc_dir / f"{same_day_early.name}.gpg").exists()
    assert premig_dump.exists()
    assert deploy_dump.exists()
    assert newest_dump.exists()


def test_retention_blocks_below_safety_floor(tmp_path):
    backup_dir = tmp_path / "backups"
    for i in range(5):
        make_dump(backup_dir, datetime(2026, 12, 1 + i, 3, 5, 0, tzinfo=timezone.utc))
    plan = ops.plan_retention(ops.list_backup_records(backup_dir), set(), set(), daily_keep=2, monthly_keep=1, min_floor=7)
    assert plan.blocked_reason
    assert plan.prune == ()


def test_retry_only_on_concurrent_write(tmp_path):
    cfg = make_cfg(tmp_path, retry_count=2, retry_delay_s=5)
    dump, _, sha = make_dump(cfg.backup_dir, datetime(2026, 12, 31, 3, 5, 0, tzinfo=timezone.utc))
    sleeps: list[float] = []

    transient = subprocess.CompletedProcess(
        [str(cfg.mentorpro_bin), "backup"],
        1,
        stdout="BACKUP FAILED: the data changed during the dump; retry, or stop app and tutor first\n",
        stderr="",
    )
    success = subprocess.CompletedProcess(
        [str(cfg.mentorpro_bin), "backup"],
        0,
        stdout=f"BACKUP OK {dump} sha256:{sha}\n",
        stderr="",
    )

    with mock.patch("subprocess.run", side_effect=[transient, success]):
        got_dump, got_verify, attempts = ops.run_mentorpro_backup(cfg, sleep_fn=sleeps.append)
    assert got_dump == dump
    assert got_verify == Path(f"{dump}.verify")
    assert attempts == 2
    assert sleeps == [5]

    fatal = subprocess.CompletedProcess([str(cfg.mentorpro_bin), "backup"], 1, stdout="BACKUP FAILED: pg_dump failed\n", stderr="")
    sleeps.clear()
    with mock.patch("subprocess.run", return_value=fatal) as run_mock:
        with pytest.raises(ops.BackupOpsError, match="after 1 attempt"):
            ops.run_mentorpro_backup(cfg, sleep_fn=sleeps.append)
    assert run_mock.call_count == 1
    assert sleeps == []


def test_encrypt_and_upload_wiring(tmp_path):
    cfg = make_cfg(tmp_path)
    dump, verify, _ = make_dump(cfg.backup_dir, datetime(2026, 12, 31, 3, 5, 0, tzinfo=timezone.utc))

    def fake_gpg(cmd, **kwargs):
        out_idx = cmd.index("--output") + 1
        Path(cmd[out_idx]).write_bytes(b"PGP-CIPHERTEXT-BYTES")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with mock.patch("subprocess.run", side_effect=fake_gpg) as gpg_mock:
        artifacts = ops.encrypt_backup(dump, verify, cfg)

    assert artifacts.gpg_path.is_file()
    assert artifacts.verify_path.is_file()
    assert artifacts.sha256_path.read_text(encoding="utf-8").startswith(artifacts.gpg_sha256 + "  ")
    gpg_cmd = gpg_mock.call_args.args[0]
    assert "--encrypt" in gpg_cmd and "--recipient" in gpg_cmd and cfg.gpg_recipient in gpg_cmd

    rclone_calls: list[list[str]] = []

    def fake_rclone(cmd, **kwargs):
        rclone_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with mock.patch("subprocess.run", side_effect=fake_rclone):
        ops.upload_encrypted(artifacts, cfg)

    assert len(rclone_calls) == 3
    for call in rclone_calls:
        assert call[0] == "rclone" and call[1] == "copy"
        assert "--delete" not in call
        assert call[-1] == cfg.rclone_remote


def test_redact_and_kuma_push_never_leak_secrets():
    secret_url = "https://kuma.example/api/push/TopSecretToken12345"
    leaked = f"error calling {secret_url}?status=down Bearer AbCdEf12345 API_KEY=xyz999 postgresql://u:pw123@db/m"
    cleaned = ops.redact(leaked)
    assert "TopSecretToken12345" not in cleaned
    assert "AbCdEf12345" not in cleaned
    assert "xyz999" not in cleaned
    assert "pw123" not in cleaned
    assert "/api/push/[REDACTED]" in cleaned

    captured: list[str] = []

    class FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(req, timeout=15):
        captured.append(req.full_url)
        return FakeResp()

    ok, note = ops.notify_kuma(secret_url, "up", "RESULT=OK progress_answers=76", ping_ms=420, opener=fake_open)
    assert ok is True
    assert note == "http_200"
    parsed = urllib.parse.urlsplit(captured[0])
    params = dict(urllib.parse.parse_qsl(parsed.query))
    assert params["status"] == "up"
    assert params["ping"] == "420"
    assert "progress_answers=76" in params["msg"]


def test_cmd_run_blocks_prune_and_alerts_kuma_on_shrinkage(tmp_path):
    cfg = make_cfg(tmp_path, daily_keep=1, monthly_keep=1, min_verified_floor=1)
    # Seed 3 older healthy backups so pruning WOULD delete older ones if unblocked
    for day in (28, 29, 30):
        make_dump(cfg.backup_dir, datetime(2026, 12, day, 3, 5, 0, tzinfo=timezone.utc))

    shrunk = dict(BASE_TABLES, **{"practice.answer": 50})
    new_dump, new_verify, _ = make_dump(
        cfg.backup_dir,
        datetime(2026, 12, 31, 3, 5, 0, tzinfo=timezone.utc),
        tables=shrunk,
    )

    kuma_calls: list[tuple[str, str]] = []

    def fake_kuma(url, status, msg, ping_ms=None):
        kuma_calls.append((status, msg))
        return True, "http_200"

    args = argparse.Namespace(skip_encrypt=True, skip_upload=True, skip_prune=False, ack_shrinkage="")
    with (
        mock.patch.object(ops, "run_mentorpro_backup", return_value=(new_dump, new_verify, 1)),
        mock.patch.object(ops, "notify_kuma", side_effect=fake_kuma),
    ):
        rc = ops.cmd_run(args, cfg)

    assert rc == 1
    assert kuma_calls and kuma_calls[0][0] == "down"
    assert "SHRINKAGE_ALERT" in kuma_calls[0][1]
    assert "practice.answer:76->50" in kuma_calls[0][1]
    # All 4 dumps preserved because pruning is blocked during shrinkage alert
    assert len(list(cfg.backup_dir.glob("*.dump"))) == 4


def test_cmd_run_ack_shrinkage_succeeds_and_notifies_up(tmp_path):
    cfg = make_cfg(tmp_path)
    make_dump(cfg.backup_dir, datetime(2026, 12, 30, 3, 5, 0, tzinfo=timezone.utc))
    shrunk = dict(BASE_TABLES, **{"practice.answer": 50})
    new_dump, new_verify, _ = make_dump(
        cfg.backup_dir,
        datetime(2026, 12, 31, 3, 5, 0, tzinfo=timezone.utc),
        tables=shrunk,
    )

    kuma_calls: list[tuple[str, str]] = []

    def fake_kuma(url, status, msg, ping_ms=None):
        kuma_calls.append((status, msg))
        return True, "http_200"

    args = argparse.Namespace(
        skip_encrypt=True,
        skip_upload=True,
        skip_prune=True,
        ack_shrinkage="PO-CLEANUP-2026-12-31",
    )
    with (
        mock.patch.object(ops, "run_mentorpro_backup", return_value=(new_dump, new_verify, 1)),
        mock.patch.object(ops, "notify_kuma", side_effect=fake_kuma),
    ):
        rc = ops.cmd_run(args, cfg)

    assert rc == 0
    assert kuma_calls and kuma_calls[0][0] == "up"
    log_text = cfg.log_file.read_text(encoding="utf-8")
    assert "SHRINKAGE_ACKNOWLEDGED ref=PO-CLEANUP-2026-12-31" in log_text
    assert "SuperSecretPushToken999" not in log_text


def test_systemd_units_and_windows_pull_script_contract():
    service = (REPO / "deploy" / "mentorpro-backup.service").read_text(encoding="utf-8")
    timer = (REPO / "deploy" / "mentorpro-backup.timer").read_text(encoding="utf-8")
    pull_ps1 = (REPO / "scripts" / "ops" / "pull_backups.ps1").read_text(encoding="utf-8")

    assert "UMask=0077" in service
    assert "EnvironmentFile=-/etc/mentor-pro/backup.env" in service
    assert "mentorpro_backup_ops.py run" in service
    assert "OnCalendar=*-*-* 03:05:00" in timer
    assert "Persistent=true" in timer
    assert "Get-FileHash" in pull_ps1
    assert "SHA256" in pull_ps1
    assert "/var/backups/mentor-pro-encrypted" in pull_ps1
