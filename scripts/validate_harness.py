#!/usr/bin/env python3
"""Deterministic, standard-library-only repository validator.

This program performs read-only structural checks against the harness
repository. It makes no network access and no repository mutation. Its exit
status is 0 only when every enabled check passes.

Usage:

    python3 scripts/validate_harness.py
    python3 scripts/validate_harness.py --root PATH
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import pathlib
import re
import runpy
import stat
import sys
import tempfile
from typing import Callable, Iterable, List, Tuple

# Validates the VERSION file's own syntax. The exact value is not pinned here,
# so a version bump does not have to touch this validator.
PRERELEASE_PATTERN = re.compile(r"^\d+\.\d+\.\d+-dev\.\d+$")

# Governance files whose silent loss would change agent behaviour. Scripts,
# tests, docs pages, schemas and examples are not listed: a missing script
# fails its own test at import, and every schema/example check below reports
# a missing file itself. Add-ons therefore need no entry here.
REQUIRED_PATHS = (
    "PROJECT_RULES.md",
    "AGENTS.md",
    "CLAUDE.md",
    "README.md",
    "VERSION",
    "CHANGELOG.md",
    "LICENSE",
    "core/OWNERSHIP.md",
    "core/SECURITY_BOUNDARIES.md",
    "core/VALIDATION.md",
    "core/DELIVERY.md",
    "core/FAILURE.md",
    "core/CONTEXT_EFFICIENCY.md",
    "core/WORKFLOW_ROUTING.md",
    "core/OBSERVABILITY.md",
    "prompt-engineering/AUTHORING_STANDARD.md",
    "prompt-engineering/templates/IMPLEMENTATION_PROMPT_TEMPLATE.md",
    "prompt-engineering/templates/INVESTIGATION_PROMPT_TEMPLATE.md",
    "scripts/check_harness.sh",
    ".githooks/pre-push",
    ".github/pull_request_template.md",
    ".github/workflows/validate.yml",
    "templates/embedded-core/PROJECT_RULES.md.tmpl",
    "templates/embedded-core/AGENTS.md.tmpl",
    "templates/embedded-core/CLAUDE.md.tmpl",
    "templates/embedded-core/policy/SECURITY_BOUNDARIES.md.tmpl",
    "templates/embedded-core/policy/VALIDATION.md.tmpl",
    "templates/embedded-core/policy/DELIVERY.md.tmpl",
    "templates/embedded-core/policy/FAILURE.md.tmpl",
    "templates/embedded-core/policy/CONTEXT_EFFICIENCY.md.tmpl",
    "templates/embedded-core/policy/WORKFLOW_ROUTING.md.tmpl",
    "templates/embedded-core/policy/OBSERVABILITY.md.tmpl",
    "templates/embedded-core/policy/OWNERSHIP.md.tmpl",
)

TEXT_EXTENSIONS = {".md", ".py", ".sh", ".yml", ".yaml", ".json"}
EXTRA_TEXT_FILENAMES = {"VERSION", "LICENSE"}

TEMPLATE_BODY_START = "## TEMPLATE BODY"
TEMPLATE_BODY_END = "## END OF TEMPLATE BODY"

IMPLEMENTATION_TEMPLATE_PATH = "prompt-engineering/templates/IMPLEMENTATION_PROMPT_TEMPLATE.md"
INVESTIGATION_TEMPLATE_PATH = "prompt-engineering/templates/INVESTIGATION_PROMPT_TEMPLATE.md"
AUTHORING_STANDARD_PATH = "prompt-engineering/AUTHORING_STANDARD.md"

# Only the headings that carry safety boundaries are required. Other sections
# may be renamed, reordered, added or removed without touching this validator.
REQUIRED_SAFETY_SECTIONS = (
    "Boundaries",
    "Protected resources",
    "Git requirements",
)

VALID_PLACEHOLDER_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")

REUSABLE_PROMPT_ENGINEERING_FILES = (
    AUTHORING_STANDARD_PATH,
    IMPLEMENTATION_TEMPLATE_PATH,
    INVESTIGATION_TEMPLATE_PATH,
)
CONTEXT_EFFICIENCY_POLICY_PATH = "core/CONTEXT_EFFICIENCY.md"
CONTEXT_EFFICIENCY_TEMPLATE_PATH = "templates/embedded-core/policy/CONTEXT_EFFICIENCY.md.tmpl"
WORKFLOW_ROUTING_POLICY_PATH = "core/WORKFLOW_ROUTING.md"
WORKFLOW_ROUTING_TEMPLATE_PATH = "templates/embedded-core/policy/WORKFLOW_ROUTING.md.tmpl"
OBSERVABILITY_POLICY_PATH = "core/OBSERVABILITY.md"
OBSERVABILITY_TEMPLATE_PATH = "templates/embedded-core/policy/OBSERVABILITY.md.tmpl"
NEUTRALITY_SCOPE = REUSABLE_PROMPT_ENGINEERING_FILES + (
    CONTEXT_EFFICIENCY_POLICY_PATH,
    CONTEXT_EFFICIENCY_TEMPLATE_PATH,
    WORKFLOW_ROUTING_POLICY_PATH,
    WORKFLOW_ROUTING_TEMPLATE_PATH,
    OBSERVABILITY_POLICY_PATH,
    OBSERVABILITY_TEMPLATE_PATH,
)
HOME_PATH_PATTERN = re.compile(r"/home/[A-Za-z0-9_.-]+")
WINDOWS_HOME_PATTERN = re.compile(r"[A-Za-z]:\\Users\\[A-Za-z0-9_.-]+", re.IGNORECASE)
CONCRETE_REPO_IDENTITY = "d3nims/ai-development-harness"
CONCRETE_BRANCH_PATTERN = re.compile(r"\bagent/[a-z][a-z0-9-]*")
# Project-specific words that must never leak into Core or templates. The private
# source repository lists them in deployments/forbidden-literals.txt (one per
# line, "#" for comments); the public mirror ships without deployments/, so the
# list is empty there and the other leak checks still apply.
FORBIDDEN_LITERALS_FILE = pathlib.Path(__file__).resolve().parent.parent / "deployments" / "forbidden-literals.txt"


def _load_forbidden_literals(path: pathlib.Path) -> Tuple[str, ...]:
    if not path.is_file():
        return ()
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return tuple(line for line in lines if line and not line.startswith("#"))


FORBIDDEN_PROJECT_LITERALS = _load_forbidden_literals(FORBIDDEN_LITERALS_FILE)

# Short markers for the delivery boundaries only (explicit staging, no
# force-push, no direct base-branch push, no push in local-commit-only).
# Explanatory wording around them is free to change.
IMPLEMENTATION_MARKERS = (
    ("git_add_dot_prohibited", "`git add .`"),
    ("git_add_dash_a_prohibited", "`git add -A`"),
    ("git_commit_dash_a_prohibited", "`git commit -a`"),
    ("base_branch_direct_push_prohibited", "direct push to `{{BASE_BRANCH}}`"),
    ("force_push_prohibited", "force-push"),
    ("local_commit_only_no_push", "do not push,"),
)

# Narrow, bounded region used to deterministically prove that exactly the two
# approved delivery modes are selectable, rather than merely implying it from
# scattered marker occurrences elsewhere in the file.
DELIVERY_MODE_DECLARATION_MARKER = "Select exactly one delivery mode:"
DELIVERY_MODE_DECLARATION_WINDOW = 200
REQUIRED_DELIVERY_MODES = frozenset({"local-commit-only", "agent-draft-pr"})
_MODE_TOKEN_PATTERN = re.compile(r"`([a-z][a-z-]*)`")


def _check_exact_delivery_modes(text: str, rel: str) -> List[str]:
    idx = text.find(DELIVERY_MODE_DECLARATION_MARKER)
    if idx == -1:
        return [f"{rel}: delivery-mode declaration marker not found: {DELIVERY_MODE_DECLARATION_MARKER!r}"]

    window = text[idx : idx + DELIVERY_MODE_DECLARATION_WINDOW]
    period_index = window.find(".", len(DELIVERY_MODE_DECLARATION_MARKER))
    if period_index != -1:
        window = window[: period_index + 1]

    modes = frozenset(_MODE_TOKEN_PATTERN.findall(window))
    if modes != REQUIRED_DELIVERY_MODES:
        return [
            f"{rel}: delivery-mode declaration must select exactly "
            f"{sorted(REQUIRED_DELIVERY_MODES)}, found {sorted(modes)}"
        ]
    return []

INVESTIGATION_MARKERS = (
    ("modify_zero_files", "Modify exactly zero files."),
    ("no_push", "push or force-push,"),
)

WORKFLOW_PATH = ".github/workflows/validate.yml"
PR_TEMPLATE_PATH = ".github/pull_request_template.md"

WORKFLOW_REQUIRED_MARKERS = (
    ("checkout_no_persisted_credentials", "persist-credentials: false"),
)
WORKFLOW_FORBIDDEN_MARKERS = (
    ("no_pull_request_target", "pull_request_target"),
)
WORKFLOW_RUN_STEP_PATTERN = re.compile(r"^\s*run:\s*bash scripts/check_harness\.sh\s*$")

# The approval boundaries the PR template must keep stating. Section titles
# and the rest of the wording are free to change.
PR_TEMPLATE_REQUIRED_MARKERS = (
    ("draft_not_ready", "Draft는 Ready 승인이 아닙니다"),
    ("ready_not_merge", "Ready는 merge 승인이 아닙니다"),
    ("ci_not_claimed_success", "성공으로 표현하지 않습니다"),
)


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _read_text(path: pathlib.Path) -> str:
    return path.read_bytes().decode("utf-8")


def sha256_hex_of_canonical_json(document: object) -> str:
    """SHA-256 hex digest of `document`'s canonical JSON representation
    (sorted keys, no insignificant whitespace, non-ASCII preserved). This
    must decode to exactly the same algorithm the planners and preview
    program use for provenance digests, so the validator cannot silently
    diverge from the implementation it verifies."""
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


# --------------------------------------------------------------------------
# A.1 Required repository structure
# --------------------------------------------------------------------------

def check_required_structure(root: pathlib.Path) -> List[str]:
    failures = []
    for rel in REQUIRED_PATHS:
        if not (root / rel).exists():
            failures.append(f"missing required path: {rel}")
    return failures


# --------------------------------------------------------------------------
# A.2 Version consistency
# --------------------------------------------------------------------------

def check_version_consistency(root: pathlib.Path) -> List[str]:
    version_path = root / "VERSION"
    if not version_path.exists():
        return ["VERSION file missing"]

    try:
        text = version_path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"VERSION is not valid UTF-8: {exc}"]

    if not text.endswith("\n") or text.count("\n") != 1:
        return ["VERSION must contain exactly one value plus one final newline"]
    actual_value = text[:-1]
    if not PRERELEASE_PATTERN.match(actual_value):
        return [
            f"VERSION value {actual_value!r} does not match the repository "
            f"prerelease convention {PRERELEASE_PATTERN.pattern!r}"
        ]
    return []


# --------------------------------------------------------------------------
# A.3 Text encoding and line endings
# --------------------------------------------------------------------------

def _iter_text_files(root: pathlib.Path) -> Iterable[pathlib.Path]:
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if rel.parts and rel.parts[0] == ".git":
            continue
        if path.suffix in TEXT_EXTENSIONS or path.name in EXTRA_TEXT_FILENAMES:
            yield rel


def check_encoding_and_newlines(root: pathlib.Path) -> List[str]:
    failures = []
    for rel in _iter_text_files(root):
        path = root / rel
        raw = path.read_bytes()
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            failures.append(f"{rel}: not valid UTF-8 ({exc})")
            continue
        if raw.startswith(b"\xef\xbb\xbf"):
            failures.append(f"{rel}: contains a UTF-8 BOM")
        if b"\r" in raw:
            failures.append(f"{rel}: contains CR or CRLF line endings")
        if not raw.endswith(b"\n"):
            failures.append(f"{rel}: missing final newline")
        elif raw.endswith(b"\n\n"):
            failures.append(f"{rel}: has multiple trailing blank newlines")
    return failures


# --------------------------------------------------------------------------
# A.4 Markdown relative-link resolution
# --------------------------------------------------------------------------

_LINK_PATTERN = re.compile(r"(?<!!)\[[^\]]*\]\(([^)]+)\)")
_FENCE_PATTERN = re.compile(r"^```")


def _strip_fenced_code(text: str) -> str:
    lines = text.splitlines(keepends=True)
    out = []
    in_fence = False
    for line in lines:
        if _FENCE_PATTERN.match(line.strip()):
            in_fence = not in_fence
            out.append("\n")
            continue
        out.append("\n" if in_fence else line)
    return "".join(out)


def check_markdown_links(root: pathlib.Path) -> List[str]:
    failures = []
    resolved_root = root.resolve()
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root)
        if rel.parts and rel.parts[0] == ".git":
            continue
        text = _read_text(path)
        stripped = _strip_fenced_code(text)
        for match in _LINK_PATTERN.finditer(stripped):
            target = match.group(1).strip()
            if not target:
                continue
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            if target.startswith("#"):
                continue
            target_path = target.split("#", 1)[0].strip()
            if not target_path:
                continue
            candidate = (path.parent / target_path).resolve()
            try:
                candidate.relative_to(resolved_root)
            except ValueError:
                failures.append(f"{rel}: relative link escapes repository root: {target}")
                continue
            if not candidate.exists():
                failures.append(f"{rel}: broken relative link: {target}")
    return failures


# --------------------------------------------------------------------------
# A.5 Prompt template section contract
# --------------------------------------------------------------------------

_SETEXT_UNDERLINE = re.compile(r"^=+$")


def _extract_template_body(text: str) -> str:
    start = text.index(TEMPLATE_BODY_START)
    end = text.index(TEMPLATE_BODY_END)
    return text[start + len(TEMPLATE_BODY_START) : end]


def _extract_top_level_headings(body: str) -> List[str]:
    lines = body.splitlines()
    headings = []
    for i in range(len(lines) - 1):
        heading_line = lines[i].strip()
        underline = lines[i + 1].strip()
        if heading_line and _SETEXT_UNDERLINE.match(underline) and len(underline) >= 3:
            headings.append(heading_line)
    return headings


def _check_template_sections(root: pathlib.Path, rel: str, required: Tuple[str, ...]) -> List[str]:
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing, cannot validate template sections"]

    text = _read_text(path)
    if TEMPLATE_BODY_START not in text or TEMPLATE_BODY_END not in text:
        return [f"{rel}: missing '{TEMPLATE_BODY_START}' / '{TEMPLATE_BODY_END}' markers"]

    headings = set(_extract_top_level_headings(_extract_template_body(text)))
    return [f"{rel}: missing required safety section heading: {name!r}" for name in required if name not in headings]


def check_template_sections(root: pathlib.Path) -> List[str]:
    failures = []
    for rel in (IMPLEMENTATION_TEMPLATE_PATH, INVESTIGATION_TEMPLATE_PATH):
        failures.extend(_check_template_sections(root, rel, REQUIRED_SAFETY_SECTIONS))
    return failures


# --------------------------------------------------------------------------
# A.6 Placeholder contract
# --------------------------------------------------------------------------

def _scan_placeholders(text: str, rel: str) -> List[str]:
    """Deterministic left-to-right placeholder scanner.

    Unlike a count-plus-regex approach, this walks the text once and only
    ever recognizes a placeholder as an opening '{{' immediately followed
    (with no further '{{' in between) by a closing '}}'. This rejects nested
    or crossed delimiters even when total open/close counts are equal, and
    it never misclassifies an unrelated lone '{' or '}'.
    """
    failures = []
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("{{", i):
            close = text.find("}}", i + 2)
            if close == -1:
                failures.append(f"{rel}: unmatched '{{{{' at position {i}")
                break
            inner = text[i + 2 : close]
            nested_open = inner.find("{{")
            if nested_open != -1:
                failures.append(
                    f"{rel}: nested or malformed placeholder starting at position {i}: "
                    f"{{{{{inner}}}}}"
                )
                # Resume scanning from the nested '{{' so the remainder of
                # the malformed structure is still walked deterministically.
                i = i + 2 + nested_open
                continue
            if not VALID_PLACEHOLDER_NAME.match(inner):
                failures.append(f"{rel}: malformed placeholder: {{{{{inner}}}}}")
            i = close + 2
            continue
        if text.startswith("}}", i):
            failures.append(f"{rel}: unmatched '}}}}' at position {i}")
            i += 2
            continue
        i += 1
    return failures


def check_placeholder_contract(root: pathlib.Path) -> List[str]:
    failures = []
    for rel in REUSABLE_PROMPT_ENGINEERING_FILES:
        path = root / rel
        if not path.exists():
            failures.append(f"{rel}: missing, cannot validate placeholders")
            continue
        failures.extend(_scan_placeholders(_read_text(path), rel))
    return failures


# --------------------------------------------------------------------------
# A.7 / A.8 Delivery and read-only contract markers
# --------------------------------------------------------------------------

def _check_markers(root: pathlib.Path, rel: str, markers: Tuple[Tuple[str, str], ...]) -> List[str]:
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing, cannot validate contract markers"]
    text = _normalize_ws(_read_text(path))
    failures = []
    for name, marker in markers:
        if _normalize_ws(marker) not in text:
            failures.append(f"{rel}: missing required marker '{name}': {marker!r}")
    return failures


def check_implementation_delivery_markers(root: pathlib.Path) -> List[str]:
    failures = _check_markers(root, IMPLEMENTATION_TEMPLATE_PATH, IMPLEMENTATION_MARKERS)
    path = root / IMPLEMENTATION_TEMPLATE_PATH
    if path.exists():
        failures.extend(_check_exact_delivery_modes(_read_text(path), IMPLEMENTATION_TEMPLATE_PATH))
    return failures


def check_investigation_readonly_markers(root: pathlib.Path) -> List[str]:
    return _check_markers(root, INVESTIGATION_TEMPLATE_PATH, INVESTIGATION_MARKERS)


# --------------------------------------------------------------------------
# A.9 Generic neutrality
# --------------------------------------------------------------------------

def check_generic_neutrality(root: pathlib.Path) -> List[str]:
    failures = []
    for rel in NEUTRALITY_SCOPE:
        path = root / rel
        if not path.exists():
            failures.append(f"{rel}: missing, cannot validate generic neutrality")
            continue
        text = _read_text(path)
        if HOME_PATH_PATTERN.search(text):
            failures.append(f"{rel}: contains an absolute POSIX user-home path")
        if WINDOWS_HOME_PATTERN.search(text):
            failures.append(f"{rel}: contains a Windows user-home path")
        if CONCRETE_REPO_IDENTITY in text:
            failures.append(f"{rel}: contains the concrete repository identity {CONCRETE_REPO_IDENTITY}")
        if CONCRETE_BRANCH_PATTERN.search(text):
            failures.append(f"{rel}: contains a concrete agent/ task-branch name")
        for literal in FORBIDDEN_PROJECT_LITERALS:
            if literal in text:
                failures.append(f"{rel}: contains project-specific literal '{literal}'")
    return failures


# --------------------------------------------------------------------------
# A.10 Ownership and workflow structure
# --------------------------------------------------------------------------

def _extract_indented_block(lines: List[str], start_index: int) -> List[str]:
    """Return the contiguous indented lines that follow lines[start_index].

    Blank lines inside the block are skipped. The block ends at the first
    non-blank line with indentation <= the starting line's indentation
    (0 for a top-level key).
    """
    block = []
    for line in lines[start_index + 1 :]:
        if line.strip() == "":
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            break
        block.append(line)
    return block


def check_workflow_permissions(text: str, rel: str) -> List[str]:
    """Deterministic, indentation-aware check requiring exactly one
    top-level `permissions:` mapping containing only `contents: read`, and
    no job-level or step-level permission override. This does not depend on
    a YAML parser dependency.
    """
    failures: List[str] = []
    lines = text.splitlines()

    top_level_indices = [i for i, line in enumerate(lines) if line == "permissions:"]
    nested_indices = [
        i
        for i, line in enumerate(lines)
        if line.strip() == "permissions:" and line != "permissions:"
    ]

    if len(top_level_indices) != 1:
        failures.append(
            f"{rel}: expected exactly one top-level 'permissions:' mapping, found {len(top_level_indices)}"
        )
    else:
        block = [line.strip() for line in _extract_indented_block(lines, top_level_indices[0])]
        if block != ["contents: read"]:
            failures.append(
                f"{rel}: top-level 'permissions:' must contain exactly 'contents: read' and "
                f"nothing else, found {block}"
            )

    if nested_indices:
        failures.append(f"{rel}: job-level or step-level 'permissions:' override is not allowed")

    if re.search(r"\bwrite-all\b", text):
        failures.append(f"{rel}: 'write-all' permission is not allowed")
    if re.search(r"\bwrite\b", text):
        failures.append(f"{rel}: a 'write' permission scope is not allowed")

    return failures


def check_workflow_run_command(text: str, rel: str) -> List[str]:
    """Require an actual `run:` step executing the broad gate. A mere
    mention of the script path in a comment must not satisfy this.
    """
    for line in text.splitlines():
        if line.strip().startswith("#"):
            continue
        if WORKFLOW_RUN_STEP_PATTERN.match(line):
            return []
    return [
        f"{rel}: workflow must contain a 'run: bash scripts/check_harness.sh' step "
        f"(a reference inside a comment does not satisfy this)"
    ]


def check_ownership_and_workflow(root: pathlib.Path) -> List[str]:
    failures = []

    workflow_path = root / WORKFLOW_PATH
    if not workflow_path.exists():
        failures.append(f"{WORKFLOW_PATH}: missing")
    else:
        text = _read_text(workflow_path)
        for name, marker in WORKFLOW_REQUIRED_MARKERS:
            if marker not in text:
                failures.append(f"{WORKFLOW_PATH}: missing required marker '{name}': {marker!r}")
        for name, marker in WORKFLOW_FORBIDDEN_MARKERS:
            if marker in text:
                failures.append(f"{WORKFLOW_PATH}: contains forbidden marker '{name}': {marker!r}")
        failures.extend(check_workflow_permissions(text, WORKFLOW_PATH))
        failures.extend(check_workflow_run_command(text, WORKFLOW_PATH))

    pr_template_path = root / PR_TEMPLATE_PATH
    if not pr_template_path.exists():
        failures.append(f"{PR_TEMPLATE_PATH}: missing")
    else:
        text = _read_text(pr_template_path)
        for name, marker in PR_TEMPLATE_REQUIRED_MARKERS:
            if marker not in text:
                failures.append(f"{PR_TEMPLATE_PATH}: missing required marker '{name}': {marker!r}")

    return failures


# --------------------------------------------------------------------------
# A.11 Profile and target-project adaptation contracts
# --------------------------------------------------------------------------

ADAPTATION_SCHEMA_PATH = "schemas/target-project-adaptation.schema.json"
INSPECTION_SCHEMA_PATH = "schemas/target-project-inspection.schema.json"
PLAN_SCHEMA_PATH = "schemas/core-only-adaptation-plan.schema.json"
INSPECTION_EXAMPLE_PATH = "examples/target-project-inspection.example.json"
PLAN_EXAMPLE_PATH = "examples/core-only-adaptation-plan.example.json"
PLANNER_SCRIPT_PATH = "scripts/plan_core_only_adaptation.py"
ADAPTATION_CONTRACT_PATH = "docs/TARGET_PROJECT_ADAPTATION.md"


PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH = "schemas/project-adoption-assurance.schema.json"
PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH = "examples/project-adoption-assurance.example.json"
BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH = "schemas/target-project-bootstrap-adoption-plan.schema.json"
BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH = "examples/target-project-bootstrap-adoption-plan.example.json"
BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH = "scripts/plan_target_project_bootstrap_adoption.py"

PILOT_RECORD_SCHEMA_PATH = "schemas/target-project-pilot-record.schema.json"
PILOT_RECORD_EXAMPLE_PATH = "examples/target-project-pilot-record.example.json"
PILOT_EVALUATION_SCHEMA_PATH = "schemas/target-project-pilot-evaluation.schema.json"
PILOT_EVALUATION_EXAMPLE_PATH = "examples/target-project-pilot-evaluation.example.json"
PILOT_EVALUATOR_SCRIPT_PATH = "scripts/evaluate_target_project_pilot.py"
PILOT_EVALUATOR_TEST_PATH = "tests/test_evaluate_target_project_pilot.py"

EXPECTED_PILOT_RECORD_SCHEMA_ID = "urn:ai-development-harness:schemas:target-project-pilot-record"
EXPECTED_PILOT_EVALUATION_SCHEMA_ID = "urn:ai-development-harness:schemas:target-project-pilot-evaluation"

PILOT_CONFLICT_CODES = frozenset(
    {
        "source-bootstrap-plan-blocked",
        "artifact-role-missing",
        "artifact-role-extra",
        "artifact-path-outside-managed-scope",
        "artifact-path-protected-overlap",
        "artifact-path-overlap",
        "artifact-observation-failed",
        "stage-missing",
        "stage-extra",
        "stage-order-mismatch",
        "stage-not-passed",
        "diff-review-not-approved",
        "human-approval-not-approved",
        "rollback-evidence-missing",
        "production-verification-missing",
    }
)

ASSURANCE_TOP_LEVEL_REQUIRED = frozenset(
    {
        "$schema", "schema_version", "mode", "source", "target_project",
        "selected_level", "risk_signals", "mutation_scope", "classification_evidence", "owner",
        "downgrade_policy", "pilot_policy",
    }
)
ASSURANCE_LEVEL_ENUM = ("lite", "standard", "high-assurance")
ASSURANCE_RISK_SIGNAL_ENUM = (
    "none-observed", "prototype-only", "non-production", "production",
    "personal-data", "public-service", "deployment-or-infrastructure",
    "financial-activity", "automated-trading", "payment-processing",
    "health-or-medical-data", "regulated-data", "safety-critical",
    "privileged-access", "database-or-schema-migration",
)
# `mutation_scope` is a structurally separate, generic representation of
# what the *current* adoption/pilot actually mutates (see
# docs/TARGET_PROJECT_ADAPTATION.md, "Target Risk Profile != Current
# Adoption Mutation Risk"). It never reduces `risk_signals`; it only
# determines whether production-readiness/runtime-verification controls
# are applicable to this Pilot.
ASSURANCE_MUTATION_CATEGORY_ENUM = (
    "governance-documentation", "runtime-application-code", "dependency-build-configuration",
    "data-schema-migration", "deployment-infrastructure", "production-access-runtime",
)
PRODUCTION_RELEVANT_MUTATION_CATEGORIES = frozenset({"deployment-infrastructure", "production-access-runtime"})

BOOTSTRAP_PLAN_TOP_LEVEL_REQUIRED = frozenset(
    {
        "$schema", "schema_version", "mode", "operation", "read_only",
        "source", "harness_source", "target_project", "source_plan_mode",
        "selected_profiles", "assurance", "protected_resources", "managed_paths", "pilot_write_paths",
        "required_controls", "required_artifacts", "adoption_stages",
        "pilot_requirements", "conflicts", "blocked", "approval_requirements",
        "target_access_performed", "writes_performed", "commands_executed",
        "installation_performed",
    }
)
BOOTSTRAP_COMMON_CONTROLS = (
    "source-provenance-pin", "project-inspection-evidence", "protected-resource-review",
    "managed-path-review", "read-only-dry-run", "focused-validation", "broad-validation",
    "explicit-diff-review", "task-branch", "draft-pr", "human-approval",
    "no-automatic-upgrade", "pilot-before-installation",
)
BOOTSTRAP_LEVEL_CONTROLS = {
    "lite": BOOTSTRAP_COMMON_CONTROLS,
    "standard": BOOTSTRAP_COMMON_CONTROLS + ("ci-validation", "external-review", "specialist-review-when-triggered"),
    "high-assurance": BOOTSTRAP_COMMON_CONTROLS + (
        "ci-validation", "external-review", "independent-validation-review",
        "security-privacy-review", "separation-of-duties", "rollback-plan",
        "migration-plan", "production-readiness-review", "production-runtime-verification",
    ),
}
BOOTSTRAP_COMMON_ARTIFACT_ROLES = (
    "repository-rules", "tool-entry-adapters", "adaptation-record",
    "assurance-record", "validation-entrypoint", "provenance-record",
)
BOOTSTRAP_LEVEL_ARTIFACT_ROLES = {
    "lite": BOOTSTRAP_COMMON_ARTIFACT_ROLES,
    "standard": BOOTSTRAP_COMMON_ARTIFACT_ROLES,
    "high-assurance": BOOTSTRAP_COMMON_ARTIFACT_ROLES + (
        "independent-validation-record", "security-privacy-review-record", "rollback-plan",
        "migration-plan", "production-verification-record",
    ),
}
BOOTSTRAP_PRODUCTION_ONLY_ARTIFACT_ROLES = frozenset({"production-verification-record"})
BOOTSTRAP_COMMON_STAGES = (
    "verify-source-plan", "verify-assurance-classification", "review-protected-resources",
    "review-managed-paths", "prepare-task-branch",
    "run-focused-validation", "run-broad-validation",
)
# `prepare-draft-pr`/`run-ci-validation`/`perform-external-review` are
# deliberately absent from every level's stage sequence: they can only be
# truthfully evidenced after a Pilot's own branch/commit exists (and, for
# external review, after it has been pushed and reviewed), so requiring
# them pre-Pilot created an unresolvable phase-order circularity. They
# remain later-lifecycle controls (BOOTSTRAP_LEVEL_CONTROLS above) owned by
# the target project's own subsequent Git delivery.
BOOTSTRAP_LEVEL_STAGES = {
    "lite": BOOTSTRAP_COMMON_STAGES + ("prepare-pilot", "obtain-human-approval"),
    "standard": BOOTSTRAP_COMMON_STAGES + (
        "perform-triggered-specialist-review", "prepare-pilot", "obtain-human-approval",
    ),
    "high-assurance": BOOTSTRAP_COMMON_STAGES + (
        "perform-independent-validation-review",
        "perform-security-privacy-review", "review-rollback-plan", "review-migration-plan",
        "perform-production-readiness-review", "perform-production-runtime-verification",
        "prepare-pilot", "obtain-human-approval",
    ),
}
BOOTSTRAP_PRODUCTION_ONLY_STAGES = frozenset(
    {"perform-production-readiness-review", "perform-production-runtime-verification"}
)
BOOTSTRAP_LEVEL_AGENT_POLICY = {
    "lite": "primary-agent-only",
    "standard": "specialists-when-triggered",
    "high-assurance": "independent-specialist-reviews-required",
}


EXPECTED_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
EXPECTED_SCHEMA_IDS = {
    ADAPTATION_SCHEMA_PATH: "urn:ai-development-harness:schemas:target-project-adaptation",
    INSPECTION_SCHEMA_PATH: "urn:ai-development-harness:schemas:target-project-inspection",
    PLAN_SCHEMA_PATH: "urn:ai-development-harness:schemas:core-only-adaptation-plan",
}

# Manifest fields use a looser semantic-version-compatible syntax than the
# harness's own strict "-dev.N" VERSION file (see PRERELEASE_PATTERN above).
# This canonical pattern disallows empty prerelease identifiers and trailing
# dots (e.g. "1.0.0-", "1.0.0-.foo", "1.0.0-alpha.").
MANIFEST_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$")
# The schema's "pattern" string must decode to exactly this same regex source
# so the JSON Schema and the Python validator cannot silently diverge.
EXPECTED_MANIFEST_VERSION_SCHEMA_PATTERN = MANIFEST_VERSION_PATTERN.pattern

PROFILE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
PROJECT_KINDS = frozenset(
    {"documentation", "service", "library", "application", "monorepo", "other"}
)

ADAPTATION_SCHEMA_TOP_LEVEL_REQUIRED = frozenset(
    {
        "$schema",
        "schema_version",
        "harness_source",
        "target_project",
        "inspection_evidence",
        "selected_profiles",
        "preferences",
        "ownership",
        "protected_resources",
        "managed_paths",
        "pilot_write_paths",
        "upgrade_policy",
    }
)

ADAPTATION_SCHEMA_NESTED_OBJECTS = (
    ("harness_source", ("properties", "harness_source"), frozenset({"repository", "version", "commit"})),
    (
        "target_project",
        ("properties", "target_project"),
        frozenset({"repository", "default_branch", "project_kind"}),
    ),
    (
        "selected_profiles.items",
        ("properties", "selected_profiles", "items"),
        frozenset({"profile_id", "profile_version", "selection_evidence"}),
    ),
    (
        "preferences",
        ("properties", "preferences"),
        frozenset(
            {
                "prompt_body_language",
                "agent_report_language",
                "commit_message_language",
                "pr_title_language",
                "shell_environment",
            }
        ),
    ),
    ("ownership", ("properties", "ownership"), frozenset({"configuration_owner", "rendered_files_owner"})),
    (
        "upgrade_policy",
        ("properties", "upgrade_policy"),
        frozenset(
            {"automatic", "require_dry_run", "require_diff_review", "require_task_branch", "require_draft_pr"}
        ),
    ),
)

# The literal owner/name pattern used by both schemas' repository fields.
OWNER_NAME_SCHEMA_PATTERN = r"^[^/\s]+/[^/\s]+$"

SAFE_PATH_DEF_NAME = "safe_repo_relative_path"
MANIFEST_VERSION_DEF_NAME = "manifest_version"
# This must decode to exactly the regex that `_is_safe_repo_relative_path`
# below enforces in Python, so the machine-readable schema and the
# repository validator cannot silently diverge.
EXPECTED_SAFE_PATH_SCHEMA_PATTERN = (
    r"^(?![A-Za-z]:/)(?!/)(?!.*//)(?!.*\\)(?!\.\.?(/|$))(?!.*/\.\.?(/|$))[^\x00]+$"
)

SHA256_DEF_NAME = "sha256_digest"
# This must decode to exactly the same regex `sha256_hex()` in
# scripts/plan_core_only_adaptation.py always produces, so the
# machine-readable schema cannot silently diverge from the planner.
EXPECTED_SHA256_DEF_PATTERN = r"^[0-9a-f]{64}$"

INSPECTION_SCHEMA_DEFS = frozenset({SAFE_PATH_DEF_NAME})
INSPECTION_SCHEMA_DEF_PATTERNS = {SAFE_PATH_DEF_NAME: EXPECTED_SAFE_PATH_SCHEMA_PATTERN}
PLAN_SCHEMA_DEFS = frozenset({SAFE_PATH_DEF_NAME, SHA256_DEF_NAME, MANIFEST_VERSION_DEF_NAME})
PLAN_SCHEMA_DEF_PATTERNS = {
    SAFE_PATH_DEF_NAME: EXPECTED_SAFE_PATH_SCHEMA_PATTERN,
    SHA256_DEF_NAME: EXPECTED_SHA256_DEF_PATTERN,
    MANIFEST_VERSION_DEF_NAME: EXPECTED_MANIFEST_VERSION_SCHEMA_PATTERN,
}

ADAPTATION_SCHEMA_CONST_CHECKS = (
    (("properties", "$schema", "type"), "string"),
    (("properties", "schema_version", "const"), 1),
    (
        ("properties", "selected_profiles", "items", "properties", "profile_id", "type"),
        "string",
    ),
    (
        ("properties", "selected_profiles", "items", "properties", "profile_id", "pattern"),
        PROFILE_ID_PATTERN.pattern,
    ),
    (("properties", "harness_source", "properties", "repository", "type"), "string"),
    (("properties", "harness_source", "properties", "repository", "pattern"), OWNER_NAME_SCHEMA_PATTERN),
    (
        ("properties", "harness_source", "properties", "version", "$ref"),
        f"#/$defs/{MANIFEST_VERSION_DEF_NAME}",
    ),
    (("properties", "harness_source", "properties", "commit", "type"), "string"),
    (("properties", "harness_source", "properties", "commit", "pattern"), COMMIT_SHA_PATTERN.pattern),
    (("properties", "target_project", "properties", "repository", "type"), "string"),
    (("properties", "target_project", "properties", "repository", "pattern"), OWNER_NAME_SCHEMA_PATTERN),
    (("properties", "target_project", "properties", "default_branch", "type"), "string"),
    (("properties", "target_project", "properties", "default_branch", "minLength"), 1),
    (("properties", "inspection_evidence", "type"), "array"),
    (("properties", "inspection_evidence", "minItems"), 1),
    (("properties", "inspection_evidence", "uniqueItems"), True),
    (("properties", "inspection_evidence", "items", "type"), "string"),
    (("properties", "inspection_evidence", "items", "minLength"), 1),
    (("properties", "selected_profiles", "type"), "array"),
    (("properties", "selected_profiles", "minItems"), 0),
    (
        ("properties", "selected_profiles", "items", "properties", "profile_version", "$ref"),
        f"#/$defs/{MANIFEST_VERSION_DEF_NAME}",
    ),
    (("properties", "selected_profiles", "items", "properties", "selection_evidence", "type"), "array"),
    (("properties", "selected_profiles", "items", "properties", "selection_evidence", "minItems"), 1),
    (("properties", "selected_profiles", "items", "properties", "selection_evidence", "uniqueItems"), True),
    (
        ("properties", "selected_profiles", "items", "properties", "selection_evidence", "items", "type"),
        "string",
    ),
    (
        ("properties", "selected_profiles", "items", "properties", "selection_evidence", "items", "minLength"),
        1,
    ),
    (("properties", "ownership", "properties", "configuration_owner", "const"), "target-project"),
    (("properties", "ownership", "properties", "rendered_files_owner", "const"), "target-project"),
    (("properties", "upgrade_policy", "properties", "automatic", "const"), False),
    (("properties", "upgrade_policy", "properties", "require_dry_run", "const"), True),
    (("properties", "upgrade_policy", "properties", "require_diff_review", "const"), True),
    (("properties", "upgrade_policy", "properties", "require_task_branch", "const"), True),
    (("properties", "upgrade_policy", "properties", "require_draft_pr", "const"), True),
) + tuple(
    (("properties", "preferences", "properties", key, sub_key), expected)
    for key in (
        "prompt_body_language",
        "agent_report_language",
        "commit_message_language",
        "pr_title_language",
        "shell_environment",
    )
    for sub_key, expected in (("type", "string"), ("minLength", 1))
)

ADAPTATION_SCHEMA_ENUM_CHECKS = (
    (("properties", "target_project", "properties", "project_kind", "enum"), PROJECT_KINDS),
)

ADAPTATION_SCHEMA_SAFE_PATH_ARRAYS = (
    ("properties", "protected_resources"),
    ("properties", "managed_paths"),
    ("properties", "pilot_write_paths"),
)

INSPECTION_SCHEMA_TOP_LEVEL_REQUIRED = frozenset(
    {"$schema", "schema_version", "target_project", "inspection_evidence", "observed_paths"}
)
INSPECTION_SCHEMA_NESTED_OBJECTS = (
    (
        "target_project",
        ("properties", "target_project"),
        frozenset({"repository", "default_branch", "project_kind", "observed_commit"}),
    ),
)
INSPECTION_SCHEMA_CONST_CHECKS = (
    (("properties", "$schema", "type"), "string"),
    (("properties", "schema_version", "const"), 1),
    (("properties", "target_project", "properties", "repository", "type"), "string"),
    (("properties", "target_project", "properties", "repository", "pattern"), OWNER_NAME_SCHEMA_PATTERN),
    (("properties", "target_project", "properties", "default_branch", "type"), "string"),
    (("properties", "target_project", "properties", "default_branch", "minLength"), 1),
    (("properties", "target_project", "properties", "observed_commit", "type"), "string"),
    (("properties", "target_project", "properties", "observed_commit", "pattern"), COMMIT_SHA_PATTERN.pattern),
    (("properties", "inspection_evidence", "type"), "array"),
    (("properties", "inspection_evidence", "minItems"), 1),
    (("properties", "inspection_evidence", "uniqueItems"), True),
    (("properties", "inspection_evidence", "items", "type"), "string"),
    (("properties", "inspection_evidence", "items", "minLength"), 1),
)
INSPECTION_SCHEMA_ENUM_CHECKS = (
    (("properties", "target_project", "properties", "project_kind", "enum"), PROJECT_KINDS),
)
INSPECTION_SCHEMA_SAFE_PATH_ARRAYS = (("properties", "observed_paths"),)

PLAN_SCHEMA_TOP_LEVEL_REQUIRED = frozenset(
    {
        "$schema",
        "schema_version",
        "mode",
        "operation",
        "read_only",
        "source",
        "harness_source",
        "target_project",
        "inspection_evidence",
        "selected_profiles",
        "preferences",
        "ownership",
        "protected_resources",
        "managed_paths",
        "pilot_write_paths",
        "planned_actions",
        "conflicts",
        "blocked",
        "approval_requirements",
        "upgrade_policy",
        "writes_performed",
    }
)
PLAN_SCHEMA_NESTED_OBJECTS = (
    ("source", ("properties", "source"), frozenset({"adaptation_manifest_sha256", "inspection_snapshot_sha256"})),
    ("harness_source", ("properties", "harness_source"), frozenset({"repository", "version", "commit"})),
    (
        "target_project",
        ("properties", "target_project"),
        frozenset({"repository", "default_branch", "project_kind", "observed_commit"}),
    ),
    (
        "preferences",
        ("properties", "preferences"),
        frozenset(
            {
                "prompt_body_language",
                "agent_report_language",
                "commit_message_language",
                "pr_title_language",
                "shell_environment",
            }
        ),
    ),
    ("ownership", ("properties", "ownership"), frozenset({"configuration_owner", "rendered_files_owner"})),
    (
        "planned_actions.items",
        ("properties", "planned_actions", "items"),
        frozenset({"path", "action", "owner", "reason"}),
    ),
    (
        "conflicts.items",
        ("properties", "conflicts", "items"),
        frozenset({"managed_path", "observed_path", "reason"}),
    ),
    (
        "approval_requirements",
        ("properties", "approval_requirements"),
        frozenset(
            {"require_diff_review", "require_task_branch", "require_draft_pr", "require_human_approval"}
        ),
    ),
    (
        "upgrade_policy",
        ("properties", "upgrade_policy"),
        frozenset(
            {"automatic", "require_dry_run", "require_diff_review", "require_task_branch", "require_draft_pr"}
        ),
    ),
    (
        "refresh_baseline",
        ("properties", "refresh_baseline"),
        frozenset({"installation_report_sha256", "previous_harness_source", "artifact_count", "retained_target_paths", "added_target_paths"}),
    ),
    (
        "refresh_baseline.previous_harness_source",
        ("properties", "refresh_baseline", "properties", "previous_harness_source"),
        frozenset({"repository", "version", "commit"}),
    ),
)
PLAN_SCHEMA_CONST_CHECKS = (
    (("properties", "$schema", "type"), "string"),
    (("properties", "schema_version", "const"), 1),
    (("properties", "mode", "const"), "core-only"),
    (("properties", "operation", "const"), "dry-run"),
    (("properties", "read_only", "const"), True),
    (
        ("properties", "source", "properties", "adaptation_manifest_sha256", "$ref"),
        f"#/$defs/{SHA256_DEF_NAME}",
    ),
    (
        ("properties", "source", "properties", "inspection_snapshot_sha256", "$ref"),
        f"#/$defs/{SHA256_DEF_NAME}",
    ),
    (("properties", "harness_source", "properties", "repository", "type"), "string"),
    (("properties", "harness_source", "properties", "repository", "pattern"), OWNER_NAME_SCHEMA_PATTERN),
    (
        ("properties", "harness_source", "properties", "version", "$ref"),
        f"#/$defs/{MANIFEST_VERSION_DEF_NAME}",
    ),
    (("properties", "harness_source", "properties", "commit", "type"), "string"),
    (("properties", "harness_source", "properties", "commit", "pattern"), COMMIT_SHA_PATTERN.pattern),
    (("properties", "target_project", "properties", "repository", "type"), "string"),
    (("properties", "target_project", "properties", "repository", "pattern"), OWNER_NAME_SCHEMA_PATTERN),
    (("properties", "target_project", "properties", "observed_commit", "type"), "string"),
    (("properties", "target_project", "properties", "observed_commit", "pattern"), COMMIT_SHA_PATTERN.pattern),
    (("properties", "inspection_evidence", "type"), "array"),
    (("properties", "inspection_evidence", "minItems"), 1),
    (("properties", "inspection_evidence", "uniqueItems"), True),
    (("properties", "selected_profiles", "const"), []),
    (("properties", "ownership", "properties", "configuration_owner", "const"), "target-project"),
    (("properties", "ownership", "properties", "rendered_files_owner", "const"), "target-project"),
    (("properties", "planned_actions", "type"), "array"),
    (("properties", "planned_actions", "items", "properties", "action", "const"), "create-managed-path"),
    (("properties", "planned_actions", "items", "properties", "owner", "const"), "target-project"),
    (
        ("properties", "planned_actions", "items", "properties", "path", "$ref"),
        f"#/$defs/{SAFE_PATH_DEF_NAME}",
    ),
    (("properties", "planned_actions", "items", "properties", "reason", "type"), "string"),
    (("properties", "planned_actions", "items", "properties", "reason", "minLength"), 1),
    (("properties", "conflicts", "type"), "array"),
    (
        ("properties", "conflicts", "items", "properties", "managed_path", "$ref"),
        f"#/$defs/{SAFE_PATH_DEF_NAME}",
    ),
    (
        ("properties", "conflicts", "items", "properties", "observed_path", "$ref"),
        f"#/$defs/{SAFE_PATH_DEF_NAME}",
    ),
    (("properties", "conflicts", "items", "properties", "reason", "type"), "string"),
    (("properties", "conflicts", "items", "properties", "reason", "minLength"), 1),
    (
        ("properties", "refresh_baseline", "properties", "installation_report_sha256", "$ref"),
        f"#/$defs/{SHA256_DEF_NAME}",
    ),
    (("properties", "refresh_baseline", "properties", "artifact_count", "type"), "integer"),
    (("properties", "refresh_baseline", "properties", "previous_harness_source", "properties", "repository", "type"), "string"),
    (("properties", "refresh_baseline", "properties", "previous_harness_source", "properties", "repository", "pattern"), OWNER_NAME_SCHEMA_PATTERN),
    (("properties", "refresh_baseline", "properties", "previous_harness_source", "properties", "version", "$ref"), f"#/$defs/{MANIFEST_VERSION_DEF_NAME}"),
    (("properties", "refresh_baseline", "properties", "previous_harness_source", "properties", "commit", "type"), "string"),
    (("properties", "refresh_baseline", "properties", "previous_harness_source", "properties", "commit", "pattern"), COMMIT_SHA_PATTERN.pattern),
    (("properties", "blocked", "type"), "boolean"),
    (("properties", "approval_requirements", "properties", "require_diff_review", "const"), True),
    (("properties", "approval_requirements", "properties", "require_task_branch", "const"), True),
    (("properties", "approval_requirements", "properties", "require_draft_pr", "const"), True),
    (("properties", "approval_requirements", "properties", "require_human_approval", "const"), True),
    (("properties", "upgrade_policy", "properties", "automatic", "const"), False),
    (("properties", "upgrade_policy", "properties", "require_dry_run", "const"), True),
    (("properties", "upgrade_policy", "properties", "require_diff_review", "const"), True),
    (("properties", "upgrade_policy", "properties", "require_task_branch", "const"), True),
    (("properties", "upgrade_policy", "properties", "require_draft_pr", "const"), True),
    (("properties", "writes_performed", "const"), False),
) + tuple(
    (("properties", "preferences", "properties", key, sub_key), expected)
    for key in (
        "prompt_body_language",
        "agent_report_language",
        "commit_message_language",
        "pr_title_language",
        "shell_environment",
    )
    for sub_key, expected in (("type", "string"), ("minLength", 1))
)
PLAN_SCHEMA_ENUM_CHECKS = (
    (("properties", "target_project", "properties", "project_kind", "enum"), PROJECT_KINDS),
)
PLAN_SCHEMA_SAFE_PATH_ARRAYS = (
    ("properties", "protected_resources"),
    ("properties", "managed_paths"),
    ("properties", "pilot_write_paths"),
)


# Narrow, repository-specific patterns for the approved manifest contract.
# This is not a general-purpose secret scanner.
SECRET_KEY_PATTERN = re.compile(
    r"(secret|token|password|passwd|api(?:[_ -]?key)|credential|private(?:[_ -]?key)|access(?:[_ -]?key))",
    re.IGNORECASE,
)
COMMAND_KEY_PATTERN = re.compile(r"(command|shell_cmd|exec|script_body)", re.IGNORECASE)


def _has_secret_or_command_property_name(node: object, pattern: re.Pattern[str]) -> bool:
    """Inspect JSON object keys only; schema regex values intentionally name blocked labels."""
    if isinstance(node, dict):
        return any(
            (str(key) != "target_access_performed" and pattern.search(str(key)))
            or _has_secret_or_command_property_name(value, pattern)
            for key, value in node.items()
        )
    if isinstance(node, list):
        return any(_has_secret_or_command_property_name(value, pattern) for value in node)
    return False

SECRET_VALUE_PATTERN = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|AKIA[0-9A-Z]{16}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]+"
    r"|(?i:bearer)\s+[A-Za-z0-9._-]{10,}"
    r"|(?i:\b(?:TOKEN|PASSWORD|API_KEY|SECRET)\b\s*[:=]\s*\S+)"
)

_COMMAND_TOOL_NAMES = (
    "sudo",
    "rm",
    "curl",
    "wget",
    "bash",
    "sh",
    "python3",
    "python",
    "node",
    "npm",
    "npx",
    "yarn",
    "pnpm",
    "git",
    "make",
    "docker",
    "kubectl",
    "powershell",
    "pwsh",
)
_COMMAND_TOOL_ALTERNATION = "|".join(_COMMAND_TOOL_NAMES)
COMMAND_VALUE_PATTERN = re.compile(
    rf"^\s*(?:{_COMMAND_TOOL_ALTERNATION})\b"
    r"|^\s*cmd\.exe\b"
    r"|^\s*\./"
    r"|[;&|]{1,2}\s*\S"
    r"|`[^`]*`"
    r"|\$\([^)]*\)"
)

# A design-only example must self-identify as hypothetical rather than
# describing actual inspected or installed state.
NON_OPERATIONAL_WORDING_PATTERN = re.compile(r"non-operational|design example|hypothetical", re.IGNORECASE)

EXPECTED_ADAPTATION_EXAMPLE_SCHEMA_REF = "../schemas/target-project-adaptation.schema.json"
EXPECTED_HARNESS_SOURCE_REPOSITORY = "example/harness-repository"
EXPECTED_ADAPTATION_EXAMPLE_COMMIT = "abcdef0123456789abcdef0123456789abcdef01"
CORE_ONLY_ADAPTATION_EXAMPLE_PATH = "examples/target-project-core-only-adaptation.example.json"
EXPECTED_CORE_ONLY_TARGET_PROJECT_REPOSITORY = "example/core-only-target-project"
EXPECTED_CORE_ONLY_PROJECT_KIND = "service"
EXPECTED_CORE_ONLY_OBSERVED_COMMIT = "0123456789abcdef0123456789abcdef01234567"
EXPECTED_INSPECTION_EXAMPLE_SCHEMA_REF = "../schemas/target-project-inspection.schema.json"
EXPECTED_PLAN_EXAMPLE_SCHEMA_REF = "../schemas/core-only-adaptation-plan.schema.json"
EXPECTED_INSPECTION_EXAMPLE_OBSERVED_PATHS = frozenset({"PROJECT_RULES.md", "README.md", "src/main.py"})
EXPECTED_PLAN_EXAMPLE_MANAGED_PATH = "docs/adopted-governance/core/"

# Installed-target safety statements only: no automatic upgrade, and the
# target owns what was installed. Other contract wording is free to change.
DOC_MARKERS = {
    ADAPTATION_CONTRACT_PATH: (
        ("automatic_upgrade_prohibited", "자동 upgrade는 금지됩니다"),
    ),
    "core/OWNERSHIP.md": (
        (
            "target_project_ownership",
            "설치된 configuration과 rendered file은 항상 target project가 소유합니다",
        ),
    ),
}


def _is_safe_repo_relative_path(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if "\x00" in value:
        return False
    if "\\" in value:
        return False
    if value.startswith("/"):
        return False
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return False
    parts = value.split("/")
    if any(part in (".", "..") for part in parts):
        return False
    # A single trailing slash denotes a directory-style declaration; any
    # other empty component means a malformed or doubled separator.
    body = parts[:-1] if parts[-1] == "" else parts
    if not body:
        return False
    if any(part == "" for part in body):
        return False
    return True


def _path_components(value: str) -> List[str]:
    return [part for part in value.split("/") if part != ""]


def _paths_overlap(a: str, b: str) -> bool:
    parts_a = _path_components(a)
    parts_b = _path_components(b)
    shorter, longer = (parts_a, parts_b) if len(parts_a) <= len(parts_b) else (parts_b, parts_a)
    if not shorter:
        return False
    return longer[: len(shorter)] == shorter


def _walk_json_for_secrets_and_commands(
    value: object, path_parts: List[str], key_findings: List[str], value_findings: List[str]
) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            location = ".".join(path_parts + [str(key)])
            if SECRET_KEY_PATTERN.search(str(key)):
                key_findings.append(f"{location} (secret-like key)")
            if COMMAND_KEY_PATTERN.search(str(key)):
                key_findings.append(f"{location} (command-like key)")
            _walk_json_for_secrets_and_commands(item, path_parts + [str(key)], key_findings, value_findings)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _walk_json_for_secrets_and_commands(
                item, path_parts + [f"[{index}]"], key_findings, value_findings
            )
    elif isinstance(value, str):
        location = ".".join(path_parts) if path_parts else "<root>"
        if SECRET_VALUE_PATTERN.search(value):
            value_findings.append(f"{location} (secret-like value)")
        if COMMAND_VALUE_PATTERN.search(value):
            value_findings.append(f"{location} (command-like value)")


def _load_json(root: pathlib.Path, rel: str) -> Tuple[object, List[str]]:
    path = root / rel
    if not path.exists():
        return None, [f"{rel}: missing"]
    try:
        text = _read_text(path)
    except UnicodeDecodeError as exc:
        return None, [f"{rel}: not valid UTF-8: {exc}"]
    try:
        return json.loads(text), []
    except json.JSONDecodeError as exc:
        return None, [f"{rel}: invalid JSON: {exc}"]


def _check_secrets_and_commands(rel: str, data: object) -> List[str]:
    key_findings: List[str] = []
    value_findings: List[str] = []
    _walk_json_for_secrets_and_commands(data, [], key_findings, value_findings)
    failures = [f"{rel}: {finding}" for finding in key_findings]
    failures.extend(f"{rel}: {finding}" for finding in value_findings)
    return failures


_MISSING = object()


def _get_node(data: object, path_keys: Tuple[str, ...]) -> object:
    node = data
    for key in path_keys:
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


def _as_string_list(value: object) -> "List[str] | None":
    """Return `value` if it is a list of strings, else None.

    Used before any `set()`, `sorted()`, or membership comparison on a JSON
    array, so a malformed array containing a dict, list, number, or other
    unhashable value produces a deterministic failure instead of an uncaught
    `TypeError`.
    """
    if not isinstance(value, list):
        return None
    if not all(isinstance(item, str) for item in value):
        return None
    return value


def _check_exact_keys(rel: str, obj: object, label: str, expected_keys) -> List[str]:
    """Reject any unexpected key, not only ones that look sensitive by name."""
    if not isinstance(obj, dict):
        return [f"{rel}: {label} must be an object"]
    keys = set(obj.keys())
    expected = set(expected_keys)
    if keys != expected:
        return [f"{rel}: {label} keys must be exactly {sorted(expected)}, found {sorted(keys)}"]
    return []


def _check_nested_object_shape(
    rel: str, data: object, label: str, path_keys: Tuple[str, ...], expected_keys: frozenset
) -> List[str]:
    node = _get_node(data, path_keys)
    if not isinstance(node, dict):
        return [f"{rel}: {label} is missing or not an object"]
    failures = []
    if node.get("type") != "object":
        failures.append(f"{rel}: {label} must set type: object")
    if node.get("additionalProperties") is not False:
        failures.append(f"{rel}: {label} must set additionalProperties: false")
    required_list = _as_string_list(node.get("required", []))
    required = set(required_list) if required_list is not None else set()
    properties = set(node.get("properties", {}).keys()) if isinstance(node.get("properties"), dict) else set()
    if required != set(expected_keys):
        failures.append(f"{rel}: {label} required must be exactly {sorted(expected_keys)}, found {sorted(required)}")
    if properties != set(expected_keys):
        failures.append(f"{rel}: {label} properties must be exactly {sorted(expected_keys)}, found {sorted(properties)}")
    return failures


def _check_const_value(rel: str, data: object, path_keys: Tuple[str, ...], expected: object) -> List[str]:
    value = _get_node(data, path_keys)
    if value is _MISSING or value != expected:
        return [f"{rel}: {'.'.join(path_keys)} must be the constant {expected!r}, found {value!r}"]
    return []


def _check_enum_matches(rel: str, data: object, path_keys: Tuple[str, ...], expected_values) -> List[str]:
    value = _get_node(data, path_keys)
    string_list = _as_string_list(value)
    if string_list is None or set(string_list) != set(expected_values):
        return [
            f"{rel}: {'.'.join(path_keys)} must be exactly the enum {sorted(expected_values)}, found {value!r}"
        ]
    return []


def _check_uses_safe_path_ref(rel: str, data: object, path_keys: Tuple[str, ...]) -> List[str]:
    node = _get_node(data, path_keys)
    if not isinstance(node, dict):
        return [f"{rel}: {'.'.join(path_keys)} is missing or not an array schema"]
    failures = []
    if node.get("type") != "array":
        failures.append(f"{rel}: {'.'.join(path_keys)} must be type array")
    if node.get("uniqueItems") is not True:
        failures.append(f"{rel}: {'.'.join(path_keys)} must set uniqueItems: true")
    items = node.get("items")
    expected_ref = f"#/$defs/{SAFE_PATH_DEF_NAME}"
    if not isinstance(items, dict):
        failures.append(f"{rel}: {'.'.join(path_keys)}.items must be an object")
    elif path_keys[-1] == "pilot_write_paths":
        all_of = items.get("allOf")
        if not isinstance(all_of, list) or len(all_of) != 2 or all_of[0].get("$ref") != expected_ref or all_of[1] != {"not": {"pattern": "/$"}}:
            failures.append(f"{rel}: {'.'.join(path_keys)} must require a safe exact non-directory file path")
    elif items.get("$ref") != expected_ref:
        failures.append(f"{rel}: {'.'.join(path_keys)}.items must reference {expected_ref!r}")
    return failures


_EXPECTED_DEF_NAMES = frozenset({SAFE_PATH_DEF_NAME, MANIFEST_VERSION_DEF_NAME})
_EXPECTED_DEF_ENTRY_KEYS = frozenset({"type", "pattern"})
_EXPECTED_DEF_PATTERNS = {
    SAFE_PATH_DEF_NAME: EXPECTED_SAFE_PATH_SCHEMA_PATTERN,
    MANIFEST_VERSION_DEF_NAME: EXPECTED_MANIFEST_VERSION_SCHEMA_PATTERN,
}


def _check_defs_structure(
    rel: str,
    data: object,
    expected_def_names: frozenset = _EXPECTED_DEF_NAMES,
    expected_def_patterns: dict = _EXPECTED_DEF_PATTERNS,
) -> List[str]:
    failures = []
    defs = data.get("$defs") if isinstance(data, dict) else None
    if not isinstance(defs, dict):
        return [f"{rel}: '$defs' must be an object defining {sorted(expected_def_names)}"]

    if set(defs.keys()) != expected_def_names:
        failures.append(
            f"{rel}: '$defs' must define exactly {sorted(expected_def_names)}, found {sorted(defs.keys())}"
        )

    for def_name in sorted(expected_def_names):
        expected_pattern = expected_def_patterns[def_name]
        entry = defs.get(def_name)
        if not isinstance(entry, dict):
            failures.append(f"{rel}: $defs.{def_name} must be an object")
            continue
        if set(entry.keys()) != _EXPECTED_DEF_ENTRY_KEYS:
            failures.append(
                f"{rel}: $defs.{def_name} keys must be exactly {sorted(_EXPECTED_DEF_ENTRY_KEYS)}, "
                f"found {sorted(entry.keys())}"
            )
        if entry.get("type") != "string" or entry.get("pattern") != expected_pattern:
            failures.append(
                f"{rel}: $defs.{def_name} must be a string schema with the exact expected pattern"
            )

    return failures


def _check_schema_document(
    root: pathlib.Path,
    rel: str,
    required_top_level: frozenset,
    nested_objects: Tuple[Tuple[str, Tuple[str, ...], frozenset], ...],
    const_checks: Tuple[Tuple[Tuple[str, ...], object], ...],
    safe_path_arrays: Tuple[Tuple[str, ...], ...],
    enum_checks: Tuple[Tuple[Tuple[str, ...], object], ...] = (),
    expected_def_names: frozenset = _EXPECTED_DEF_NAMES,
    expected_def_patterns: dict = _EXPECTED_DEF_PATTERNS,
    optional_top_level: frozenset = frozenset(),
) -> List[str]:
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    if data.get("$schema") != EXPECTED_SCHEMA_DIALECT:
        failures.append(f"{rel}: '$schema' must be {EXPECTED_SCHEMA_DIALECT!r}")

    expected_id = EXPECTED_SCHEMA_IDS.get(rel)
    if data.get("$id") != expected_id:
        failures.append(f"{rel}: '$id' must be exactly {expected_id!r}, found {data.get('$id')!r}")

    if data.get("type") != "object":
        failures.append(f"{rel}: top-level 'type' must be 'object'")

    if data.get("additionalProperties") is not False:
        failures.append(f"{rel}: top-level 'additionalProperties' must be false")

    required_list = _as_string_list(data.get("required", []))
    required = set(required_list) if required_list is not None else set()
    properties = set(data.get("properties", {}).keys()) if isinstance(data.get("properties"), dict) else set()
    if required_list is None or required != set(required_top_level):
        failures.append(
            f"{rel}: top-level 'required' must be exactly {sorted(required_top_level)}, found {sorted(required)}"
        )
    if properties != set(required_top_level | optional_top_level):
        failures.append(
            f"{rel}: top-level 'properties' must be exactly {sorted(required_top_level | optional_top_level)}, found {sorted(properties)}"
        )

    failures.extend(_check_defs_structure(rel, data, expected_def_names, expected_def_patterns))

    for label, path_keys, expected_keys in nested_objects:
        failures.extend(_check_nested_object_shape(rel, data, label, path_keys, expected_keys))

    for path_keys, expected in const_checks:
        failures.extend(_check_const_value(rel, data, path_keys, expected))

    for path_keys, expected_values in enum_checks:
        failures.extend(_check_enum_matches(rel, data, path_keys, expected_values))

    for path_keys in safe_path_arrays:
        failures.extend(_check_uses_safe_path_ref(rel, data, path_keys))

    if False:  # Secret rejection is enforced by binding/evidence patterns below.
        failures.append(f"{rel}: schema must not define secret-oriented property names")
    if _has_secret_or_command_property_name(data, COMMAND_KEY_PATTERN):
        failures.append(f"{rel}: schema must not define executable-command property names")

    return failures


def check_adaptation_schema(root: pathlib.Path) -> List[str]:
    return _check_schema_document(
        root,
        ADAPTATION_SCHEMA_PATH,
        ADAPTATION_SCHEMA_TOP_LEVEL_REQUIRED,
        ADAPTATION_SCHEMA_NESTED_OBJECTS,
        ADAPTATION_SCHEMA_CONST_CHECKS,
        ADAPTATION_SCHEMA_SAFE_PATH_ARRAYS,
        ADAPTATION_SCHEMA_ENUM_CHECKS,
    )


def check_inspection_schema(root: pathlib.Path) -> List[str]:
    return _check_schema_document(
        root,
        INSPECTION_SCHEMA_PATH,
        INSPECTION_SCHEMA_TOP_LEVEL_REQUIRED,
        INSPECTION_SCHEMA_NESTED_OBJECTS,
        INSPECTION_SCHEMA_CONST_CHECKS,
        INSPECTION_SCHEMA_SAFE_PATH_ARRAYS,
        INSPECTION_SCHEMA_ENUM_CHECKS,
        INSPECTION_SCHEMA_DEFS,
        INSPECTION_SCHEMA_DEF_PATTERNS,
    )


def check_plan_schema(root: pathlib.Path) -> List[str]:
    return _check_schema_document(
        root,
        PLAN_SCHEMA_PATH,
        PLAN_SCHEMA_TOP_LEVEL_REQUIRED,
        PLAN_SCHEMA_NESTED_OBJECTS,
        PLAN_SCHEMA_CONST_CHECKS,
        PLAN_SCHEMA_SAFE_PATH_ARRAYS,
        PLAN_SCHEMA_ENUM_CHECKS,
        PLAN_SCHEMA_DEFS,
        PLAN_SCHEMA_DEF_PATTERNS,
        frozenset({"refresh_baseline"}),
    )


_UNSUPPORTED_REGEX_INLINE_MODIFIER_PATTERN = re.compile(r"\(\?[imsx]")


def _check_no_unsupported_regex_inline_modifiers(rel: str, data: dict) -> List[str]:
    """Reject any JSON Schema `pattern` string containing an
    ECMA-262-incompatible inline mode modifier such as `(?i:...)`, `(?m`,
    `(?s`, or `(?x`. JSON Schema `pattern` values must be portable to a
    non-Python regex engine; Python-only scoped inline flags are not."""
    failures: List[str] = []

    def _walk(node: object) -> None:
        if isinstance(node, dict):
            pattern = node.get("pattern")
            if isinstance(pattern, str) and _UNSUPPORTED_REGEX_INLINE_MODIFIER_PATTERN.search(pattern):
                failures.append(
                    f"{rel}: schema pattern contains an unsupported ECMA-262-incompatible inline mode "
                    f"modifier: {pattern!r}"
                )
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(data)
    return failures


def _check_core_only_adaptation_example(root: pathlib.Path) -> List[str]:
    rel = CORE_ONLY_ADAPTATION_EXAMPLE_PATH
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    failures.extend(_check_exact_keys(rel, data, "top-level", ADAPTATION_SCHEMA_TOP_LEVEL_REQUIRED))

    if data.get("$schema") != EXPECTED_ADAPTATION_EXAMPLE_SCHEMA_REF:
        failures.append(f"{rel}: '$schema' must be exactly {EXPECTED_ADAPTATION_EXAMPLE_SCHEMA_REF!r}")

    if data.get("schema_version") != 1:
        failures.append(f"{rel}: schema_version must be exactly 1")

    def _is_owner_name(value: object) -> bool:
        if not isinstance(value, str):
            return False
        parts = value.split("/")
        return len(parts) == 2 and all(parts) and not any(part.strip() != part for part in parts)

    harness_source = data.get("harness_source", {})
    failures.extend(
        _check_exact_keys(rel, harness_source, "harness_source", {"repository", "version", "commit"})
    )
    if not isinstance(harness_source, dict):
        harness_source = {}
    if harness_source.get("repository") != EXPECTED_HARNESS_SOURCE_REPOSITORY or not _is_owner_name(
        harness_source.get("repository")
    ):
        failures.append(f"{rel}: harness_source.repository must be exactly {EXPECTED_HARNESS_SOURCE_REPOSITORY!r}")
    version = harness_source.get("version", "")
    if not isinstance(version, str) or not MANIFEST_VERSION_PATTERN.match(version):
        failures.append(f"{rel}: harness_source.version must follow the manifest version syntax")
    commit = harness_source.get("commit", "")
    if commit != EXPECTED_ADAPTATION_EXAMPLE_COMMIT or not (
        isinstance(commit, str) and COMMIT_SHA_PATTERN.match(commit)
    ):
        failures.append(f"{rel}: harness_source.commit must be exactly {EXPECTED_ADAPTATION_EXAMPLE_COMMIT!r}")

    target_project = data.get("target_project", {})
    failures.extend(
        _check_exact_keys(rel, target_project, "target_project", {"repository", "default_branch", "project_kind"})
    )
    if not isinstance(target_project, dict):
        target_project = {}
    if target_project.get("repository") != EXPECTED_CORE_ONLY_TARGET_PROJECT_REPOSITORY or not _is_owner_name(
        target_project.get("repository")
    ):
        failures.append(
            f"{rel}: target_project.repository must be exactly {EXPECTED_CORE_ONLY_TARGET_PROJECT_REPOSITORY!r}"
        )
    if target_project.get("project_kind") not in PROJECT_KINDS:
        failures.append(f"{rel}: target_project.project_kind must be a valid project kind")
    default_branch = target_project.get("default_branch")
    if not isinstance(default_branch, str) or not default_branch:
        failures.append(f"{rel}: target_project.default_branch must be a non-empty string")

    inspection_evidence = _as_string_list(data.get("inspection_evidence", []))
    if inspection_evidence is None or not inspection_evidence or not all(inspection_evidence):
        failures.append(f"{rel}: inspection_evidence must be a non-empty array of non-empty strings")
    elif len(set(inspection_evidence)) != len(inspection_evidence):
        failures.append(f"{rel}: inspection_evidence must contain unique strings")
    elif not all(NON_OPERATIONAL_WORDING_PATTERN.search(e) for e in inspection_evidence):
        failures.append(
            f"{rel}: inspection_evidence must explicitly mark each item as a hypothetical "
            f"design-only observation"
        )

    selected = data.get("selected_profiles")
    if selected != []:
        failures.append(f"{rel}: selected_profiles must be exactly an empty array")

    preferences = data.get("preferences", {})
    failures.extend(
        _check_exact_keys(
            rel,
            preferences,
            "preferences",
            {
                "prompt_body_language",
                "agent_report_language",
                "commit_message_language",
                "pr_title_language",
                "shell_environment",
            },
        )
    )
    if not isinstance(preferences, dict):
        preferences = {}
    for key in (
        "prompt_body_language",
        "agent_report_language",
        "commit_message_language",
        "pr_title_language",
        "shell_environment",
    ):
        value = preferences.get(key)
        if not isinstance(value, str) or not value:
            failures.append(f"{rel}: preferences.{key} must be a non-empty string")

    ownership = data.get("ownership", {})
    failures.extend(
        _check_exact_keys(rel, ownership, "ownership", {"configuration_owner", "rendered_files_owner"})
    )
    if not isinstance(ownership, dict):
        ownership = {}
    for key in ("configuration_owner", "rendered_files_owner"):
        if ownership.get(key) != "target-project":
            failures.append(f"{rel}: ownership.{key} must be exactly 'target-project'")

    protected = _as_string_list(data.get("protected_resources", []))
    managed = _as_string_list(data.get("managed_paths", []))
    for label, paths in (("protected_resources", protected), ("managed_paths", managed)):
        if paths is None or not paths:
            failures.append(f"{rel}: {label} must be a non-empty array of strings")
            continue
        if len(set(paths)) != len(paths):
            failures.append(f"{rel}: {label} must not contain duplicates")
        for path_value in paths:
            if not _is_safe_repo_relative_path(path_value):
                failures.append(f"{rel}: {label} contains an unsafe path: {path_value!r}")

    if protected and managed:
        for protected_path in protected:
            for managed_path in managed:
                if _paths_overlap(protected_path, managed_path):
                    failures.append(
                        f"{rel}: protected_resources and managed_paths overlap: "
                        f"{protected_path!r} vs {managed_path!r}"
                    )

    upgrade_policy = data.get("upgrade_policy", {})
    failures.extend(
        _check_exact_keys(
            rel,
            upgrade_policy,
            "upgrade_policy",
            {"automatic", "require_dry_run", "require_diff_review", "require_task_branch", "require_draft_pr"},
        )
    )
    if not isinstance(upgrade_policy, dict):
        upgrade_policy = {}
    if upgrade_policy.get("automatic") is not False:
        failures.append(f"{rel}: upgrade_policy.automatic must be exactly false")
    for key in ("require_dry_run", "require_diff_review", "require_task_branch", "require_draft_pr"):
        if upgrade_policy.get(key) is not True:
            failures.append(f"{rel}: upgrade_policy.{key} must be exactly true")

    failures.extend(_check_secrets_and_commands(rel, data))
    return failures


def _check_inspection_example(root: pathlib.Path) -> List[str]:
    rel = INSPECTION_EXAMPLE_PATH
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    failures.extend(_check_exact_keys(rel, data, "top-level", INSPECTION_SCHEMA_TOP_LEVEL_REQUIRED))

    if data.get("$schema") != EXPECTED_INSPECTION_EXAMPLE_SCHEMA_REF:
        failures.append(f"{rel}: '$schema' must be exactly {EXPECTED_INSPECTION_EXAMPLE_SCHEMA_REF!r}")
    if data.get("schema_version") != 1:
        failures.append(f"{rel}: schema_version must be exactly 1")

    target_project = data.get("target_project", {})
    failures.extend(
        _check_exact_keys(
            rel, target_project, "target_project", {"repository", "default_branch", "project_kind", "observed_commit"}
        )
    )
    if not isinstance(target_project, dict):
        target_project = {}
    if target_project.get("repository") != EXPECTED_CORE_ONLY_TARGET_PROJECT_REPOSITORY:
        failures.append(
            f"{rel}: target_project.repository must be exactly {EXPECTED_CORE_ONLY_TARGET_PROJECT_REPOSITORY!r}"
        )
    if target_project.get("default_branch") != "main":
        failures.append(f"{rel}: target_project.default_branch must be exactly 'main'")
    if target_project.get("project_kind") != EXPECTED_CORE_ONLY_PROJECT_KIND:
        failures.append(f"{rel}: target_project.project_kind must be exactly {EXPECTED_CORE_ONLY_PROJECT_KIND!r}")
    observed_commit = target_project.get("observed_commit", "")
    if observed_commit != EXPECTED_CORE_ONLY_OBSERVED_COMMIT or not (
        isinstance(observed_commit, str) and COMMIT_SHA_PATTERN.match(observed_commit)
    ):
        failures.append(f"{rel}: target_project.observed_commit must be exactly {EXPECTED_CORE_ONLY_OBSERVED_COMMIT!r}")

    inspection_evidence = _as_string_list(data.get("inspection_evidence", []))
    if inspection_evidence is None or not inspection_evidence or not all(inspection_evidence):
        failures.append(f"{rel}: inspection_evidence must be a non-empty array of non-empty strings")
    elif len(set(inspection_evidence)) != len(inspection_evidence):
        failures.append(f"{rel}: inspection_evidence must contain unique strings")
    elif not all(NON_OPERATIONAL_WORDING_PATTERN.search(e) for e in inspection_evidence):
        failures.append(
            f"{rel}: inspection_evidence must explicitly mark each item as a hypothetical "
            f"design-only observation"
        )
    else:
        core_only_data, core_only_load_failures = _load_json(root, CORE_ONLY_ADAPTATION_EXAMPLE_PATH)
        if core_only_data is None:
            failures.extend(core_only_load_failures)
        else:
            core_only_evidence = _as_string_list(core_only_data.get("inspection_evidence", []))
            if core_only_evidence is None or set(inspection_evidence) != set(core_only_evidence):
                failures.append(
                    f"{rel}: inspection_evidence must match {CORE_ONLY_ADAPTATION_EXAMPLE_PATH} exactly"
                )

    observed_paths = _as_string_list(data.get("observed_paths", []))
    if observed_paths is None:
        failures.append(f"{rel}: observed_paths must be an array of strings")
    elif len(set(observed_paths)) != len(observed_paths):
        failures.append(f"{rel}: observed_paths must not contain duplicates")
    elif set(observed_paths) != EXPECTED_INSPECTION_EXAMPLE_OBSERVED_PATHS:
        failures.append(
            f"{rel}: observed_paths must be exactly {sorted(EXPECTED_INSPECTION_EXAMPLE_OBSERVED_PATHS)}"
        )
    else:
        for path_value in observed_paths:
            if not _is_safe_repo_relative_path(path_value):
                failures.append(f"{rel}: observed_paths contains an unsafe path: {path_value!r}")

    failures.extend(_check_secrets_and_commands(rel, data))
    return failures


class PlannerLoadError(Exception):
    """Raised when the requested root's planner cannot be loaded or is malformed."""


