# CLI usage

Run any subcommand as `python3 <ossemble>/scripts/ossemble <subcommand>`, or see
`python3 <ossemble>/scripts/ossemble <subcommand> --help` for the authoritative
flags. Across every subcommand, exit 0 means done and clean, exit 1
means gaps, drift, a taken name or a failure (always one line on
stderr, never a traceback), and exit 2 is argparse's own for a bad
invocation. `ossemble` with no subcommand prints the full help and exits
2; `ossemble --version` prints the version from `pyproject.toml`.

| Subcommand | Arguments | Exit 1 means |
| --- | --- | --- |
| `audit [path] --json --api` | checks the repo against `rules/rules.json`, loaded from beside the script, never from the target | at least one failed default rule (a gap), or no rule applies to the repo. `--api` also reads repo settings, the ruleset and, as a fallback, the automated security fixes setting through `gh`. `--json` prints the same rows as objects; with `--api` it nests them under `gaps`, alongside an `unverified` list naming any api-check rule id `gh` could not reach a verdict for, every one of them when the origin is not a GitHub `owner/name` it can read. A malformed `rules.json`, a file that is not UTF-8 or a `.ossemble/state.json` of the wrong shape is one stderr line and exit 1 |
| `scaffold [path] --set NAME --var KEY=VALUE --check` | stamps a named template set; idempotent, refuses symlinks; `--help` and an unknown set name (exit 2) list every set in `templates/manifest.json` | with `--check`, at least one file would change; without it, a file on disk differs from every version this manifest has ever stamped (drift); a missing var, a symlink or drift in any file of the set means no file of the set is written; a file that cannot be read or written is one stderr line, and a failed write puts back every file of the set written before it |
| `name CANDIDATE... --json --owner-pick` | screens every candidate against npm, PyPI, a GitHub user or org and an exact-name GitHub repo, each candidate's checks in parallel, one aligned row a candidate that says where it is taken, where a check failed and where it is free; `--owner-pick` lets a name the owner picked break the one-word rule (a hyphen, a leading digit) | at least one candidate is taken or a check errored; or a candidate is not one lowercase word of letters and digits, which `--owner-pick` relaxes only to a valid package and repo name (lowercase letters, digits and inner hyphens), and the stderr line names the flag when it is missing |
| `resume [path] --json` | environment check, stage, regressions, new-rule gaps, next step, from `.ossemble/state.json` and a live audit | the path is not a directory, a required tool is missing, the no-reply git identity is not set (a git command that times out counts as not set, with one stderr line), the state file failed to parse or has the wrong shape, or the live audit failed, with its cause on stderr |
| `floor [path] --coverage-xml FILE` | raises `fail_under` in `pyproject.toml` to the achieved coverage, rounded down; never lowers it | the path is not a directory, a symlink was refused, or the coverage XML could not be read |

`audit`'s plain report groups its rows by kind and by the stage of
each rule under a heading such as `Gaps from build-stage rules`, which
names the rule's stage, not the run's, then an aligned
`ID  FILE  MESSAGE` header, rows sorted by rule id and wrapped to 80
columns. A `recommendation` rule that is missing prints under a
`Recommendations` heading and never changes the exit code. Rule ids no
probe could settle this run (an `--api` read `gh` could not make, or the
zizmor part of a rule when zizmor is missing) are listed on an
`Unverified:` line. The report always ends with one summary line,
`G gaps from N rules checked at the <stage> stage` (`0 gaps` on a clean
pass), plus `; U unverified` when any are. When no rule applies to the
repo it prints `no rules apply:` and the reason (such as
`no pyproject.toml found`) instead, and exits 1. `--json` output is
unchanged. Only `name`, and `audit --api`, touch the
network; everything else is offline and deterministic (sorted output,
no timestamps, no absolute paths).
