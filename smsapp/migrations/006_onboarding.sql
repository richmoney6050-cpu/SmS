-- Per-user first-time tour: stored permanently so it is shown once per account and survives every redeploy.
ALTER TABLE users ADD COLUMN onboarding_done_at TEXT;