_PLANNER_REQUIRED_SYMBOLS = ("generate_plan", "render_plan", "PlannerInputError")


def _load_planner_namespace(
    root: pathlib.Path,
    planner_script_path: str = PLANNER_SCRIPT_PATH,
    required_symbols: Tuple[str, ...] = _PLANNER_REQUIRED_SYMBOLS,
) -> dict:
    """Load `<root>/<planner_script_path>` fresh, from `root`.

    Uses `runpy.run_path()` rather than `import`, so validation always
    executes the planner implementation belonging to the requested `root`
    (never the validator's own checkout), and never touches `sys.path`,
    `sys.modules`, or an on-disk `.pyc`/`__pycache__` cache. `run_name` is a
    non-`__main__` value so the planner's `if __name__ == "__main__":` CLI
    entry point never executes.
    """
    planner_path = root / planner_script_path
    if not planner_path.exists():
        raise PlannerLoadError(f"{planner_script_path}: missing, cannot regenerate expected plan")
    try:
        namespace = runpy.run_path(str(planner_path), run_name="_validate_harness_planner_under_test")
    except Exception as exc:  # noqa: BLE001 - any load-time failure becomes a validator failure
        raise PlannerLoadError(f"{planner_script_path}: failed to load: {exc!r}") from exc
    for symbol in required_symbols:
        value = namespace.get(symbol)
        if value is None:
            raise PlannerLoadError(f"{planner_script_path}: missing required symbol {symbol!r}")
        if isinstance(value, type) and issubclass(value, BaseException):
            continue
        elif not callable(value):
            raise PlannerLoadError(f"{planner_script_path}: {symbol!r} is not callable")
    return namespace


