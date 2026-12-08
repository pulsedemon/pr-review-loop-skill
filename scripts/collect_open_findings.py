#!/usr/bin/env python3
# collect_open_findings.py: the still-open suggestion and nit sets for Step 5.
#
# Step 5 renders its suggestion and nit bullets from one iteration's
# synthesized partitions. On a delta-gated run the persona that raised an
# earlier one may not have run again, so that finding sits in
# history[].findings, counted in n_suggestions / n_nits, and is never shown.
# This script walks history[] plus the current iteration and returns the ones
# still open. See docs/step5-summary.md#carrying-open-suggestions-and-nits.
#
# stdin: {
#   iteration: int,                the iteration Step 5 is exiting from:
#                                  `state.iteration + 1` on every exit before
#                                  §4i appended it, `state.iteration` on the
#                                  §4d.1 SUCCESS path which appended an entry
#                                  (carrying `findings: []` in older state),
#                                  and `0` before any iteration ran.
#   suggestions: [finding],        this iteration's synthesized partitions,
#   nits: [finding],               passed through from promote_findings.py.
#                                  An owner is read from `source_reviewers`
#                                  (or `reviewer`, on a persisted finding);
#                                  without one the item is never settled by
#                                  the owner test.
#   blockers: [finding]|null,      supersession and legacy approval handling.
#                                  See docs/step5-summary.md.
#   findings: [finding]|null,      raw current findings, including out_of_scope
#   deferred: [str|record]|null,   current deferrals. Structured records match
#                                  carried findings after stripping evidence notes.
#   panel_ran: [str]|null,         personas §4a.1 selected this iteration
#   reviewer_errors: [obj]|null,   of those, the ones whose output failed
#   shallow_review: [str]|null,    validation or came back shallow: selected,
#                                  but no verdict to speak with
#   adversary: obj|null,           §4d.0's record for this iteration, shaped
#   adversary_shallow_giveup: bool like history[]'s. The adversary is not a
#                                  panel persona, so panel_ran cannot say it
#                                  reviewed, and its two shallow states mean it
#                                  did not (docs/adversary.md).
#   forced_full_sweep: bool|null   true when the pre-approval sweep completed
#                                  the full panel (docs/delta-gate.md)
# }
# argv: --state <path to <git-dir>/pr-loop/state.json>
#
# stdout: {
#   suggestions: [item],
#   nits: [item],
#   carried: int                   items first raised before `iteration`
# }
# item = {file?, line?, summary, first_seen_iteration}.
#
# `reviewer` is deliberately dropped from every item: the posted comment must
# not claim attribution (docs/step5-summary.md), and a field that never
# reaches the renderer cannot leak into it.
#
# exit codes:
#   0: emitted the open sets
#   2: usage, malformed input, or an unusable state schema.
#
# Matching rule: docs/synthesis.md.

import argparse
import json
import sys
from functools import cache
from pathlib import Path

from finding_contract import (
    base_summary,
    finding_key,
    located_fields_ok,
    normalized_line,
    owners,
    source_reviewers_error,
)
from finding_matcher import is_match_or_summary, token_overlap
from jsonschema.exceptions import SchemaError
from pr_loop_state import (
    APPROVER_LIST,
    StateSchemaError,
    StateValidationError,
    addressed_record_field,
    adversary_gave_up,
    iteration_committed,
    load_state,
    valid_panel_reviewers,
    validate_current_deferrals,
    validate_history_field,
    validate_panel_selection,
    validate_persisted_findings,
)
from validate_reviewer_output import has_read_evidence, load_validator, response_errors

OPEN_SEVERITIES = ("suggestion", "nit")
ADVERSARY = "adversary"


@cache
def _adversary_validator():
    try:
        return load_validator()
    except (OSError, SchemaError, ValueError):
        return None


