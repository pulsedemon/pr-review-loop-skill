#!/usr/bin/env bats

# reviewers/*.md must match the files reviewers/personas.yaml names. no generator
# manages the on-disk set; scripts/regen-check.sh owns the enum-vs-manifest check.

load test_helper

@test "reviewers/*.md filesystem matches the manifest (panel + adversary + addendums)" {
  local fs_set
  fs_set=$(cd "${REPO_ROOT}/reviewers" && ls *.md | sort | tr '\n' ',')

  local manifest_files
  manifest_files=$(python3 "${SCRIPTS}/personas_manifest.py" --list all-known-files | sort | tr '\n' ',')

  if [[ "$fs_set" != "$manifest_files" ]]; then
    # test_manifest_drift_localization.bats asserts this line names personas.yaml.
    echo "reviewers/*.md / manifest mismatch. fix reviewers/personas.yaml or reviewers/:"
    echo "  filesystem (reviewers/*.md):       $fs_set"
    echo "  manifest panel+adversary+addendums: $manifest_files"
    echo ""
    echo "If you added a new persona file: add it to reviewers/personas.yaml panel."
    echo "If you added a shared addendum:   add it to reviewers/personas.yaml addendums."
    echo ""
    echo "Diff (filesystem vs manifest):"
    diff <(echo "$fs_set" | tr ',' '\n') <(echo "$manifest_files" | tr ',' '\n') || true
    return 1
  fi
}
