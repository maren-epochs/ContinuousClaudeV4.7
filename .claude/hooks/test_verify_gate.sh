#!/usr/bin/env bash
# Tests for .claude/hooks/verify-gate.mjs (Stop): block once when code changed this
# turn with no check after the last edit; pass on check, untested reply, retry, docs-only.
set -u
D="$(mktemp -d)"; trap 'rm -rf "$D"' EXIT
DN="$(cd "$D" && { pwd -W 2>/dev/null || pwd; })"
HOOK="$(cd "$(dirname "$0")" && pwd)/verify-gate.mjs"
pass=0; fail=0
user() { printf '{"type":"user","message":{"content":"%s"}}\n' "$1"; }
edit() { printf '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"e%s","name":"Edit","input":{"file_path":"%s"}}]}}\n' "$RANDOM" "$1"; }
bashc() { printf '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"b%s","name":"Bash","input":{"command":"%s"}}]}}\n' "$RANDOM" "$1"; }
run() { # $1 transcript file, $2 extra json fields
  printf '{"transcript_path":"%s"%s}' "$DN/$1" "${2:-}" | node "$HOOK"; }
check() { if printf '%s' "$2" | grep -q -- "$3"; then echo "PASS $1"; pass=$((pass+1)); else echo "FAIL $1: $2"; fail=$((fail+1)); fi; }
{ user "fix it"; edit "src/a.py"; } > "$D/t1.jsonl"
check "edit without check blocks" "$(run t1.jsonl)" '"block"'
check "retry passes" "$(run t1.jsonl ',"stop_hook_active":true')" '^{}$'
check "untested reply passes" "$(run t1.jsonl ',"last_assistant_message":"Done; not tested because it needs the live gateway."')" '^{}$'
{ user "fix it"; edit "src/a.py"; bashc "py -3.13 -m pytest -q tests"; } > "$D/t2.jsonl"
check "check after edit passes" "$(run t2.jsonl)" '^{}$'
{ user "fix it"; bashc "py -3.13 -m pytest -q"; edit "src/a.py"; } > "$D/t3.jsonl"
check "check before last edit blocks" "$(run t3.jsonl)" '"block"'
{ user "docs"; edit "README.md"; } > "$D/t4.jsonl"
check "docs-only edit passes" "$(run t4.jsonl)" '^{}$'
{ user "old"; edit "src/a.py"; user "now just answer"; } > "$D/t5.jsonl"
check "edit in earlier turn passes" "$(run t5.jsonl)" '^{}$'
{ user "run it"; edit "tools/x.py"; bashc "py -3.13 tools/x.py --dry-run"; } > "$D/t6.jsonl"
check "direct script run counts" "$(run t6.jsonl)" '^{}$'
{ user "fix"; bashc "cat > stats.py <<'EOF'\\ndef f():\\n    return 1\\nEOF"; } > "$D/t7.jsonl"
check "shell write without check blocks" "$(run t7.jsonl)" '"block"'
{ user "fix"; bashc "cat > stats.py <<'EOF'\\ndef f():\\n    return 1\\nEOF\\npython -m unittest -v"; } > "$D/t8.jsonl"
check "shell write then test in same command passes" "$(run t8.jsonl)" '^{}$'
{ user "fix"; bashc "python -m pytest -q && cat > stats.py <<'EOF'\\nx = 1\\nEOF"; } > "$D/t9.jsonl"
check "test before shell write in same command blocks" "$(run t9.jsonl)" '"block'
{ user "look"; bashc "ls src 2>&1 > listing.txt"; } > "$D/t10.jsonl"
check "redirect to non-code file passes" "$(run t10.jsonl)" '^{}$'
# A test file named as a sed target, or a .py extension, is not a check (live miss, 2026-12-14).
{ user "rename"; bashc "sed -i 's/average/mean/g' stats.py report.py test_stats.py && grep -n mean *.py"; } > "$D/t11.jsonl"
check "multi-file sed then grep blocks" "$(run t11.jsonl)" '"block"'
{ user "rename"; bashc "sed -i 's/average/mean/g' stats.py report.py && python -m unittest -v"; } > "$D/t12.jsonl"
check "multi-file sed then tests passes" "$(run t12.jsonl)" '^{}$'
{ user "fix"; edit "src/a.py"; bashc "bash .claude/hooks/test_verify_gate.sh"; } > "$D/t13.jsonl"
check "running a test_ script passes" "$(run t13.jsonl)" '^{}$'
{ user "fix"; edit "src/a.py"; bashc "cat report.py test_stats.py"; } > "$D/t14.jsonl"
check "reading a test file blocks" "$(run t14.jsonl)" '"block"'
# A page test in headless Edge/Chrome is a direct run (live miss, 2026-12-17: scripted UI checks blocked three times).
{ user "fix"; bashc "cat > inj.js <<'EOF'\\nclick();\\nEOF"; bashc "msedge --headless --disable-gpu --virtual-time-budget=3000 --dump-dom file:///t.html"; } > "$D/t15.jsonl"
check "headless browser run after edit passes" "$(run t15.jsonl)" '^{}$'
{ user "fix"; bashc "msedge --headless --screenshot=a.png file:///t.html"; edit "src/app.js"; } > "$D/t16.jsonl"
check "headless run before last edit blocks" "$(run t16.jsonl)" '"block"'
check "disabled by env" "$(VERIFY_GATE=0 run t1.jsonl)" '^{}$'
check "bad input fails open" "$(printf 'nope' | node "$HOOK")" '^{}$'
echo "RESULT: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