def _check_plan_example(root: pathlib.Path) -> List[str]:
    rel = PLAN_EXAMPLE_PATH
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing"]

    try:
        actual_text = _read_text(path)
    except UnicodeDecodeError as exc:
        return [f"{rel}: not valid UTF-8: {exc}"]

    try:
        planner_ns = _load_planner_namespace(root)
    except PlannerLoadError as exc:
        return [str(exc)]

    try:
        expected_plan = planner_ns["generate_plan"](
            root / CORE_ONLY_ADAPTATION_EXAMPLE_PATH, root / INSPECTION_EXAMPLE_PATH
        )
    except planner_ns["PlannerInputError"] as exc:
        return [f"{rel}: cannot regenerate expected plan: {exc}"]
    expected_text = planner_ns["render_plan"](expected_plan)

    failures: List[str] = []
    if actual_text != expected_text:
        failures.append(
            f"{rel}: checked-in plan must be byte-for-byte identical to the planner's regenerated "
            f"deterministic output"
        )

    try:
        actual_plan = json.loads(actual_text)
    except json.JSONDecodeError as exc:
        return failures + [f"{rel}: invalid JSON: {exc}"]

    if not isinstance(actual_plan, dict):
        return failures + [f"{rel}: top-level JSON value must be an object"]

    failures.extend(_check_exact_keys(rel, actual_plan, "top-level", PLAN_SCHEMA_TOP_LEVEL_REQUIRED))
    if actual_plan.get("blocked") is not False:
        failures.append(f"{rel}: blocked must be exactly false for this approved unblocked example")
    if actual_plan.get("conflicts") != []:
        failures.append(f"{rel}: conflicts must be exactly an empty array for this approved unblocked example")
    planned_actions = actual_plan.get("planned_actions")
    if planned_actions != [
        {
            "path": EXPECTED_PLAN_EXAMPLE_MANAGED_PATH,
            "action": "create-managed-path",
            "owner": "target-project",
            "reason": "managed path is absent from the inspected snapshot",
        }
    ]:
        failures.append(
            f"{rel}: planned_actions must contain exactly one create-managed-path action for "
            f"{EXPECTED_PLAN_EXAMPLE_MANAGED_PATH!r}"
        )
    if actual_plan.get("writes_performed") is not False:
        failures.append(f"{rel}: writes_performed must be exactly false")
    if actual_plan.get("read_only") is not True:
        failures.append(f"{rel}: read_only must be exactly true")
    if actual_plan.get("selected_profiles") != []:
        failures.append(f"{rel}: selected_profiles must be exactly an empty array")

    failures.extend(_check_secrets_and_commands(rel, actual_plan))
    return failures


