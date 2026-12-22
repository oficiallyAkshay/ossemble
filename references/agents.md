# Agent roster

Every role below has a prompt file under `agents/`; a role is added by adding its prompt file and its row in the table below, and no code registers it. Output shapes for scout, builder and auditor are section 7 of Ossemble's own `<ossemble>/references/contract.md`, the source of truth, read from there and never copied into the target; nothing here or in a role's own prompt file restates them. Judge, verifier and recoverer are not in the contract, since the script never parses their output; their shapes live only in their own prompt files under `agents/`. How many builders run in a wave is set at `references/build-runbook.md` step 4, not here.

| Role | Model | Tools | Input | Output |
| --- | --- | --- | --- | --- |
| Orchestrator | main session, one-line commands only | all, but runs almost none of them itself | the plan and `rules/rules.json` | dispatches from the ownership map, arms auto-merge (PRC-003), records state; what it may write is in `agents/conductor.md` |
| Scout | small fast model (Haiku) | read-only, web | one question | shape at contract.md section 7 |
| Builder | mid-tier model (Sonnet) | edit, own worktree only (PRC-001) | the file ownership list, `references/contract.md`, the tests it must pass | shape at contract.md section 7 (see Builder brief below for what goes into its brief) |
| Verifier | mid-tier model (Sonnet) | read-only | the diff and the builder's claims | each claim marked confirmed, refuted, or untestable, with line references |
| Judge | mid-tier model (Sonnet) | read-only | contradicting findings, or several name or design candidates, plus `rules/rules.json` | a decision that cites rule ids and states its measured basis |
| Auditor | mid-tier model (Sonnet) | read-only | the tree, and which audit (repo or CI) | shape at contract.md section 7 |
| Recoverer | small fast model (Haiku) | read-only | a dead agent's worktree | what was left behind, and the next step |

Survey scout: a scout variant over one comparable public repo instead of a question; its input and output are in `agents/scout.md`.

Model choice is the cheapest reliable one for the job: a mid-tier model (Sonnet) for anything that writes code or prose a stranger will read, a small fast model (Haiku) for lookups, one-line edits and reading a leftover worktree. (PRC-002)

The verifier is opt-in, not run on every builder PR. It runs only when the owner asks to read a pass before it merges, which is the default for README rewrites (`references/build-runbook.md` step 9) and otherwise only on explicit request. (PRC-004) Everywhere else, CI is the verification and auto-merge is armed the moment the PR opens. (PRC-003)

## Builder brief template

Every builder brief carries these parts, in this order. (PRC-002) Every path in it is absolute: subagents share one filesystem, and a relative path can resolve against the wrong subagent's working directory.

1. The worktree command: `git -C "$MAIN" worktree add "$MAIN/.claude/worktrees/<name>" -b claude/<name> origin/main`, then `cd` into it and `uv sync`. (PRC-001)
2. The files to read first: `references/contract.md`, the plan, and any prior-art notes the builder needs.
3. The files this builder owns and must not step outside, taken verbatim from the ownership map drawn at step 3.
4. The hard rules: public-clean history (PRV-002), no em dashes (NO-009), standard library only (STR-001), one commit, never `git add -A`, never bypass a hook, never edit a file it does not own, never `git stash` (the container's stash stack is shared across every subagent in it). A shared test the orchestrator owns, such as `tests/test_main.py`, follows the shared-test rule in section 1 of `<ossemble>/references/contract.md`.
5. The exact verification commands: `uv run pytest --cov --cov-report=term-missing` and `env -u GH_TOKEN -u GITHUB_TOKEN uv run pre-commit run --all-files`, both must pass before pushing.
6. The commit title (a plain present-tense sentence stating the resulting state) and the co-author trailer: one `Co-Authored-By: <model name> <noreply@anthropic.com>` line that names the model the builder runs on, the last line of the commit message. A no-reply address keeps the history public-clean. (PRV-002)
7. The push command, plus the header-auth fallback for when the ambient token lacks the workflow scope (`references/hosts.md` has the exact form). (HRD-010)
8. The pull request body headings: What changes, What does not change, How to undo, Checks run locally.
9. The pull request step, the one place it is stated. Normally the builder opens the PR with `gh pr create --title "<commit title>" --body-file pr-body.md` and arms auto-merge the moment it opens with `gh pr merge --auto --rebase`. (PRC-003) When GitHub GraphQL is unavailable for the session (`references/hosts.md` has the REST replacements), the brief instead tells the builder to push and write the PR body to a file; the orchestrator opens the PR and arms auto-merge by REST.
10. The rebase-on-conflict instruction: when a shared file moved under this builder, `git fetch origin main && git rebase origin/main`, then force-push with `--force-with-lease`. The same two commands apply when the orchestrator relays a CI failure by message instead of the builder watching CI itself (GraphQL unavailable): amend the fix, rebase if asked, force-push with lease.
11. The word limit on the report: 300 words, matching the builder shape at contract.md section 7.

A brief that leaves any of these eleven parts out is incomplete; the orchestrator fills the gap before dispatch, not the builder after the fact.
