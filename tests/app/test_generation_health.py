"""Execute the passive health query against synthetic rows only."""

from pathlib import Path

import psycopg
import pytest

from workbook_fixtures import new_target

SQL = (Path(__file__).resolve().parents[2] / "scripts/dev/generation_health.sql").read_text(encoding="utf-8")


@pytest.mark.parametrize("status,reason,bank,age,health", [
    ("complete", None, 5, 0, "UNKNOWN"),
    ("complete", None, 2, 0, "OK"),
    ("failed", "provider_unavailable", 1, 0, "PROVIDER_FAILURE"),
    ("failed", "llm_unavailable", 3, 0, "PROVIDER_FAILURE"),
    ("failed", "daily_budget", 0, 0, "DEGRADED"),
    ("failed", "provider_auth_error", 1, 2, "UNKNOWN"),
    ("running", None, 0, 0, "UNKNOWN"),
])
def test_health_excludes_bank_only_and_stale_sessions(status, reason, bank, age, health):
    row = """(SELECT %s::text AS status, %s::text AS stop_reason, %s::int AS bank_count,
              5 AS slots_total, now() - %s * interval '1 hour' AS created_at) AS sample"""
    query = SQL[SQL.index("WITH recent"):SQL.index("FROM totals;") + len("FROM totals;")]
    with psycopg.connect(new_target().url) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        result = conn.execute(query.replace("practice.session", row), (status, reason, bank, age))
        assert result.fetchone()[0] == health


def test_attempt_metrics_separate_background_traffic():
    query = SQL[SQL.index("SELECT CASE WHEN practice_set_id"):SQL.index("ROLLBACK;")]
    sample = """(SELECT x AS practice_set_id, 'sample' AS model_requested, 'error' AS status,
                 'http_404' AS error_kind, now() AS started_at, 'generation' AS purpose
                 FROM (VALUES ('seed-a'), ('set-b'), (NULL)) AS cases(x)) AS sample"""
    with psycopg.connect(new_target().url) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(query.replace("llm.usage_record", sample)).fetchall()
        assert {row[0]: row[4] for row in rows} == {"interactive": 1, "background": 1, "unlinked": 1}