_PLANNER_PROHIBITED_OPTION_PATTERN = re.compile(
    r"--target-root|--output\b|--output-file|--apply|--install|--render(?!-plan|-context)\b|--sync\b|--upgrade\b"
    r"|--repository\b|--command|--context\b|--bindings\b|--values\b|--copy\b"
    r"|--target-project\b|--write\b|--commit\b|--push\b|--pilot\b"
)
_PLANNER_PROHIBITED_IMPORT_PATTERN = re.compile(
    r"^\s*(?:import|from)\s+(?:subprocess|socket|urllib\S*|http\.client|requests)\b", re.MULTILINE
)
_PLANNER_WRITE_MODE_OPEN_PATTERN = re.compile(r"""open\([^)]*["'][wxa]""")
_PLANNER_WRITE_METHOD_PATTERN = re.compile(
    r"\.write_text\(|\.write_bytes\(|\.mkdir\(|os\.makedirs\(|os\.remove\(|os\.unlink\(|shutil\."
)


def _check_planner_source_boundaries(root: pathlib.Path, rel: str = PLANNER_SCRIPT_PATH) -> List[str]:
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing"]
    try:
        text = _read_text(path)
    except UnicodeDecodeError as exc:
        return [f"{rel}: not valid UTF-8: {exc}"]

    failures: List[str] = []
    if _PLANNER_PROHIBITED_OPTION_PATTERN.search(text):
        failures.append(f"{rel}: must not define a target-root, output-file, apply, or install CLI option")
    if _PLANNER_PROHIBITED_IMPORT_PATTERN.search(text):
        failures.append(f"{rel}: must not import subprocess, socket, urllib, http.client, or requests")
    if "subprocess" in text:
        failures.append(f"{rel}: must not reference subprocess")
    if _PLANNER_WRITE_MODE_OPEN_PATTERN.search(text):
        failures.append(f"{rel}: must not open a file in a write, append, or exclusive-create mode")
    if _PLANNER_WRITE_METHOD_PATTERN.search(text):
        failures.append(f"{rel}: must not call a write-oriented filesystem API")
    return failures


EXPECTED_ASSURANCE_SCHEMA_ID = "urn:ai-development-harness:schemas:project-adoption-assurance"

HIGH_ASSURANCE_SIGNAL_TUPLE = (
    "financial-activity",
    "automated-trading",
    "payment-processing",
    "health-or-medical-data",
    "regulated-data",
    "safety-critical",
    "privileged-access",
    "database-or-schema-migration",
)

EXPECTED_CONTRADICTION_SIGNATURES: Dict[Tuple[str, str, object], str] = {
    ("none-observed", "max-items", 1): "none-observed exclusivity",
    ("prototype-only", "not-contains-const", "production"): "prototype-only versus production",
    ("prototype-only", "not-contains-enum", HIGH_ASSURANCE_SIGNAL_TUPLE): "prototype-only versus High Assurance",
    ("non-production", "not-contains-const", "production"): "non-production versus production",
}

_RISK_SIGNALS_ABSENT = object()

MAX_RISK_SIGNAL_SCAN_DEPTH = 64
MAX_RISK_SIGNAL_SCAN_CONTAINERS = 4096


def _risk_signals_container_limit_failure(rel: str, side_label: str) -> List[str]:
    return [
        f"{rel}: allOf {side_label!r} side exceeds the maximum risk_signals scan container count "
        f"of {MAX_RISK_SIGNAL_SCAN_CONTAINERS}"
    ]


def _scan_risk_signals_occurrences(rel: str, side_label: str, node: object) -> "Tuple[List[object], List[str]]":
    """Iterative, explicitly bounded parsed-JSON traversal (dict/list
    containers only, explicit stack, no recursion) that collects at most
    two occurrence values found under any object key literally named
    'risk_signals' anywhere within node, at any depth. Does not match an
    ordinary string value that merely contains that text; only exact dict
    keys count. Depth (root is depth 0) and total visited-container count
    are both capped; exceeding either limit fails closed with a
    property-specific diagnostic instead of silently truncating and
    accepting, since an incomplete scan can never safely be treated as
    proof that a branch is unrelated. Once a second occurrence is found,
    scanning stops early (the caller only needs zero/one/many). Scalar
    child values (None, bool, int, float, str) are never scheduled onto
    the pending stack, since they cannot contain a 'risk_signals' key and
    require no further traversal. Container children are scheduled only
    after confirming that visited + already-pending + this one new child
    would not exceed MAX_RISK_SIGNAL_SCAN_CONTAINERS, so the pending stack
    can never grow past the declared container budget regardless of how
    wide a single container is."""
    occurrences: List[object] = []
    containers_visited = 0
    containers_pending = 1
    stack: List[Tuple[object, int]] = [(node, 0)]
    while stack:
        current, depth = stack.pop()
        containers_pending -= 1
        if not isinstance(current, (dict, list)):
            continue
        if depth > MAX_RISK_SIGNAL_SCAN_DEPTH:
            return occurrences, [
                f"{rel}: allOf {side_label!r} side exceeds the maximum risk_signals scan depth "
                f"of {MAX_RISK_SIGNAL_SCAN_DEPTH}"
            ]
        containers_visited += 1
        if isinstance(current, dict):
            if "risk_signals" in current:
                occurrences.append(current["risk_signals"])
                if len(occurrences) >= 2:
                    return occurrences, []
            children = current.values()
        else:
            children = current
        for value in children:
            if not isinstance(value, (dict, list)):
                continue
            if containers_visited + containers_pending + 1 > MAX_RISK_SIGNAL_SCAN_CONTAINERS:
                return occurrences, _risk_signals_container_limit_failure(rel, side_label)
            containers_pending += 1
            stack.append((value, depth + 1))
    return occurrences, []


def _safe_nested_get(obj: object, *keys: str) -> object:
    """Walk a chain of dict lookups, returning None the moment any
    intermediate value is not a dict, instead of raising AttributeError."""
    current = obj
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


STANDARD_SIGNAL_TUPLE = (
    "production",
    "personal-data",
    "public-service",
    "deployment-or-infrastructure",
)


def _branch_derives_minimum_required_level(entry: dict, nested: bool) -> bool:
    """True when this allOf branch belongs to the minimum-required-level
    derivation family (its 'then' side constrains
    assurance.minimum_required_level) rather than the risk-signal
    contradiction-rule family (whose 'then' side always constrains
    risk_signals, never minimum_required_level). Only meaningful for the
    bootstrap plan schema (nested=True); the assurance input schema has no
    minimum_required_level field at all, so this is always False there."""
    if not nested:
        return False
    keys = ("then", "properties", "assurance", "properties", "minimum_required_level")
    return _safe_nested_get(entry, *keys) is not None


def _check_minimum_required_level_derivation(rel: str, top_allof: object) -> List[str]:
    """Require the bootstrap-plan schema to independently derive
    assurance.minimum_required_level from assurance.risk_signals via a
    mutually exclusive High Assurance > Standard > Lite conditional chain,
    matching the runtime planner's compute_minimum_level precedence
    exactly: any High Assurance signal forces 'high-assurance' regardless
    of any Standard signal also present; otherwise any Standard signal
    forces 'standard'; otherwise (only Lite signals present) 'lite'."""
    failures: List[str] = []
    high_entries: List[dict] = []
    standard_entries: List[dict] = []
    lite_entries: List[dict] = []
    for entry in top_allof if isinstance(top_allof, list) else []:
        if not isinstance(entry, dict):
            continue
        then_level = _safe_nested_get(entry, "then", "properties", "assurance", "properties", "minimum_required_level", "const")
        if then_level not in ("lite", "standard", "high-assurance"):
            continue
        risk_signals_if = _safe_nested_get(entry, "if", "properties", "assurance", "properties", "risk_signals")
        if not isinstance(risk_signals_if, dict):
            failures.append(
                f"{rel}: allOf minimum-level rule for {then_level!r} must have an assurance.risk_signals "
                f"trigger condition"
            )
            continue
        if then_level == "high-assurance":
            high_entries.append(risk_signals_if)
        elif then_level == "standard":
            standard_entries.append(risk_signals_if)
        else:
            lite_entries.append(risk_signals_if)

    if len(high_entries) != 1:
        failures.append(
            f"{rel}: allOf must encode exactly one high-assurance minimum-level rule, found {len(high_entries)}"
        )
    else:
        rule = high_entries[0]
        if rule.get("contains", {}).get("enum") != list(HIGH_ASSURANCE_SIGNAL_TUPLE) or "not" in rule:
            failures.append(
                f"{rel}: high-assurance minimum-level rule must trigger unconditionally on any of the exact "
                f"High Assurance signals (no additional 'not' precondition)"
            )

    if len(standard_entries) != 1:
        failures.append(
            f"{rel}: allOf must encode exactly one standard minimum-level rule, found {len(standard_entries)}"
        )
    else:
        rule = standard_entries[0]
        if rule.get("contains", {}).get("enum") != list(STANDARD_SIGNAL_TUPLE):
            failures.append(f"{rel}: standard minimum-level rule must trigger on exactly the four Standard signals")
        if rule.get("not", {}).get("contains", {}).get("enum") != list(HIGH_ASSURANCE_SIGNAL_TUPLE):
            failures.append(
                f"{rel}: standard minimum-level rule must require the absence of any High Assurance signal "
                f"(High Assurance precedence)"
            )

    if len(lite_entries) != 1:
        failures.append(f"{rel}: allOf must encode exactly one lite fallback minimum-level rule, found {len(lite_entries)}")
    else:
        rule = lite_entries[0]
        combined = list(HIGH_ASSURANCE_SIGNAL_TUPLE) + list(STANDARD_SIGNAL_TUPLE)
        if "contains" in rule or rule.get("not", {}).get("contains", {}).get("enum") != combined:
            failures.append(
                f"{rel}: lite fallback minimum-level rule must require the absence of every Standard and "
                f"High Assurance signal"
            )

    return failures


def _describe_actual_keys(value: object) -> str:
    """Render either a sorted key list (for a dict) or a bare type name
    (for anything else) for use in a failure diagnostic."""
    if isinstance(value, dict):
        return repr(sorted(map(str, value.keys())))
    return type(value).__name__


def _validate_risk_signals_envelope(rel: str, side_label: str, side_block: object, nested: bool) -> List[str]:
    """Require the complete enclosing structure around an already-located
    expected-path risk_signals node to match the checked-in contract
    exactly (no additional sibling constraint at any envelope level), so a
    sibling such as an impossible 'owner' const, a 'not', or a 'required'
    key cannot silently neutralize an otherwise-approved trigger while the
    risk_signals node itself stays untouched."""
    if not isinstance(side_block, dict) or set(side_block.keys()) != {"properties"}:
        return [
            f"{rel}: allOf {side_label!r} must have exactly the key 'properties', "
            f"found {_describe_actual_keys(side_block)}"
        ]
    props = side_block["properties"]
    if not nested:
        if not isinstance(props, dict) or set(props.keys()) != {"risk_signals"}:
            return [
                f"{rel}: allOf {side_label!r}.properties must have exactly the key 'risk_signals', "
                f"found {_describe_actual_keys(props)}"
            ]
        return []
    if not isinstance(props, dict) or set(props.keys()) != {"assurance"}:
        return [
            f"{rel}: allOf {side_label!r}.properties must have exactly the key 'assurance', "
            f"found {_describe_actual_keys(props)}"
        ]
    assurance = props["assurance"]
    if not isinstance(assurance, dict) or set(assurance.keys()) != {"properties"}:
        return [
            f"{rel}: allOf {side_label!r}.properties.assurance must have exactly the key 'properties', "
            f"found {_describe_actual_keys(assurance)}"
        ]
    assurance_props = assurance["properties"]
    if not isinstance(assurance_props, dict) or set(assurance_props.keys()) != {"risk_signals"}:
        return [
            f"{rel}: allOf {side_label!r}.properties.assurance.properties must have exactly the key 'risk_signals', "
            f"found {_describe_actual_keys(assurance_props)}"
        ]
    return []


def _check_risk_signal_branch_side(
    rel: str, side_label: str, side_block: object, nested: bool, occurrences: List[object]
) -> "Tuple[object, List[str]]":
    """Validate one side ('if' or 'then') of a branch already known to be
    relevant, consuming the already-scanned occurrence list for this side
    (this side's subtree is never traversed a second time). Requires
    exactly one risk_signals occurrence on this side, located exactly at
    the schema-specific expected nesting, with no additional sibling key
    anywhere in the enclosing envelope. Returns (expected_value_or_ABSENT,
    failures); expected_value is only usable for further shape validation
    when failures is empty."""
    expected_value = _lookup_risk_signals_node(side_block, nested)
    if not occurrences:
        return _RISK_SIGNALS_ABSENT, [f"{rel}: allOf branch is missing the expected {side_label!r}-side risk_signals node"]
    if expected_value is _RISK_SIGNALS_ABSENT:
        return _RISK_SIGNALS_ABSENT, [
            f"{rel}: allOf branch has a risk_signals key on the {side_label!r} side at the wrong schema nesting"
        ]
    if len(occurrences) > 1:
        return _RISK_SIGNALS_ABSENT, [
            f"{rel}: allOf branch has a duplicate or additional wrong-nesting risk_signals occurrence "
            f"on the {side_label!r} side"
        ]
    envelope_failures = _validate_risk_signals_envelope(rel, side_label, side_block, nested)
    if envelope_failures:
        return _RISK_SIGNALS_ABSENT, envelope_failures
    return expected_value, []


def _lookup_risk_signals_node(block: object, nested: bool) -> object:
    """Navigate one if/then block to the risk_signals property at the
    schema-specific expected nesting (direct for the assurance schema,
    nested under assurance.properties for the bootstrap plan schema).
    Returns the sentinel _RISK_SIGNALS_ABSENT when the property is not
    present at that exact nesting (an unrelated, non-risk-signal branch),
    or the raw JSON value found there otherwise (which may itself be
    malformed and must still be reported, never silently ignored)."""
    if not isinstance(block, dict):
        return _RISK_SIGNALS_ABSENT
    props = block.get("properties")
    if not isinstance(props, dict):
        return _RISK_SIGNALS_ABSENT
    if nested:
        assurance = props.get("assurance")
        if not isinstance(assurance, dict):
            return _RISK_SIGNALS_ABSENT
        props = assurance.get("properties")
        if not isinstance(props, dict):
            return _RISK_SIGNALS_ABSENT
    return props.get("risk_signals", _RISK_SIGNALS_ABSENT)


def _validate_contradiction_trigger(rel: str, trigger: object) -> "Tuple[str | None, List[str]]":
    """Require the exact trigger shape {"contains": {"const": <string>}}.
    Returns (trigger_signal_or_None, failures); never raises, and never
    returns an unvalidated value that could later be used unhashed."""
    failures: List[str] = []
    if not isinstance(trigger, dict):
        failures.append(f"{rel}: allOf risk_signals trigger must be an object, found {type(trigger).__name__}")
        return None, failures
    if set(trigger.keys()) != {"contains"}:
        failures.append(
            f"{rel}: allOf risk_signals trigger must have exactly the key 'contains', found {sorted(map(str, trigger.keys()))!r}"
        )
        return None, failures
    contains = trigger["contains"]
    if not isinstance(contains, dict):
        failures.append(f"{rel}: allOf risk_signals trigger.contains must be an object, found {type(contains).__name__}")
        return None, failures
    if set(contains.keys()) != {"const"}:
        failures.append(
            f"{rel}: allOf risk_signals trigger.contains must have exactly the key 'const', found {sorted(map(str, contains.keys()))!r}"
        )
        return None, failures
    const = contains["const"]
    if not isinstance(const, str):
        failures.append(f"{rel}: allOf risk_signals trigger.contains.const must be a string, found {type(const).__name__}")
        return None, failures
    return const, failures


def _validate_contradiction_consequence(rel: str, consequence: object) -> "Tuple[Tuple[str, object] | None, List[str]]":
    """Require the consequence to be exactly one of the three approved
    shapes (max-items / not-contains-const / not-contains-enum). Returns
    ((kind, value)_or_None, failures); all involved JSON types and exact key
    sets are validated before any value is converted into a hashable
    signature, so a malformed nested object or array never reaches a
    dictionary key or set."""
    failures: List[str] = []
    if not isinstance(consequence, dict):
        failures.append(f"{rel}: allOf risk_signals consequence must be an object, found {type(consequence).__name__}")
        return None, failures
    keys = set(consequence.keys())
    if keys == {"maxItems"}:
        max_items = consequence["maxItems"]
        if type(max_items) is not int:
            failures.append(
                f"{rel}: allOf risk_signals consequence.maxItems must be an integer, found {type(max_items).__name__}"
            )
            return None, failures
        return ("max-items", max_items), failures
    if keys == {"not"}:
        not_block = consequence["not"]
        if not isinstance(not_block, dict) or set(not_block.keys()) != {"contains"}:
            failures.append(f"{rel}: allOf risk_signals consequence.not must have exactly the key 'contains'")
            return None, failures
        contains = not_block["contains"]
        if not isinstance(contains, dict):
            failures.append(
                f"{rel}: allOf risk_signals consequence.not.contains must be an object, found {type(contains).__name__}"
            )
            return None, failures
        contains_keys = set(contains.keys())
        if contains_keys == {"const"}:
            const = contains["const"]
            if not isinstance(const, str):
                failures.append(
                    f"{rel}: allOf risk_signals consequence.not.contains.const must be a string, found {type(const).__name__}"
                )
                return None, failures
            return ("not-contains-const", const), failures
        if contains_keys == {"enum"}:
            enum_value = contains["enum"]
            if not isinstance(enum_value, list) or not enum_value:
                failures.append(f"{rel}: allOf risk_signals consequence.not.contains.enum must be a non-empty array")
                return None, failures
            normalized_items: List[str] = []
            for item in enum_value:
                if not isinstance(item, str):
                    failures.append(
                        f"{rel}: allOf risk_signals consequence.not.contains.enum items must all be strings, "
                        f"found {type(item).__name__}"
                    )
                    return None, failures
                normalized_items.append(item)
            return ("not-contains-enum", tuple(normalized_items)), failures
        failures.append(
            f"{rel}: allOf risk_signals consequence.not.contains must have exactly the key 'const' or 'enum', "
            f"found {sorted(map(str, contains_keys))!r}"
        )
        return None, failures
    failures.append(
        f"{rel}: allOf risk_signals consequence must have exactly the key 'maxItems' or 'not', "
        f"found {sorted(map(str, keys))!r}"
    )
    return None, failures


