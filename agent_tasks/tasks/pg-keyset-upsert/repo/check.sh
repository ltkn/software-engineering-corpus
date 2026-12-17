#!/bin/sh
set -eu
pg-up
PSQL="psql -h localhost -U app -d app -v ON_ERROR_STOP=1 -q"
$PSQL -f schema.sql
out="$($PSQL -tA -F '|' -f queries.sql)"
want="11|3|eleven
12|4|twelve"
[ "$out" = "$want" ] || { echo "page: $out"; exit 1; }
rows="$($PSQL -tA -F '|' -c 'SELECT tenant_id, id, seq, payload FROM events ORDER BY tenant_id, id')"
wanted="1|8|2|early
1|10|3|new10
1|11|3|eleven
1|12|4|twelve
2|10|9|other"
[ "$rows" = "$wanted" ] || { echo "rows: $rows"; exit 1; }
echo ok