def _settled_field(record: dict, field: str) -> str | None:
    try:
        if field == "addressed":
            return addressed_record_field(record, field)
        validate_history_field(field, record, field, item=True)
    except StateSchemaError:
        raise
    except StateValidationError:
        return None
    return field


def _settled(entry: dict) -> tuple[set[tuple], dict[tuple, dict]]:
    """Provenance records for findings this entry promoted, deferred or fixed.

    promote_findings.py appends a promoted suggestion to blockers[] without
    rewriting `severity`, and routes a failed evidence check to deferred[] the
    same way, so severity alone cannot tell an open suggestion from one that
    already has a home elsewhere in the summary. addressed[]/deferred[] carry
    the provenance record for exactly those. A `fixed_from` record in
    addressed[] is a suggestion or nit §4e fixed; its finding keeps its severity
    the same way.

    match the file, numeric line, base summary and original severity exactly.
    a fuzzy match could retire a different finding within the matcher window.

    The deferred record's summary is annotated with the verification failure
    before it is parked, so the key is built from the summary the finding itself
    wrote (`base_summary`); comparing the annotated text would never fire and
    that finding would render under the deferred section *and* as an open suggestion.

    A malformed provenance record is skipped rather than fatal: the cost is one
    finding rendered in two sections, against losing every carried finding on
    the entry. That is the opposite tradeoff from check_exit_conditions.py,
    where a short set silently ends the loop.
    """
    keys = set()
    deferrals = {}
    for field in ("addressed", "deferred"):
        records = entry.get(field)
        if not isinstance(records, list):
            continue
        for record in records:
            actual_field = _settled_field(record, field) if isinstance(record, dict) else None
            if actual_field is None:
                continue
            severity = record.get("promoted_from", record.get("fixed_from"))
            summary = base_summary(record["summary"])
            key = (record.get("file"), record.get("line"), summary, severity)
            keys.add(key)
            if actual_field == "deferred":
                deferrals.setdefault(key, {**record, "summary": summary})
    return keys, deferrals


def _settlement_key(finding: dict) -> tuple:
    return (*finding_key(finding), finding.get("severity"))


def _candidates(findings: list[dict], settled: set[tuple]) -> list[dict]:
    """In-scope suggestions and nits this entry left open.

    out_of_scope findings are dropped: partition() routes them to deferred[],
    which the summary renders in its own section.
    """
    out = []
    for f in findings:
        if f.get("severity") not in OPEN_SEVERITIES or f.get("scope") != "in_scope":
            continue
        if _settlement_key(f) in settled:
            continue
        out.append(f)
    return out


def _saved_findings(entry: dict) -> list[dict]:
    findings = entry.get("findings")
    if not isinstance(findings, list):
        return []
    readable = []
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        # validate the matchable record independently of its ownership.
        record = {**finding, "reviewer": APPROVER_LIST[0]}
        record.pop("source_reviewers", None)
        try:
            validate_history_field("findings", record, "findings", item=True)
        except StateSchemaError:
            raise
        except StateValidationError:
            continue
        readable.append(finding)
    return readable


def _adversary_reviewed(entry: dict) -> bool:
    adversary = entry.get(ADVERSARY)
    if not isinstance(adversary, dict) or "adversary_error" in entry:
        return False
    # legacy records may omit the reviewer and carry a separate shallow flag.
    response = {"reviewer": ADVERSARY, **adversary}
    if not isinstance(response.pop("shallow_blocker", False), bool):
        return False
    validator = _adversary_validator()
    if validator is None:
        return False
    try:
        error = next(response_errors(validator, response), None)
    except ValueError:
        return False
    if response["reviewer"] != ADVERSARY or error is not None:
        return False
    if response["verdict"] == "approve":
        return has_read_evidence(response)
    return bool(response["findings"])


