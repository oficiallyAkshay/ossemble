# Changelog

## Unreleased

- The push hook that ran the whole test suite is gone, here and in the finish template set. CI runs the suite on every pull request.
- CI's `scans` job, which the required `ci` check waits on, now also runs the Spillproof leak guard over the commits a pull request or push adds. It adds a step, not a job.
- `audit`'s plain report now groups rows under a kind and stage heading with an aligned header, keeps every line within 80 columns and ends with one summary line (`0 gaps from N rules checked at the build stage`), so a clean pass is visible. With zizmor missing, the rules it feeds go on an `Unverified:` line and stderr names only their zizmor part. An unset coverage floor reads `fail_under is not set`. `--json` output is unchanged.
- `audit`'s plain report headings now name the stage of their rules (`Gaps from build-stage rules`), and the summary line alone names the stage the run checked at, so a finish-stage run that fails a build-stage rule no longer names two stages as if both ran. `--json` output is unchanged.
- `scaffold` no longer reports drift when only a `uses:` pin and its version comment changed, so `scaffold --set finish` runs after a Dependabot bump; a bumped pin is kept. The boot `.gitignore` now ignores everything in `.ossemble/` except `state.json`.
- A new repository's README hero is now a screenshot of its site, written by readmerlin; a repository with no site has no hero yet. The build runbook no longer runs figurehead, and a scaffold from a scope holds no figurehead file or step. figurehead is frozen from 2026-12-19: nothing new uses it.
- DOC-003 now also passes a Security and limits list that follows a "never:" lead-in, so its items need no ❌ each. The README uses that form, its comparison table has short column labels with the repository links in a line below it, and its hero text is 18 or larger.
- New rule DOC-010: a README hero, when present, is the readmerlin site screenshot or an existing figurehead hero with its `.hero.json` spec beside it. A repository with no hero passes. DOC-007 now recommends a hero only for a repository with a site.
- DOC-010 now reads a logo SVG at the top of a README as no hero, resolves a hero path that starts with `/` from the repository root, and decodes `%20`-style escapes in the path. It fails only a hero image that is not a file in the repository.
