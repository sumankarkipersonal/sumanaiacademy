-- Account erasure: a deleted student's row is kept (anonymised) only because order records
-- must be retained for tax purposes (Privacy Policy: "order records for 6 years").
ALTER TABLE users ADD COLUMN deleted_at TEXT;
