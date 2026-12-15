#!/usr/bin/env bash
# Run the CI matrix of .github/workflows/validate.yml on this machine.
#
# Usage: bash scripts/run_local_ci.sh [REF] [--comment-pr NUMBER]
#   REF               commit or branch to test (default: HEAD)
#   --comment-pr N    post the summary as a comment on PR N (needs gh)
#
# Each platform runs on a fresh clone of REF, so uncommitted files and stale
# __pycache__ never leak into the result. The clone's origin is set to this
# repository's origin URL because some tests read it.
#   - Linux: bash scripts/check_harness.sh
#   - Windows (WSL only, when cmd.exe and a Windows Python are reachable):
#     every test module whose first line marks `windows` in
#     `# harness-ci-platforms:`, run with the Windows Python on an NTFS clone
#     made with core.autocrlf=false, as the workflow does.
#   - macOS: reported as unavailable.
# Set LOCAL_CI_WINDOWS_PYTHON to a Windows path of python.exe to override the
# `py -3` launcher.
#
# The result is local validation on one machine, not independent CI; report it
# that way (core/VALIDATION.md).
set -uo pipefail

ref="HEAD"
comment_pr=""
while [ $# -gt 0 ]; do
  case "$1" in
    --comment-pr) comment_pr="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) ref="$1"; shift ;;
  esac
done

repo="$(git rev-parse --show-toplevel)" || exit 2
sha="$(git -C "$repo" rev-parse --verify "$ref^{commit}")" || { echo "unknown ref: $ref" >&2; exit 2; }
origin="$(git -C "$repo" remote get-url origin 2>/dev/null || true)"
work="$(mktemp -d)"
win_dir=""
cleanup() {
  rm -rf "$work"
  [ -n "$win_dir" ] && rm -rf "$win_dir"
}
trap cleanup EXIT

clone() {  # clone <dir> [git options...]
  local dir="$1"; shift
  git "$@" clone -q --no-checkout "$repo" "$dir" &&
    git -C "$dir" checkout -q --detach "$sha" &&
    { [ -z "$origin" ] || git -C "$dir" remote set-url origin "$origin"; }
}

summary=()
failed=0

# Linux
echo "== Linux: bash scripts/check_harness.sh"
if clone "$work/linux"; then
  if (cd "$work/linux" && bash scripts/check_harness.sh) >"$work/linux.log" 2>&1; then
    summary+=("Linux ($(python3 --version 2>&1)): pass — $(grep -E '^Ran [0-9]+ tests' "$work/linux.log" | tail -1), $(tail -1 "$work/linux.log")")
  else
    failed=1
    summary+=("Linux: FAIL — see output below")
    tail -40 "$work/linux.log"
  fi
else
  failed=1; summary+=("Linux: FAIL — clone failed")
fi

# Windows
win_python="${LOCAL_CI_WINDOWS_PYTHON:-}"
if command -v cmd.exe >/dev/null 2>&1 && command -v wslpath >/dev/null 2>&1; then
  win_temp="$(cmd.exe /d /c "echo %TEMP%" 2>/dev/null | tr -d '\r')"
  if [ -z "$win_python" ] && cmd.exe /d /c "py -3 --version" >/dev/null 2>&1; then
    win_python="py -3"
  fi
  if [ -n "$win_temp" ] && [ -n "$win_python" ]; then
    win_dir="$(wslpath -u "$win_temp")/harness-local-ci-$$"
    echo "== Windows: marked test modules ($win_python)"
    if clone "$win_dir" -c core.autocrlf=false; then
      win_path="$(wslpath -w "$win_dir")"
      modules=$(cd "$win_dir" && grep -lE '^# harness-ci-platforms:.* windows( |$)' tests/test_*.py | sed -e 's#^tests/#tests.#' -e 's#\.py$##')
      win_fail=0; win_ran=0
      for module in $modules; do
        log="$work/win-$module.log"
        if cmd.exe /d /c "cd /d $win_path && $win_python -m unittest $module" >"$log" 2>&1; then
          win_ran=$((win_ran + 1))
        else
          win_fail=1
          echo "-- $module failed"; tail -30 "$log"
        fi
      done
      if [ "$win_fail" -eq 0 ]; then
        summary+=("Windows: pass — $win_ran marked modules OK")
      else
        failed=1; summary+=("Windows: FAIL — see output above")
      fi
    else
      failed=1; summary+=("Windows: FAIL — clone failed")
    fi
  else
    summary+=("Windows: unavailable — no Windows Python found (set LOCAL_CI_WINDOWS_PYTHON)")
  fi
else
  summary+=("Windows: unavailable — not running under WSL")
fi

summary+=("macOS: unavailable — no macOS host")

report="Local CI (${sha:0:7}):"
for line in "${summary[@]}"; do report+=$'\n'"- $line"; done
report+=$'\n'"This is local validation on one machine, not independent CI."
echo
echo "$report"

if [ -n "$comment_pr" ]; then
  gh pr comment "$comment_pr" --body "$report" >/dev/null && echo "posted to PR #$comment_pr"
fi
exit "$failed"
