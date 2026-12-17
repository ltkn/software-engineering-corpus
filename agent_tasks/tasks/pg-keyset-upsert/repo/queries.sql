INSERT INTO events (tenant_id, id, seq, payload)
SELECT tenant_id, id, seq, payload FROM incoming
ON CONFLICT (tenant_id, id) DO NOTHING;

SELECT id, seq, payload
FROM events
WHERE tenant_id = 1 AND id > 10
ORDER BY seq, id
LIMIT 2;
