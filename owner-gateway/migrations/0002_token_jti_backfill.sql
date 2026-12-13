-- No automatic backfill on purpose.
--
-- Writing a jti into an existing row would silently bless a credential the owner did not
-- reissue. Legacy clients stay unusable for API calls until the owner rotates them from the
-- independent console, which mints and stores a fresh jti in one step.
SELECT 1;
