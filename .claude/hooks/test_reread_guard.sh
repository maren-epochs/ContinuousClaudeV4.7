#!/usr/bin/env bash
# Tests for .claude/hooks/reread-guard.mjs: deny once on an identical repeat Read of an
# unchanged file, allow the next, allow after a change or with another range.
set -u
TEST_TMP="$(mktemp -d)"
TEST_TMP_NATIVE="$(cd "$TEST_TMP" && { pwd -W 2>/dev/null || pwd; })"
export TMPDIR="$TEST_TMP_NATIVE" TEMP="$TEST_TMP_NATIVE" TMP="$TEST_TMP_NATIVE"
trap 'rm -rf "$TEST_TMP"' EXIT
HOOK="$(cd "$(dirname "$0")" && pwd)/reread-guard.mjs"
F="$TEST_TMP_NATIVE/a.txt"; printf 'one\n' > "$TEST_TMP/a.txt"
fails=0; passes=0
run() { printf '{"tool_name":"Read","session_id":"s1","tool_input":{"file_path":"%s"%s}}' "$F" "${1:-}" | node "$HOOK"; }
check() { if printf '%s' "$2" | grep -q "$3"; then echo "PASS $1"; passes=$((passes+1)); else echo "FAIL $1: $2"; fails=$((fails+1)); fi; }
check "first read allowed" "$(run)" '^{}$'
check "repeat denied" "$(run)" '"deny"'
check "next repeat allowed" "$(run)" '^{}$'
check "other range allowed" "$(run ',"offset":5')" '^{}$'
sleep 1; printf 'two\n' >> "$TEST_TMP/a.txt"
check "changed file allowed" "$(run)" '^{}$'
check "disabled by env" "$(REREAD_GUARD=0 run)" '^{}$'
check "bad input fails open" "$(printf 'not json' | node "$HOOK")" '^{}$'
echo "RESULT: $passes passed, $fails failed"
[ "$fails" -eq 0 ]
