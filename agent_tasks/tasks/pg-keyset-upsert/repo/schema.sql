DROP TABLE IF EXISTS events;
DROP TABLE IF EXISTS incoming;
CREATE TABLE events (
    tenant_id int NOT NULL,
    id bigint NOT NULL,
    seq int NOT NULL,
    payload text NOT NULL,
    PRIMARY KEY (tenant_id, id)
);
CREATE TABLE incoming (
    tenant_id int NOT NULL,
    id bigint NOT NULL,
    seq int NOT NULL,
    payload text NOT NULL
);
INSERT INTO events VALUES (1, 8, 2, 'early'), (1, 10, 1, 'stale'), (2, 10, 9, 'other');
INSERT INTO incoming VALUES (1, 10, 3, 'new10'), (1, 10, 2, 'older10'),
                            (1, 11, 3, 'eleven'), (1, 12, 4, 'twelve');
