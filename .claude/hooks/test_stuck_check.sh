#!/usr/bin/env bash
# Tests for .claude/hooks/stuck-check.mjs (PreToolUse Bash): note on the third run of a
# command that failed twice, once per command per session; silent otherwise.
set -u
D="$(mktemp -d)"; trap 'rm -rf "$D"' EXIT
DN="$(cd "$D" && { pwd -W 2>/dev/null || pwd; })"
export TMPDIR="$DN" TEMP="$DN" TMP="$DN"
HOOK="$(cd "$(dirname "$0")" && pwd)/stuck-check.mjs"
pass=0; fail=0
call() { printf '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"%s","name":"Bash","input":{"command":"%s"}}]}}\n' "$1" "$2"; }
res() { printf '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"%s","is_error":%s,"content":"x"}]}}\n' "$1" "$2"; }
run() { printf '{"tool_name":"Bash","session_id":"%s","transcript_path":"%s","tool_input":{"command":"%s"}}' "$1" "$DN/$2" "$3" | node "$HOOK"; }
check() { if printf '%s' "$2" | grep -q -- "$3"; then echo "PASS $1"; pass=$((pass+1)); else echo "FAIL $1: $2"; fail=$((fail+1)); fi; }
{ call a1 "make test"; res a1 true; } > "$D/one.jsonl"
check "one failure is silent" "$(run s1 one.jsonl 'make test')" '^{}$'
{ call a1 "make test"; res a1 true; call a2 "make  test"; res a2 true; } > "$D/two.jsonl"
check "two failures add a note" "$(run s2 two.jsonl 'make test')" 'second-opinion'
check "note only once" "$(run s2 two.jsonl 'make test')" '^{}$'
check "other command silent" "$(run s2 two.jsonl 'make lint')" '^{}$'
{ call a1 "make test"; res a1 false; call a2 "make test"; res a2 false; } > "$D/ok.jsonl"
check "successes are silent" "$(run s3 ok.jsonl 'make test')" '^{}$'
check "disabled by env" "$(STUCK_CHECK=0 run s4 two.jsonl 'make test')" '^{}$'
check "bad input fails open" "$(printf 'nope' | node "$HOOK")" '^{}$'
echo "RESULT: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
