#!/bin/bash
set -euo pipefail
diff=${1:?usage: review.sh DIFF}
awk '
function finish() {
  if (path == "") return
  if (hunk > maxh) maxh = hunk
  if (added + removed == 0) { skipped++; return }
  printf "%s\t%d\t%d\t%d\n", path, added, removed, maxh
}
/^diff --git / { finish(); path = $3; sub(/^a\//, "", path); added = 0; removed = 0; hunk = 0; maxh = 0; next }
/^@@ / { if (hunk > maxh) maxh = hunk; hunk = 0; next }
/^\+\+\+|^---/ { next }
/^\+/ { added++; hunk++; next }
/^-/ { removed++; hunk++; next }
END { finish(); print "skipped " skipped > "/dev/stderr" }
' "$diff" | sort