def _ran(entry: dict, panel: set[str]) -> set[str]:
    """use selection only when legacy history lacks completed review receipts."""
    selection = entry.get("panel_selection")
    ran: set[str] = set()
    if "reviewers_completed" in entry:
        completed = entry["reviewers_completed"]
        if valid_panel_reviewers(completed):
            ran.update(completed)
    elif entry.get("forced_full_sweep") is True:
        ran.update(panel)
    else:
        try:
            validate_panel_selection(selection)
        except StateSchemaError:
            raise
        except StateValidationError:
            selection = None
        if selection is not None:
            selected = set(selection["ran"])
            skipped = selection["skipped"]
            if selected.isdisjoint(skipped) and (selection["mode"] != "full" or not skipped):
                ran.update(selected)
    ran.discard(ADVERSARY)
    if _adversary_reviewed(entry):
        ran.add(ADVERSARY)
    return ran


def _no_verdict(entry: dict, *, nullable: bool = False) -> set[str] | None:
    """return personas without a usable verdict, or None for unreadable review evidence.

    legacy `shallow_blocker` and `adversary_shallow_giveup` records cannot
    settle earlier findings even when `adversary` is populated.
    """
    errors = entry.get("reviewer_errors", [])
    shallow = entry.get("shallow_review", [])
    if nullable:
        errors = [] if errors is None else errors
        shallow = [] if shallow is None else shallow
    if not isinstance(errors, list) or source_reviewers_error(shallow):
        return None
    if errors:
        try:
            validate_history_field("reviewer_errors", errors, "reviewer_errors")
        except StateSchemaError:
            raise
        except StateValidationError:
            return None
    names = set(shallow)
    for record in errors:
        name = record.get("reviewer") if isinstance(record, dict) else None
        if not isinstance(name, str) or not name.strip() or not record["error"].strip():
            return None
        names.add(name)
    adversary = entry.get(ADVERSARY)
    shallow_adversary = isinstance(adversary, dict) and adversary.get("shallow_blocker") is True
    if shallow_adversary or adversary_gave_up(entry):
        names.add(ADVERSARY)
    return names


def _owners_ran(item: dict, rnd: dict) -> bool:
    """Whether every persona that has ever raised this item reviewed again.

    Every, not any: §4c unions `source_reviewers` when two personas surface the
    same issue, and one of them going quiet is not the panel withdrawing it.
    An item whose owners cannot be determined is never settled this way; it can
    still be retired by a re-raise, a promotion or a deferral.

    Reads the item's accumulated owner set rather than its current finding's,
    because `source_reviewers` is per-iteration: `promote_findings.py` counts it
    within one call and never reads history[] (docs/synthesis.md). A
    delta-gated iteration that runs one of two co-owners therefore re-raises the
    finding with a *narrower* list, and taking the newest instance's list would
    let that persona alone retire what the panel co-owns.
    """
    ran = rnd["ran"].get(item["finding"].get("severity"))
    no_verdict = rnd["no_verdict"]
    owners = item["owners"]
    return (
        bool(owners)
        and ran is not None
        and no_verdict is not None
        and owners <= ran
        and owners.isdisjoint(no_verdict)
    )


def _unmatched(findings: list[dict], previous: list[dict], rnd: dict) -> list[dict]:
    items = [{"finding": f, "owners": owners(f)} for f in findings]
    paired = _pair(items, previous, rnd)
    return [f for index, f in enumerate(findings) if index not in paired]


