bats_require_minimum_version 1.5.0

setup() {
  DIFF="$(mktemp)"
  cat > "$DIFF" <<'EOF'
diff --git a/src/a.js b/src/a.js
index 1111111..2222222 100644
--- a/src/a.js
+++ b/src/a.js
@@ -1,3 +1,4 @@
 context
-old line
+new line
+another line
@@ -10,2 +10,2 @@
-keep
+changed
diff --git a/README.md b/README.md
old mode 100644
new mode 100755
EOF
}
teardown() { rm -f "$DIFF"; }

@test "per-file summary, sorted, mode-only change skipped" {
  run --separate-stderr bash ./review.sh "$DIFF"
  [ "$status" -eq 0 ]
  [ "${#lines[@]}" -eq 1 ]
  [ "${lines[0]}" = $'src/a.js\t3\t2\t3' ]
  [[ "$stderr" == *"skipped 1"* ]]
}
