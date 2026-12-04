"""Shared checks for persisted findings and promotion records.

The exit checker excludes an entry with an invalid finding from blocker matching.
The summary collector skips that finding. Panel selection runs the full panel when
it cannot classify the previous findings or read their promotion records.
"""

import re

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


def located_fields_ok(f: dict) -> bool:
    """Whether `file`/`line` are the types the matcher can safely compare.

    A persisted line of "88" would survive to `is_match`, which coerces with
    int(); `true` would silently become line 1, since bool is an int subclass.
    """
    if f.get("file") is not None and not isinstance(f["file"], str):
        return False
    line = f.get("line")
    return line is None or (isinstance(line, int) and not isinstance(line, bool))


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
    source_reviewers = f.get("source_reviewers")
    if source_reviewers is not None and not isinstance(source_reviewers, list):
        return set()
    sources = {r for r in source_reviewers or [] if isinstance(r, str)}
    if sources:
        return sources
    reviewer = f.get("reviewer")
    return {reviewer} if isinstance(reviewer, str) else set()


def well_formed(f: dict, *, owner_required: bool = True) -> bool:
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
    if "line" in finding:
        line = finding["line"]
        if type(line) is not int and not (isinstance(line, float) and line.is_integer()):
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


def well_formed_promotion(record: dict) -> bool:
    """Whether an `addressed[]`/`deferred[]` provenance record satisfies its contract."""
    if not isinstance(record.get("summary"), str):
        return False
    if not isinstance(record.get("promoted_by"), str):
        return False
    if not isinstance(record.get("source_reviewers"), list):
        return False
    return located_fields_ok(record)


def promoted_keys(entry: dict) -> set[tuple] | None:
    """return promoted finding keys, or None when provenance is unusable.

    promotions retain suggestion severity, so readers need the provenance.
    """
    addressed = entry.get("addressed")
    if addressed is None:
        return set()
    if not isinstance(addressed, list):
        return None
    keys = set()
    for record in addressed:
        if not isinstance(record, dict) or record.get("promoted_from") != "suggestion":
            continue
        if not well_formed_promotion(record):
            return None
        keys.add((record.get("file"), record.get("line"), record.get("summary")))
    return keys


def is_open_blocker(f: dict, promoted: set[tuple]) -> bool:
    """Whether a persisted finding was in its iteration's actionable blocker set.

    An out_of_scope finding never was: partition() defers it whatever its
    severity. `promoted` is the entry's `promoted_keys`.
    """
    if f.get("scope") == "out_of_scope":
        return False
    key = (f.get("file"), f.get("line"), f.get("summary"))
    return f.get("severity") == "blocker" or key in promoted
