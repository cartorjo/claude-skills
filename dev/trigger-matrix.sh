#!/usr/bin/env bash
# Collision check for YOUR machine. Eval runs load only the skill under test; this runs
# each prompt headless with your normal Claude Code setup (superpowers, ecc,
# mattpocock-skills, ponytail and the bundled skills all load) and records which skill
# Claude starts first. Paid: each run is a real model call, about $0.05-0.15.
#
# Usage: dev/trigger-matrix.sh PROMPTS_FILE [RUNS] [-- extra claude flags]
#   dev/trigger-matrix.sh dev/prompts/mise-en-place.tsv 3
#   Test a working copy: claude plugin disable mise-en-place@craft-skills, then
#   dev/trigger-matrix.sh dev/prompts/mise-en-place.tsv 3 -- --plugin-dir "$PWD/mise-en-place"
# PROMPTS_FILE lines: EXPECTED<TAB>PROMPT. EXPECTED is a skill name, "!name" (anything
# but that skill, including none) or "none". Lines starting with # are skipped.
set -uo pipefail
file=${1:?usage: trigger-matrix.sh PROMPTS_FILE [RUNS] [-- claude flags]}
runs=${2:-1}
case $runs in ""|*[!0-9]*) echo "RUNS must be a number" >&2; exit 2 ;; esac
shift $(( $# < 2 ? $# : 2 ))
[ "${1:-}" = "--" ] && shift
work=$(mktemp -d) && git -C "$work" init -q   # empty repo: nothing real is read or changed
trap 'rm -rf "$work"' EXIT
pass=0 total=0 cost=0
while IFS=$'\t' read -r expect prompt <&3 || [ -n "$expect" ]; do
  [ -z "$expect" ] || [ "${expect:0:1}" = "#" ] && continue
  for _ in $(seq "$runs"); do
    out=$(cd "$work" && claude -p "$prompt" --output-format stream-json --verbose \
      --max-turns 2 --max-budget-usd 0.30 --no-session-persistence "$@" </dev/null 2>/dev/null)
    fired=$(jq -r 'select(.type=="assistant") | .message.content[]?
      | select(.type=="tool_use" and .name=="Skill") | .input.skill' <<<"$out" | head -n 1)
    fired=${fired:-none} short=${fired##*:}
    run_cost=$(jq -r 'select(.type=="result") | .total_cost_usd // 0' <<<"$out" | tail -n 1)
    cost=$(awk -v a="$cost" -v b="${run_cost:-0}" 'BEGIN { printf "%.4f", a + b }')
    case $expect in
      !*) [ "$short" != "${expect#!}" ] && ok=PASS || ok=MISS ;;
      *) [ "$short" = "$expect" ] && ok=PASS || ok=MISS ;;
    esac
    [ "$ok" = PASS ] && pass=$((pass + 1))
    total=$((total + 1))
    printf '%s\t%-36s\t%-16s\t%s\n' "$ok" "$fired" "$expect" "$prompt"
  done
done 3< "$file"
printf '%d/%d as expected, about $%s\n' "$pass" "$total" "$cost"
[ "$pass" -eq "$total" ]