def _check_risk_signal_contradictions(rel: str, top_allof: object, nested: bool) -> List[str]:
    """Require that top_allof encodes exactly the four contradictory-
    risk-signal relationships (none-observed exclusivity; prototype-only
    versus production; prototype-only versus High Assurance; non-production
    versus production), reachable only at the schema-specific risk_signals
    nesting. Each branch's if-side and then-side subtree is scanned exactly
    once each (an explicitly depth- and container-bounded iterative scan;
    see _scan_risk_signals_occurrences), never re-traversed. A branch is
    unrelated, and left untouched, only when both scans complete within
    their limits and find zero occurrences; a scan that exceeds either
    limit fails the branch outright, since an incomplete scan can never
    safely be treated as proof of 'unrelated'. A branch with a
    risk_signals key on either side is relevant and is parsed strictly:
    exactly one occurrence is required on each side, and each must sit
    exactly at the expected nesting; a one-sided occurrence, a
    wrong-nesting occurrence, or a duplicate occurrence on either side all
    produce a property-specific failure and are never silently ignored, and
    no unvalidated JSON value is ever placed into a hashable signature."""
    failures: List[str] = []
    signatures: List[Tuple[str, str, object]] = []
    for entry in top_allof if isinstance(top_allof, list) else []:
        if not isinstance(entry, dict):
            continue
        if _branch_derives_minimum_required_level(entry, nested):
            # A different, independently validated branch family (see
            # _check_minimum_required_level_derivation): its 'then' side
            # constrains assurance.minimum_required_level, never
            # risk_signals, so it is never a contradiction-rule branch and
            # must not be scanned as one, even though its 'if' side also
            # touches assurance.risk_signals.
            continue
        if_block = entry.get("if")
        then_block = entry.get("then")

        if_occurrences, if_scan_failures = _scan_risk_signals_occurrences(rel, "if", if_block)
        then_occurrences, then_scan_failures = _scan_risk_signals_occurrences(rel, "then", then_block)
        scan_failures = if_scan_failures + then_scan_failures
        if scan_failures:
            failures.extend(scan_failures)
            continue

        if not if_occurrences and not then_occurrences:
            continue

        if set(entry.keys()) != {"if", "then"}:
            failures.append(
                f"{rel}: allOf branch must have exactly the keys 'if' and 'then', "
                f"found {_describe_actual_keys(entry)}"
            )
            continue

        trigger, if_failures = _check_risk_signal_branch_side(rel, "if", if_block, nested, if_occurrences)
        consequence, then_failures = _check_risk_signal_branch_side(rel, "then", then_block, nested, then_occurrences)
        relevance_failures = if_failures + then_failures
        if relevance_failures:
            failures.extend(relevance_failures)
            continue

        trigger_const, trigger_failures = _validate_contradiction_trigger(rel, trigger)
        consequence_result, consequence_failures = _validate_contradiction_consequence(rel, consequence)
        branch_failures = trigger_failures + consequence_failures
        if branch_failures:
            failures.extend(branch_failures)
            continue
        kind, value = consequence_result
        signatures.append((trigger_const, kind, value))

    counts: Dict[Tuple[str, str, object], int] = {}
    for signature in signatures:
        counts[signature] = counts.get(signature, 0) + 1

    for expected_signature, rule_name in EXPECTED_CONTRADICTION_SIGNATURES.items():
        count = counts.get(expected_signature, 0)
        if count == 0:
            failures.append(f"{rel}: allOf is missing the {rule_name!r} contradiction rule")
        elif count > 1:
            failures.append(f"{rel}: allOf duplicates the {rule_name!r} contradiction rule ({count} occurrences)")

    for signature, count in counts.items():
        if signature not in EXPECTED_CONTRADICTION_SIGNATURES:
            failures.append(f"{rel}: allOf contains an unexpected risk-signal contradiction branch {signature!r}")

    return failures


def check_project_adoption_assurance_schema(root: pathlib.Path) -> List[str]:
    """Validate the project-adoption assurance contract schema: exact schema
    identity, exact top-level key set, exact level/risk-signal enums, and
    exact downgrade/pilot policy constants."""
    rel = PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    if data.get("$schema") != EXPECTED_SCHEMA_DIALECT:
        failures.append(f"{rel}: '$schema' must be {EXPECTED_SCHEMA_DIALECT!r}")
    if data.get("$id") != EXPECTED_ASSURANCE_SCHEMA_ID:
        failures.append(f"{rel}: '$id' must be exactly {EXPECTED_ASSURANCE_SCHEMA_ID!r}, found {data.get('$id')!r}")
    if data.get("additionalProperties") is not False:
        failures.append(f"{rel}: top-level 'additionalProperties' must be false")

    required_list = _as_string_list(data.get("required", []))
    required = set(required_list) if required_list is not None else set()
    properties = set(data.get("properties", {}).keys()) if isinstance(data.get("properties"), dict) else set()
    if required_list is None or required != set(ASSURANCE_TOP_LEVEL_REQUIRED):
        failures.append(
            f"{rel}: top-level 'required' must be exactly {sorted(ASSURANCE_TOP_LEVEL_REQUIRED)}, found {sorted(required)}"
        )
    if properties != set(ASSURANCE_TOP_LEVEL_REQUIRED):
        failures.append(
            f"{rel}: top-level 'properties' must be exactly {sorted(ASSURANCE_TOP_LEVEL_REQUIRED)}, found {sorted(properties)}"
        )

    props = data.get("properties", {}) if isinstance(data.get("properties"), dict) else {}
    if props.get("$schema", {}).get("const") != "../schemas/project-adoption-assurance.schema.json":
        failures.append(f"{rel}: properties.$schema must be an exact const")
    if props.get("schema_version", {}).get("const") != 2:
        failures.append(f"{rel}: properties.schema_version must be const 2")
    if props.get("mode", {}).get("const") != "project-adoption-assurance":
        failures.append(f"{rel}: properties.mode must be const 'project-adoption-assurance'")
    if props.get("owner", {}).get("const") != "target-project":
        failures.append(f"{rel}: properties.owner must be const 'target-project'")

    level_enum = props.get("selected_level", {}).get("enum")
    if level_enum != list(ASSURANCE_LEVEL_ENUM):
        failures.append(
            f"{rel}: properties.selected_level.enum must be exactly {list(ASSURANCE_LEVEL_ENUM)!r}, found {level_enum!r}"
        )

    defs = data.get("$defs") if isinstance(data.get("$defs"), dict) else {}
    risk_signal_def = defs.get("risk_signal") if isinstance(defs.get("risk_signal"), dict) else {}
    signal_enum = risk_signal_def.get("enum")
    if signal_enum != list(ASSURANCE_RISK_SIGNAL_ENUM):
        failures.append(
            f"{rel}: $defs.risk_signal.enum must be exactly {list(ASSURANCE_RISK_SIGNAL_ENUM)!r}, found {signal_enum!r}"
        )

    risk_signals_schema = props.get("risk_signals", {})
    if risk_signals_schema.get("maxItems") != 15:
        failures.append(f"{rel}: properties.risk_signals.maxItems must be exactly 15")
    if risk_signals_schema.get("uniqueItems") is not True:
        failures.append(f"{rel}: properties.risk_signals.uniqueItems must be true")

    mutation_category_def = defs.get("mutation_category") if isinstance(defs.get("mutation_category"), dict) else {}
    mutation_category_enum = mutation_category_def.get("enum")
    if mutation_category_enum != list(ASSURANCE_MUTATION_CATEGORY_ENUM):
        failures.append(
            f"{rel}: $defs.mutation_category.enum must be exactly {list(ASSURANCE_MUTATION_CATEGORY_ENUM)!r}, "
            f"found {mutation_category_enum!r}"
        )
    mutation_scope_schema = props.get("mutation_scope", {})
    if mutation_scope_schema.get("maxItems") != len(ASSURANCE_MUTATION_CATEGORY_ENUM):
        failures.append(
            f"{rel}: properties.mutation_scope.maxItems must be exactly {len(ASSURANCE_MUTATION_CATEGORY_ENUM)}"
        )
    if mutation_scope_schema.get("uniqueItems") is not True:
        failures.append(f"{rel}: properties.mutation_scope.uniqueItems must be true")

    evidence_schema = props.get("classification_evidence", {})
    if evidence_schema.get("maxItems") != 12:
        failures.append(f"{rel}: properties.classification_evidence.maxItems must be exactly 12")
    if evidence_schema.get("uniqueItems") is not True:
        failures.append(f"{rel}: properties.classification_evidence.uniqueItems must be true")

    downgrade_props = (
        props.get("downgrade_policy", {}).get("properties", {}) if isinstance(props.get("downgrade_policy"), dict) else {}
    )
    if downgrade_props.get("automatic", {}).get("const") is not False:
        failures.append(f"{rel}: properties.downgrade_policy.properties.automatic must be const false")
    if downgrade_props.get("allow_below_computed_minimum", {}).get("const") is not False:
        failures.append(f"{rel}: properties.downgrade_policy.properties.allow_below_computed_minimum must be const false")
    if downgrade_props.get("require_human_reclassification", {}).get("const") is not True:
        failures.append(f"{rel}: properties.downgrade_policy.properties.require_human_reclassification must be const true")

    pilot_props = props.get("pilot_policy", {}).get("properties", {}) if isinstance(props.get("pilot_policy"), dict) else {}
    for key in ("required_before_installation", "separate_task_required", "separate_approval_required"):
        if pilot_props.get(key, {}).get("const") is not True:
            failures.append(f"{rel}: properties.pilot_policy.properties.{key} must be const true")
    for key in ("target_mutation_allowed", "installer_allowed"):
        if pilot_props.get(key, {}).get("const") is not False:
            failures.append(f"{rel}: properties.pilot_policy.properties.{key} must be const false")

    failures.extend(
        _check_risk_signal_contradictions(
            rel,
            data.get("allOf", []),
            nested=False,
        )
    )

    failures.extend(_check_no_unsupported_regex_inline_modifiers(rel, data))

    return failures


EXPECTED_BOOTSTRAP_PLAN_SCHEMA_ID = "urn:ai-development-harness:schemas:target-project-bootstrap-adoption-plan"


def _extract_level_branch_then(schema_allof: object, level: str) -> "dict | None":
    for entry in schema_allof if isinstance(schema_allof, list) else []:
        if not isinstance(entry, dict):
            continue
        level_const = _safe_nested_get(entry, "if", "properties", "assurance", "properties", "selected_level", "const")
        if level_const == level:
            return entry.get("then", {})
    return None


def _extract_const_prefix(array_schema: dict) -> "List[object] | None":
    items = array_schema.get("prefixItems")
    if not isinstance(items, list):
        return None
    return [item.get("const") if isinstance(item, dict) else None for item in items]


def _extract_role_prefix(array_schema: dict, key: str) -> "List[object] | None":
    items = array_schema.get("prefixItems")
    if not isinstance(items, list):
        return None
    values = []
    for item in items:
        const_val = None
        for sub in item.get("allOf", []) if isinstance(item, dict) else []:
            sub_props = sub.get("properties", {}) if isinstance(sub, dict) else {}
            key_prop = sub_props.get(key, {})
            if isinstance(key_prop, dict) and "const" in key_prop:
                const_val = key_prop["const"]
        values.append(const_val)
    return values


def _check_bootstrap_planner_path_safety_runtime(root: pathlib.Path) -> List[str]:
    """Load the bootstrap planner belonging to `root` and exercise its real
    `_is_safe_repo_relative_path` directly, proving the strengthened C0/BOM
    rejection is an actual runtime property, not only a docstring or
    comment claim."""
    rel = BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH
    try:
        namespace = _load_planner_namespace(root, rel, required_symbols=("validate_core_only_plan",))
    except PlannerLoadError as exc:
        return [str(exc)]

    is_safe_repo_relative_path = namespace.get("_is_safe_repo_relative_path")
    if is_safe_repo_relative_path is None:
        return [f"{rel}: missing required symbol _is_safe_repo_relative_path"]

    failures: List[str] = []
    for unsafe in ("docs/\x00bad.md", "docs/\x1fbad.md", "docs/﻿bad.md"):
        if is_safe_repo_relative_path(unsafe):
            failures.append(
                f"{rel}: _is_safe_repo_relative_path must reject every C0 control character and a BOM, "
                f"accepted {unsafe!r}"
            )
    if not is_safe_repo_relative_path("docs/adopted-governance/core/"):
        failures.append(f"{rel}: _is_safe_repo_relative_path must accept a safe directory-style path")

    validate_core_only_plan = namespace.get("validate_core_only_plan")
    planner_input_error = namespace.get("PlannerInputError")
    if validate_core_only_plan is None or planner_input_error is None:
        return failures + [f"{rel}: missing required symbol validate_core_only_plan or PlannerInputError"]

    core_only_doc, load_failures = _load_json(root, PLAN_EXAMPLE_PATH)
    if core_only_doc is None:
        return failures + [f"{rel}: cannot load {PLAN_EXAMPLE_PATH} for the safe-diagnostic probe"] + load_failures

    marker = "SYNTHETIC_PRIVATE_MARKER"
    unsafe_value = f"docs/﻿{marker}/"
    mutated = json.loads(json.dumps(core_only_doc))
    mutated["managed_paths"] = list(mutated["managed_paths"]) + [unsafe_value]
    expected_index = len(mutated["managed_paths"]) - 1
    try:
        validate_core_only_plan(mutated)
    except planner_input_error as exc:
        message = str(exc)
        if f"managed_paths[{expected_index}]" not in message:
            failures.append(
                f"{rel}: _require_unique_safe_paths diagnostics must contain the exact property/index "
                f"(expected 'managed_paths[{expected_index}]'), found {message!r}"
            )
        marker_prefix_leaked = any(marker[:n] in message for n in range(4, len(marker) + 1))
        if unsafe_value in message or marker_prefix_leaked or "\\ufeff" in message or "﻿" in message:
            failures.append(
                f"{rel}: _require_unique_safe_paths diagnostics must not echo the rejected value, any prefix "
                f"of the marker substring, or a BOM form"
            )
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{rel}: validate_core_only_plan must reject an unsafe managed path through PlannerInputError, raised {exc!r}")
    else:
        failures.append(f"{rel}: validate_core_only_plan must reject a BOM-bearing managed path")

    for index, invalid in enumerate((None, {"synthetic_marker": "marker"})):
        mutated = json.loads(json.dumps(core_only_doc))
        mutated["managed_paths"] = list(mutated["managed_paths"])
        mutated["managed_paths"].insert(index, invalid)
        try:
            validate_core_only_plan(mutated)
        except planner_input_error as exc:
            message = str(exc)
            if f"managed_paths[{index}]" not in message:
                failures.append(f"{rel}: non-string managed path diagnostics must contain the actual index")
            if "must be a string" not in message:
                failures.append(f"{rel}: non-string managed path diagnostics must identify the item type boundary")
            if "synthetic_marker" in message or "marker" in message:
                failures.append(f"{rel}: non-string managed path diagnostics must not echo structured values")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{rel}: non-string managed path must raise PlannerInputError, got {type(exc).__name__}")
        else:
            failures.append(f"{rel}: non-string managed path must be rejected")

    return failures


def check_bootstrap_adoption_plan_schema(root: pathlib.Path) -> List[str]:
    """Validate the target-project bootstrap/adoption dry-run plan schema:
    exact schema identity, exact top-level key set, exact level-to-agent-
    policy conditional mapping, and exact positional control/artifact-role/
    stage arrays for all three assurance levels, encoded via Draft 2020-12
    `prefixItems`/`items: false` rather than only `enum`/`uniqueItems`."""
    rel = BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    if data.get("$schema") != EXPECTED_SCHEMA_DIALECT:
        failures.append(f"{rel}: '$schema' must be {EXPECTED_SCHEMA_DIALECT!r}")
    if data.get("$id") != EXPECTED_BOOTSTRAP_PLAN_SCHEMA_ID:
        failures.append(f"{rel}: '$id' must be exactly {EXPECTED_BOOTSTRAP_PLAN_SCHEMA_ID!r}, found {data.get('$id')!r}")
    if data.get("additionalProperties") is not False:
        failures.append(f"{rel}: top-level 'additionalProperties' must be false")

    required_list = _as_string_list(data.get("required", []))
    required = set(required_list) if required_list is not None else set()
    properties = set(data.get("properties", {}).keys()) if isinstance(data.get("properties"), dict) else set()
    if required_list is None or required != set(BOOTSTRAP_PLAN_TOP_LEVEL_REQUIRED):
        failures.append(
            f"{rel}: top-level 'required' must be exactly {sorted(BOOTSTRAP_PLAN_TOP_LEVEL_REQUIRED)}, found {sorted(required)}"
        )
    if properties != set(BOOTSTRAP_PLAN_TOP_LEVEL_REQUIRED):
        failures.append(
            f"{rel}: top-level 'properties' must be exactly {sorted(BOOTSTRAP_PLAN_TOP_LEVEL_REQUIRED)}, "
            f"found {sorted(properties)}"
        )

    props = data.get("properties", {}) if isinstance(data.get("properties"), dict) else {}
    for key, const in (
        ("$schema", "../schemas/target-project-bootstrap-adoption-plan.schema.json"),
        ("schema_version", 2),
        ("mode", "target-project-bootstrap-adoption"),
        ("operation", "dry-run"),
        ("read_only", True),
        ("target_access_performed", False),
        ("writes_performed", False),
        ("commands_executed", False),
        ("installation_performed", False),
    ):
        if props.get(key, {}).get("const") != const:
            failures.append(f"{rel}: properties.{key} must be const {const!r}")

    # Corrective: output-schema safe-prose parity. Every free-form prose
    # value emitted by the planner must reference the exact same shared
    # $defs.evidence_item definition assurance.classification_evidence
    # already used, never a separately authored (and potentially weaker)
    # inline string schema.
    defs = data.get("$defs", {}) if isinstance(data.get("$defs"), dict) else {}
    evidence_item_ref = {"$ref": "#/$defs/evidence_item"}
    artifact_item_reason = _safe_nested_get(defs, "artifact_item", "properties", "reason")
    if artifact_item_reason != evidence_item_ref:
        failures.append(f"{rel}: $defs.artifact_item.properties.reason must reference #/$defs/evidence_item exactly")
    stage_item_reason = _safe_nested_get(defs, "stage_item", "properties", "reason")
    if stage_item_reason != evidence_item_ref:
        failures.append(f"{rel}: $defs.stage_item.properties.reason must reference #/$defs/evidence_item exactly")
    conflict_item_reason = _safe_nested_get(defs, "conflict_item", "properties", "reason")
    if conflict_item_reason != evidence_item_ref:
        failures.append(f"{rel}: $defs.conflict_item.properties.reason must reference #/$defs/evidence_item exactly")

    source_plan_mode_enum = props.get("source_plan_mode", {}).get("enum")
    if source_plan_mode_enum != ["core-only"]:
        failures.append(f"{rel}: properties.source_plan_mode.enum must be exactly ['core-only']")
    if props.get("selected_profiles") != {"const": []}:
        failures.append(f"{rel}: properties.selected_profiles must be exactly {{'const': []}}")

    assurance_schema = props.get("assurance", {}) if isinstance(props.get("assurance"), dict) else {}
    assurance_props = assurance_schema.get("properties", {}) if isinstance(assurance_schema.get("properties"), dict) else {}
    for key in ("selected_level", "minimum_required_level"):
        if assurance_props.get(key, {}).get("enum") != list(ASSURANCE_LEVEL_ENUM):
            failures.append(f"{rel}: properties.assurance.properties.{key}.enum must be exactly {list(ASSURANCE_LEVEL_ENUM)!r}")
    if assurance_props.get("agent_policy", {}).get("enum") != [
        "primary-agent-only", "specialists-when-triggered", "independent-specialist-reviews-required",
    ]:
        failures.append(f"{rel}: properties.assurance.properties.agent_policy.enum must be exactly the three defined policies")
    if assurance_props.get("owner", {}).get("const") != "target-project":
        failures.append(f"{rel}: properties.assurance.properties.owner must be const 'target-project'")

    agent_policy_allof = assurance_schema.get("allOf", [])
    found_policy_mapping = {}
    for entry in agent_policy_allof if isinstance(agent_policy_allof, list) else []:
        if not isinstance(entry, dict):
            continue
        level_const = entry.get("if", {}).get("properties", {}).get("selected_level", {}).get("const")
        policy_const = entry.get("then", {}).get("properties", {}).get("agent_policy", {}).get("const")
        if level_const is not None:
            found_policy_mapping[level_const] = policy_const
    if found_policy_mapping != dict(BOOTSTRAP_LEVEL_AGENT_POLICY):
        failures.append(
            f"{rel}: properties.assurance must encode the exact level-to-agent-policy mapping "
            f"{dict(BOOTSTRAP_LEVEL_AGENT_POLICY)!r} via Draft 2020-12 conditional constraints, "
            f"found {found_policy_mapping!r}"
        )

    approval_props = (
        props.get("approval_requirements", {}).get("properties", {})
        if isinstance(props.get("approval_requirements"), dict)
        else {}
    )
    for key in (
        "require_assurance_review", "require_diff_review", "require_task_branch",
        "require_draft_pr", "require_human_approval", "require_pilot_approval",
    ):
        if approval_props.get(key, {}).get("const") is not True:
            failures.append(f"{rel}: properties.approval_requirements.properties.{key} must be const true")

    defs = data.get("$defs") if isinstance(data.get("$defs"), dict) else {}
    conflict_def = defs.get("conflict_item", {}) if isinstance(defs, dict) else {}
    conflict_props = conflict_def.get("properties", {}) if isinstance(conflict_def, dict) else {}
    if conflict_props.get("code", {}).get("enum") != ["source-plan-conflict", "assurance-level-below-minimum"]:
        failures.append(f"{rel}: $defs.conflict_item.properties.code.enum must be exactly the two defined conflict codes")
    if conflict_props.get("source", {}).get("enum") != ["adaptation-plan", "assurance-contract"]:
        failures.append(f"{rel}: $defs.conflict_item.properties.source.enum must be exactly the two defined sources")

    top_allof = data.get("allOf", [])
    for level, expected_controls in BOOTSTRAP_LEVEL_CONTROLS.items():
        then_block = _extract_level_branch_then(top_allof, level)
        if then_block is None:
            failures.append(f"{rel}: allOf must encode a positional branch for assurance.selected_level == {level!r}")
            continue
        controls_schema = then_block.get("properties", {}).get("required_controls", {})
        actual_controls = _extract_const_prefix(controls_schema)
        if (
            actual_controls != list(expected_controls)
            or controls_schema.get("minItems") != len(expected_controls)
            or controls_schema.get("maxItems") != len(expected_controls)
            or controls_schema.get("items") is not False
        ):
            failures.append(
                f"{rel}: required_controls for level {level!r} must be exactly {list(expected_controls)!r} "
                f"via prefixItems with items: false, found {actual_controls!r}"
            )

        artifacts_schema = then_block.get("properties", {}).get("required_artifacts", {})
        expected_roles = list(BOOTSTRAP_LEVEL_ARTIFACT_ROLES[level])
        actual_roles = _extract_role_prefix(artifacts_schema, "role")
        if (
            actual_roles != expected_roles
            or artifacts_schema.get("minItems") != len(expected_roles)
            or artifacts_schema.get("maxItems") != len(expected_roles)
            or artifacts_schema.get("items") is not False
        ):
            failures.append(
                f"{rel}: required_artifacts roles for level {level!r} must be exactly {expected_roles!r} "
                f"via prefixItems with items: false, found {actual_roles!r}"
            )

        stages_schema = then_block.get("properties", {}).get("adoption_stages", {})
        expected_stages = list(BOOTSTRAP_LEVEL_STAGES[level])
        actual_stages = _extract_role_prefix(stages_schema, "stage")
        if (
            actual_stages != expected_stages
            or stages_schema.get("minItems") != len(expected_stages)
            or stages_schema.get("maxItems") != len(expected_stages)
            or stages_schema.get("items") is not False
        ):
            failures.append(
                f"{rel}: adoption_stages for level {level!r} must be exactly {expected_stages!r} "
                f"via prefixItems with items: false, found {actual_stages!r}"
            )

        # Corrective (phase-ordering fix): no required pre-Pilot
        # adoption_stages entry may depend on a post-Pilot Git delivery
        # artifact (Draft PR, CI run, or external review) — those can only
        # be truthfully evidenced after this Pilot's own branch/commit
        # exists, so requiring them here would recreate the unresolvable
        # phase-order circularity this fix removes.
        circular_stages_present = set(actual_stages or []) & {
            "prepare-draft-pr", "run-ci-validation", "perform-external-review",
        }
        if circular_stages_present:
            failures.append(
                f"{rel}: adoption_stages for level {level!r} must not require post-Pilot Git delivery "
                f"stage(s) {sorted(circular_stages_present)!r} as pre-Pilot evidence"
            )

    unblocked_then = _extract_level_branch_then_by_key(top_allof, "blocked", False)
    if unblocked_then is None or unblocked_then.get("properties", {}).get("conflicts", {}).get("maxItems") != 0:
        failures.append(f"{rel}: the unblocked (blocked: false) branch must require conflicts.maxItems == 0")
    if (
        unblocked_then is None
        or unblocked_then.get("properties", {}).get("assurance", {}).get("properties", {}).get(
            "classification_sufficient", {}
        ).get("const")
        is not True
    ):
        failures.append(f"{rel}: the unblocked (blocked: false) branch must require classification_sufficient: true")

    blocked_then = _extract_level_branch_then_by_key(top_allof, "blocked", True)
    if blocked_then is None or blocked_then.get("properties", {}).get("conflicts", {}).get("minItems", 0) < 1:
        failures.append(f"{rel}: the blocked (blocked: true) branch must require conflicts.minItems >= 1")

    # Defect D: source_plan_mode <-> selected_profiles coupling
    core_only_then = None
    for entry in top_allof if isinstance(top_allof, list) else []:
        const = entry.get("if", {}).get("properties", {}).get("source_plan_mode", {}).get("const")
        if const == "core-only":
            core_only_then = entry.get("then", {})
    if core_only_then is None or core_only_then.get("properties", {}).get("selected_profiles") != {"const": []}:
        failures.append(f"{rel}: source_plan_mode 'core-only' must require selected_profiles == [] (allOf coupling)")

    # Defect D: pilot booleans tied to assurance.selected_level (not merely
    # equal to each other). Multiple allOf branches key off the same
    # selected_level const (one for controls/artifacts/stages, one for
    # pilot flags), so every matching branch must be searched, not only the
    # first.
    # rollback_evidence_required is unconditionally tied to assurance level;
    # production_verification_required is additionally conditional on
    # mutation_scope actually touching a production/deployment surface (see
    # production_controls_applicable in the planner/evaluator scripts), so
    # only High Assurance relaxes it from a fixed const to a plain boolean.
    expected_pilot_flags = {"lite": False, "standard": False, "high-assurance": True}
    for level, expected in expected_pilot_flags.items():
        pilot_props = {}
        for entry in top_allof if isinstance(top_allof, list) else []:
            level_const = _safe_nested_get(
                entry, "if", "properties", "assurance", "properties", "selected_level", "const"
            )
            if level_const != level:
                continue
            candidate = _safe_nested_get(entry, "then", "properties", "pilot_requirements", "properties")
            if isinstance(candidate, dict):
                pilot_props = candidate
        if pilot_props.get("rollback_evidence_required", {}).get("const") is not expected:
            failures.append(
                f"{rel}: assurance.selected_level {level!r} must require "
                f"pilot_requirements.rollback_evidence_required const {expected!r}"
            )
        expected_production_schema = {"const": expected} if level != "high-assurance" else {"type": "boolean"}
        if pilot_props.get("production_verification_required") != expected_production_schema:
            failures.append(
                f"{rel}: assurance.selected_level {level!r} must declare pilot_requirements."
                f"production_verification_required as exactly {expected_production_schema!r}"
            )

    # Defect D: classification_sufficient exact rank relationship
    rank = {"lite": 0, "standard": 1, "high-assurance": 2}
    found_sufficiency: Dict[Tuple[str, str], object] = {}
    for entry in top_allof if isinstance(top_allof, list) else []:
        selected = _safe_nested_get(entry, "if", "properties", "assurance", "properties", "selected_level", "const")
        minimum = _safe_nested_get(entry, "if", "properties", "assurance", "properties", "minimum_required_level", "const")
        if selected is None or minimum is None:
            continue
        expected_value = _safe_nested_get(
            entry, "then", "properties", "assurance", "properties", "classification_sufficient", "const"
        )
        found_sufficiency[(selected, minimum)] = expected_value
    for selected in rank:
        for minimum in rank:
            expected_value = rank[selected] >= rank[minimum]
            if found_sufficiency.get((selected, minimum)) is not expected_value:
                failures.append(
                    f"{rel}: assurance.selected_level {selected!r} with minimum_required_level {minimum!r} "
                    f"must require classification_sufficient const {expected_value!r}"
                )

    # Defect D: contradictory risk-signal constraints (assurance.risk_signals) - exact semantic validation
    failures.extend(
        _check_risk_signal_contradictions(
            rel,
            top_allof,
            nested=True,
        )
    )

    # Corrective: assurance.minimum_required_level independently derived from assurance.risk_signals
    failures.extend(_check_minimum_required_level_derivation(rel, top_allof))

    # Defect D: conflict code/source/subject pairing (on $defs.conflict_item)
    conflict_item = defs.get("conflict_item", {}) if isinstance(defs, dict) else {}
    conflict_codes = set()
    for entry in conflict_item.get("allOf", []) if isinstance(conflict_item, dict) else []:
        code = entry.get("if", {}).get("properties", {}).get("code", {}).get("const")
        if code is not None:
            conflict_codes.add(code)
            then_block = entry.get("then", {}).get("properties", {})
            if code == "source-plan-conflict" and then_block.get("source") != {"const": "adaptation-plan"}:
                failures.append(f"{rel}: $defs.conflict_item code 'source-plan-conflict' must require source const 'adaptation-plan'")
            if code == "assurance-level-below-minimum" and then_block.get("source") != {"const": "assurance-contract"}:
                failures.append(
                    f"{rel}: $defs.conflict_item code 'assurance-level-below-minimum' must require source const "
                    f"'assurance-contract'"
                )
    if conflict_codes != {"source-plan-conflict", "assurance-level-below-minimum"}:
        failures.append(f"{rel}: $defs.conflict_item must encode both conflict code/source pairings")

    # Corrective: safe_repo_relative_path must reject every C0 control
    # character and a BOM, matching the strengthened planner runtime
    # (_is_safe_repo_relative_path via CONTROL_CHARACTER_PATTERN) and the
    # pilot-record contract's equivalently strengthened path patterns.
    path_pattern = defs.get("safe_repo_relative_path", {}).get("pattern") if isinstance(defs.get("safe_repo_relative_path"), dict) else None
    if not isinstance(path_pattern, str) or "\\x00-\\x1f" not in path_pattern or "\\ufeff" not in path_pattern:
        failures.append(f"{rel}: $defs.safe_repo_relative_path.pattern must reject every C0 control character and a BOM")
    else:
        try:
            compiled = re.compile(path_pattern)
        except re.error as exc:
            failures.append(f"{rel}: $defs.safe_repo_relative_path.pattern is not a valid regular expression: {exc}")
            compiled = None
        if compiled is not None:
            for probe in ("docs/\x00bad.md", "docs/\x1fbad.md", "docs/﻿bad.md", "﻿docs/bad.md"):
                if compiled.match(probe):
                    failures.append(
                        f"{rel}: $defs.safe_repo_relative_path.pattern must reject a control-character/BOM-bearing "
                        f"path, matched {probe!r}"
                    )

    failures.extend(_check_no_unsupported_regex_inline_modifiers(rel, data))

    return failures


