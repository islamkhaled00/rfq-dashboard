-- RC.1 credential generation.
--
-- The clients table gains the jti of the API credential that is currently valid. A rotated
-- credential replaces this value, which is what makes the previous token stop working even
-- though its signature is still valid. Existing rows keep NULL, and NULL can never match a
-- presented jti, so legacy API tokens are rejected until the owner rotates them.
ALTER TABLE clients ADD COLUMN token_jti TEXT;