def _rounds(history: list, current: dict, panel: set[str]) -> list[dict]:
    """History entries oldest-first, with the current iteration folded in.

    The current iteration reaches Step 5 in one of two states: not yet in
    history[] (every exit before §4i), or in it once §4i appended it, as on the
    §4d.1 SUCCESS path.
    Folding on the iteration number covers both. Older state records that
    SUCCESS entry with `findings: []`, which leaves the stdin partitions as the
    only record that iteration's panel produced anything at all.
    """
    if current["full_sweep"]:
        current = {
            **current,
            "ran": {severity: names | panel for severity, names in current["ran"].items()},
        }
    rounds = []
    for entry in history:
        if not isinstance(entry, dict):
            continue
        iteration = entry.get("iteration")
        if not isinstance(iteration, int) or isinstance(iteration, bool):
            # Skipped whole, which does drop any findings it held: the one
            # place this module loses an item. There is no honest alternative:
            # the number is what orders the rounds and dates an item, and
            # `iteration` is required by templates/state.schema.json, so an
            # entry without one was not written by this loop.
            continue
        settled, deferrals = _settled(entry)
        findings = _saved_findings(entry)
        finding_keys = {_settlement_key(finding) for finding in findings}
        standalone_deferrals = [row for key, row in deferrals.items() if key not in finding_keys]
        raw_findings = entry.get("findings")
        # an unreadable finding may be the one an owner re-raised.
        readable = isinstance(raw_findings, list) and len(raw_findings) == len(findings)
        # an earlier empty approval may be a legacy placeholder for omitted findings.
        empty_approval = (
            not findings
            and entry.get("findings_recorded") is not True
            and not iteration_committed(entry)
            and (entry.get("ci_status") == "success" or isinstance(entry.get(ADVERSARY), dict))
        )
        if empty_approval and (
            iteration != current["iteration"] or not current["partitions_available"]
        ):
            readable = False
        rounds.append(
            {
                "iteration": iteration,
                "findings": findings + standalone_deferrals,
                "candidates": _candidates(findings, settled),
                "settled": settled,
                "ran": dict.fromkeys(OPEN_SEVERITIES, _ran(entry, panel)),
                "has_receipts": "reviewers_completed" in entry,
                "no_verdict": _no_verdict(entry) if readable else None,
            }
        )
    existing = next((r for r in rounds if r["iteration"] == current["iteration"]), None)
    if existing is None:
        rounds.append(current)
        # Sorted after appending, not before: a caller that legitimately passes a
        # number below the last persisted one (iteration 0 on a resume) must not
        # have its round processed as though it came last.
        rounds.sort(key=lambda r: r["iteration"])
        return rounds
    rounds.sort(key=lambda r: r["iteration"])
    # Union, not replacement. The stdin partitions are what an older-state §4d.1
    # SUCCESS entry lacks (its `findings: []` would otherwise read as "the full
    # panel ran and re-raised nothing" and resolve every carried item), but a caller
    # that passes nothing for an already-persisted iteration must not erase what
    # §4i wrote, which would be the same silent loss from the other direction.
    #
    # maximum matching keeps restatement order from duplicating a finding whose
    # only match a greedy pass gave to another item with alternatives.
    #
    # the stdin partitions still hold what §4i recorded as fixed. drop it before
    # matching, or it can take an open neighbor's match and duplicate that item.
    fresh = [f for f in current["candidates"] if _settlement_key(f) not in existing["settled"]]
    kept = _unmatched(fresh, existing["candidates"], current)
    current_candidates = {id(f) for f in current["candidates"]}
    existing_candidates = {id(f) for f in existing["candidates"]}
    live_settlers = [f for f in current["findings"] if id(f) not in current_candidates]
    saved_settlers = [f for f in existing["findings"] if id(f) not in existing_candidates]
    # reserve exact copies before nearby findings can take their fuzzy matches.
    live_deferrals = {finding_key(f) for f in live_settlers if "promoted_from" in f}
    saved_deferrals = {finding_key(f) for f in saved_settlers if "promoted_from" in f}
    exact = live_deferrals & saved_deferrals
    settlers = _unmatched(
        [f for f in live_settlers if "promoted_from" not in f or finding_key(f) not in exact],
        [f for f in saved_settlers if "promoted_from" not in f or finding_key(f) not in exact],
        current,
    )
    # a duplicate settlement target would retire another nearby open finding.
    kept_ids = {id(f) for f in [*kept, *settlers]}
    existing["findings"] += [f for f in current["findings"] if id(f) in kept_ids]
    existing["candidates"] += kept
    # keep saved review evidence when folding in current partitions.
    if current["full_sweep"] and not existing["has_receipts"]:
        for severity in current["ran"]:
            existing["ran"][severity] = existing["ran"][severity] | panel
    if existing["no_verdict"] is None or current["no_verdict"] is None:
        existing["no_verdict"] = None
    else:
        existing["no_verdict"] |= current["no_verdict"]
    return rounds


