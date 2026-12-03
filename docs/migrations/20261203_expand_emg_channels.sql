-- The sensor mapping contains 16 channels. Existing databases initially
-- allowed only 8 in these two metadata tables, rejecting 14-channel CSVs.
BEGIN;
ALTER TABLE session_channel DROP CONSTRAINT IF EXISTS session_channel_channel_no_check;
ALTER TABLE session_channel ADD CONSTRAINT session_channel_channel_no_check
    CHECK (channel_no BETWEEN 0 AND 15);
ALTER TABLE session_baseline DROP CONSTRAINT IF EXISTS session_baseline_channel_no_check;
ALTER TABLE session_baseline ADD CONSTRAINT session_baseline_channel_no_check
    CHECK (channel_no BETWEEN 0 AND 15);
COMMIT;
