-- Passive check. Only completed attempts at generated practices count.
-- No recent activity is unknown, never evidence of provider availability.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';
WITH recent AS (
    SELECT status, stop_reason, created_at
    FROM practice.session
    WHERE created_at >= now() - interval '1 hour'
      AND status IN ('complete', 'failed')
      AND bank_count < slots_total
), totals AS (
    SELECT count(*) AS sessions,
           count(*) FILTER (WHERE status = 'complete') AS completed,
           count(*) FILTER (WHERE stop_reason IN (
               'llm_unavailable', 'provider_unavailable', 'provider_rate_limited',
               'provider_discovery_error', 'provider_auth_error'
           )) AS provider_failures,
           max(created_at) AS latest
    FROM recent
)
SELECT CASE WHEN sessions = 0 THEN 'UNKNOWN'
            WHEN completed = 0 AND provider_failures > 0 THEN 'PROVIDER_FAILURE'
            WHEN completed < sessions THEN 'DEGRADED'
            ELSE 'OK' END AS generation_health, totals.*
FROM totals;

SELECT model_requested, status, error_kind, count(*) AS calls, max(started_at) AS latest
FROM llm.usage_record
WHERE started_at >= now() - interval '1 hour' AND purpose = 'generation'
GROUP BY model_requested, status, error_kind ORDER BY latest DESC;
ROLLBACK;
