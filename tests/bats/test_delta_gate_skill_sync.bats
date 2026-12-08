#!/usr/bin/env bats

# Delta-gate cross-surface drift guard. Pins:
#   1. gate.schema.json `reviewer` enum == personas.yaml panel set
#      (the adversary is NOT gate-eligible and must be absent).
#   2. SKILL.md §4a.1 exists and links docs/delta-gate.md.
#   3. Both knobs (delta_gate, delta_gate_min_candidates) appear in SKILL.md.
#   4. The forced pre-approval sweep runs the sweep set from select_panel.py --sweep,
#      in SKILL.md §4b/§4d and docs/delta-gate.md, never the whole panel.

load test_helper

gate_enum_matches_panel() {
  jq -se --arg panel "$1" \
    'length == 1 and ((.[0].properties.reviewer.enum | sort) == ($panel | split("\n") | sort))'
}

@test "gate.schema.json reviewer enum matches the personas.yaml panel" {
  local panel
  panel=$(python3 "${SCRIPTS}/personas_manifest.py" --list panel-names)
  gate_enum_matches_panel "$panel" <"${REPO_ROOT}/reviewers/gate.schema.json"
}

@test "the gate enum can list reviewers in a different order" {
  gate_enum_matches_panel $'alpha\nbeta' <<<'{"properties":{"reviewer":{"enum":["beta","alpha"]}}}'
}

@test "a single comma-joined enum entry cannot match two panel names" {
  run gate_enum_matches_panel $'alpha\nbeta' <<<'{"properties":{"reviewer":{"enum":["alpha,beta"]}}}'
  [[ "$status" -eq 1 && "$output" == false ]]
}

@test "a gate enum must include every panel name and no additional names" {
  run gate_enum_matches_panel $'alpha\nbeta' <<<'{"properties":{"reviewer":{"enum":["alpha"]}}}'
  [[ "$status" -eq 1 && "$output" == false ]]
  run gate_enum_matches_panel $'alpha\nbeta' <<<'{"properties":{"reviewer":{"enum":["alpha","gamma"]}}}'
  [[ "$status" -eq 1 && "$output" == false ]]
  run gate_enum_matches_panel alpha <<<'{"properties":{"reviewer":{"enum":["alpha","beta"]}}}'
  [[ "$status" -eq 1 && "$output" == false ]]
}

@test "the gate enum comparison requires exactly one schema document" {
  local schema='{"properties":{"reviewer":{"enum":["alpha"]}}}'
  run gate_enum_matches_panel alpha </dev/null
  [[ "$status" -eq 1 && "$output" == false ]]
  run gate_enum_matches_panel alpha <<<"$schema $schema"
  [[ "$status" -eq 1 && "$output" == false ]]
}

@test "gate.schema.json does not list the adversary" {
  run python3 -c "import json,sys;sys.exit(0 if 'adversary' not in json.load(open('${REPO_ROOT}/reviewers/gate.schema.json'))['properties']['reviewer']['enum'] else 1)"
  [ "$status" -eq 0 ]
}

@test "SKILL.md has a 4a.1 section that links docs/delta-gate.md" {
  grep -q '4a.1' "${REPO_ROOT}/SKILL.md"
  grep -q 'docs/delta-gate.md' "${REPO_ROOT}/SKILL.md"
}

@test "SKILL.md documents both delta-gate knobs" {
  grep -q 'delta_gate\b' "${REPO_ROOT}/SKILL.md"
  grep -q 'delta_gate_min_candidates' "${REPO_ROOT}/SKILL.md"
}

@test "SKILL.md §4d sweep bullet invokes the sweep mode and does not rerun the full panel" {
  local section
  section=$(_skill_section 4d | tr '\n' ' ')
  [[ -n "$section" ]]
  [[ "$section" == *'select_panel.py" --sweep'* ]]
  [[ "$section" != *'re-run the **full** panel'* ]]
  [[ "$section" != *'re-run the full panel'* ]]
}

@test "SKILL.md §4b launches the sweep set on a forced sweep, not the full panel" {
  local section
  section=$(_skill_section 4b | tr '\n' ' ')
  [[ -n "$section" ]]
  [[ "$section" == *'a forced pre-approval sweep launches its sweep set'* ]]
  [[ "$section" != *'during a forced pre-approval full sweep'* ]]
}

@test "docs/delta-gate.md sweep section runs the sweep set, not the whole panel" {
  local section whole
  section=$(extract_markdown_section '## Forced pre-approval full sweep' <"${REPO_ROOT}/docs/delta-gate.md" | tr '\n' ' ')
  [[ -n "$section" ]]
  [[ "$section" == *'select_panel.py --sweep'* ]]
  [[ "$section" != *'re-runs the **full** panel'* ]]
  whole=$(tr '\n' ' ' <"${REPO_ROOT}/docs/delta-gate.md")
  [[ "$whole" != *'re-runs the whole panel'* ]]
}