def _item(finding: dict, first_seen: int) -> dict:
    item = {}
    if finding.get("file") is not None:
        item["file"] = finding["file"]
    if finding.get("line") is not None:
        item["line"] = normalized_line(finding["line"])
    item["summary"] = finding.get("summary")
    item["first_seen_iteration"] = first_seen
    return item


def _rank(item: dict, finding: dict) -> tuple:
    """How well a round finding answers an open item. Higher sorts first.

    Only ever used to order candidate pairs that already match, so it ranks
    matches; it does not decide them. The §4c rule owns that.
    """
    distance = 0
    if item.get("line") is not None and finding.get("line") is not None:
        distance = abs(int(item["line"]) - int(finding["line"]))
    return (token_overlap(item.get("summary", ""), finding.get("summary", "")), -distance)


def _pair(items: list[dict], findings: list[dict], rnd: dict) -> dict[int, dict]:
    """Match open items to this round's findings, one finding per item.

    The ±5 line window is a window, not an equivalence relation: one re-raised
    finding can match two open items that do not match each other. Letting it
    answer for both retires an item nothing actually revisited (the silent drop
    this whole script exists to prevent), so each finding settles at most one
    item.

    Augmenting paths rather than a greedy sweep, for the reason
    `check_exit_conditions.py::_pairs_off` gives: matching is neither transitive
    nor injective, and a greedy pass can strand an item whose only match was
    taken by one that had alternatives. Stranding is not cosmetic here: an
    item whose owners all reviewed again is dropped when it goes unpaired.

    At-risk items are offered first for that reason: an item whose owner was
    skipped carries whether or not it pairs, so it must not take a finding an
    at-risk one needs. Maximum cardinality holds regardless of that order;
    the order decides *which* maximum matching, and this is the one that keeps
    the newer text on the item that has to survive on it.
    """
    prefs: dict[int, list[int]] = {}
    for ii, item in enumerate(items):
        matches = [fi for fi, f in enumerate(findings) if is_match_or_summary(item["finding"], f)]
        matches.sort(
            key=lambda fi: (
                -_rank(item["finding"], findings[fi])[0],
                -_rank(item["finding"], findings[fi])[1],
                findings[fi].get("scope") == "out_of_scope" or "promoted_from" in findings[fi],
                fi,
            )
        )
        prefs[ii] = matches

    owner_of: dict[int, int] = {}

    def augment(ii: int, seen: set[int]) -> bool:
        for fi in prefs[ii]:
            if fi in seen:
                continue
            seen.add(fi)
            if fi not in owner_of or augment(owner_of[fi], seen):
                owner_of[fi] = ii
                return True
        return False

    at_risk = [_owners_ran(item, rnd) for item in items]
    for ii in sorted(range(len(items)), key=lambda ii: (not at_risk[ii], ii)):
        augment(ii, set())
    return {ii: findings[fi] for fi, ii in owner_of.items()}