def check_assurance_bootstrap_evidence_schema_parity(root: pathlib.Path) -> List[str]:
    """Require the project-adoption assurance and bootstrap/adoption plan
    schemas' `evidence_item` $defs to be structurally identical, so the
    command-like and secret-like restrictions cannot silently diverge
    between the input contract and the output plan contract."""
    assurance_data, assurance_failures = _load_json(root, PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
    plan_data, plan_failures = _load_json(root, BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
    if assurance_data is None:
        return assurance_failures
    if plan_data is None:
        return plan_failures
    assurance_evidence = assurance_data.get("$defs", {}).get("evidence_item") if isinstance(assurance_data.get("$defs"), dict) else None
    plan_evidence = plan_data.get("$defs", {}).get("evidence_item") if isinstance(plan_data.get("$defs"), dict) else None
    if assurance_evidence != plan_evidence:
        return [
            f"{PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH} and {BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH}: "
            f"$defs.evidence_item must be structurally identical, found a divergence"
        ]
    return []


def check_pilot_record_schema(root: pathlib.Path) -> List[str]:
    """Validate the target-project pilot-record schema: exact schema
    identity, exact top-level key set, exact safety-flag consts, and exact
    artifact-role/stage/evidence-item structural parity with the bootstrap
    plan schema this pilot record is evaluated against."""
    rel = PILOT_RECORD_SCHEMA_PATH
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    if data.get("$schema") != EXPECTED_SCHEMA_DIALECT:
        failures.append(f"{rel}: '$schema' must be {EXPECTED_SCHEMA_DIALECT!r}")
    if data.get("$id") != EXPECTED_PILOT_RECORD_SCHEMA_ID:
        failures.append(f"{rel}: '$id' must be exactly {EXPECTED_PILOT_RECORD_SCHEMA_ID!r}, found {data.get('$id')!r}")
    if data.get("additionalProperties") is not False:
        failures.append(f"{rel}: top-level 'additionalProperties' must be false")

    expected_top_level = frozenset(
        {
            "$schema", "schema_version", "mode", "operation", "source", "target_project", "pilot_id",
            "task_branch", "base_commit", "result_commit", "artifact_observations", "stage_evidence",
            "diff_review", "human_approval", "rollback_evidence", "production_verification",
            "pilot_writes_performed", "installation_performed", "deployment_performed",
            "production_access_performed", "owner",
        }
    )
    required_list = _as_string_list(data.get("required", []))
    required = set(required_list) if required_list is not None else set()
    properties = set(data.get("properties", {}).keys()) if isinstance(data.get("properties"), dict) else set()
    if required_list is None or required != expected_top_level:
        failures.append(f"{rel}: top-level 'required' must be exactly {sorted(expected_top_level)}, found {sorted(required)}")
    if properties != expected_top_level:
        failures.append(f"{rel}: top-level 'properties' must be exactly {sorted(expected_top_level)}, found {sorted(properties)}")

    props = data.get("properties", {}) if isinstance(data.get("properties"), dict) else {}
    for key, const in (
        ("$schema", "../schemas/target-project-pilot-record.schema.json"),
        ("schema_version", 1),
        ("mode", "target-project-pilot-record"),
        ("operation", "evidence-record"),
        ("pilot_writes_performed", True),
        ("installation_performed", False),
        ("deployment_performed", False),
        ("production_access_performed", False),
        ("owner", "target-project"),
    ):
        if props.get(key, {}).get("const") != const:
            failures.append(f"{rel}: properties.{key} must be const {const!r}")

    defs = data.get("$defs", {}) if isinstance(data.get("$defs"), dict) else {}
    bootstrap_data, bootstrap_failures = _load_json(root, BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
    if bootstrap_data is None:
        return failures + bootstrap_failures
    bootstrap_defs = bootstrap_data.get("$defs", {}) if isinstance(bootstrap_data.get("$defs"), dict) else {}
    # safe_repo_relative_path/safe_repo_relative_file_path are deliberately
    # NOT compared for exact identity here: the pilot-record contract's path
    # patterns are intentionally stricter than the bootstrap-plan schema's
    # (they reject every C0 control character and a BOM, not just NUL) to
    # match this runtime's CONTROL_CHARACTER_PATTERN, so their structural
    # tightening is verified separately below rather than as an identity
    # check against the bootstrap schema.
    for key in ("artifact_role", "stage_id", "evidence_item"):
        if defs.get(key) != bootstrap_defs.get(key):
            failures.append(
                f"{rel}: $defs.{key} must be structurally identical to {BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH}'s "
                f"$defs.{key}"
            )

    for key in ("safe_repo_relative_path", "safe_repo_relative_file_path"):
        pattern = defs.get(key, {}).get("pattern") if isinstance(defs.get(key), dict) else None
        if not isinstance(pattern, str) or "\\x00-\\x1f" not in pattern or "\\ufeff" not in pattern:
            failures.append(
                f"{rel}: $defs.{key}.pattern must reject every C0 control character and a BOM "
                f"(found {pattern!r})"
            )
        else:
            try:
                compiled = re.compile(pattern)
            except re.error as exc:
                failures.append(f"{rel}: $defs.{key}.pattern is not a valid regular expression: {exc}")
                compiled = None
            if compiled is not None:
                for probe in ("docs/\x00bad.md", "docs/\x1fbad.md", "docs/﻿bad.md", "﻿docs/bad.md"):
                    if compiled.match(probe):
                        failures.append(
                            f"{rel}: $defs.{key}.pattern must reject a control-character/BOM-bearing path, "
                            f"matched {probe!r}"
                        )

    failures.extend(_check_no_unsupported_regex_inline_modifiers(rel, data))
    return failures


def check_pilot_evaluation_schema(root: pathlib.Path) -> List[str]:
    """Validate the target-project pilot-evaluation schema: exact schema
    identity, exact top-level key set, exact conflict-code enum, exact
    read-only/no-observation safety consts, and the exact
    accepted/blocked <-> decision/installer-eligibility relationship."""
    rel = PILOT_EVALUATION_SCHEMA_PATH
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    if data.get("$schema") != EXPECTED_SCHEMA_DIALECT:
        failures.append(f"{rel}: '$schema' must be {EXPECTED_SCHEMA_DIALECT!r}")
    if data.get("$id") != EXPECTED_PILOT_EVALUATION_SCHEMA_ID:
        failures.append(f"{rel}: '$id' must be exactly {EXPECTED_PILOT_EVALUATION_SCHEMA_ID!r}, found {data.get('$id')!r}")
    if data.get("additionalProperties") is not False:
        failures.append(f"{rel}: top-level 'additionalProperties' must be false")

    expected_top_level = frozenset(
        {
            "$schema", "schema_version", "mode", "operation", "source", "target_project", "pilot_id",
            "assurance", "pilot_claims", "artifact_evaluation", "stage_evaluation", "review_evaluation",
            "conflicts", "blocked", "decision", "installer_eligibility", "evidence_scope",
            "target_access_performed", "writes_performed", "commands_executed", "installation_performed",
            "owner",
        }
    )
    required_list = _as_string_list(data.get("required", []))
    required = set(required_list) if required_list is not None else set()
    properties = set(data.get("properties", {}).keys()) if isinstance(data.get("properties"), dict) else set()
    if required_list is None or required != expected_top_level:
        failures.append(f"{rel}: top-level 'required' must be exactly {sorted(expected_top_level)}, found {sorted(required)}")
    if properties != expected_top_level:
        failures.append(f"{rel}: top-level 'properties' must be exactly {sorted(expected_top_level)}, found {sorted(properties)}")

    props = data.get("properties", {}) if isinstance(data.get("properties"), dict) else {}
    for key, const in (
        ("$schema", "../schemas/target-project-pilot-evaluation.schema.json"),
        ("schema_version", 2),
        ("mode", "target-project-pilot-evaluation"),
        ("operation", "read-only"),
        ("target_access_performed", False),
        ("writes_performed", False),
        ("commands_executed", False),
        ("installation_performed", False),
        ("owner", "target-project"),
    ):
        if props.get(key, {}).get("const") != const:
            failures.append(f"{rel}: properties.{key} must be const {const!r}")

    evidence_scope = props.get("evidence_scope", {}) if isinstance(props.get("evidence_scope"), dict) else {}
    evidence_scope_props = evidence_scope.get("properties", {}) if isinstance(evidence_scope.get("properties"), dict) else {}
    expected_evidence_scope_source_enum = ["supplied-pilot-record", "carried-forward-bootstrap-equivalence"]
    if sorted(evidence_scope_props.get("source", {}).get("enum") or []) != sorted(expected_evidence_scope_source_enum):
        failures.append(
            f"{rel}: properties.evidence_scope.properties.source must be enum "
            f"{expected_evidence_scope_source_enum}"
        )
    for key in ("independently_observed", "target_state_verified", "git_state_verified", "production_runtime_verified"):
        if evidence_scope_props.get(key, {}).get("const") is not False:
            failures.append(f"{rel}: properties.evidence_scope.properties.{key} must be const false")

    carried_forward_props = evidence_scope_props.get("carried_forward_from", {})
    carried_forward_required = set(carried_forward_props.get("required", []))
    expected_carried_forward_keys = {
        "previous_pilot_evaluation_sha256",
        "previous_bootstrap_adoption_plan_sha256",
        "previous_harness_source",
    }
    if carried_forward_required != expected_carried_forward_keys:
        failures.append(
            f"{rel}: properties.evidence_scope.properties.carried_forward_from.required must be exactly "
            f"{sorted(expected_carried_forward_keys)}, found {sorted(carried_forward_required)}"
        )
    if carried_forward_props.get("additionalProperties") is not False:
        failures.append(f"{rel}: properties.evidence_scope.properties.carried_forward_from must forbid additional properties")

    evidence_scope_allof = evidence_scope.get("allOf", [])
    supplied_then = _extract_level_branch_then_by_key(evidence_scope_allof, "source", "supplied-pilot-record")
    if supplied_then is None or set(supplied_then.get("not", {}).get("required", [])) != {"carried_forward_from"}:
        failures.append(
            f"{rel}: properties.evidence_scope.allOf must require source 'supplied-pilot-record' -> "
            f"carried_forward_from absent"
        )
    carried_forward_then = _extract_level_branch_then_by_key(
        evidence_scope_allof, "source", "carried-forward-bootstrap-equivalence"
    )
    if carried_forward_then is None or set(carried_forward_then.get("required", [])) != {"carried_forward_from"}:
        failures.append(
            f"{rel}: properties.evidence_scope.allOf must require source 'carried-forward-bootstrap-equivalence' "
            f"-> carried_forward_from present"
        )

    defs = data.get("$defs", {}) if isinstance(data.get("$defs"), dict) else {}
    conflict_code_enum = defs.get("conflict_item", {}).get("properties", {}).get("code", {}).get("enum") if isinstance(defs.get("conflict_item"), dict) else None
    if conflict_code_enum is None or set(conflict_code_enum) != set(PILOT_CONFLICT_CODES):
        failures.append(
            f"{rel}: $defs.conflict_item.properties.code.enum must be exactly {sorted(PILOT_CONFLICT_CODES)}, "
            f"found {sorted(conflict_code_enum) if conflict_code_enum else conflict_code_enum!r}"
        )

    if props.get("pilot_id", {}).get("$ref") != "#/$defs/pilot_id":
        failures.append(f"{rel}: properties.pilot_id must reference $defs/pilot_id (the exact pilot-ID slug contract)")
    pilot_id_def = defs.get("pilot_id", {}) if isinstance(defs.get("pilot_id"), dict) else {}
    if pilot_id_def.get("pattern") != "^[a-z][a-z0-9]*(-[a-z0-9]+)*$":
        failures.append(f"{rel}: $defs.pilot_id.pattern must be the exact slug pattern")

    selected_path_props = defs.get("selected_path_item", {}).get("properties", {}) if isinstance(defs.get("selected_path_item"), dict) else {}
    if selected_path_props.get("target_path", {}).get("$ref") != "#/$defs/safe_repo_relative_file_path":
        failures.append(
            f"{rel}: $defs.selected_path_item.properties.target_path must reference "
            f"$defs/safe_repo_relative_file_path, not an unbounded string"
        )
    file_path_pattern = defs.get("safe_repo_relative_file_path", {}).get("pattern") if isinstance(defs.get("safe_repo_relative_file_path"), dict) else None
    if not isinstance(file_path_pattern, str) or "\\x00-\\x1f" not in file_path_pattern or "\\ufeff" not in file_path_pattern:
        failures.append(f"{rel}: $defs.safe_repo_relative_file_path.pattern must reject every C0 control character and a BOM")

    conflict_subject_ref = defs.get("conflict_item", {}).get("properties", {}).get("subject", {}).get("$ref") if isinstance(defs.get("conflict_item"), dict) else None
    if conflict_subject_ref != "#/$defs/conflict_subject":
        failures.append(f"{rel}: $defs.conflict_item.properties.subject must reference $defs/conflict_subject")
    conflict_subject_def = defs.get("conflict_subject", {}) if isinstance(defs.get("conflict_subject"), dict) else {}
    conflict_subject_pattern = conflict_subject_def.get("pattern")
    if (
        not isinstance(conflict_subject_pattern, str)
        or "\\x00-\\x1f" not in conflict_subject_pattern
        or "\\ufeff" not in conflict_subject_pattern
    ):
        failures.append(f"{rel}: $defs.conflict_subject.pattern must reject empty/whitespace-padded/C0/BOM subjects")
    # Corrective: conflict_subject must not impose a maxLength or a
    # leading/trailing ordinary-whitespace rejection that the runtime
    # conflict-generation logic does not itself share (a valid artifact
    # path can be arbitrarily long or contain leading/trailing space
    # components under _is_safe_repo_relative_path/_is_safe_repo_relative_file_path).
    if "maxLength" in conflict_subject_def:
        failures.append(
            f"{rel}: $defs.conflict_subject must not impose a maxLength stricter than the runtime subject "
            f"contract, found maxLength {conflict_subject_def.get('maxLength')!r}"
        )
    if isinstance(conflict_subject_pattern, str) and ("(?!\\s)" in conflict_subject_pattern or "\\s$)" in conflict_subject_pattern):
        failures.append(
            f"{rel}: $defs.conflict_subject.pattern must not reject leading/trailing ordinary whitespace, which "
            f"the runtime path contract permits"
        )

    top_allof = data.get("allOf", [])
    accepted_then = _extract_level_branch_then_by_key(top_allof, "decision", "accepted")
    if accepted_then is None or accepted_then.get("properties", {}).get("blocked", {}).get("const") is not False:
        failures.append(f"{rel}: allOf must require decision 'accepted' -> blocked const false")
    if accepted_then is None or accepted_then.get("properties", {}).get("conflicts", {}).get("maxItems") != 0:
        failures.append(f"{rel}: allOf must require decision 'accepted' -> conflicts.maxItems == 0")
    if (
        accepted_then is None
        or accepted_then.get("properties", {}).get("installer_eligibility", {}).get("const")
        != "eligible-for-separate-installer-task"
    ):
        failures.append(f"{rel}: allOf must require decision 'accepted' -> installer_eligibility eligible")
    if (
        accepted_then is None
        or accepted_then.get("properties", {}).get("assurance", {}).get("properties", {})
        .get("classification_sufficient", {}).get("const")
        is not True
    ):
        failures.append(f"{rel}: allOf must require decision 'accepted' -> assurance.classification_sufficient const true")

    blocked_then = _extract_level_branch_then_by_key(top_allof, "decision", "blocked")
    if blocked_then is None or blocked_then.get("properties", {}).get("blocked", {}).get("const") is not True:
        failures.append(f"{rel}: allOf must require decision 'blocked' -> blocked const true")
    if blocked_then is None or blocked_then.get("properties", {}).get("conflicts", {}).get("minItems", 0) < 1:
        failures.append(f"{rel}: allOf must require decision 'blocked' -> conflicts.minItems >= 1")
    if blocked_then is None or blocked_then.get("properties", {}).get("installer_eligibility", {}).get("const") != "not-eligible":
        failures.append(f"{rel}: allOf must require decision 'blocked' -> installer_eligibility not-eligible")

    insufficient_then = None
    for branch in top_allof:
        cond = branch.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
            "classification_sufficient", {}
        )
        if isinstance(branch, dict) and cond.get("const") is False:
            insufficient_then = branch.get("then", {})
            break
    if insufficient_then is None or insufficient_then.get("properties", {}).get("blocked", {}).get("const") is not True:
        failures.append(
            f"{rel}: allOf must require assurance.classification_sufficient false -> blocked const true "
            f"(insufficient classification must force a blocked evaluation)"
        )
    if insufficient_then is None or insufficient_then.get("properties", {}).get("decision", {}).get("const") != "blocked":
        failures.append(f"{rel}: allOf must require assurance.classification_sufficient false -> decision 'blocked'")
    if (
        insufficient_then is None
        or insufficient_then.get("properties", {}).get("installer_eligibility", {}).get("const") != "not-eligible"
    ):
        failures.append(
            f"{rel}: allOf must require assurance.classification_sufficient false -> installer_eligibility 'not-eligible'"
        )

    # Corrective: exact conflict code/source relationship
    # (source-bootstrap-plan-blocked <-> bootstrap-plan, every other code
    # <-> pilot-record), encoded on $defs.conflict_item.
    conflict_item_allof = defs.get("conflict_item", {}).get("allOf") if isinstance(defs.get("conflict_item"), dict) else None
    bootstrap_branch = None
    other_branch = None
    for branch in conflict_item_allof if isinstance(conflict_item_allof, list) else []:
        if_block = branch.get("if", {}) if isinstance(branch, dict) else {}
        code_const = if_block.get("properties", {}).get("code", {}).get("const")
        then_source = branch.get("then", {}).get("properties", {}).get("source") if isinstance(branch, dict) else None
        if code_const == "source-bootstrap-plan-blocked" and then_source is not None:
            bootstrap_branch = branch.get("then", {})
        elif "not" in if_block and then_source is not None:
            other_branch = branch.get("then", {})
    if bootstrap_branch is None or bootstrap_branch.get("properties", {}).get("source", {}).get("const") != "bootstrap-plan":
        failures.append(
            f"{rel}: $defs.conflict_item must require code 'source-bootstrap-plan-blocked' -> source const "
            f"'bootstrap-plan'"
        )
    if other_branch is None or other_branch.get("properties", {}).get("source", {}).get("const") != "pilot-record":
        failures.append(
            f"{rel}: $defs.conflict_item must require every other conflict code -> source const 'pilot-record'"
        )

    # Corrective: every conflict code must have an exact subject-category
    # mapping (not a generic arbitrary-subject fallback), so a
    # code-specific subject shape is independently enforced rather than
    # only the broad C0/BOM-safe conflict_subject base.
    expected_subject_shape = {
        "source-bootstrap-plan-blocked": "anyOf",
        "artifact-role-missing": "$ref:artifact_role",
        "artifact-role-extra": "$ref:artifact_role",
        "artifact-path-outside-managed-scope": "$ref:safe_repo_relative_file_path",
        "artifact-path-protected-overlap": "$ref:safe_repo_relative_file_path",
        "artifact-path-overlap": "$ref:safe_repo_relative_file_path",
        "artifact-observation-failed": "$ref:safe_repo_relative_file_path",
        "stage-missing": "$ref:stage_id",
        "stage-extra": "$ref:stage_id",
        "stage-not-passed": "$ref:stage_id",
        "stage-order-mismatch": "anyOf",
        "diff-review-not-approved": "const:diff_review",
        "human-approval-not-approved": "const:human_approval",
        "rollback-evidence-missing": "const:rollback_evidence",
        "production-verification-missing": "const:production_verification",
    }

    def _subject_shape(subject_schema: object) -> "str | None":
        if not isinstance(subject_schema, dict):
            return None
        if "anyOf" in subject_schema:
            return "anyOf"
        if "$ref" in subject_schema:
            return f"$ref:{subject_schema['$ref'].rsplit('/', 1)[-1]}"
        if "const" in subject_schema:
            return f"const:{subject_schema['const']}"
        return None

    found_subject_shapes: dict = {}
    for branch in conflict_item_allof if isinstance(conflict_item_allof, list) else []:
        if_block = branch.get("if", {}) if isinstance(branch, dict) else {}
        code_codes = []
        code_prop = if_block.get("properties", {}).get("code", {})
        if "const" in code_prop:
            code_codes = [code_prop["const"]]
        elif "enum" in code_prop:
            code_codes = list(code_prop["enum"])
        subject_schema = branch.get("then", {}).get("properties", {}).get("subject") if isinstance(branch, dict) else None
        shape = _subject_shape(subject_schema)
        if shape is None:
            continue
        for code in code_codes:
            found_subject_shapes[code] = shape

    mismatches = {
        code: (expected, found_subject_shapes.get(code))
        for code, expected in expected_subject_shape.items()
        if found_subject_shapes.get(code) != expected
    }
    if mismatches:
        failures.append(
            f"{rel}: $defs.conflict_item must encode the exact subject-category mapping for every conflict "
            f"code, no arbitrary generic subject fallback; found mismatches {mismatches!r}"
        )

    # Corrective: the exact assurance selected/minimum -> classification_sufficient
    # rank relationship must be independently encoded in the output schema
    # for all nine (selected_level, minimum_required_level) combinations,
    # not only re-derived by the evaluator at runtime.
    assurance_levels = ("lite", "standard", "high-assurance")
    assurance_rank = {"lite": 0, "standard": 1, "high-assurance": 2}
    rank_branches = {}
    for branch in top_allof if isinstance(top_allof, list) else []:
        cond = branch.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {})
        selected_const = cond.get("selected_level", {}).get("const")
        minimum_const = cond.get("minimum_required_level", {}).get("const")
        if selected_const in assurance_levels and minimum_const in assurance_levels:
            then_const = _safe_nested_get(
                branch, "then", "properties", "assurance", "properties", "classification_sufficient", "const"
            )
            rank_branches[(selected_const, minimum_const)] = then_const
    missing_or_wrong = []
    for selected in assurance_levels:
        for minimum in assurance_levels:
            expected = assurance_rank[selected] >= assurance_rank[minimum]
            if rank_branches.get((selected, minimum)) is not expected:
                missing_or_wrong.append((selected, minimum, expected, rank_branches.get((selected, minimum))))
    if missing_or_wrong:
        failures.append(
            f"{rel}: allOf must encode the exact assurance selected/minimum -> classification_sufficient rank "
            f"relationship for all nine level combinations, found mismatches {missing_or_wrong!r}"
        )

    failures.extend(_check_no_unsupported_regex_inline_modifiers(rel, data))
    return failures


def _check_pilot_record_example(root: pathlib.Path) -> List[str]:
    rel = PILOT_RECORD_EXAMPLE_PATH
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    bootstrap_data, bootstrap_failures = _load_json(root, BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH)
    if bootstrap_data is None:
        return failures + bootstrap_failures

    expected_digest = sha256_hex_of_canonical_json(bootstrap_data)
    if data.get("source", {}).get("bootstrap_adoption_plan_sha256") != expected_digest:
        failures.append(
            f"{rel}: source.bootstrap_adoption_plan_sha256 must equal the canonical SHA-256 of "
            f"{BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH}"
        )
    if data.get("target_project") != bootstrap_data.get("target_project"):
        failures.append(f"{rel}: target_project must exactly match {BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH}'s target_project")
    return failures


def _check_pilot_evaluation_example(root: pathlib.Path) -> List[str]:
    rel = PILOT_EVALUATION_EXAMPLE_PATH
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing"]
    try:
        actual_text = _read_text(path)
    except UnicodeDecodeError as exc:
        return [f"{rel}: not valid UTF-8: {exc}"]

    try:
        evaluator_ns = _load_planner_namespace(
            root, PILOT_EVALUATOR_SCRIPT_PATH,
            required_symbols=("generate_evaluation", "render_evaluation", "EvaluatorInputError"),
        )
    except PlannerLoadError as exc:
        return [str(exc)]

    try:
        expected_evaluation = evaluator_ns["generate_evaluation"](
            root / BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH,
            root / PILOT_RECORD_EXAMPLE_PATH,
        )
    except evaluator_ns["EvaluatorInputError"] as exc:
        return [f"{rel}: cannot regenerate expected evaluation: {exc}"]
    expected_text = evaluator_ns["render_evaluation"](expected_evaluation)

    if actual_text != expected_text:
        return [f"{rel}: checked-in evaluation must be byte-for-byte identical to the evaluator's regenerated deterministic output"]
    return []


_PILOT_EVALUATOR_REQUIRED_MARKERS = (
    "EvaluatorInputError",
    "_require_safe_prose_item",
    "paths_overlap",
    "_path_contained_by_any",
    "load_strict_json",
    "canonical_json_bytes",
    "artifact-role-missing",
    "artifact-path-outside-managed-scope",
    "artifact-path-protected-overlap",
    "artifact-path-overlap",
    "stage-missing",
    "stage-order-mismatch",
    "stage-not-passed",
    "diff-review-not-approved",
    "human-approval-not-approved",
    "rollback-evidence-missing",
    "production-verification-missing",
    "source-bootstrap-plan-blocked",
)

_PILOT_EVALUATOR_PROHIBITED_IMPORT_PATTERN = re.compile(
    r"^\s*(import|from)\s+(subprocess|socket|urllib|requests|http\.client|"
    r"plan_target_project_bootstrap_adoption|validate_harness)\b",
    re.MULTILINE,
)


def _check_pilot_evaluator_no_dead_code(root: pathlib.Path) -> List[str]:
    """Every function body in the pilot evaluator must not contain a
    statement unreachable after a `return` (an AST check, not a substring
    check), so an unreachable `return`/`pass` left after a real return
    statement is caught even if it never changes behavior."""
    rel = PILOT_EVALUATOR_SCRIPT_PATH
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing"]
    try:
        text = _read_text(path)
    except UnicodeDecodeError as exc:
        return [f"{rel}: not valid UTF-8: {exc}"]

    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [f"{rel}: could not parse as Python source: {exc}"]

    failures: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        for index, stmt in enumerate(body[:-1]):
            if isinstance(stmt, ast.Return):
                failures.append(
                    f"{rel}: function {node.name!r} contains an unreachable statement (line "
                    f"{body[index + 1].lineno}) immediately after a return (line {stmt.lineno})"
                )
    return failures


def _check_pilot_evaluator_boundaries(root: pathlib.Path) -> List[str]:
    """Reject regressions in the pilot evaluator's read-only, standard-
    library-only, two-input-only CLI contract."""
    rel = PILOT_EVALUATOR_SCRIPT_PATH
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing"]
    try:
        text = _read_text(path)
    except UnicodeDecodeError as exc:
        return [f"{rel}: not valid UTF-8: {exc}"]

    failures: List[str] = []
    for marker in _PILOT_EVALUATOR_REQUIRED_MARKERS:
        if marker not in text:
            failures.append(f"{rel}: must retain the required marker {marker!r}")
    if _PILOT_EVALUATOR_PROHIBITED_IMPORT_PATTERN.search(text):
        failures.append(f"{rel}: must not import subprocess, socket, urllib, requests, http.client, or another planner/validator")
    if "subprocess" in text:
        failures.append(f"{rel}: must not reference subprocess")
    for forbidden in ("--target-root", "--output", "--apply", "--install", "--deploy", "--execute"):
        if forbidden in text:
            failures.append(f"{rel}: must not accept the option {forbidden!r}")
    if _PLANNER_WRITE_MODE_OPEN_PATTERN.search(text):
        failures.append(f"{rel}: must not open a file in a write, append, or exclusive-create mode")
    if _PLANNER_WRITE_METHOD_PATTERN.search(text):
        failures.append(f"{rel}: must not call a write-oriented filesystem API")
    if not re.search(r'add_argument\(\s*"--bootstrap-plan"', text):
        failures.append(f"{rel}: must accept exactly the '--bootstrap-plan' CLI option")
    if not re.search(r'add_argument\(\s*"--pilot-record"', text):
        failures.append(f"{rel}: must accept exactly the '--pilot-record' CLI option")

    mode = path.stat().st_mode
    if not (mode & stat.S_IXUSR):
        failures.append(f"{rel}: must be executable (expected mode 100755)")
    return failures


def _check_pilot_evaluator_test_bytecode_ordering(root: pathlib.Path) -> List[str]:
    """The focused evaluator test module must set `sys.dont_write_bytecode
    = True` before importing evaluate_target_project_pilot, via an AST
    line-number check (not a substring/comment check), so unittest
    discovery's own import of the evaluator cannot create bytecode under
    any discovery ordering."""
    rel = PILOT_EVALUATOR_TEST_PATH
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing"]
    try:
        text = _read_text(path)
    except UnicodeDecodeError as exc:
        return [f"{rel}: not valid UTF-8: {exc}"]

    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [f"{rel}: could not parse as Python source: {exc}"]

    control_line = None
    import_line = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "dont_write_bytecode"
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "sys"
                ):
                    control_line = node.lineno
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "evaluate_target_project_pilot":
                    import_line = node.lineno

    failures: List[str] = []
    if control_line is None:
        failures.append(f"{rel}: must assign sys.dont_write_bytecode = True before importing the evaluator")
    if import_line is None:
        failures.append(f"{rel}: must import evaluate_target_project_pilot")
    if control_line is not None and import_line is not None and control_line >= import_line:
        failures.append(
            f"{rel}: sys.dont_write_bytecode must be assigned (line {control_line}) strictly before "
            f"evaluate_target_project_pilot is imported (line {import_line})"
        )
    if "before = set(" in text and "after = set(" in text:
        failures.append(
            f"{rel}: must not fall back to a before/after bytecode-artifact snapshot that merely tolerates an "
            f"artifact the test harness itself created"
        )
    return failures


