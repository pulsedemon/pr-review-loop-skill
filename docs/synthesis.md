# Synthesis: Mechanics

This document owns the mechanics for the §4c synthesis step. `SKILL.md` keeps only the inputs/outputs/branches/knobs contract for §4c; everything below moved here from the original SKILL.

## Matcher

Findings from different reviewers are deduped using this rule:

> `same_file AND abs(line_a - line_b) <= 5 AND token_overlap(summary_a, summary_b) >= 0.6`

`token_overlap` is Jaccard similarity over lowercased word-sets with English stop-word filtering. The shared implementation lives in `scripts/finding_matcher.py`; `scripts/match_findings.py` exposes the CLI contract, and `scripts/promote_findings.py` uses the same matcher for adversary/panel merge logic. Findings without `file` + `line` are not deduped against anything: they pass through as-is.

`finding_matcher.py` also exports `token_containment`, a scorer for comparing summaries of very different lengths. §4c does not use it and must not: two panel findings are the same length and register, and containment merges distinct findings that share vocabulary. It exists for the offline recall harness, which pairs a terse loop finding against a much longer bot comment. `is_match` takes the scorer and its bounds as keyword-only arguments defaulting to the rule above, so a two-argument call is exactly §4c.

## Promotion paths

After dedupe, the synthesizer hands the findings to `scripts/promote_findings.py`. The script owns all three opt-in promotion paths and returns the partitioned `{blockers, suggestions, nits, addressed, deferred}` set. Fresh runs leave suggestions unpromoted by default; explicit blockers remain blockers.

```bash
jq --argjson f "$findings" --argjson dem "$demoted" \
  '{findings:$f, suggestion_promotion_threshold, adversary_promotion, adversary_solo_promotion, demoted:$dem}' \
  "$(git rev-parse --git-dir)/pr-loop/state.json" \
  | python3 "$SKILL_ROOT/scripts/promote_findings.py"
```

- Exit 0: use the partitioned set as this iteration's action plan.
- Exit 2: synthesizer error: surface to the harness (treat as `SETUP_ERROR`).

The three promotion paths, applied in order per `suggestion`:

1. **Adversary endorsement** (`promotion_reason: "adversary_endorsed"`, `promoted_by: "adversary"`): `"adversary" in source_reviewers` AND `len(set(source_reviewers)) >= 2`. Promotes regardless of `suggestion_promotion_threshold`. Disabled when `adversary_promotion=false`.
2. **Multi-source** (`promotion_reason: "multi_source"`, `promoted_by: "multi-persona"`) applies when the distinct reviewers reach a positive `suggestion_promotion_threshold`. A suggestion raised only by the adversary uses the solo-adversary path.
3. **Evidence-gated solo-adversary** (`promotion_reason: "evidence_gated_solo_adversary"`, `promoted_by: "adversary"`): `source_reviewers == ["adversary"]` AND severity `suggestion`, scope `in_scope`, `finding_evidence` present and well-formed, no entry in this or an earlier iteration's `demoted[]` with same `file` and `abs(line - finding_evidence.line) <= 5`. The window is a location heuristic, not finding identity: an earlier iteration's line may have moved since. On promotion, the script verifies the evidence against the working tree (file exists, line in range, symbol/snippet present). On any verification failure: the finding lands in `deferred[]` with `promotion_reason: "evidence_verification_failed"`. Disabled when `adversary_solo_promotion=false`.

What does NOT get promoted:

- `out_of_scope` findings.
- `nits`.
- A single non-adversary persona's suggestion, unless the configured threshold is `1`.
- Findings without both `file` and `line`: the matcher needs them.

`partition()` checks `nit` before every promotion path. Agreement alone never
promotes a nit, even when suggestion promotion is enabled. Explicit blockers
survive the adversary merge; see [merge behavior](adversary.md).

Emitted by `tests` and `comments` today. Both summary templates render a nits
section; without one an emitted nit is counted in `n_nits` and then never shown.
The same holds for the `suggestions[]` partition: an in-scope suggestion no
promotion path picked up: which is why both templates carry a suggestions
section too. Neither is rendered from one iteration's partitions: a delta-gated
panel leaves earlier ones unrevisited, so Step 5 accumulates both across
`history[]` (see
[`docs/step5-summary.md`](step5-summary.md#carrying-open-suggestions-and-nits)).

Multi-source counting is **per-iteration**: `promote_findings.py` counts `source_reviewers` within a single call and never reads `history[]`. A delta-gated partial panel (see [`docs/delta-gate.md`](delta-gate.md)) therefore just feeds fewer findings into one `partition()` call: it does not change the promotion math.

## Demotion recording

When the synthesizer drops a finding as not-a-problem or demotes a `blocker` to `suggestion`/`nit`, it MUST append a record to this iteration's `demoted[]` (a finding without `file` and `line` cannot form one; record that drop in `addressed` as a `declined: <summary>: <reason>` string instead, which later panels treat as settled):

```json
{"file": "src/a.ts", "line": 42, "summary": "unchecked json.loads", "reviewer": "security", "reason": "not_a_problem", "note": "input is controlled by caller"}
```

`reason` is `"not_a_problem"` (dropped entirely) or `"synthesis_demoted"` (downgraded blocker → suggestion or blocker → nit). `note` is optional but recommended. A record that does not match `templates/state.schema.json` makes `promote_findings.py` exit 2. Persist `demoted[]` to `history[].demoted[]` at iteration end alongside `findings`, `addressed`, `deferred`. Later panels receive these records through `loop_history` ([`reviewers/_loop_history_addendum.md`](../reviewers/_loop_history_addendum.md)), so a missing record lets a settled finding come back. §4d.0.5 reads `demoted[]` from this and every earlier iteration to detect panelist objection, since a later panel withholds a settled finding instead of raising it again: a stored entry without `demoted[]`, or an empty list, contributes no objections, so a forgotten record may let an unfounded adversary suggestion auto-promote.

## Synthesis knobs

### `suggestion_promotion_threshold` (default `0`)

Number of distinct reviewer outputs that must surface the same `in_scope: suggestion` finding (matched per the matcher rule above) for the synthesizer to promote it to `blocker`. Zero disables this path. A positive value opts into promotion by reviewer agreement.

The threshold only governs the multi-source path. Adversary endorsement (§4d.0.5) and the evidence-gated solo-adversary path use independent gates owned by the adversary knobs in [`docs/adversary.md`](adversary.md#adversary-knobs).

To select the previous automatic-promotion policy explicitly, set `suggestion_promotion_threshold=2`, `adversary_promotion=true`, and `adversary_solo_promotion=true`. Existing runs retain their recorded settings and historical promotion provenance. The explicit-blocker merge behavior is independent of these opt-ins.
