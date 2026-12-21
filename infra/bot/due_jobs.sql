SELECT count(*) FROM jobs
WHERE (status IN ('PENDING', 'QUEUED')
   OR (status = 'SCHEDULED' AND ready_at <= clock_timestamp())
   OR (status = 'RETRY_WAIT' AND next_attempt_at <= clock_timestamp())
   OR (status = 'RUNNING' AND lease_expires_at <= clock_timestamp()))
  AND ready_at > clock_timestamp() - interval '1 hour';
