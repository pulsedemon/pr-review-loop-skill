"""Shared checks for persisted findings and promotion records.

The exit checker skips an entry with a malformed finding. The collector skips
individual findings it cannot match and carries findings with unknown owners.
"""

import re
from collections.abc import Collection

SEVERITIES = ("blocker", "suggestion", "nit")
SCOPES = ("in_scope", "out_of_scope")

# promote_findings.py annotates the summary of a finding whose evidence failed
# verification before parking it in deferred[]. The annotation is why a deferred
# record no longer compares equal to the finding it came from, so the format
# lives here rather than inline at the one site that writes it.
#
# DOTALL because the reason interpolates un-repr'd strings from LLM JSON: a
# symbol name or path with a newline in it would otherwise defeat the strip and
# the finding would render under Deferred *and* as an open suggestion.
_EVIDENCE_FAILURE_ANNOTATION = re.compile(r" \[evidence_verification_failed: .*\]$", re.DOTALL)


def annotate_evidence_failure(summary: str, reason: str) -> str:
    return f"{summary} [evidence_verification_failed: {reason}]"


def base_summary(summary: str) -> str:
    """A provenance record's summary as the finding itself wrote it."""
    return _EVIDENCE_FAILURE_ANNOTATION.sub("", summary or "")


def is_integral_line(line: object) -> bool:
    """follow JSON Schema's integer type, which includes numbers like 10.0."""
    return type(line) is int or (isinstance(line, float) and line.is_integer())


def located_fields_ok(f: dict) -> bool:
    """check the optional location without letting the matcher coerce it."""
    if f.get("file") is not None and not isinstance(f["file"], str):
        return False
    line = f.get("line")
    return line is None or is_integral_line(line)


def owners(f: dict) -> set[str]:
    """The personas that raised a finding.

    `source_reviewers` is the real answer and the only one a *synthesized*
    finding carries: `reviewers/output.schema.json` puts `reviewer` at the
    response level with `additionalProperties: false` on each finding, so a
    finding object never has one until something attaches it. §4c unions
    `source_reviewers` across the personas that raised the same issue, and
    `templates/state.schema.json` additionally requires a singular `reviewer` on
    each persisted finding. Hence both, in that order.

    An empty set means "owner unknown", which callers must treat as "nothing can
    speak for this finding" rather than as "nobody owns it".
    """
    source_reviewers = f.get("source_reviewers", [])
    if source_reviewers_error(source_reviewers):
        return set()
    if source_reviewers:
        return set(source_reviewers)
    reviewer = f.get("reviewer")
    return {reviewer} if isinstance(reviewer, str) and reviewer.strip() else set()


def well_formed(f: dict, *, owner_required: bool = True, nullable_location: bool = False) -> bool:
    """Whether a persisted finding satisfies the schema's finding contract.

    `owner_required=False` admits a finding whose owner cannot be determined.
    A caller that only *matches* findings needs the shape, not the owner, and
    rejecting the finding would drop it from the set it is reconstructing.
    """
    if not isinstance(f.get("summary"), str):
        return False
    # `reviewer` specifically, not `owners`: templates/state.schema.json requires
    # it on every persisted finding, and loosening the check here would change
    # which history entries check_exit_conditions.py trusts.
    if owner_required and not isinstance(f.get("reviewer"), str):
        return False
    if f.get("severity") not in SEVERITIES or f.get("scope") not in SCOPES:
        return False
    if not nullable_location and any(key in f and f[key] is None for key in ("file", "line")):
        return False
    return located_fields_ok(f)


def source_reviewers_error(sources: object) -> str | None:
    if not isinstance(sources, list) or not all(isinstance(name, str) for name in sources):
        return "source_reviewers must be a list of strings"
    if any(not name.strip() for name in sources):
        return "source_reviewers contains a blank owner"
    return None


def classification_error(finding: object) -> str | None:
    """accept historical source-only ownership when classifying a stored finding."""
    if not isinstance(finding, dict):
        return "expected an object"
    if finding.get("severity") not in SEVERITIES:
        return "missing or invalid severity"
    if finding.get("scope") not in SCOPES:
        return "missing or invalid scope"
    if not isinstance(finding.get("summary"), str):
        return "summary must be a string"
    if "file" in finding and not isinstance(finding["file"], str):
        return "file must be a string"
    if "line" in finding and not is_integral_line(finding["line"]):
        return "line must be an integer"
    reviewer = finding.get("reviewer", "")
    if not isinstance(reviewer, str):
        return "reviewer must be a string"
    sources = finding.get("source_reviewers", [])
    if error := source_reviewers_error(sources):
        return error
    if not reviewer.strip() and not sources:
        return "expected an owner in reviewer or source_reviewers"
    return None


def finding_key(finding: dict) -> tuple:
    return (finding.get("file"), finding.get("line"), finding.get("summary"))


def is_open_blocker(f: dict, promoted: Collection[tuple]) -> bool:
    """Whether a persisted finding was in its iteration's actionable blocker set.

    out_of_scope findings are always deferred. promotions keep suggestion severity.
    """
    if f.get("scope") == "out_of_scope":
        return False
    return f.get("severity") == "blocker" or finding_key(f) in promoted
