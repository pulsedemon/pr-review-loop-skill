#!/usr/bin/env python3
"""select_panel.py: decide which reviewer personas run this iteration.

Implements the delta-gated panel selection described in
docs/delta-gate.md. The orchestrator calls this once per iteration after
the §4a.1 gate pre-pass (if any) and before the §4b fan-out.

stdin: {
  panel: [str],                  effective panel after approvers_required
  iteration: int,                1-based
  delta_gate: bool,              master switch
  delta_gate_min_candidates: int cap below which the gate is skipped
  prev_history: object|null      history[] entry of iteration N-1 (null at N=1)
  gate_results: [object]         validated gate outputs for candidates
}
stdout: panel_selection object (see docs/delta-gate.md).

--sweep: derive the forced pre-approval sweep set instead.
stdin: {
  panel: [str],                  effective panel
  reviewers_completed: [str],    receipts from the partial pass
  reviewer_errors: [{reviewer, error}]  partial pass errors
}
stdout: {"sweep": [str]}, panel order: personas without a receipt or named in an error.

exit codes:
  0: emitted a panel_selection, or the sweep set with --sweep
  2: usage / malformed input
"""

import argparse
import json
import sys

from finding_contract import classification_error, finding_key, is_open_blocker

REQUIRED = ("panel", "iteration", "delta_gate", "delta_gate_min_candidates")


def full_panel_selection(panel: list) -> dict:
    return {
        "mode": "full",
        "ran": list(panel),
        "skipped": [],
        "gate_relevant": [],
        "gate_fail_open": [],
        "open_blocker_carryover": [],
    }


def _usable_prev_history(prev_history: dict | None) -> bool:
    return (
        isinstance(prev_history, dict)
        and isinstance(prev_history.get("findings"), list)
        and all(classification_error(f) is None for f in prev_history["findings"])
    )


def _open_blocker_personas(prev_history: dict, panel: list) -> list | None:
    """include owners from the finding and its promotion, or signal unreadable history."""
    promoted = {}
    addressed = prev_history.get("addressed", [])
    if not isinstance(addressed, list) or any(not isinstance(record, str) for record in addressed):
        from pr_loop_state import StateSchemaError, promotion_sources

        try:
            promoted = promotion_sources(prev_history)
        except StateSchemaError:
            return None
        if promoted is None:
            return None
    panel_set = set(panel)
    out = []
    for finding in prev_history["findings"]:
        if not is_open_blocker(finding, promoted):
            continue
        owners = set(finding.get("source_reviewers", []))
        reviewer = finding.get("reviewer")
        if isinstance(reviewer, str):
            owners.add(reviewer)
        if finding["severity"] == "suggestion":
            owners.update(promoted.get(finding_key(finding), ()))
        for src in owners:
            if src in panel_set and src not in out:
                out.append(src)
    return [p for p in panel if p in out]  # panel order, stable


def _gate_verdicts(results: object) -> dict[str, bool | None]:
    if not isinstance(results, list) or not results:
        return {}
    from validate_gate_output import load_gate_validator
    from validate_reviewer_output import response_errors

    try:
        validator = load_gate_validator()
    except ValueError:
        return {}
    verdicts: dict[str, bool | None] = {}
    for result in results:
        name = result.get("reviewer") if isinstance(result, dict) else None
        if not isinstance(name, str):
            continue
        try:
            error = next(response_errors(validator, result), None)
        except ValueError:
            return {}
        verdict = result["relevant"] if error is None else None
        if name in verdicts and verdicts[name] != verdict:
            verdict = None
        verdicts[name] = verdict
    return verdicts


