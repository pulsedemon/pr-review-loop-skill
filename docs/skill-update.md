# Skill install auto-update (startup sync)

## Pinning a version

A detached checkout keeps an installed revision fixed. From the skill clone, fetch tags and check out a published tag or a reviewed commit SHA:

```bash
git fetch origin --tags
git checkout --detach v0.1.0
git rev-parse HEAD
export PR_REVIEW_LOOP_SKIP_SKILL_SYNC=1
```

The example pins the `v0.1.0` release; record its SHA. Substitute another published tag or a reviewed SHA to select that exact version. Set the environment variable in the shell that launches the host. Detached HEAD also makes the startup helper skip updates; the variable makes that choice explicit if the clone is later put on a branch.

To update, check out the selected new tag or SHA, refresh the installation for your host, and restart the host. If you use the [locked Python environment](../README.md#python-environment-if-needed), run its setup again after changing revisions. Cursor refresh and opencode restart details are below. To follow a branch again, switch to it and unset `PR_REVIEW_LOOP_SKIP_SKILL_SYNC`; startup sync then follows the contract below. Do not discard local changes to change versions.

## Startup sync

On every loop invocation, the orchestrator runs `scripts/sync_skill.sh` **at the
start of Step 1**, before touching the user's PR checkout. The script fast-forwards
the **skill install directory** (the git clone that `install.sh` symlinks into
`~/.cursor/skills/pr-review-loop`, etc.), not the target repo.

After a successful fast-forward, reload `SKILL.md` and its linked workflow
before invoking a helper in the target repository. If the host caches its
workflow, stop the current invocation and restart the host. A helper that
reports a missing `LOOP_IDENTITY` needs the matching workflow.

## First upgrade to loop identities

Before updating, pin the old install or disable startup sync. Finish or
stop all old runs across every checkout served by that install, including
writers from separate host copies that can operate on the same checkouts.
Wait for any commands those runs already started to exit. Update the
install and refresh any affected copies. Reload or restart the hosts
before restoring automatic sync or resuming saved state. Existing unfinished
state can resume with the new workflow.

Apply the same procedure when first upgrading to guarded summary publication.
Let old Step 5 writes reach a confirmed outcome. If an old publisher stops
with a request outstanding, hold the affected PR until there is evidence of
that specific write or its definitive rejection. A pre-existing body match or
an exited local command is insufficient to settle the request.

## Contract

- **Best-effort:** sync failures never produce `SETUP_ERROR` and never block
  the PR loop. The run continues with whatever skill version is already on disk.
- **Fast-forward only:** uses `git fetch origin` and `git pull --ff-only`.
  Diverged local branches are left unchanged (pull fails with a stderr warning).
- **stderr prefix:** all messages use `sync_skill:` for easy filtering.

## Skip conditions

| Condition | Behavior |
| --- | --- |
| `PR_REVIEW_LOOP_SKIP_SKILL_SYNC=1` | Skip (offline runs, skill CI, local dev) |
| Skill root is not the physical Git top-level | Skip (copy install, including one inside an unrelated Git repository) |
| `git status --porcelain` non-empty | Skip pull (protects local skill development) |
| Detached `HEAD` | Skip |
| No `origin` remote | Skip |
| `git fetch` or `git pull --ff-only` fails | Warn; continue with installed version |

## Symlink installs

`install.sh` symlinks the host skill path to this repo. The script resolves
`SKILL_ROOT` from `BASH_SOURCE` (`scripts/..`), so it updates the real clone
regardless of which symlink path invoked it.

## opencode restart semantics

The opencode install is symlinked (skill dir and each `prl-*` agent file), so
`sync_skill.sh` fast-forwarding the clone keeps the on-disk content current,
but opencode reads config, skills, and agents once at startup and never
hot-reloads. A running opencode session keeps using the previously loaded
skill version until it is restarted. Same rule after editing an agent file:
restart to reload it.

## Hardlink (Cursor) installs

Claude/Codex symlink hosts see updates immediately (opencode's symlink content
is current too, but the running session reloads only after restart: see
"opencode restart semantics"). The Cursor install is a hardlinked
tree, so an update that *replaces* files (most `git pull`s) breaks those
hardlinks and leaves the install serving stale content. Re-running
`install.sh` detects this: it compares the installed tree against the source
(recursive paths + per-file content/inode) and rebuilds when anything diverged
so a stale Cursor install is fixed by `./install.sh` (or `--force` to rebuild
unconditionally). `sync_skill.sh` only fast-forwards the clone; it does not
re-run the installer.

## Resume and version changes

Sync runs on **fresh starts and mid-loop resumes**. Pulling mid-resume can
change persona prompts or synthesis behavior while `<git-dir>/pr-loop/state.json`
was written by an older skill version. That is an intentional tradeoff for
staying current. Use the matching workflow and helpers when resuming the saved state.

## Contributors

If you have uncommitted changes in this skill repo, sync skips automatically.
Set `PR_REVIEW_LOOP_SKIP_SKILL_SYNC=1` to disable sync even on a clean tree.