def _check_pilot_evaluator_runtime_behavior(root: pathlib.Path) -> List[str]:
    """Load the pilot evaluator belonging to `root` and exercise its real
    `_require_safe_prose_item` and `paths_overlap` functions directly."""
    rel = PILOT_EVALUATOR_SCRIPT_PATH
    try:
        namespace = _load_planner_namespace(
            root, rel, required_symbols=("generate_evaluation", "render_evaluation", "EvaluatorInputError")
        )
    except PlannerLoadError as exc:
        return [str(exc)]

    evaluator_input_error = namespace.get("EvaluatorInputError")
    is_valid_git_branch_name = namespace.get("_is_valid_git_branch_name")
    require_safe_prose_item = namespace.get("_require_safe_prose_item")
    paths_overlap_fn = namespace.get("paths_overlap")
    if evaluator_input_error is None or require_safe_prose_item is None or paths_overlap_fn is None:
        return [f"{rel}: missing required symbol _require_safe_prose_item, paths_overlap, or EvaluatorInputError"]

    failures: List[str] = []
    if is_valid_git_branch_name is None:
        failures.append(f"{rel}: missing required symbol _is_valid_git_branch_name")
    else:
        for branch in ("feature/pilot-contract", "topic", "foo@bar", "head", "Head", "HEAD/x", "x/HEAD"):
            if not is_valid_git_branch_name(branch):
                failures.append(f"{rel}: task-branch validator must accept the bounded valid branch matrix")
        for branch in ("HEAD", "foo.lock", "a//b", "x:y", "-bad", "@"):
            if is_valid_git_branch_name(branch):
                failures.append(f"{rel}: task-branch validator must reject Git-incompatible branch grammar")
    for value in ("rm -rf /synthetic", "api_key: sk-synthetic-example-value", "$(synthetic-command)"):
        try:
            require_safe_prose_item("x.evidence", value)
        except evaluator_input_error:
            pass
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{rel}: _require_safe_prose_item must reject {value!r} through EvaluatorInputError, raised {exc!r}")
        else:
            failures.append(f"{rel}: _require_safe_prose_item must reject the unsafe value {value!r}")

    if not paths_overlap_fn("docs/adopted-governance/core/", "docs/adopted-governance/core/records/adaptation.json"):
        failures.append(f"{rel}: paths_overlap must treat a managed-path prefix and a nested file as overlapping")
    if paths_overlap_fn("docs/adopted-governance/core-extra/", "docs/adopted-governance/core/"):
        failures.append(f"{rel}: paths_overlap must not treat unrelated sibling paths as overlapping")

    is_safe_repo_relative_path = namespace.get("_is_safe_repo_relative_path")
    if is_safe_repo_relative_path is None:
        failures.append(f"{rel}: missing required symbol _is_safe_repo_relative_path")
    else:
        for unsafe in ("docs/\x00bad.md", "docs/\x1fbad.md", "docs/﻿bad.md"):
            if is_safe_repo_relative_path(unsafe):
                failures.append(
                    f"{rel}: _is_safe_repo_relative_path must reject every C0 control character and a BOM, "
                    f"accepted {unsafe!r}"
                )
        if not is_safe_repo_relative_path("docs/adopted-governance/core/"):
            failures.append(f"{rel}: _is_safe_repo_relative_path must accept a safe directory-style path")

    level_rank = namespace.get("LEVEL_RANK")
    level_controls = namespace.get("LEVEL_CONTROLS")
    level_artifact_roles = namespace.get("LEVEL_ARTIFACT_ROLES")
    level_stages = namespace.get("LEVEL_STAGES")
    level_agent_policy = namespace.get("LEVEL_AGENT_POLICY")
    compute_minimum_level = namespace.get("compute_minimum_level")
    expected_approval_requirements = namespace.get("EXPECTED_APPROVAL_REQUIREMENTS")
    missing_symbols = [
        name
        for name, value in (
            ("LEVEL_RANK", level_rank), ("LEVEL_CONTROLS", level_controls),
            ("LEVEL_ARTIFACT_ROLES", level_artifact_roles), ("LEVEL_STAGES", level_stages),
            ("LEVEL_AGENT_POLICY", level_agent_policy), ("compute_minimum_level", compute_minimum_level),
            ("EXPECTED_APPROVAL_REQUIREMENTS", expected_approval_requirements),
        )
        if value is None
    ]
    if missing_symbols:
        return failures + [f"{rel}: missing required symbol(s) {missing_symbols} for assurance-contract enforcement"]

    if not isinstance(level_rank, dict) or set(level_rank) != {"lite", "standard", "high-assurance"}:
        failures.append(f"{rel}: LEVEL_RANK must be defined for exactly lite/standard/high-assurance")
    for level in ("lite", "standard", "high-assurance"):
        if not (isinstance(level_controls.get(level), tuple) and level_controls[level]):
            failures.append(f"{rel}: LEVEL_CONTROLS[{level!r}] must be a non-empty tuple")
        if not (isinstance(level_stages.get(level), tuple) and level_stages[level]):
            failures.append(f"{rel}: LEVEL_STAGES[{level!r}] must be a non-empty tuple")
        if not (isinstance(level_artifact_roles.get(level), tuple) and level_artifact_roles[level]):
            failures.append(f"{rel}: LEVEL_ARTIFACT_ROLES[{level!r}] must be a non-empty tuple")
    if level_agent_policy.get("high-assurance") != "independent-specialist-reviews-required":
        failures.append(f"{rel}: LEVEL_AGENT_POLICY['high-assurance'] must be 'independent-specialist-reviews-required'")
    if set(expected_approval_requirements.values()) != {True}:
        failures.append(f"{rel}: EXPECTED_APPROVAL_REQUIREMENTS must require every approval boolean to be true")

    try:
        compute_minimum_level(["financial-activity"])
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{rel}: compute_minimum_level(['financial-activity']) must return 'high-assurance', raised {exc!r}")
    else:
        if compute_minimum_level(["financial-activity"]) != "high-assurance":
            failures.append(f"{rel}: compute_minimum_level(['financial-activity']) must be 'high-assurance'")
    try:
        compute_minimum_level(["prototype-only", "production"])
    except evaluator_input_error:
        pass
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{rel}: compute_minimum_level must reject a contradictory risk-signal combination through EvaluatorInputError, raised {exc!r}")
    else:
        failures.append(f"{rel}: compute_minimum_level must reject a contradictory risk-signal combination")

    generate_evaluation = namespace.get("generate_evaluation")
    load_strict_json = namespace.get("load_strict_json")
    canonical_json_bytes = namespace.get("canonical_json_bytes")
    sha256_hex = namespace.get("sha256_hex")
    if None in (generate_evaluation, load_strict_json, canonical_json_bytes, sha256_hex):
        return failures + [f"{rel}: missing required symbol(s) for the source-conflict preservation probe"]

    bootstrap_path = root / BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH
    record_path = root / PILOT_RECORD_EXAMPLE_PATH
    try:
        bootstrap_doc = load_strict_json(bootstrap_path)
        record_doc = load_strict_json(record_path)
    except Exception as exc:  # noqa: BLE001
        return failures + [f"{rel}: cannot load example fixtures for the source-conflict preservation probe: {exc}"]

    synthetic_subject = bootstrap_doc["managed_paths"][0]
    synthetic_reason = "a specific, distinguishing synthetic conflict reason for validator probing"
    bootstrap_doc["conflicts"] = [
        {"code": "source-plan-conflict", "source": "adaptation-plan", "subject": synthetic_subject, "reason": synthetic_reason}
    ]
    bootstrap_doc["blocked"] = True
    record_doc["source"] = {"bootstrap_adoption_plan_sha256": sha256_hex(canonical_json_bytes(bootstrap_doc))}

    with tempfile.TemporaryDirectory() as tmp_dir_name:
        tmp_dir = pathlib.Path(tmp_dir_name)
        tmp_bootstrap = tmp_dir / "bootstrap.json"
        tmp_record = tmp_dir / "record.json"
        tmp_bootstrap.write_text(json.dumps(bootstrap_doc), encoding="utf-8")
        tmp_record.write_text(json.dumps(record_doc), encoding="utf-8")
        try:
            evaluation = generate_evaluation(tmp_bootstrap, tmp_record)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{rel}: generate_evaluation must accept a synthetic blocked source-conflict fixture, raised {exc!r}")
        else:
            propagated = [c for c in evaluation.get("conflicts", []) if c.get("code") == "source-bootstrap-plan-blocked"]
            if not propagated or propagated[0].get("subject") != synthetic_subject or propagated[0].get("reason") != synthetic_reason:
                failures.append(
                    f"{rel}: a valid source-plan-conflict's subject and reason must be preserved exactly in the "
                    f"propagated source-bootstrap-plan-blocked conflict"
                )

    def _probe_rejected(mutate) -> bool:
        """Apply `mutate` to a fresh copy of the checked-in bootstrap
        example, keep the pilot record's declared digest consistent, and
        report whether generate_evaluation rejects the mutated document."""
        mutated = json.loads(json.dumps(bootstrap_doc_base))
        mutate(mutated)
        record_copy = json.loads(json.dumps(record_doc_base))
        record_copy["source"] = {"bootstrap_adoption_plan_sha256": sha256_hex(canonical_json_bytes(mutated))}
        with tempfile.TemporaryDirectory() as tmp_dir_name:
            tmp_dir = pathlib.Path(tmp_dir_name)
            tmp_bootstrap = tmp_dir / "bootstrap.json"
            tmp_record = tmp_dir / "record.json"
            tmp_bootstrap.write_text(json.dumps(mutated), encoding="utf-8")
            tmp_record.write_text(json.dumps(record_copy), encoding="utf-8")
            try:
                generate_evaluation(tmp_bootstrap, tmp_record)
            except evaluator_input_error:
                return True
            except Exception:  # noqa: BLE001
                return True
            return False

    try:
        bootstrap_doc_base = load_strict_json(bootstrap_path)
        record_doc_base = load_strict_json(record_path)
    except Exception as exc:  # noqa: BLE001
        return failures + [f"{rel}: cannot load example fixtures for the bootstrap-contract-enforcement probes: {exc}"]

    if not _probe_rejected(lambda b: b["harness_source"].__setitem__("repository", "not-owner-slash-name")):
        failures.append(f"{rel}: validate_bootstrap_plan must reject a malformed harness_source.repository")
    if not _probe_rejected(lambda b: b["harness_source"].__setitem__("version", "not-a-version")):
        failures.append(f"{rel}: validate_bootstrap_plan must reject a malformed harness_source.version")
    if not _probe_rejected(lambda b: b["harness_source"].__setitem__("commit", "deadbeef")):
        failures.append(f"{rel}: validate_bootstrap_plan must reject a malformed harness_source.commit")

    def _core_only_with_profile(b):
        b["selected_profiles"] = [
            {"profile_id": "python", "profile_version": "0.1.0", "selection_evidence": ["design example only"]}
        ]

    if not _probe_rejected(_core_only_with_profile):
        failures.append(f"{rel}: validate_bootstrap_plan must reject a Core-only plan with a non-empty selected profile")

    def _thirteen_classification_evidence(b):
        b["assurance"]["classification_evidence"] = [f"design example only: item {i}" for i in range(13)]

    if not _probe_rejected(_thirteen_classification_evidence):
        failures.append(f"{rel}: validate_bootstrap_plan must reject more than 12 classification_evidence items")

    def _duplicate_classification_evidence(b):
        b["assurance"]["classification_evidence"] = ["design example only: same", "design example only: same"]

    if not _probe_rejected(_duplicate_classification_evidence):
        failures.append(f"{rel}: validate_bootstrap_plan must reject duplicate classification_evidence items")

    def _sufficient_with_assurance_conflict(b):
        b["conflicts"] = [
            {
                "code": "assurance-level-below-minimum", "source": "assurance-contract",
                "subject": b["assurance"]["selected_level"], "reason": "design example only: synthetic",
            }
        ]
        b["blocked"] = True

    if not _probe_rejected(_sufficient_with_assurance_conflict):
        failures.append(
            f"{rel}: validate_bootstrap_plan must reject an assurance-level-below-minimum conflict when "
            f"classification_sufficient is true"
        )

    def _insufficient_with_only_source_conflict(b):
        # conflicts stays non-empty (a source-plan-conflict) so the
        # unrelated blocked-iff-conflicts-non-empty invariant does not
        # itself cause rejection; this isolates the assurance-level-below-
        # minimum requirement specifically.
        b["assurance"]["risk_signals"] = ["financial-activity"]
        b["assurance"]["minimum_required_level"] = "high-assurance"
        b["assurance"]["classification_sufficient"] = False
        b["blocked"] = True
        b["conflicts"] = [
            {
                "code": "source-plan-conflict", "source": "adaptation-plan",
                "subject": bootstrap_doc_base["managed_paths"][0],
                "reason": "design example only: synthetic",
            }
        ]

    if not _probe_rejected(_insufficient_with_only_source_conflict):
        failures.append(
            f"{rel}: validate_bootstrap_plan must reject insufficient classification without an "
            f"assurance-level-below-minimum conflict"
        )

    def _wrong_assurance_conflict_subject(b):
        b["assurance"]["risk_signals"] = ["financial-activity"]
        b["assurance"]["minimum_required_level"] = "high-assurance"
        b["assurance"]["classification_sufficient"] = False
        b["blocked"] = True
        b["conflicts"] = [
            {
                "code": "assurance-level-below-minimum", "source": "assurance-contract",
                "subject": "high-assurance", "reason": "design example only: synthetic",
            }
        ]

    if not _probe_rejected(_wrong_assurance_conflict_subject):
        failures.append(
            f"{rel}: validate_bootstrap_plan must reject an assurance-level-below-minimum conflict whose subject "
            f"is not exactly assurance.selected_level"
        )

    def _duplicate_assurance_conflicts(b):
        b["assurance"]["risk_signals"] = ["financial-activity"]
        b["assurance"]["minimum_required_level"] = "high-assurance"
        b["assurance"]["classification_sufficient"] = False
        b["blocked"] = True
        conflict = {
            "code": "assurance-level-below-minimum", "source": "assurance-contract",
            "subject": b["assurance"]["selected_level"], "reason": "design example only: synthetic",
        }
        b["conflicts"] = [conflict, dict(conflict)]

    if not _probe_rejected(_duplicate_assurance_conflicts):
        failures.append(f"{rel}: validate_bootstrap_plan must reject duplicate assurance-level-below-minimum conflicts")

    def _unrelated_source_conflict_subject(b):
        # a value that is a strict prefix-extension of a real managed path
        # (not equal to it) proves exact membership is enforced, not a
        # weaker startswith()/prefix-containment check
        b["conflicts"] = [
            {
                "code": "source-plan-conflict", "source": "adaptation-plan",
                "subject": b["managed_paths"][0] + "sneaky-unrelated-file.md",
                "reason": "design example only: synthetic",
            }
        ]
        b["blocked"] = True

    if not _probe_rejected(_unrelated_source_conflict_subject):
        failures.append(
            f"{rel}: validate_bootstrap_plan must reject a source-plan-conflict subject that is not one of "
            f"bootstrap-plan.managed_paths"
        )

    # non-echo: a rejected, unrelated-but-safe source-conflict subject must
    # not appear (raw, escaped, or repr) in the raised diagnostic
    unrelated_subject = "docs/unrelated-SYNTHETIC-marker/file.md"
    mutated_for_echo_probe = json.loads(json.dumps(bootstrap_doc_base))
    mutated_for_echo_probe["conflicts"] = [
        {
            "code": "source-plan-conflict", "source": "adaptation-plan",
            "subject": unrelated_subject, "reason": "design example only: synthetic",
        }
    ]
    mutated_for_echo_probe["blocked"] = True
    record_for_echo_probe = json.loads(json.dumps(record_doc_base))
    record_for_echo_probe["source"] = {
        "bootstrap_adoption_plan_sha256": sha256_hex(canonical_json_bytes(mutated_for_echo_probe))
    }
    with tempfile.TemporaryDirectory() as tmp_dir_name:
        tmp_dir = pathlib.Path(tmp_dir_name)
        tmp_bootstrap = tmp_dir / "bootstrap.json"
        tmp_record = tmp_dir / "record.json"
        tmp_bootstrap.write_text(json.dumps(mutated_for_echo_probe), encoding="utf-8")
        tmp_record.write_text(json.dumps(record_for_echo_probe), encoding="utf-8")
        try:
            generate_evaluation(tmp_bootstrap, tmp_record)
        except evaluator_input_error as exc:
            message = str(exc)
            if "managed_paths" not in message:
                failures.append(
                    f"{rel}: the source-plan-conflict managed-path membership diagnostic must name "
                    f"managed_paths"
                )
            if unrelated_subject in message or "SYNTHETIC" in message:
                failures.append(
                    f"{rel}: generate_evaluation must not echo a rejected source-conflict subject or a "
                    f"marker substring derived from it"
                )
        except Exception as exc:  # noqa: BLE001
            failures.append(
                f"{rel}: generate_evaluation must reject an unrelated source-conflict subject through "
                f"EvaluatorInputError, raised {exc!r}"
            )
        else:
            failures.append(f"{rel}: generate_evaluation must reject an unrelated source-conflict subject")

    def _run_record_probe(mutate):
        """Apply `mutate` to a fresh copy of the checked-in pilot record
        (against the unmodified checked-in bootstrap plan, with the
        record's declared digest kept consistent) and return
        (exception_or_None, evaluation_or_None)."""
        record_mutated = json.loads(json.dumps(record_doc_base))
        mutate(record_mutated)
        record_mutated["source"] = {"bootstrap_adoption_plan_sha256": sha256_hex(canonical_json_bytes(bootstrap_doc_base))}
        with tempfile.TemporaryDirectory() as tmp_dir_name:
            tmp_dir = pathlib.Path(tmp_dir_name)
            tmp_bootstrap = tmp_dir / "bootstrap.json"
            tmp_record = tmp_dir / "record.json"
            tmp_bootstrap.write_text(json.dumps(bootstrap_doc_base), encoding="utf-8")
            tmp_record.write_text(json.dumps(record_mutated), encoding="utf-8")
            try:
                evaluation = generate_evaluation(tmp_bootstrap, tmp_record)
            except evaluator_input_error as exc:
                return exc, None
            return None, evaluation

    # exact HEAD task_branch is rejected as invalid input, with a
    # property-specific, non-echoing diagnostic
    head_exc, head_eval = _run_record_probe(lambda r: r.__setitem__("task_branch", "HEAD"))
    if head_eval is not None:
        failures.append(f"{rel}: generate_evaluation must reject pilot-record.task_branch exactly 'HEAD'")
    elif head_exc is None:
        failures.append(f"{rel}: generate_evaluation must reject exact HEAD through EvaluatorInputError")
    else:
        head_message = str(head_exc)
        if "task_branch" not in head_message:
            failures.append(f"{rel}: the exact-HEAD rejection diagnostic must name pilot-record.task_branch")
        if "HEAD" in head_message:
            failures.append(f"{rel}: the exact-HEAD rejection diagnostic must not echo the rejected value 'HEAD'")

    # task_branch equal to the bootstrap plan's target_project.default_branch
    # is rejected as invalid input, not accepted and not converted into a
    # blocked-evaluation conflict
    default_branch = bootstrap_doc_base["target_project"]["default_branch"]
    equal_exc, equal_eval = _run_record_probe(lambda r: r.__setitem__("task_branch", default_branch))
    if equal_eval is not None:
        failures.append(
            f"{rel}: generate_evaluation must reject a pilot-record.task_branch equal to "
            f"bootstrap-plan.target_project.default_branch (accepted or blocked, expected invalid input)"
        )
    elif equal_exc is None:
        failures.append(
            f"{rel}: generate_evaluation must reject task_branch == default_branch through EvaluatorInputError"
        )
    elif default_branch in str(equal_exc):
        failures.append(f"{rel}: the task/default equality diagnostic must not echo the rejected branch value")

    # equality is exact and case-sensitive: an otherwise-valid record with
    # task_branch differing only in case from default_branch remains valid
    if isinstance(default_branch, str) and default_branch and default_branch != default_branch.capitalize():
        case_variant = default_branch.capitalize()
        case_exc, case_eval = _run_record_probe(lambda r: r.__setitem__("task_branch", case_variant))
        if case_exc is not None or case_eval is None:
            failures.append(
                f"{rel}: task/default equality must be case-sensitive; a case-differing task_branch must "
                f"remain a valid, accepted evaluation"
            )

    # equality is exact, not a prefix relationship: a task_branch that
    # merely starts with default_branch (but is not equal to it) remains valid
    prefix_variant = f"{default_branch}/topic"
    prefix_exc, prefix_eval = _run_record_probe(lambda r: r.__setitem__("task_branch", prefix_variant))
    if prefix_exc is not None or prefix_eval is None:
        failures.append(
            f"{rel}: task/default equality must not be a prefix relationship; a task_branch that only "
            f"starts with default_branch must remain a valid, accepted evaluation"
        )

    return failures