def select(data: dict) -> dict:
    panel = data["panel"]
    if data["iteration"] <= 1 or not data["delta_gate"]:
        return full_panel_selection(panel)

    prev_history = data.get("prev_history")
    if not _usable_prev_history(prev_history):
        # The carryover contract is safety-critical: if the caller fails to pass a
        # usable history[N-1] entry, run the full panel rather than risk skipping
        # a persona that still owns an open blocker.
        return full_panel_selection(panel)

    carryover = _open_blocker_personas(prev_history, panel)
    if carryover is None:
        return full_panel_selection(panel)
    carry_set = set(carryover)
    candidates = [p for p in panel if p not in carry_set]

    gate_relevant: list[str] = []
    gate_fail_open: list[str] = []

    if len(candidates) < data["delta_gate_min_candidates"]:
        # Below the cap: the gate is not worth running; every persona runs.
        ran = list(panel)
    else:
        verdicts = _gate_verdicts(data.get("gate_results"))
        ran = list(carryover)
        for c in candidates:
            verdict = verdicts.get(c)
            if verdict is None:
                gate_fail_open.append(c)  # fail-open: no trustworthy verdict
                ran.append(c)
            elif verdict:
                gate_relevant.append(c)
                ran.append(c)
            # verdicts[c] is False => skipped
        ran = [p for p in panel if p in set(ran)]  # panel order, stable

    skipped = [p for p in panel if p not in set(ran)]
    return {
        "mode": "full" if not skipped else "delta_gated",
        "ran": ran,
        "skipped": skipped,
        "gate_relevant": [p for p in panel if p in set(gate_relevant)],
        "gate_fail_open": [p for p in panel if p in set(gate_fail_open)],
        "open_blocker_carryover": list(carryover),
    }


def sweep(data: dict) -> dict:
    clean = set(data["reviewers_completed"]) - {e["reviewer"] for e in data["reviewer_errors"]}
    return {"sweep": [p for p in data["panel"] if p not in clean]}


def _sweep_input_error(data: dict) -> str | None:
    for key in ("panel", "reviewers_completed", "reviewer_errors"):
        if not isinstance(data.get(key), list):
            return f"`{key}` must be an array"
    if not data["panel"] or any(not isinstance(n, str) for n in data["panel"]):
        return "`panel` must be a non-empty array of strings"
    if len(data["panel"]) != len(set(data["panel"])):
        return "`panel` must not contain duplicate persona names"
    if any(not isinstance(n, str) for n in data["reviewers_completed"]):
        return "`reviewers_completed` entries must be strings"
    for entry in data["reviewer_errors"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("reviewer"), str):
            return "`reviewer_errors` entries must be objects with a string `reviewer`"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print(f"select_panel: stdin is not valid JSON ({exc})", file=sys.stderr)
        return 2
    if not isinstance(data, dict):
        print("select_panel: stdin must be a JSON object", file=sys.stderr)
        return 2
    if args.sweep:
        error = _sweep_input_error(data)
        if error:
            print(f"select_panel: {error}", file=sys.stderr)
            return 2
        json.dump(sweep(data), sys.stdout)
        sys.stdout.write("\n")
        return 0
    for key in REQUIRED:
        if key not in data:
            print(f"select_panel: missing required key `{key}`", file=sys.stderr)
            return 2
    if not isinstance(data["panel"], list) or not data["panel"]:
        print("select_panel: `panel` must be a non-empty array", file=sys.stderr)
        return 2
    if any(not isinstance(name, str) for name in data["panel"]):
        print("select_panel: `panel` entries must be strings", file=sys.stderr)
        return 2
    if len(data["panel"]) != len(set(data["panel"])):
        print("select_panel: `panel` must not contain duplicate persona names", file=sys.stderr)
        return 2
    # bool is an int subclass; reject it explicitly so `iteration`/
    # `delta_gate_min_candidates` cannot be satisfied by `true`/`false`.
    if not isinstance(data["iteration"], int) or isinstance(data["iteration"], bool):
        print("select_panel: `iteration` must be an integer", file=sys.stderr)
        return 2
    if not isinstance(data["delta_gate"], bool):
        print("select_panel: `delta_gate` must be a boolean", file=sys.stderr)
        return 2
    if not isinstance(data["delta_gate_min_candidates"], int) or isinstance(
        data["delta_gate_min_candidates"], bool
    ):
        print("select_panel: `delta_gate_min_candidates` must be an integer", file=sys.stderr)
        return 2

    json.dump(select(data), sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
