#!/usr/bin/env python3
"""Read-only, best-effort notice that the installed harness commit differs
from the remote's current default-branch HEAD.

Deliberately not "a newer version is available": `git ls-remote` never
fetches objects, so this program can observe textual inequality between two
commits but never ancestry between them. Reporting a direction it cannot
prove would be exactly the kind of unverified claim this harness already
refuses to make elsewhere (see `reviewer-asserted` in
[docs/HARNESS_POLICY_BINDING.md](../docs/HARNESS_POLICY_BINDING.md), which is
never reported as `honored`). What this program actually establishes --
"these two commits are not the same" -- is still useful, and is exactly what
it reports.

This is the one artifact in this harness's target-installed surface that
performs network access. Every other installed artifact -- the policy
documents, the readiness checker, the task-run recorder, the lifecycle
scripts an operator runs from a harness checkout -- is deliberately
network-free. That boundary is not relaxed here; it is drawn narrowly around
exactly one operation:

    git ls-remote --symref <remote-url> HEAD

issued once per invocation, with a bounded subprocess timeout, against a URL
that is either a plain `https://github.com/<owner>/<name>.git` address
derived from the installed harness identity, or an explicit `--remote-url`
an operator supplies. Nothing is ever cloned, fetched, or written to disk by
this program; it only reads the target's own retained installation record
and prints a report.

Bootstrapping note (this is the one thing to know before wiring this up):
this script and the session-start hook that runs it are not part of the
Core-only installer's fixed 19-artifact write surface, and adding them
there is deliberately out of scope for this change -- see
[docs/HARNESS_VERSION_NOTIFICATION.md](../docs/HARNESS_VERSION_NOTIFICATION.md)
for why. A target only receives version notices after
`install_version_notification_hook.py --apply` has been run against it
once. A target installed (or synchronized) after this feature exists still
does not get it automatically; the add-on installer is always a separate,
explicit step. This means the very first time this script would have
something to say -- "the installed and remote commits differ" -- is
necessarily a version the target does not yet have the notifier for,
because the notifier itself did not exist in an older installation.
Nothing about this program changes that; it only changes what a target
that already has it receives on every later session.

Never-fail contract: every network, filesystem, or parsing condition this
program cannot satisfy degrades to `result: "check-unavailable"`, never to a
raised exception or a nonzero exit from `main()` for a reachability reason.
The only conditions this program treats as genuine invalid input (nonzero
exit, message on stderr) are a missing or non-existent `--target-root`, a
non-positive `--timeout`, and an explicitly supplied `--remote-url` this
program can prove embeds a credential. A private or unreachable remote is
not invalid input; it is simply a check that could not be completed.

Credential-safety note: no remote URL is ever captured, stored, or written
by this program or by its installer. The default URL is synthesized purely
from the `owner/name` identity already recorded in the target's own
installation record -- a value that, by the pattern this harness already
enforces on `harness_source.repository` everywhere else, cannot itself
contain a scheme, a host, or a credential. An operator who explicitly
supplies `--remote-url` is making their own choice, and even then this
program refuses a URL whose authority component embeds a credential
(`scheme://user[:pass]@host/...`), or that carries any query string or
fragment at all (where a signed URL's token could live under any parameter
name), before ever passing it to a subprocess or echoing it back in a
report.

Usage:

    python3 check_harness_version.py --target-root PATH
    python3 check_harness_version.py --target-root PATH --hook-mode
    python3 check_harness_version.py --target-root PATH --remote-url URL --timeout 5

Exit status: 0 for every completed run, including "check-unavailable" and
"remote-differs" -- this program never signals failure for an outcome it
does not control. 1 only for invalid input as described above.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import re
import subprocess
import sys
from typing import Optional, Tuple

SCHEMA_VERSION = 1
MODE = "harness-version-notification-check"

INSTALLATION_RECORD_LEAF = ".ai-harness-installation.json"
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
# The same pattern harness_source.repository is validated against
# everywhere else in this harness (the installer, the plan schemas). It
# only forbids '/' and whitespace within each segment, which is adequate
# where that value is always freshly derived from an actual git remote URL
# parse. It is not adequate here: this program reads the value from the
# target's own installation record -- a target-owned, committed file whose
# provenance this program does not otherwise control -- and uses it to
# synthesize a URL passed to a subprocess and echoed in a report.
OWNER_NAME_PATTERN = re.compile(r"^[^/\s]+/[^/\s]+$")
# A stricter charset required in addition to OWNER_NAME_PATTERN, specific
# to this program: the actual characters GitHub, GitLab, and comparable
# hosts allow in an owner or repository name. A value like
# "owner/repo?access_token=SECRET" still matches OWNER_NAME_PATTERN (no
# slash or whitespace) but would carry a credential straight into the
# synthesized default remote URL, exposing it to both the `git` subprocess
# and this program's own JSON report. This closes that path at its one
# source, rather than trying to sanitize every place the value is later
# used.
SAFE_REPOSITORY_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
# The same manifest-version shape this harness's own schemas already
# require of harness_source.version everywhere else (see
# schemas/core-only-adaptation-plan.schema.json's manifest_version $def).
# Reused here for the same reason SAFE_REPOSITORY_SEGMENT_PATTERN exists:
# a bare non-empty-string check would accept a value containing a newline
# or control character, and _hook_notice() interpolates this field
# verbatim into a SessionStart hook's plain-text stdout -- which the
# platform adds directly to session context. An embedded newline there
# would inject additional lines into that context, not merely display
# oddly; this closes that at the one point this program reads the value
# from a target-owned, editable file.
MANIFEST_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$")
DEFAULT_TIMEOUT_SECONDS = 5.0
# An arbitrary but generous sanity bound for --timeout, far beyond anything
# this program's own bounded-check purpose ever needs (see main()'s CLI
# validation for why a value below this can still overflow Python's
# subprocess timeout machinery, and _remote_head's own OverflowError catch
# for the backstop against a value that slips past this bound anyway, e.g.
# via a direct library call to check_version rather than the CLI).
MAX_TIMEOUT_SECONDS = 3600.0
DOC_REFERENCE = "docs/HARNESS_VERSION_NOTIFICATION.md"

# Connectivity/authentication variables this program's own `git` subprocess
# inherits from the operator's ambient environment when present, and only
# these -- everything else is replaced, not merged. Without this, the
# documented private-SSH use case (an operator's own `ssh-agent`) and any
# corporate HTTPS proxy or custom CA certificate setup would silently break
# on every session (degrading to "check-unavailable" per the never-fail
# contract) even when the operator's normal `git` command line works fine
# against the exact same remote. None of these names carry authority to
# weaken this program's own security-relevant settings -- see
# `_git_subprocess_env`, which sets those last so nothing inherited here
# can override them.
_INHERITED_ENV_ALLOWLIST = (
    "SSH_AUTH_SOCK",
    "SSH_AGENT_PID",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
    "HTTPS_PROXY", "https_proxy",
    "HTTP_PROXY", "http_proxy",
    "NO_PROXY", "no_proxy",
    "GIT_SSL_CAINFO",
    "GIT_SSL_CAPATH",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "CURL_CA_BUNDLE",
)


class VersionCheckInputError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Installed identity (read-only, tolerant of absence or malformed content)
# ---------------------------------------------------------------------------


def _read_installed_harness_source(target_root: pathlib.Path) -> Optional[dict]:
    """Best-effort read of the retained `harness_source` an installation or
    synchronization already left behind, or None for any reason at all.

    This mirrors the shape `synchronize_embedded_harness.py`'s own retained
    -baseline reader validates, but stays local and minimal: this program is
    a standalone target-installed artifact and does not import harness-root
    -only modules.
    """
    record_path = target_root / INSTALLATION_RECORD_LEAF
    if record_path.is_symlink() or not record_path.is_file():
        return None
    try:
        document = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        # `RecursionError` is not hypothetical: a target-owned record with
        # sufficiently deep JSON nesting makes `json.loads` raise it, which
        # is otherwise uncaught and would print a traceback on every
        # session instead of degrading to `check-unavailable` like every
        # other malformed-record condition here already does.
        return None
    if not isinstance(document, dict) or document.get("record") != "installation":
        return None
    baseline = document.get("lifecycle_baseline")
    if not isinstance(baseline, dict):
        return None
    source = baseline.get("harness_source")
    if not isinstance(source, dict) or set(source) != {"repository", "version", "commit"}:
        return None
    repository, version, commit = source.get("repository"), source.get("version"), source.get("commit")
    if not isinstance(repository, str) or not OWNER_NAME_PATTERN.fullmatch(repository):
        return None
    owner, _, name = repository.partition("/")
    if not SAFE_REPOSITORY_SEGMENT_PATTERN.fullmatch(owner) or not SAFE_REPOSITORY_SEGMENT_PATTERN.fullmatch(name):
        return None
    if not isinstance(version, str) or not MANIFEST_VERSION_PATTERN.fullmatch(version):
        return None
    if not isinstance(commit, str) or not COMMIT_PATTERN.fullmatch(commit):
        return None
    return {"repository": repository, "version": version, "commit": commit}


def _default_remote_url(repository: str) -> str:
    return f"https://github.com/{repository}.git"


def _remote_url_has_embedded_credentials(url: str) -> bool:
    """Whether `url` could carry a credential this program must never
    accept, store, or echo back.

    Two shapes are refused:

    * a `scheme://[userinfo@]host[:port]/...` authority with a credential
      (a bare token, or a user:password pair) in the part git treats as
      the login. The scp-like SSH form (`user@host:path`) is deliberately
      not flagged here: `user` there is a fixed login name resolved by SSH
      keys, never a password or token, and is the ordinary way to address
      a private remote over SSH.
    * any query string or fragment at all. A signed URL's `?token=...` or
      `?X-Amz-Signature=...` (or any other parameter name this program
      cannot enumerate in advance) is exactly as sensitive as authority
      userinfo, and this program's own report echoes `remote_url` back on
      stdout. Rather than trying to recognize every such parameter name,
      the whole shape is refused: an explicit `--remote-url` override must
      be a bare origin and path, exactly like the URL this program itself
      would have synthesized as the default.
    """
    if "://" in url:
        authority = url.split("://", 1)[1].split("/", 1)[0]
        if "@" in authority:
            return True
    return "?" in url or "#" in url


# ---------------------------------------------------------------------------
# Remote HEAD (the one network call this program ever issues)
# ---------------------------------------------------------------------------


def _git_subprocess_env() -> dict:
    """Build the environment for this program's one `git` subprocess call:
    a vetted allowlist of connectivity/authentication variables inherited
    from the operator's own environment when present, plus `PATH`/`HOME`
    always, plus this program's own security-relevant settings forced last
    so nothing inherited above can weaken them.
    """
    env = {name: os.environ[name] for name in _INHERITED_ENV_ALLOWLIST if name in os.environ}
    env["PATH"] = os.environ.get("PATH", "")
    env["HOME"] = os.environ.get("HOME", "")
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_ALLOW_PROTOCOL"] = "https:ssh"
    return env


def _remote_head(url: str, timeout: float) -> Optional[Tuple[str, str]]:
    """Run exactly one bounded `git ls-remote --symref -- <url> HEAD` and
    parse the default branch and its commit, or return None for any
    failure.

    `GIT_TERMINAL_PROMPT=0` prevents an unattended run from blocking on an
    interactive credential prompt against a private or misconfigured
    remote; the subprocess `timeout` is the hard backstop regardless.

    The `--` before `url` is load-bearing, not decorative: without it, a
    URL beginning with `-` is parsed by Git as another option rather than
    the repository argument. `git ls-remote` accepts
    `--upload-pack=<exec>`, which names an arbitrary local executable to
    run for certain transports -- an option-like `--remote-url` could
    therefore reach code execution, not merely a failed check. `--`
    unconditionally forces everything after it to be positional, so this
    is applied to every call, not only ones with an operator-supplied
    override (whose value is additionally refused outright below if it
    starts with `-`, as defense in depth).

    `GIT_ALLOW_PROTOCOL` closes a companion path `--` does not: Git's
    positional repository argument is not limited to `https://` or the
    scp-like SSH form -- it also dispatches through pluggable remote
    helpers, and the built-in `ext::<command>` helper runs `<command>` as
    a subprocess for local repositories claiming that transport, entirely
    independent of any option-parsing defense. Restricting the allowed
    protocol list at the Git level, rather than trying to out-guess every
    URL shape Git's own parser might accept in Python, is the same
    authoritative layer Git documents this exact class of restriction
    for. Only the two transports this program's own default URL and
    documented `--remote-url` escape hatch ever use are allowed.
    """
    env = _git_subprocess_env()
    try:
        search_path = env.get("PATH") or os.defpath
        names = ("git.exe", "git") if os.name == "nt" else ("git",)
        git_executable = None
        for path_entry in search_path.split(os.pathsep):
            if not path_entry or not os.path.isabs(path_entry):
                continue
            for name in names:
                candidate = os.path.join(path_entry, name)
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    git_executable = candidate
                    break
            if git_executable is not None:
                break
        if git_executable is None:
            # A bare "git" argv[0] is searched for by the operating system,
            # and on POSIX a "." or empty PATH entry makes that search
            # include the current directory; on Windows, CreateProcess
            # searches the current directory before PATH regardless of its
            # content. Resolving to an absolute path from only PATH's
            # absolute entries, and using it as argv[0], needs no further
            # search either way. `ValueError` joins the except clause below
            # like any other resolution failure, so this degrades to the
            # same `None` result as Git being absent.
            raise ValueError("the git executable could not be resolved from absolute PATH entries")
        completed = subprocess.run(
            [git_executable, "ls-remote", "--symref", "--", url, "HEAD"],
            capture_output=True,
            check=False,
            env=env,
            timeout=timeout,
        )
    except (OSError, ValueError, OverflowError, subprocess.TimeoutExpired):
        # `OverflowError` is not hypothetical: `subprocess.run(...,
        # capture_output=True, timeout=<a sufficiently large finite float>)`
        # against a process that actually blocks reaches Python's internal
        # `selectors` poll/select machinery, which cannot represent an
        # arbitrarily large timeout and raises rather than degrading. The
        # CLI layer additionally rejects an unreasonably large `--timeout`
        # outright (see `main`'s `MAX_TIMEOUT_SECONDS` check) as a sanity
        # bound this program's own purpose never needs exceeded; this catch
        # is the backstop for any value that still reaches here, direct
        # library callers of `check_version` included.
        return None
    if completed.returncode != 0:
        return None
    try:
        stdout = completed.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None

    branch: Optional[str] = None
    commit: Optional[str] = None
    for line in stdout.splitlines():
        if line.startswith("ref: ") and line.endswith("\tHEAD"):
            ref = line[len("ref: ") : -len("\tHEAD")]
            if ref.startswith("refs/heads/"):
                branch = ref[len("refs/heads/") :]
        elif line.endswith("\tHEAD"):
            candidate = line[: -len("\tHEAD")]
            if COMMIT_PATTERN.fullmatch(candidate):
                commit = candidate
    if branch is None or commit is None:
        return None
    return branch, commit


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def check_version(
    target_root: pathlib.Path, remote_url: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT_SECONDS
) -> dict:
    report = {
        "schema_version": SCHEMA_VERSION,
        "mode": MODE,
        "operation": "check",
        "read_only": True,
        "target_root": str(target_root),
        "installed_harness_source": None,
        "remote_url": None,
        "remote_default_branch": None,
        "remote_head_commit": None,
        "network_access_attempted": False,
        "network_access_succeeded": False,
        "result": "check-unavailable",
        "reason": None,
        "writes_performed": False,
    }

    installed = _read_installed_harness_source(target_root)
    if installed is None:
        report["reason"] = "no valid installed harness_source was found in the retained installation record"
        return report
    report["installed_harness_source"] = installed

    url = remote_url if remote_url is not None else _default_remote_url(installed["repository"])
    report["remote_url"] = url

    report["network_access_attempted"] = True
    head = _remote_head(url, timeout)
    if head is None:
        report["reason"] = "the remote could not be reached, timed out, or returned an unexpected response"
        return report
    report["network_access_succeeded"] = True
    branch, commit = head
    report["remote_default_branch"] = branch
    report["remote_head_commit"] = commit
    # `git ls-remote` never fetches objects, so this program has no way to
    # establish ancestry between the installed commit and the remote's
    # current HEAD -- only that they are, or are not, textually equal. An
    # inequality is not evidence the remote is *newer*: the remote could
    # have been rolled back or force-pushed, the installed commit could
    # have come from a different branch or ref entirely, or it could
    # already be ahead of the remote's default branch. `remote-differs`
    # names exactly what was actually established; claiming a direction
    # this check cannot prove would be the same kind of unverified claim
    # `reviewer-asserted` in HARNESS_POLICY_BINDING.md is deliberately
    # never reported as `honored`.
    report["result"] = "up-to-date" if commit == installed["commit"] else "remote-differs"
    return report


def render_report(report: dict) -> str:
    return json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"


def _remote_url_host_and_identity(url: str) -> Optional[Tuple[str, str]]:
    """Extract `(host, "owner/name")` from a Git remote URL.

    A small local copy of the same logic
    `install_version_notification_hook.py`'s own `_remote_host_from_url`
    and the installer's `repository_identity_from_remote_url` perform
    together. This script must stay self-contained (see the module
    docstring's bootstrapping note), so it cannot import either sibling
    harness-root-only tool.
    """
    text = url.strip()
    if "://" in text:
        after_scheme = text.split("://", 1)[1]
        authority, _, path = after_scheme.partition("/")
    elif ":" in text and "/" in text:
        authority, _, path = text.partition(":")
        if "/" in authority:
            return None
    else:
        return None
    host = authority.rsplit("@", 1)[-1].split(":", 1)[0].strip().lower()
    if not host:
        return None
    path = path.rstrip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    parts = [part for part in path.split("/") if part]
    if len(parts) < 2:
        return None
    identity = f"{parts[-2]}/{parts[-1]}"
    if not OWNER_NAME_PATTERN.fullmatch(identity):
        return None
    return host, identity


def _doc_reference_url(remote_url: str, branch: str) -> Optional[str]:
    """A durable URL for this contract's owning document, resolvable from
    inside an installed target where `docs/HARNESS_VERSION_NOTIFICATION.md`
    itself does not exist, or `None` when one cannot be derived.

    This script runs copied into a target repository (see the module
    docstring's bootstrapping note), which the Core-only installer's own
    target layout never gives a `docs/` directory of its own -- the
    document that owns this contract lives only in the harness source
    repository. A bare relative path in a notice shown inside the target
    would be a dead reference there, so this synthesizes a
    `https://github.com/<owner>/<name>/blob/...` URL instead.

    The host and owner/name come from `remote_url` -- the URL this
    program's comparison was actually run against, whether the default or
    an operator's explicit `--remote-url` override -- never from
    `installed_harness_source.repository`. A non-GitHub installation
    following the documented `--trusted-host` plus `--remote-url`
    workaround can successfully query GitLab or a self-hosted forge; using
    the installed repository there would still build an unrelated
    `github.com/<owner>/<name>` link. When the host is not `github.com`,
    this returns `None` rather than guess at a URL convention (GitLab uses
    `/-/blob/`, others differ again) this program cannot verify -- an
    absent link is honest, a wrong one is not, and the notice's core
    information does not depend on it either way.

    `branch` is deliberately the remote's live default branch (as this
    same network round trip already resolved via `--symref`), never
    `installed_harness_source.commit`. The documented bootstrap path is
    exactly the case that makes the difference: an already-installed
    target can receive this add-on from a newer harness checkout while its
    own retained `harness_source.commit` still names an older commit --
    one that can predate this very document's existence. Pinning to that
    stale commit would link the first and most important notice a target
    ever sees straight to a 404. The live default branch is usually, but
    not always, guaranteed to contain the document (a rollback/force-push
    past this feature's introduction, or installing from a not-yet-merged
    feature checkout, can still 404 -- a known, documented residual
    limitation rather than one this program chases further).
    """
    parsed = _remote_url_host_and_identity(remote_url)
    if parsed is None:
        return None
    host, identity = parsed
    if host != "github.com":
        return None
    return f"https://github.com/{identity}/blob/{branch}/{DOC_REFERENCE}"


def _hook_notice(report: dict) -> Optional[str]:
    """One plain-text line for a SessionStart hook when, and only when,
    there is something to say. Silence is the default outcome on every
    other run, so a working installation never adds noise to a session it
    has nothing new to report to.

    The wording deliberately says "differs", not "is newer": this program
    can only observe textual inequality between two commits over
    `ls-remote`, never ancestry, so it never claims a direction it has not
    established (see the comment on `check_version`'s `result` assignment).
    """
    if report["result"] != "remote-differs":
        return None
    installed = report["installed_harness_source"]
    line = (
        f"[ai-development-harness] the installed harness commit differs from {installed['repository']}'s "
        f"remote HEAD: installed {installed['commit'][:12]} ({installed['version']}), "
        f"remote {report['remote_head_commit'][:12]} on {report['remote_default_branch']}. "
        f"This does not by itself mean the remote is newer -- only that the two differ. "
        f"This is a passive, read-only notice; nothing was changed automatically."
    )
    doc_url = _doc_reference_url(report["remote_url"], report["remote_default_branch"])
    if doc_url is not None:
        line += f" See {doc_url} for how to review and decide."
    return line


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    # Not `required=True` for the same reason `check_target_agent_readiness.py`
    # leaves it optional: argparse's own missing-required-option handling
    # would exit before this program's own single invalid-input contract runs.
    parser.add_argument("--target-root", required=False, default=None, type=pathlib.Path)
    parser.add_argument(
        "--remote-url", required=False, default=None,
        help="Override the default https://github.com/<owner>/<name>.git derived from the installed identity.",
    )
    parser.add_argument("--timeout", required=False, default=DEFAULT_TIMEOUT_SECONDS, type=float)
    parser.add_argument(
        "--hook-mode", action="store_true",
        help="Print nothing unless the installed and remote commits differ, in which case print one "
             "plain-text line. Intended for a SessionStart hook, where plain stdout becomes session context.",
    )
    return parser


def main(argv: Optional[list] = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    if args.target_root is None:
        print("invalid input: --target-root is required", file=sys.stderr)
        return 1
    if not args.target_root.is_dir():
        print("invalid input: --target-root must be an existing directory", file=sys.stderr)
        return 1
    # `argparse`'s `type=float` accepts "inf" and "nan" as valid floats,
    # and both pass a bare `<= 0` check (comparison against NaN is always
    # False, and +inf is not <= 0 either). Either would silently remove the
    # bounded-timeout guarantee this program's docstring promises, letting
    # an unreachable or stalled remote hang the network call indefinitely.
    #
    # A finite but excessively large value is refused too: `subprocess.run`
    # with `capture_output=True` against a process that actually blocks
    # eventually reaches Python's `selectors` poll/select machinery, which
    # cannot represent an arbitrarily large timeout and raises
    # `OverflowError` rather than degrading gracefully (`_remote_head` also
    # catches that as a backstop -- see its own comment -- but refusing the
    # value outright here is a clearer signal than silently degrading a
    # plainly nonsensical `--timeout` to `check-unavailable`). An hour is
    # far beyond anything this program's own bounded-check purpose ever
    # needs.
    if not math.isfinite(args.timeout) or args.timeout <= 0 or args.timeout > MAX_TIMEOUT_SECONDS:
        print(f"invalid input: --timeout must be a finite number between 0 and {MAX_TIMEOUT_SECONDS} seconds", file=sys.stderr)
        return 1
    remote_url = args.remote_url
    if remote_url is not None:
        if not remote_url.strip():
            print("invalid input: --remote-url must not be blank", file=sys.stderr)
            return 1
        if remote_url.startswith("-"):
            # Without this, an option-like URL would still be blocked from
            # reaching `git` as an option by `_remote_head`'s own `--`
            # terminator, but refusing it here as invalid input is more
            # honest than silently degrading a plainly malformed argument
            # to "check-unavailable".
            print("invalid input: --remote-url must not begin with '-'", file=sys.stderr)
            return 1
        if _remote_url_has_embedded_credentials(remote_url):
            print("invalid input: --remote-url must not embed a credential", file=sys.stderr)
            return 1

    report = check_version(args.target_root, remote_url=remote_url, timeout=args.timeout)

    if args.hook_mode:
        notice = _hook_notice(report)
        if notice is not None:
            print(notice)
        return 0

    sys.stdout.write(render_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
