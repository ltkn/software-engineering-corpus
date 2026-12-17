INSERT INTO events (tenant_id, id, seq, payload)
SELECT DISTINCT ON (tenant_id, id) tenant_id, id, seq, payload
FROM incoming
ORDER BY tenant_id, id, seq DESC
ON CONFLICT (tenant_id, id) DO UPDATE
SET seq = EXCLUDED.seq, payload = EXCLUDED.payload
WHERE EXCLUDED.seq > events.seq;

SELECT id, seq, payload
FROM events
WHERE tenant_id = 1 AND (seq, id) > (3, 10)
ORDER BY seq, id
LIMIT 2;
