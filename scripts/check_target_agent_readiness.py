#!/usr/bin/env python3
"""Read-only direct-agent readiness checker for a target repository.

This program inspects exactly one explicitly supplied target-repository
directory (`--target-root`) and prints a deterministic readiness report to
stdout. It never modifies the target repository: it only reads a small,
bounded set of top-level files and the local files they link to.

The readiness contract this program implements is owned by
[docs/DIRECT_AGENT_READINESS.md](../docs/DIRECT_AGENT_READINESS.md). This
program is that contract's implementation, not a separate policy owner.

This program invokes one fixed-argument, non-shell, network-free, read-only
Git subprocess call (`git -C <target-root> worktree list --porcelain -z`),
and only on Git that lacks `-z` one fallback call (`git -C <target-root>
rev-parse --show-toplevel --absolute-git-dir --git-common-dir`), solely to
positively verify that `target_root` is an actual Git repository -- mere
existence of a `.git` entry is not sufficient, since a copied or incomplete
directory can contain a `.git` that Git itself would reject. It invokes no
other subprocess and no network service. Beyond that check, it does not parse or execute any file content beyond
structural, read-only inspection: file existence, non-emptiness, markdown-link
extraction, a
small set of bounded case-insensitive substring checks used only to
discover which linked document to inspect, and exact matching of the
canonical `<!-- direct-agent-readiness:KEY=VALUE -->` marker described in
docs/DIRECT_AGENT_READINESS.md for the four affirmative readiness facts
(focused validation, broad-validation handling, Ready approval, merge
approval). It never infers those four facts from prose keywords alone, and
it never implements general natural-language understanding, negation
parsing, or fuzzy matching. It never echoes raw file content in
diagnostics.

Structural markdown-link discovery recognizes actual Markdown links only:
link-shaped text inside a fenced code block, an inline code span, an HTML
comment, a Markdown image destination, or behind a backslash-escaped
opening bracket (odd-length immediately preceding backslash run) is never
discovered as a live link (see `_strip_link_inert_contexts` /
`_markdown_link_targets` / `_is_backslash_escaped`). This is a small set of
narrow, line- and regex-based rules — not a general Markdown parser —
applied uniformly to every link relationship this program inspects.

Canonical readiness-marker parsing similarly ignores a marker-shaped line
that is not itself a complete, self-contained HTML comment — one that is
actually nested inside a larger, already-open outer HTML comment (see
`_strip_hidden_readiness_markers`). This is a separate, purpose-specific
scanner from the link-discovery inert-context stripper, since a legitimate
standalone marker is itself an HTML comment and must remain visible.

Usage (source repository):

    python3 scripts/check_target_agent_readiness.py --target-root PATH

Usage (installed flat layout):

    python3 .ai-harness-check_target_agent_readiness.py --target-root PATH

Exit status:

    0  the target is READY; the readiness report is printed to stdout
    2  the target is NOT_READY; the readiness report is printed to stdout
    1  invalid input (missing --target-root option, or a --target-root
       that does not exist or is not a directory); no report is printed

Every file this program reads is resolved and verified to remain inside the
resolved target root before it is read. Root containment is checked before
existence or file-type acceptance, using a non-strict resolve that follows
every symlink it can even when the terminal path component does not exist,
so a path that traverses a symlinked external directory to a nonexistent
file is still detected as an escape rather than silently treated as merely
missing. A symlink (top-level entry adapter, top-level rule entry, or a
linked document) that resolves outside the target root is never read; it is
treated as absent and produces an actionable diagnostic that never includes
the external path or its content.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
from typing import Dict, List, Optional, Set, Tuple

def _resolve_schema_ref(source_relative: str, installed_filename: str) -> str:
    """Resolve this script's own `$schema` reference for whichever physical
    layout it is actually running from.

    The Embedded Harness installer installs this script *verbatim*
    (byte-identical to the Harness source), so a fixed string constant
    cannot correctly describe both the source tree (`schemas/...` two
    directories above `scripts/`) and a flat installed layout (a
    `.ai-harness-`-prefixed schema file installed as a sibling of this
    script at the target repository root). The correct reference is
    derived at import time from what actually exists on disk next to this
    file, never hard-coded per layout and never guessed from a
    target-project-specific path.

    The installed sibling is checked first: an embedded target repository
    could coincidentally have a `schemas/...` path resolvable from
    `source_relative` (e.g. an unrelated directory two levels above this
    script's installed location), which must never be preferred over the
    actual installed schema sitting right beside this file.
    """
    own_dir = pathlib.Path(__file__).resolve().parent
    if (own_dir / installed_filename).is_file():
        return installed_filename
    if (own_dir / source_relative).is_file():
        return source_relative
    return source_relative


SCHEMA_VERSION = 1
MODE = "target-project-agent-readiness"
OPERATION = "read-only"
SCHEMA_REF = _resolve_schema_ref(
    "../schemas/target-project-agent-readiness.schema.json",
    ".ai-harness-target-project-agent-readiness.schema.json",
)

ENTRY_FILES: Dict[str, str] = {"codex": "AGENTS.md", "claude": "CLAUDE.md"}
RULE_ENTRY_FILENAME = "PROJECT_RULES.md"

PLACEHOLDER_PATTERN = re.compile(r"\{\{[A-Z0-9_]+\}\}")
# `(?<!!)` excludes Markdown image syntax (`![alt](target)`): an image
# destination is never treated as a structural link.
MARKDOWN_LINK_PATTERN = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
RULE_LIKE_FILENAME_PATTERN = re.compile(r"\b([A-Z][A-Z0-9_]*RULES\.md)\b")

SAFETY_LINK_KEYWORDS = ("security", "boundar")
VALIDATION_LINK_KEYWORDS = ("valid",)
DELIVERY_LINK_KEYWORDS = ("deliver",)

# Canonical, machine-readable readiness declaration marker. This is the
# only mechanism the checker trusts for the four affirmative facts below;
# it never infers readiness from prose keywords such as "focused",
# "broad", "Ready", or "merge" appearing anywhere in a document. The
# marker is an HTML comment (invisible in rendered Markdown, so it never
# duplicates or alters the document's normative prose) with exactly one
# `key=value` pair per line. A future installer can generate this exact
# line deterministically; an orchestrator can grep it without parsing
# natural language.
#
#     <!-- direct-agent-readiness:KEY=VALUE -->
READINESS_MARKER_PATTERN = re.compile(
    r"^[ \t]*<!--[ \t]*direct-agent-readiness:([a-z][a-z-]*)=([a-z][a-z-]*)[ \t]*-->[ \t]*$",
    re.MULTILINE,
)

FOCUSED_VALIDATION_KEY = "focused-validation"
BROAD_VALIDATION_KEY = "broad-validation"
READY_APPROVAL_KEY = "ready-approval"
MERGE_APPROVAL_KEY = "merge-approval"

# A minimal, line-based fenced-code-block detector — not a general Markdown
# parser. It recognizes exactly the CommonMark fence rules this checker
# needs. An opening fence is an optional up-to-3-space indent, then 3 or
# more backticks or 3 or more tildes, optionally followed by anything else
# on the line (an "info string", e.g. ```python). A closing fence is
# stricter: the same up-to-3-space indent, then a run of the SAME fence
# character at least as long as the opening run, and then nothing but
# spaces or tabs to end of line — trailing non-whitespace (for example
# ```` ```not-a-close ````) never closes an open fence, since that is a
# fence-opener for a *nested* info string, not a delimiter. An opening
# fence with no matching close extends to end of document. This is used to
# make readiness markers, and markdown-link targets, inside fenced example
# blocks inert; it does not affect any other text scan in this program.
FENCE_OPEN_PATTERN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
FENCE_CLOSE_PATTERN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*$")


def _strip_fenced_code_blocks(text: str) -> str:
    lines = text.split("\n")
    output: List[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in lines:
        if not in_fence:
            match = FENCE_OPEN_PATTERN.match(line)
            if match:
                marker = match.group(1)
                fence_char, fence_len = marker[0], len(marker)
                in_fence = True
                output.append("")
            else:
                output.append(line)
            continue
        # inside a fence: blank every line (including a valid closing
        # delimiter line, so a marker or link can never appear on the
        # delimiter line either) until a valid closing fence of the same
        # character, at least as long, with no trailing content is found
        close_match = FENCE_CLOSE_PATTERN.match(line)
        if close_match and close_match.group(1)[0] == fence_char and len(close_match.group(1)) >= fence_len:
            in_fence = False
        output.append("")
    return "\n".join(output)


# Additional inert contexts a structural link target must never be
# discovered inside, beyond fenced code blocks:
#
# - An HTML comment (which may span multiple lines — this is also the
#   marker's own delimiter, but link discovery is a separate concern from
#   marker parsing, via a separate text view, and never needs to see
#   inside any HTML comment). Two alternatives, tried in order: a comment
#   closed somewhere later in the text (lazy, so it stops at the nearest
#   `-->`), or — only if no closing `-->` exists anywhere after the
#   opener — an unterminated comment that consumes the rest of the
#   document, mirroring the fenced-code-block contract's own
#   unterminated-extends-to-end-of-document rule.
# - An inline code span: see `_strip_inline_code_spans` below.
HTML_COMMENT_PATTERN = re.compile(r"<!--.*?-->|<!--.*", re.DOTALL)


def _strip_inline_code_spans(text: str) -> str:
    """Deterministic, bounded scanner for inline code spans — not a
    backtracking regex. A backtracking regex built around a backreference
    (`(`+)...\\1`) can fail in exactly the way this scanner must not: when
    the greedy opening-run match cannot find a same-length closing run, the
    engine backtracks the `+` quantifier down to a *shorter* captured
    run at the same starting position, and that shorter run can then
    spuriously "close" against a later run that is merely a prefix of a
    longer one — treating a longer run's prefix as if it were a real
    delimiter. This scanner never backtracks: at each backtick, it reads
    the full maximal run once, and only a full later maximal run of the
    exact same length can close it.

    Backticks are processed as maximal consecutive runs. When a maximal
    run of length N is found, this scans forward — never past the next
    newline, since inline code spans are single-line only in this narrow
    contract — for the first later maximal run of exactly length N.
    Shorter and longer runs encountered along the way are content, never a
    partial match: the scanner always consumes an intervening run in
    full before continuing to search. If a matching run of length N is
    found, the entire span, delimiters included, is replaced by a single
    space. If no matching run exists on the same line, the opening run is
    left as ordinary text unchanged, and scanning resumes immediately
    after it — an unmatched opening run is never treated as "unterminated,
    extends to end" the way a fence or an HTML comment is. This is a
    small, bounded, non-recursive scan (one pass, linear in text length),
    not a general Markdown parser."""
    result: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "`":
            result.append(text[i])
            i += 1
            continue
        open_end = i
        while open_end < n and text[open_end] == "`":
            open_end += 1
        run_len = open_end - i

        k = open_end
        close_start: Optional[int] = None
        close_end = k
        while k < n and text[k] != "\n":
            if text[k] != "`":
                k += 1
                continue
            run_start = k
            while k < n and text[k] == "`":
                k += 1
            if k - run_start == run_len:
                close_start, close_end = run_start, k
                break
            # a run of a different length is content; the whole run has
            # already been consumed above, so scanning simply continues

        if close_start is not None:
            result.append(" ")
            i = close_end
        else:
            result.append(text[i:open_end])
            i = open_end
    return "".join(result)


def _strip_link_inert_contexts(text: str) -> str:
    """Return a derived text view, used only for structural Markdown-link
    discovery, with fenced code blocks, HTML comments, and inline code
    spans replaced by inert spacing (never concatenated away, so two
    tokens on either side of a stripped region can never accidentally
    join into a new link). Image syntax (`![alt](target)`) is not blanked
    here; it is excluded separately by the link pattern itself, which
    requires the opening `[` not be immediately preceded by `!`."""
    unfenced = _strip_fenced_code_blocks(text)
    without_comments = HTML_COMMENT_PATTERN.sub(" ", unfenced)
    without_inline_code = _strip_inline_code_spans(without_comments)
    return without_inline_code


def _is_backslash_escaped(text: str, index: int) -> bool:
    """True if the character at `index` in `text` is escaped by backslash
    parity: count only the run of consecutive backslashes immediately
    preceding `index` (not any earlier, non-adjacent backslashes). An odd
    count means the final, adjacent backslash escapes the character at
    `index`; an even count (including zero) means it does not — the last
    backslash of an even run is itself escaped by the one before it, so
    none of them reach the character at `index`. This is a simple
    backward scan, bounded by the nearest non-backslash character or the
    start of `text`."""
    count = 0
    i = index - 1
    while i >= 0 and text[i] == "\\":
        count += 1
        i -= 1
    return count % 2 == 1


def _markdown_link_targets(text: str) -> List[str]:
    """Structural markdown-link target discovery that recognizes actual
    Markdown links only. It ignores link-shaped text inside fenced code
    blocks, HTML comments, and inline code spans (via
    `_strip_link_inert_contexts`), it never treats an image destination
    (`![alt](target)`) as a link, since `MARKDOWN_LINK_PATTERN` requires
    the opening `[` not be immediately preceded by `!`, and it never
    treats a backslash-escaped opening `[` (odd-length immediately
    preceding backslash run, per `_is_backslash_escaped`) as a live link,
    since Markdown renders `\\[text](target)` as literal text. A link
    outside all of these inert contexts and escapes is unaffected."""
    view = _strip_link_inert_contexts(text)
    targets: List[str] = []
    for match in MARKDOWN_LINK_PATTERN.finditer(view):
        if _is_backslash_escaped(view, match.start()):
            continue
        targets.append(match.group(1))
    return targets


def _references_rule_entry(text: str) -> bool:
    """True only if `text` contains a markdown link, outside any fenced
    code example, whose target — after stripping any `#fragment` — is
    exactly the top-level rule-entry filename (`PROJECT_RULES.md`), with
    no directory prefix and no additional suffix. This deterministically
    rejects lookalikes such as `OLD_PROJECT_RULES.md`,
    `PROJECT_RULES.md.backup`, `MY_PROJECT_RULES.md`, or a nested
    `docs/PROJECT_RULES.md`, none of which equal the exact filename."""
    for raw_target in _markdown_link_targets(text):
        link_target = raw_target.split("#", 1)[0].strip()
        if link_target == RULE_ENTRY_FILENAME:
            return True
    return False


def _live_top_level_rule_references(text: str) -> Set[str]:
    """Return live top-level ``*_RULES.md`` link targets in ``text``.

    Authority comparison must use the same structural Markdown-link view as
    every other readiness relationship.  In particular, an old authority
    filename shown only in prose, an HTML comment, inline code, or a fenced
    example is inert and cannot contradict a live entry-point reference.
    """
    references: Set[str] = set()
    for raw_target in _markdown_link_targets(text):
        target = raw_target.split("#", 1)[0].strip()
        if RULE_LIKE_FILENAME_PATTERN.fullmatch(target):
            references.add(target)
    return references

AFFIRMATIVE_TRUE = "true"
BROAD_VALIDATION_VALID_VALUES = frozenset({"required", "conditional", "not-applicable"})
APPROVAL_USER_CONTROLLED = "user-controlled"


class ReadinessInputError(Exception):
    """Raised for invalid --target-root input, never for target readiness."""


def _read_text_within_root(
    target_root_resolved: pathlib.Path, path: pathlib.Path
) -> Tuple[Optional[str], bool]:
    """Read `path` only if its resolved location remains inside
    `target_root_resolved` AND it is a file. Returns
    (text_or_None, escaped_root).

    Root containment is checked before existence or file-type, using
    `Path.resolve()` (non-strict: it follows every symlink it can and
    normalizes the remaining, possibly nonexistent, tail). This ordering
    matters: a candidate path can traverse a symlinked external directory
    whose terminal component does not exist at all, and that must still be
    detected and reported as an escape — it must never be silently treated
    as "just missing" only because `path.is_file()` would also say False
    for a component that simply does not exist. `escaped_root` is True
    only when `path` resolves outside the target root, regardless of
    whether it exists there; the file is never read in that case, and its
    content and resolved location are never returned."""
    try:
        resolved = path.resolve()
    except OSError:
        return None, False
    try:
        resolved.relative_to(target_root_resolved)
    except ValueError:
        return None, True
    if not resolved.is_file():
        return None, False
    try:
        return resolved.read_text(encoding="utf-8", errors="strict"), False
    except (OSError, UnicodeDecodeError):
        return None, False


def _find_linked_file(
    target_root_resolved: pathlib.Path, source_text: str, keywords: Tuple[str, ...]
) -> Tuple[Optional[Tuple[str, str]], bool]:
    """Return ((relative_path, content) or None, escaped).

    Scans every markdown-linked local target whose link path
    case-insensitively contains one of `keywords`, using the same
    fence-aware text view as marker parsing so a link appearing only
    inside a fenced code example is never discovered. If any such
    matching link resolves outside the target root (for example, via a
    symlink), that link is never read and `escaped` is True; in that case
    the first element is always None, regardless of whether another
    matching link would otherwise have resolved inside the target root, so
    a root escape can never be silently shadowed by a second, valid link.
    When no matching link escapes, returns (relative_path, content) for
    the first matching link that exists inside the target root and is
    non-empty, or (None, False) if none is found."""
    found: Optional[Tuple[str, str]] = None
    escaped_any = False
    for raw_target in _markdown_link_targets(source_text):
        link_target = raw_target.split("#", 1)[0].strip()
        if not link_target or link_target.startswith(("http://", "https://", "mailto:")):
            continue
        lowered = link_target.lower()
        if not any(keyword in lowered for keyword in keywords):
            continue
        text, escaped = _read_text_within_root(target_root_resolved, target_root_resolved / link_target)
        if escaped:
            escaped_any = True
            continue
        if found is None and text is not None and text.strip():
            found = (link_target, text)
    if escaped_any:
        return None, True
    return found, False


def _strip_hidden_readiness_markers(text: str) -> str:
    """Return a derived text view, used only for readiness-marker parsing,
    in which a canonical-looking marker line is blanked out whenever it is
    not itself a complete, self-contained HTML comment — i.e., whenever it
    is actually rendered as part of a larger, already-open outer HTML
    comment (one that opened on an earlier line, and/or whose content is
    more than just this single marker line).

    This purpose-specific scanner is deliberately separate from
    `_strip_link_inert_contexts`, which unconditionally removes every HTML
    comment and would incorrectly discard legitimate standalone markers
    too (readiness markers are themselves HTML comments).

    It reuses the same top-level HTML comment span detection as link
    discovery (`HTML_COMMENT_PATTERN`: the first later `-->` always closes
    a comment, exactly matching how a renderer resolves a `<!--` token
    that happens to appear inside an already-open comment — HTML comments
    do not nest). For each such span found, in order: if the span's
    content is *exactly* one canonical marker line (nothing before or
    after it within the same comment), it is a legitimate standalone
    declaration and is left unchanged, still visible to
    `READINESS_MARKER_PATTERN`. Otherwise — the span contains other text,
    another marker line, or extends unterminated to end of document — the
    entire span is blanked, so nothing inside it (including a marker-
    shaped line) can be discovered as a live declaration; blanked markers
    also never participate in duplicate or contradictory-value detection,
    since they are removed before `READINESS_MARKER_PATTERN.findall` ever
    sees them. This correctly handles an opener and closer on the same
    line, multiple ordinary comments, multiline comments, and an
    unterminated comment — it is a small, bounded, line-oriented rule, not
    a complete HTML or Markdown parser."""
    result: List[str] = []
    cursor = 0
    for match in HTML_COMMENT_PATTERN.finditer(text):
        result.append(text[cursor:match.start()])
        span = match.group(0)
        if READINESS_MARKER_PATTERN.fullmatch(span):
            result.append(span)
        else:
            result.append(" " * len(span))
        cursor = match.end()
    result.append(text[cursor:])
    return "".join(result)


def _parse_readiness_markers(text: str) -> Tuple[Dict[str, str], Set[str]]:
    """Parse every canonical `<!-- direct-agent-readiness:KEY=VALUE -->`
    marker line in `text`. Returns (resolved, contradictory_keys).

    `resolved` maps a key to its value only when every occurrence of that
    key in `text` agreed on the same value. A key that appears more than
    once with different values is never resolved (it cannot be trusted)
    and is instead reported in `contradictory_keys`, so a caller can
    distinguish "declared once, consistently" from "declared with
    conflicting values" from "not declared at all" (absent from both).
    This is purely structural: no natural-language parsing, negation
    handling, or fuzzy matching is performed. A marker inside a fenced
    Markdown code block (backtick or tilde, closed or left unterminated to
    end of document) is ignored — fenced content is illustrative example
    text, not a live declaration. A marker that is not itself a complete,
    self-contained HTML comment — because it is actually nested inside a
    larger, already-open outer HTML comment — is likewise ignored (see
    `_strip_hidden_readiness_markers`); only fenced-block stripping is
    applied before that check, never the link-discovery inert-context
    stripper, which would remove every comment including legitimate
    standalone markers."""
    unfenced_text = _strip_fenced_code_blocks(text)
    visible_text = _strip_hidden_readiness_markers(unfenced_text)
    occurrences: Dict[str, Set[str]] = {}
    for key, value in READINESS_MARKER_PATTERN.findall(visible_text):
        occurrences.setdefault(key, set()).add(value)
    resolved: Dict[str, str] = {}
    contradictory_keys: Set[str] = set()
    for key, values in occurrences.items():
        if len(values) == 1:
            resolved[key] = next(iter(values))
        else:
            contradictory_keys.add(key)
    return resolved, contradictory_keys


def _resolve_git_executable() -> Optional[str]:
    """Resolve `git` using only PATH's absolute entries, or `None` if it
    cannot be resolved that way.

    A bare `"git"` argv[0] is searched for by the operating system: on
    POSIX, a `.` or empty `PATH` entry makes that search include the
    process's current directory; on Windows, `CreateProcess` searches the
    current directory before `PATH` regardless of its content. Either way,
    a file literally named `git`/`git.exe` committed inside the target
    repository can run instead of the real Git whenever this program's own
    working directory is inside that target. Resolving to an absolute path
    up front and using it as argv[0] needs no further search.

    This performs its own bounded, read-only directory scan (`os.scandir`
    is never called; only `os.path.isfile`/`os.access` probe fixed,
    already-absolute candidate paths) using only `os`, so this file's
    write-behavior check never has to reason about a copy/move/remove
    helper module's other, mutating functions at all.
    """
    search_path = os.environ.get("PATH") or os.defpath
    names = ("git.exe", "git") if os.name == "nt" else ("git",)
    for entry in search_path.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        for name in names:
            candidate = os.path.join(entry, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def _run_readonly_git(target_root_resolved: pathlib.Path, *args: str) -> Optional[bytes]:
    """Run one fixed-argument, non-shell, network-free, read-only Git
    subcommand against `target_root_resolved`, returning its raw stdout
    bytes, or `None` if Git failed, timed out, or could not be invoked at
    all.

    `GIT_*`-prefixed environment variables (most notably `GIT_DIR` and
    `GIT_WORK_TREE`) override Git's own repository/work-tree discovery and
    take priority over `-C <root>` -- if this process inherited them (for
    example, invoked from inside a Git hook), Git would report the
    inherited repository's location instead of discovering (or correctly
    failing to discover) one at `target_root_resolved`. They are stripped
    from this subprocess call's environment so its result depends only on
    `target_root_resolved` itself.
    """
    git_executable = _resolve_git_executable()
    if git_executable is None:
        return None
    clean_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        completed = subprocess.run(
            [git_executable, "-C", str(target_root_resolved), *args],
            capture_output=True, timeout=10, env=clean_env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def _decode_git_path(raw: bytes) -> str:
    """Decode filesystem path bytes from Git with the platform's filename
    error handler (`surrogateescape` on POSIX) rather than a locale's
    preferred encoding: a non-ASCII path can otherwise raise an uncaught
    `UnicodeDecodeError` under an ASCII/POSIX locale, crashing the checker
    with a traceback instead of yielding a readiness report."""
    return os.fsdecode(raw)


def _worktree_root_is_registered(fields: List[bytes], target_root_resolved: pathlib.Path) -> bool:
    """Field-scanning body for the NUL-delimited `worktree list -z` output:
    find a `worktree <path>` field whose path resolves to exactly
    `target_root_resolved`."""
    for field in fields:
        if not field.startswith(b"worktree "):
            continue
        path_bytes = field[len(b"worktree "):]
        if not path_bytes:
            continue
        try:
            candidate = pathlib.Path(_decode_git_path(path_bytes)).resolve()
        except OSError:
            continue
        if candidate == target_root_resolved:
            return True
    return False


def _target_is_git_repository(target_root_resolved: pathlib.Path) -> bool:
    """Positively verify that `target_root_resolved` is itself the
    registered root of an actual, distinct Git repository or worktree,
    using one fixed-argument, non-shell, network-free, read-only Git
    subcommand -- `git -C <root> worktree list --porcelain -z` -- or, only
    if that exact call fails, the registration check in
    `_target_is_registered_without_nul_records`.

    Mere existence of a `.git` entry is not sufficient: a copied,
    incomplete, or damaged directory can contain an empty `.git` directory
    (or a `.git` file pointing at a nonexistent gitdir) that Git itself
    rejects, and this call fails for all such cases. `worktree list`
    enumerates every worktree Git considers genuinely *registered* for
    whatever repository `target_root_resolved` resolves into -- always
    including the main working tree, and, for a linked worktree, only the
    paths Git's own administrative records (not this program) recognize as
    registered. `target_root_resolved` must appear as one of those listed
    paths:

    * a directory merely *nested inside* another repository is rejected,
      since only that repository's own root(s) are listed, never a
      subdirectory;
    * a directory holding a linked worktree's `.git` *file* copied
      verbatim (while the original worktree still exists) is rejected,
      since Git resolves the copy's gitfile to the original's live
      administrative directory and lists only the original's own
      registered path -- the copy's own path is never among the listed
      worktrees, even though it would satisfy a bare `--show-toplevel`
      check.

    `-z` NUL-delimits every field and worktree record instead of using
    newlines, so a registered path containing a literal newline is parsed
    unambiguously rather than needing ad hoc newline-stripping. `-z` on
    `worktree list --porcelain` is not universally available, though: it
    was added in Git 2.36, and an older Git still commonly deployed (for
    example, Ubuntu 22.04's default `apt` package is 2.34.1 -- confirmed
    in practice, not hypothetically) rejects the unrecognized option and
    fails the whole call. `_run_readonly_git` returns `None` for that
    failure exactly as it would for "genuinely not a Git repository" or
    any other failure, so the two are indistinguishable from its return
    value alone.

    Rather than trying to tell those causes apart, any failure of the
    `-z` form is followed by `_target_is_registered_without_nul_records`,
    which never parses newline-delimited worktree records: a registered
    path may itself contain a newline followed by a forged `worktree
    <path>` field, so that output cannot carry this identity guarantee.
    The fallback accepts only a main work tree, verified through one
    `rev-parse` call, and refuses linked worktrees; it fails for a
    directory that genuinely is not a repository for the same reasons.
    """
    raw = _run_readonly_git(target_root_resolved, "worktree", "list", "--porcelain", "-z")
    if raw is not None:
        return _worktree_root_is_registered(raw.split(b"\x00"), target_root_resolved)
    return _target_is_registered_without_nul_records(target_root_resolved)


def _target_is_registered_without_nul_records(target_root_resolved: pathlib.Path) -> bool:
    """Fallback for Git without `worktree list -z` (before 2.36).

    Newline-delimited `worktree list` output is never parsed here: a
    registered path may itself contain a newline followed by a forged
    `worktree <path>` record. Instead Git reports, one per line, the work
    tree it resolves for the target, that work tree's administrative
    directory, and the repository's common directory. A newline inside any
    of the three changes the line count, so such output is refused as
    ambiguous instead of being guessed at.

    * The resolved work tree must be the target itself, which rejects a
      directory merely nested inside a repository.
    * The administrative and common directories must both be the target's
      own `.git` directory, which is true only for a main work tree whose
      repository lives inside it. A linked worktree, a repository whose Git
      directory lives elsewhere (`--separate-git-dir`, a submodule), and any
      copy of those are refused in this mode: proving such a target is not
      an unregistered copy would mean reading Git metadata outside the
      target root from this program's own code, which the readiness
      contract forbids. Only Git reads that metadata.
    """
    raw = _run_readonly_git(
        target_root_resolved, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--git-common-dir"
    )
    if raw is None:
        return False
    lines = raw.split(b"\n")
    if len(lines) != 4 or lines[3] != b"" or not all(lines[:3]):
        return False
    try:
        toplevel = pathlib.Path(_decode_git_path(lines[0])).resolve()
        git_dir = pathlib.Path(_decode_git_path(lines[1])).resolve()
        common_dir = (target_root_resolved / _decode_git_path(lines[2])).resolve()
    except OSError:
        return False
    own_git_dir = (target_root_resolved / ".git").resolve()
    return toplevel == target_root_resolved and git_dir == own_git_dir and common_dir == own_git_dir


def check_target_readiness(target_root: pathlib.Path) -> dict:
    if not target_root.exists():
        raise ReadinessInputError("--target-root does not exist")
    if not target_root.is_dir():
        raise ReadinessInputError("--target-root is not a directory")
    try:
        target_root_resolved = target_root.resolve()
    except OSError as exc:
        raise ReadinessInputError(f"--target-root could not be resolved: {exc}") from exc

    diagnostics: List[str] = []
    checks: Dict[str, bool] = {}

    is_git_repo = _target_is_git_repository(target_root_resolved)
    checks["target_is_git_repository"] = is_git_repo
    if not is_git_repo:
        diagnostics.append("target-root is not a Git repository")

    has_root_escape = False

    entry_texts: Dict[str, Optional[str]] = {}
    for key, filename in ENTRY_FILES.items():
        text, escaped = _read_text_within_root(target_root_resolved, target_root_resolved / filename)
        entry_texts[key] = text
        if escaped:
            has_root_escape = True
            diagnostics.append(
                f"{filename} resolves outside target-root (for example, via a symlink) and was not read"
            )

    claude_entry_present = bool(entry_texts["claude"]) and bool(entry_texts["claude"].strip())
    codex_entry_present = bool(entry_texts["codex"]) and bool(entry_texts["codex"].strip())
    checks["claude_entry_present"] = claude_entry_present
    checks["codex_entry_present"] = codex_entry_present
    checks["agent_entry_points_present"] = claude_entry_present or codex_entry_present
    if not checks["agent_entry_points_present"]:
        diagnostics.append(
            f"no supported agent entry point found: neither {ENTRY_FILES['claude']} nor "
            f"{ENTRY_FILES['codex']} is present and non-empty at target-root"
        )

    rule_text, rule_escaped = _read_text_within_root(target_root_resolved, target_root_resolved / RULE_ENTRY_FILENAME)
    if rule_escaped:
        has_root_escape = True
        diagnostics.append(
            f"{RULE_ENTRY_FILENAME} resolves outside target-root (for example, via a symlink) and was "
            f"not read"
        )
    rule_present = rule_text is not None and bool(rule_text.strip())
    checks["authoritative_rule_entry_present"] = rule_present
    if not rule_present:
        diagnostics.append(f"{RULE_ENTRY_FILENAME} is missing or empty at target-root")

    claude_rule_referenced = (
        claude_entry_present and rule_present and _references_rule_entry(entry_texts["claude"])
    )
    codex_rule_referenced = (
        codex_entry_present and rule_present and _references_rule_entry(entry_texts["codex"])
    )
    checks["claude_rule_entry_referenced"] = claude_rule_referenced
    checks["codex_rule_entry_referenced"] = codex_rule_referenced
    if claude_entry_present and not claude_rule_referenced:
        diagnostics.append(f"{ENTRY_FILES['claude']} does not reference {RULE_ENTRY_FILENAME}")
    if codex_entry_present and not codex_rule_referenced:
        diagnostics.append(f"{ENTRY_FILES['codex']} does not reference {RULE_ENTRY_FILENAME}")
    referenced = True
    if claude_entry_present and not claude_rule_referenced:
        referenced = False
    if codex_entry_present and not codex_rule_referenced:
        referenced = False
    if not checks["agent_entry_points_present"]:
        referenced = False
    checks["rule_entry_referenced_by_entry_points"] = referenced

    safety_link, safety_escaped = (
        _find_linked_file(target_root_resolved, rule_text, SAFETY_LINK_KEYWORDS) if rule_text else (None, False)
    )
    checks["safety_boundaries_declared"] = safety_link is not None
    if safety_escaped:
        has_root_escape = True
        diagnostics.append(
            f"{RULE_ENTRY_FILENAME} links to a safety/security-boundary document that resolves outside "
            f"target-root (for example, via a symlink) and was not read"
        )
    elif safety_link is None:
        diagnostics.append(
            f"{RULE_ENTRY_FILENAME} does not link to a discoverable, non-empty safety/security-boundary "
            f"document inside target-root"
        )

    validation_link, validation_escaped = (
        _find_linked_file(target_root_resolved, rule_text, VALIDATION_LINK_KEYWORDS) if rule_text else (None, False)
    )
    validation_text = validation_link[1] if validation_link else None
    validation_markers, validation_contradictory = (
        _parse_readiness_markers(validation_text) if validation_text is not None else ({}, set())
    )

    focused_declared = validation_markers.get(FOCUSED_VALIDATION_KEY) == AFFIRMATIVE_TRUE
    checks["focused_validation_declared"] = focused_declared
    if validation_escaped:
        has_root_escape = True
        diagnostics.append(
            f"{RULE_ENTRY_FILENAME} links to a validation document that resolves outside target-root "
            f"(for example, via a symlink) and was not read"
        )
    elif FOCUSED_VALIDATION_KEY in validation_contradictory:
        diagnostics.append(
            f"the linked validation document declares conflicting values for the "
            f"'{FOCUSED_VALIDATION_KEY}' marker"
        )
    elif not focused_declared:
        diagnostics.append(
            f"the linked validation document does not declare an affirmative "
            f"'<!-- direct-agent-readiness:{FOCUSED_VALIDATION_KEY}={AFFIRMATIVE_TRUE} -->' marker"
        )

    broad_declared = validation_markers.get(BROAD_VALIDATION_KEY) in BROAD_VALIDATION_VALID_VALUES
    checks["broad_validation_declared"] = broad_declared
    if not validation_escaped:
        if BROAD_VALIDATION_KEY in validation_contradictory:
            diagnostics.append(
                f"the linked validation document declares conflicting values for the "
                f"'{BROAD_VALIDATION_KEY}' marker"
            )
        elif not broad_declared:
            diagnostics.append(
                f"the linked validation document does not declare a "
                f"'<!-- direct-agent-readiness:{BROAD_VALIDATION_KEY}=VALUE -->' marker with one of "
                f"{sorted(BROAD_VALIDATION_VALID_VALUES)}"
            )

    delivery_link, delivery_escaped = (
        _find_linked_file(target_root_resolved, rule_text, DELIVERY_LINK_KEYWORDS) if rule_text else (None, False)
    )
    delivery_text = delivery_link[1] if delivery_link else None
    delivery_markers, delivery_contradictory = (
        _parse_readiness_markers(delivery_text) if delivery_text is not None else ({}, set())
    )

    ready_approval_declared = delivery_markers.get(READY_APPROVAL_KEY) == APPROVAL_USER_CONTROLLED
    merge_approval_declared = delivery_markers.get(MERGE_APPROVAL_KEY) == APPROVAL_USER_CONTROLLED
    high_risk_declared = ready_approval_declared and merge_approval_declared
    checks["high_risk_approval_declared"] = high_risk_declared
    if delivery_escaped:
        has_root_escape = True
        diagnostics.append(
            f"{RULE_ENTRY_FILENAME} links to a delivery document that resolves outside target-root (for "
            f"example, via a symlink) and was not read"
        )
    else:
        if {READY_APPROVAL_KEY, MERGE_APPROVAL_KEY} & delivery_contradictory:
            diagnostics.append(
                "the linked delivery document declares conflicting values for the "
                f"'{READY_APPROVAL_KEY}' or '{MERGE_APPROVAL_KEY}' marker"
            )
        if not ready_approval_declared and READY_APPROVAL_KEY not in delivery_contradictory:
            diagnostics.append(
                f"the linked delivery document does not declare "
                f"'<!-- direct-agent-readiness:{READY_APPROVAL_KEY}={APPROVAL_USER_CONTROLLED} -->'"
            )
        if not merge_approval_declared and MERGE_APPROVAL_KEY not in delivery_contradictory:
            diagnostics.append(
                f"the linked delivery document does not declare "
                f"'<!-- direct-agent-readiness:{MERGE_APPROVAL_KEY}={APPROVAL_USER_CONTROLLED} -->'"
            )

    inspected_texts: List[str] = [t for t in entry_texts.values() if t]
    if rule_text:
        inspected_texts.append(rule_text)
    for linked in (safety_link, validation_link, delivery_link):
        if linked is not None:
            inspected_texts.append(linked[1])
    has_placeholder = any(PLACEHOLDER_PATTERN.search(text) for text in inspected_texts)
    checks["no_unresolved_placeholders"] = not has_placeholder
    if has_placeholder:
        diagnostics.append("one or more inspected files contain an unresolved {{PLACEHOLDER}} token")

    contradictory = False
    if entry_texts["claude"] and entry_texts["codex"]:
        claude_rule_like = _live_top_level_rule_references(entry_texts["claude"])
        codex_rule_like = _live_top_level_rule_references(entry_texts["codex"])
        if claude_rule_like and codex_rule_like and claude_rule_like != codex_rule_like:
            contradictory = True
            diagnostics.append(
                f"{ENTRY_FILES['claude']} and {ENTRY_FILES['codex']} reference different top-level rule "
                f"files"
            )
    checks["no_contradictory_authority"] = not contradictory

    # A symlink escape is treated as fail-closed for the whole target,
    # even when the other agent's entry point is otherwise intact: an
    # unexpected root-escaping symlink is itself an anomaly worth
    # blocking on, not a partial, silently-tolerated failure.
    checks["no_root_escaping_symlinks"] = not has_root_escape

    # Shared mandatory requirements every agent-specific readiness result
    # depends on, excluding the per-adapter presence/reference fields
    # (which are evaluated per agent below rather than required for both
    # agents at once).
    per_adapter_keys = {
        "claude_entry_present", "codex_entry_present",
        "claude_rule_entry_referenced", "codex_rule_entry_referenced",
    }
    shared_ready = all(value for key, value in checks.items() if key not in per_adapter_keys)

    claude_ready = claude_entry_present and claude_rule_referenced and shared_ready
    codex_ready = codex_entry_present and codex_rule_referenced and shared_ready

    ready = shared_ready
    return {
        "$schema": SCHEMA_REF,
        "schema_version": SCHEMA_VERSION,
        "mode": MODE,
        "operation": OPERATION,
        "target_root": str(target_root),
        "checks": checks,
        "claude_ready": claude_ready,
        "codex_ready": codex_ready,
        "result": "READY" if ready else "NOT_READY",
        "diagnostics": diagnostics,
        "read_only": True,
        "target_access_performed": True,
        "writes_performed": False,
    }


def render_report(report: dict) -> str:
    # Target paths on POSIX may contain non-UTF-8 bytes.  Python represents
    # those bytes as surrogate code points; ensure_ascii=False would pass a
    # surrogate through to stdout and fail UTF-8 encoding.  ASCII-only JSON
    # escapes retain the exact surrogate representation and are valid UTF-8;
    # ordinary Unicode is restored unchanged by a JSON reader.
    return json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"


def _build_arg_parser() -> argparse.ArgumentParser:
    class _ReadinessArgumentParser(argparse.ArgumentParser):
        def error(self, message: str) -> None:
            self.print_usage(sys.stderr)
            self.exit(1, f"{self.prog}: error: {message}\n")

    parser = _ReadinessArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    # Not `required=True`: argparse's own missing-required-option handling
    # calls parser.error(), which prints usage and exits 2 before this
    # program's own invalid-input handling (exit 1) ever runs. Making the
    # option optional here and checking for None below keeps exactly one
    # exit-status contract for all invalid input, including a missing
    # --target-root.
    parser.add_argument("--target-root", required=False, default=None, type=pathlib.Path)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    if args.target_root is None:
        print("invalid input: --target-root is required", file=sys.stderr)
        return 1
    try:
        report = check_target_readiness(args.target_root)
    except ReadinessInputError as exc:
        print(f"invalid input: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(render_report(report))
    return 0 if report["result"] == "READY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