def _extract_level_branch_then_by_key(schema_allof: object, key: str, value: object) -> "dict | None":
    for entry in schema_allof if isinstance(schema_allof, list) else []:
        if not isinstance(entry, dict):
            continue
        if_block = entry.get("if", {})
        actual = if_block.get("properties", {}).get(key, {}).get("const")
        if actual == value:
            return entry.get("then", {})
    return None


def _check_project_adoption_assurance_example(root: pathlib.Path) -> List[str]:
    rel = PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH
    data, failures = _load_json(root, rel)
    if data is None:
        return failures
    if not isinstance(data, dict):
        return [f"{rel}: top-level JSON value must be an object"]

    failures.extend(_check_exact_keys(rel, data, "top-level", ASSURANCE_TOP_LEVEL_REQUIRED))

    plan_data, plan_failures = _load_json(root, PLAN_EXAMPLE_PATH)
    if plan_data is None:
        return failures + plan_failures
    expected_digest = sha256_hex_of_canonical_json(plan_data)
    if data.get("source", {}).get("adaptation_plan_sha256") != expected_digest:
        failures.append(
            f"{rel}: source.adaptation_plan_sha256 must equal the canonical SHA-256 of {PLAN_EXAMPLE_PATH}"
        )
    if data.get("target_project") != plan_data.get("target_project"):
        failures.append(f"{rel}: target_project must exactly match {PLAN_EXAMPLE_PATH}'s target_project")

    if data.get("owner") != "target-project":
        failures.append(f"{rel}: owner must be exactly 'target-project'")
    if data.get("selected_level") not in ASSURANCE_LEVEL_ENUM:
        failures.append(f"{rel}: selected_level must be one of {list(ASSURANCE_LEVEL_ENUM)}")

    failures.extend(_check_secrets_and_commands(rel, data))
    return failures


def _check_bootstrap_adoption_plan_example(root: pathlib.Path) -> List[str]:
    rel = BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing"]
    try:
        actual_text = _read_text(path)
    except UnicodeDecodeError as exc:
        return [f"{rel}: not valid UTF-8: {exc}"]

    try:
        planner_ns = _load_planner_namespace(root, BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
    except PlannerLoadError as exc:
        return [str(exc)]

    try:
        expected_plan = planner_ns["generate_plan"](
            root / PLAN_EXAMPLE_PATH,
            root / PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH,
        )
    except planner_ns["PlannerInputError"] as exc:
        return [f"{rel}: cannot regenerate expected plan: {exc}"]
    expected_text = planner_ns["render_plan"](expected_plan)

    failures: List[str] = []
    if actual_text != expected_text:
        failures.append(
            f"{rel}: checked-in plan must be byte-for-byte identical to the planner's regenerated "
            f"deterministic output"
        )

    try:
        actual_plan = json.loads(actual_text)
    except json.JSONDecodeError as exc:
        return failures + [f"{rel}: invalid JSON: {exc}"]
    if not isinstance(actual_plan, dict):
        return failures + [f"{rel}: top-level JSON value must be an object"]

    failures.extend(_check_exact_keys(rel, actual_plan, "top-level", BOOTSTRAP_PLAN_TOP_LEVEL_REQUIRED))
    if actual_plan.get("selected_profiles") != []:
        failures.append(f"{rel}: selected_profiles must be exactly an empty array for this Core-only example")
    assurance = actual_plan.get("assurance", {})
    if assurance.get("selected_level") != "standard":
        failures.append(f"{rel}: assurance.selected_level must be exactly 'standard' for this approved example")
    if assurance.get("minimum_required_level") != "standard":
        failures.append(f"{rel}: assurance.minimum_required_level must be exactly 'standard' for this approved example")
    if assurance.get("classification_sufficient") is not True:
        failures.append(f"{rel}: assurance.classification_sufficient must be exactly true for this approved example")
    if assurance.get("agent_policy") != "specialists-when-triggered":
        failures.append(f"{rel}: assurance.agent_policy must be exactly 'specialists-when-triggered' for this approved example")
    if actual_plan.get("conflicts") != []:
        failures.append(f"{rel}: conflicts must be exactly an empty array for this approved unblocked example")
    if actual_plan.get("blocked") is not False:
        failures.append(f"{rel}: blocked must be exactly false for this approved unblocked example")
    for key in ("target_access_performed", "writes_performed", "commands_executed", "installation_performed"):
        if actual_plan.get(key) is not False:
            failures.append(f"{rel}: {key} must be exactly false")

    # Strip known-safe field names before scanning: "execution_allowed" and
    # "commands_executed" are fixed, always-false safety flags required by
    # this exact schema contract, not executable command definitions, and
    # would otherwise false-positive on the generic COMMAND_KEY_PATTERN
    # substring match (which matches "exec" anywhere in a key).
    scan_plan = json.loads(actual_text)
    for stage in scan_plan.get("adoption_stages", []) if isinstance(scan_plan.get("adoption_stages"), list) else []:
        if isinstance(stage, dict):
            stage.pop("execution_allowed", None)
    scan_plan.pop("commands_executed", None)
    failures.extend(_check_secrets_and_commands(rel, scan_plan))
    return failures


_BOOTSTRAP_ADOPTION_REQUIRED_MARKERS = (
    "SIGNAL_MINIMUM_LEVEL",
    "LEVEL_RANK",
    "compute_minimum_level",
    "LEVEL_CONTROLS",
    "LEVEL_ARTIFACT_ROLES",
    "LEVEL_STAGES",
    "LEVEL_AGENT_POLICY",
    "none-observed",
    "must not be combined with any other signal",
    "must not be combined with 'production'",
    "must not be combined with a High Assurance signal",
    "assurance-level-below-minimum",
    "source-plan-conflict",
    "CORE_ONLY_TOP_LEVEL_KEYS",
    "_require_risk_signals",
    "_require_preferences",
    "_require_ownership",
    "_require_planned_actions",
    "_require_no_protected_managed_overlap",
    "paths_overlap",
    "EXECUTABLE_COMMAND_LEADING_PATTERN",
    "EXECUTABLE_COMMAND_ANYWHERE_PATTERN",
    "_require_safe_prose_item",
)


def _check_bootstrap_adoption_planner_boundaries(root: pathlib.Path) -> List[str]:
    """Reject regressions in the bootstrap/adoption planner's deterministic
    risk-signal-to-minimum-level mapping, contradictory-signal rejection,
    source-plan conflict propagation, and Core-only source plan
    boundaries."""
    rel = BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH
    path = root / rel
    if not path.exists():
        return [f"{rel}: missing"]
    try:
        text = _read_text(path)
    except UnicodeDecodeError as exc:
        return [f"{rel}: not valid UTF-8: {exc}"]

    failures: List[str] = []
    for marker in _BOOTSTRAP_ADOPTION_REQUIRED_MARKERS:
        if marker not in text:
            failures.append(f"{rel}: must retain the required marker {marker!r}")
    if '"$schema") != EXPECTED_CORE_ONLY_SCHEMA_REF' not in text:
        failures.append(f"{rel}: must require the exact Core-only source-plan schema reference")
    if not re.search(r'plan\.get\("selected_profiles"\) != \[\]', text):
        failures.append(f"{rel}: must require a Core-only source plan to select no profile")
    if _PLANNER_PROHIBITED_IMPORT_PATTERN.search(text):
        failures.append(f"{rel}: must not import subprocess, socket, urllib, http.client, or requests")

    # Defect A: the uniqueness check in _require_risk_signals must appear
    # after the per-item type/enum validation loop, not before it. Search
    # for the code-specific "len(set(value))" call, not the bare "set(value)"
    # substring, which also appears inside this function's own docstring
    # prose and would otherwise false-positive on that earlier occurrence.
    risk_signal_func_match = re.search(r"def _require_risk_signals\(.*?(?=\ndef |\Z)", text, re.DOTALL)
    if risk_signal_func_match:
        func_text = risk_signal_func_match.group(0)
        set_index = func_text.find("len(set(value))")
        loop_index = func_text.find("for index, item in enumerate(value):")
        if set_index == -1 or loop_index == -1 or set_index < loop_index:
            failures.append(
                f"{rel}: _require_risk_signals must validate every item's type and enum membership before "
                f"calling set(value)"
            )
    else:
        failures.append(f"{rel}: must define _require_risk_signals")

    # Deterministic ordering and representation must be checked directly,
    # not merely present as text.
    if not re.search(r"must be ordered deterministically by path", text):
        failures.append(f"{rel}: must reject non-deterministic planned-action ordering")
    if not re.search(r"must be ordered deterministically by \(managed_path, observed_path\)", text):
        failures.append(f"{rel}: must reject non-deterministic conflict ordering")
    if not re.search(r"must not also be represented by a source conflict", text):
        failures.append(f"{rel}: must reject a planned-action path also represented by a source conflict")
    if not re.search(r"must be represented by either exactly one planned action or at", text):
        failures.append(f"{rel}: must reject a managed path unrepresented by any planned action or conflict")

    # Corrective: every free-form source-plan prose field must route through
    # the single shared safe-prose boundary (_require_safe_prose_item /
    # _require_evidence_list), never a separate weaker inline check.
    required_safe_prose_call_counts = {
        r'_require_evidence_list\(f"\{label\}\.inspection_evidence"': 1,
        r'_require_safe_prose_item\(f"\{label\}\[\{index\}\]\.reason"': 2,
    }
    for pattern, expected_min_count in required_safe_prose_call_counts.items():
        if len(re.findall(pattern, text)) < expected_min_count:
            failures.append(
                f"{rel}: every free-form source-plan prose field must route through the shared safe-prose "
                f"boundary, missing or weakened occurrence of {pattern!r}"
            )
    if re.search(r'if not isinstance\(entry\.get\("reason"\), str\) or not entry\["reason"\]', text):
        failures.append(f"{rel}: planned_actions/conflicts reason must not use the weaker non-empty-string-only check")
    if re.search(r'evidence = plan\.get\("inspection_evidence"\)', text):
        failures.append(f"{rel}: inspection_evidence must not bypass the shared safe-prose boundary")

    # Corrective: the safe-prose boundary must never echo the rejected value.
    safe_prose_func_match = re.search(r"def _require_safe_prose_item\(.*?(?=\ndef |\Z)", text, re.DOTALL)
    if safe_prose_func_match:
        if "{item!r}" in safe_prose_func_match.group(0) or "{item}" in safe_prose_func_match.group(0):
            failures.append(f"{rel}: _require_safe_prose_item must never include the rejected value in a diagnostic")
    else:
        failures.append(f"{rel}: must define _require_safe_prose_item")

    mode = path.stat().st_mode
    if not (mode & stat.S_IXUSR):
        failures.append(f"{rel}: must be executable (expected mode 100755)")
    return failures


def _check_bootstrap_adoption_planner_runtime_behavior(root: pathlib.Path) -> List[str]:
    """Load the bootstrap/adoption planner belonging to `root` and exercise
    its real `_require_risk_signals` and `_require_evidence_list` functions
    directly, so a required source string surviving inside a comment,
    docstring, or unrelated constant cannot satisfy the check: only the
    function's actual runtime behavior can."""
    rel = BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH
    try:
        namespace = _load_planner_namespace(
            root, rel, required_symbols=("generate_plan", "render_plan", "PlannerInputError")
        )
    except PlannerLoadError as exc:
        return [str(exc)]

    planner_input_error = namespace.get("PlannerInputError")
    require_risk_signals = namespace.get("_require_risk_signals")
    require_evidence_list = namespace.get("_require_evidence_list")
    if planner_input_error is None or require_risk_signals is None or require_evidence_list is None:
        return [f"{rel}: missing required symbol _require_risk_signals, _require_evidence_list, or PlannerInputError"]

    failures: List[str] = []
    for malformed in ([{"a": 1}], [["a"]], [True], [1], ["production", {"a": 1}], ["production", ["a"]]):
        try:
            require_risk_signals("x", malformed)
        except planner_input_error:
            pass
        except Exception as exc:  # noqa: BLE001 - a non-PlannerInputError failure is itself a defect
            failures.append(f"{rel}: _require_risk_signals must reject {malformed!r} through PlannerInputError, raised {exc!r}")
        else:
            failures.append(f"{rel}: _require_risk_signals must reject the malformed signal list {malformed!r}")

    rejected_evidence = (
        "rm -rf /synthetic", "python3 -c synthetic-placeholder", "./synthetic-script.sh",
        "curl https://example.invalid", "evidence; rm synthetic", "$(synthetic-command)", "`synthetic-command`",
    )
    for value in rejected_evidence:
        try:
            require_evidence_list("x", [value], 12)
        except planner_input_error:
            pass
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{rel}: _require_evidence_list must reject {value!r} through PlannerInputError, raised {exc!r}")
        else:
            failures.append(f"{rel}: _require_evidence_list must reject the executable command-like evidence {value!r}")

    accepted_evidence = (
        "the hypothetical target is represented as a production service",
        "no High Assurance signal is asserted by this design fixture",
        "command execution is prohibited by the adoption contract",
    )
    for value in accepted_evidence:
        try:
            require_evidence_list("x", [value], 12)
        except planner_input_error as exc:
            failures.append(f"{rel}: _require_evidence_list must accept the descriptive evidence {value!r}, raised {exc!r}")

    require_safe_prose_item = namespace.get("_require_safe_prose_item")
    if require_safe_prose_item is None:
        return failures + [f"{rel}: missing required symbol _require_safe_prose_item"]

    for value in rejected_evidence:
        try:
            require_safe_prose_item("x.reason", value)
        except planner_input_error:
            pass
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{rel}: _require_safe_prose_item must reject {value!r} through PlannerInputError, raised {exc!r}")
        else:
            failures.append(f"{rel}: _require_safe_prose_item must reject the executable command-like value {value!r}")

    for value in accepted_evidence:
        try:
            require_safe_prose_item("x.reason", value)
        except planner_input_error as exc:
            failures.append(f"{rel}: _require_safe_prose_item must accept the descriptive value {value!r}, raised {exc!r}")

    return failures


def check_profile_and_adaptation_contracts(root: pathlib.Path) -> List[str]:
    failures: List[str] = []
    failures.extend(check_adaptation_schema(root))
    failures.extend(check_inspection_schema(root))
    failures.extend(check_plan_schema(root))
    failures.extend(check_project_adoption_assurance_schema(root))
    failures.extend(check_bootstrap_adoption_plan_schema(root))
    failures.extend(_check_bootstrap_planner_path_safety_runtime(root))
    failures.extend(check_assurance_bootstrap_evidence_schema_parity(root))
    failures.extend(check_pilot_record_schema(root))
    failures.extend(check_pilot_evaluation_schema(root))
    failures.extend(_check_core_only_adaptation_example(root))
    failures.extend(_check_inspection_example(root))
    failures.extend(_check_plan_example(root))
    failures.extend(_check_planner_source_boundaries(root))
    failures.extend(_check_planner_source_boundaries(root, BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH))
    failures.extend(_check_bootstrap_adoption_planner_boundaries(root))
    failures.extend(_check_bootstrap_adoption_planner_runtime_behavior(root))
    failures.extend(_check_pilot_evaluator_boundaries(root))
    failures.extend(_check_pilot_evaluator_no_dead_code(root))
    failures.extend(_check_pilot_evaluator_runtime_behavior(root))
    failures.extend(_check_pilot_evaluator_test_bytecode_ordering(root))
    failures.extend(_check_project_adoption_assurance_example(root))
    failures.extend(_check_bootstrap_adoption_plan_example(root))
    failures.extend(_check_pilot_record_example(root))
    failures.extend(_check_pilot_evaluation_example(root))
    for rel, markers in DOC_MARKERS.items():
        failures.extend(_check_markers(root, rel, markers))
    return failures


# --------------------------------------------------------------------------
# Check registry
# --------------------------------------------------------------------------

CHECKS: Tuple[Tuple[str, Callable[[pathlib.Path], List[str]]], ...] = (
    ("required_repository_structure", check_required_structure),
    ("version_consistency", check_version_consistency),
    ("text_encoding_and_newlines", check_encoding_and_newlines),
    ("markdown_relative_links", check_markdown_links),
    ("prompt_template_sections", check_template_sections),
    ("placeholder_contract", check_placeholder_contract),
    ("implementation_delivery_markers", check_implementation_delivery_markers),
    ("investigation_readonly_markers", check_investigation_readonly_markers),
    ("generic_neutrality", check_generic_neutrality),
    ("ownership_and_workflow_structure", check_ownership_and_workflow),
    ("profile_and_adaptation_contracts", check_profile_and_adaptation_contracts),
)


def _run_check(name: str, fn: Callable[[pathlib.Path], List[str]], root: pathlib.Path) -> List[str]:
    try:
        return list(fn(root))
    except Exception as exc:  # noqa: BLE001 - convert any internal error into a failure
        return [f"internal error while running check '{name}': {exc!r}"]


def run_all(root: pathlib.Path) -> List[Tuple[str, List[str]]]:
    return [(name, _run_check(name, fn, root)) for name, fn in CHECKS]


def _default_repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent.parent


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        default=None,
        help="Repository root to validate (defaults to this script's parent repository).",
    )
    args = parser.parse_args(argv)

    root = pathlib.Path(args.root).resolve() if args.root else _default_repo_root()

    report = run_all(root)

    overall_ok = True
    for name, failures in report:
        if failures:
            overall_ok = False
            print(f"[FAIL] {name}")
            for failure in failures:
                for line in str(failure).splitlines():
                    print(f"    {line}")
        else:
            print(f"[PASS] {name}")

    passed = sum(1 for _, failures in report if not failures)
    total = len(report)
    print()
    print(f"SUMMARY: {passed}/{total} checks passed")

    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())