def collect(current: dict, history: list, panel: set[str] | None = None) -> dict:
    """Walk the rounds oldest-first, carrying whatever no later round settled.

    An open item survives a later round unless that round re-raised it (the
    newer instance becomes canonical, and a blocker instance retires it from
    these sets), or ran its owning persona without re-raising it (the owner
    looked again and let it go). A round that skipped the owner decides
    nothing, which is the delta-gate case this exists for.
    """
    open_items: list[dict] = []
    rounds = _rounds(history, current, set(APPROVER_LIST) if panel is None else panel)
    last_iteration = rounds[-1]["iteration"] if rounds else current["iteration"]
    for rnd in rounds:
        paired = _pair(open_items, rnd["findings"], rnd)
        surviving: list[dict] = []
        for index, entry in enumerate(open_items):
            match = paired.get(index)
            if match is not None:
                if not any(f is match for f in rnd["candidates"]):
                    # Promoted, deferred, or re-raised as a blocker: it has a
                    # section of its own now.
                    continue
                # Re-raised. Keep the newer text and location (the diff moved
                # on), but the first sighting is what dates the item.
                new_owners = owners(match)
                surviving.append(
                    {
                        "finding": match,
                        "first_seen": entry["first_seen"],
                        # a partial re-raise cannot establish the earlier owner's identity.
                        "owners": entry["owners"] | new_owners
                        if entry["owners"] and new_owners
                        else set(),
                    }
                )
                continue
            if _owners_ran(entry, rnd):
                continue
            surviving.append(entry)

        for finding in rnd["candidates"]:
            if any(e["finding"] is finding for e in surviving):
                continue
            surviving.append(
                {
                    "finding": finding,
                    "first_seen": rnd["iteration"],
                    "owners": owners(finding),
                }
            )
        open_items = surviving

    partitions: dict[str, list[dict]] = {"suggestions": [], "nits": []}
    for entry in open_items:
        key = "nits" if entry["finding"].get("severity") == "nit" else "suggestions"
        partitions[key].append(_item(entry["finding"], entry["first_seen"]))
    for items in partitions.values():
        items.sort(key=lambda i: (i.get("file") or "", i.get("line") or 0, i["summary"]))
    return {
        **partitions,
        # Against the last round walked, not the number passed in: a resume can
        # legitimately pass an iteration below every persisted one.
        "carried": sum(
            1
            for items in partitions.values()
            for i in items
            if i["first_seen_iteration"] < last_iteration
        ),
    }


def _fail(message: str) -> int:
    print(f"collect_open_findings: {message}", file=sys.stderr)
    return 2


def _validate_findings(data: dict, key: str, *, needs_owner: bool = True) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        return f"{key} must be a list or null"
    for finding in value:
        if not isinstance(finding, dict):
            return f"every {key} entry must be an object"
        if not isinstance(finding.get("summary"), str):
            return f"every {key} entry needs a string 'summary'"
        if needs_owner and not isinstance(finding.get("source_reviewers", []), list):
            return f"every {key} entry's 'source_reviewers' must be a list"
        if not located_fields_ok(finding):
            return f"every {key} entry's 'file'/'line' must be a string/integer"
    return None


def _partition(findings: list, severity: str) -> list[dict]:
    """This iteration's items, tagged by the partition they arrived in.

    The array is authoritative, not the `severity` field: `partition()` routes
    on severity, but what Step 5 renders is the arrays, and an item that arrived
    in `nits[]` must not come back out under the suggestions section because its field went
    missing in transit. out_of_scope items are dropped for the same reason the
    history filter drops them: `deferred[]` owns that section.
    """
    return [{**f, "severity": severity} for f in findings if f.get("scope") != "out_of_scope"]


def _current_round(data: dict) -> dict:
    suggestions = _partition(data.get("suggestions") or [], "suggestion")
    nits = _partition(data.get("nits") or [], "nit")
    blockers = data.get("blockers") or []
    raw_findings = data.get("findings") or []
    if raw_findings:
        records = []
        for finding in raw_findings:
            record = {
                key: value
                for key, value in finding.items()
                if value is not None or key not in ("file", "line")
            }
            # raw findings can settle an earlier match without carrying an owner.
            if "reviewer" not in record and not record.get("source_reviewers"):
                record["reviewer"] = APPROVER_LIST[0]
            records.append(record)
        validate_persisted_findings(records, "findings", allow_source_only=True)
    deferred = [f for f in raw_findings if f.get("scope") == "out_of_scope"]
    deferred.extend(
        {**record, "summary": base_summary(record["summary"])}
        for record in data.get("deferred") or []
        if isinstance(record, dict)
    )
    names = data.get("panel_ran") or []
    ran = set() if source_reviewers_error(names) else set(names)
    ran.discard(ADVERSARY)
    if _adversary_reviewed(data):
        # §4d.0 runs before MAX_ITERATIONS and the approval exit, so the
        # adversary can have reviewed this iteration. It is not a panel persona
        # and never appears in panel_ran.
        ran.add(ADVERSARY)
    reviewed_partitions = {
        severity: ran for severity in OPEN_SEVERITIES if isinstance(data.get(f"{severity}s"), list)
    }
    return {
        "iteration": data["iteration"],
        "partitions_available": len(reviewed_partitions) == len(OPEN_SEVERITIES)
        and isinstance(data.get("blockers"), list),
        # blockers and deferrals settle earlier items without entering the open sets.
        "findings": [*blockers, *deferred, *suggestions, *nits],
        "candidates": [*suggestions, *nits],
        "ran": reviewed_partitions,
        "full_sweep": data.get("forced_full_sweep") is True,
        # explicit null represents empty review diagnostics only on stdin.
        "no_verdict": _no_verdict(data, nullable=True),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect still-open suggestions and nits.")
    parser.add_argument("--state", required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        data = json.load(sys.stdin)
    except ValueError as e:
        return _fail(f"stdin is not valid JSON: {e}")
    if not isinstance(data, dict):
        return _fail("stdin must be a JSON object")

    iteration = data.get("iteration")
    if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration < 0:
        # 0 is legal and means "no iteration has run": EXTERNAL_PUSH from §3.6
        # and SCOPE_SPLIT_RECOMMENDED from Step 3.5 both post a comment before
        # the loop starts. There is nothing to accumulate, and the honest answer
        # is empty sets rather than the exit-2 that would leave Step 5 with no
        # sections at all.
        return _fail("iteration must be an integer >= 0")
    for key in ("suggestions", "nits"):
        error = _validate_findings(data, key)
        if error:
            return _fail(error)
    # Blockers are match targets only and never carry, so their owner is never
    # read. §4d.2's synthetic CI blockers do carry `reviewer: "ci"`
    # (docs/ci-conversion.md); the exemption is about what this script uses, not
    # about what they have.
    for key in ("blockers", "findings"):
        error = _validate_findings(data, key, needs_owner=False)
        if error:
            return _fail(error)
    for key in ("panel_ran", "shallow_review", "reviewer_errors"):
        if data.get(key) is not None and not isinstance(data[key], list):
            return _fail(f"{key} must be a list or null")
    try:
        if data.get("deferred") is not None:
            validate_current_deferrals(data["deferred"])
    except StateValidationError as e:
        return _fail(str(e))
    if data.get(ADVERSARY) is not None and not isinstance(data[ADVERSARY], dict):
        return _fail("adversary must be an object or null")
    if data.get("forced_full_sweep") is not None and not isinstance(
        data["forced_full_sweep"], bool
    ):
        return _fail("forced_full_sweep must be a boolean or null")

    try:
        state = load_state(args.state)
    except StateValidationError as e:
        return _fail(str(e))
    history = state.get("history")
    if not isinstance(history, list):
        history = []

    configured_panel = state.get("approvers_required_list")
    if configured_panel is None:
        legacy_panel = state.get("approvers_required")
        if legacy_panel in (None, "all"):
            configured_panel = APPROVER_LIST
        elif isinstance(legacy_panel, str):
            configured_panel = [name.strip() for name in legacy_panel.split(",")]
    panel = set(configured_panel) if valid_panel_reviewers(configured_panel) else set()
    try:
        result = collect(_current_round(data), history, panel)
    except StateValidationError as e:
        return _fail(str(e))
    json.dump(result, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
