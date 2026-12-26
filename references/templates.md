# Template sets and drift

`templates/manifest.json` lists every stampable file: its source path
under `templates/`, its destination in the target repo, the named set
it belongs to (`boot`, `finish`, and optional sets such as `scorecard`,
`codeql`, `coderabbit`, `dependabot-automerge`, `audit-deps`,
`ruleset`, `readme-check`, `clonometer`), the `{{VAR}}` placeholders it
needs, optional defaults for those, and the rule ids it satisfies.
Stamp a set with:

```
python3 <ossemble>/scripts/ossemble scaffold --set <name> --var KEY=VALUE
```

`clonometer` is opt-in: no other set stamps it, and it needs a
`TRAFFIC_TOKEN` repository secret before its first run. `readme-check`
runs `readmerlin check` on pushes to main, on pull requests and weekly.

`scaffold` is idempotent: stamping the same set twice changes nothing.
Add `--check` first to see what would happen without writing anything.
For each destination file it reports one of: unchanged, create,
update, or drift. Drift means the file on disk does not match anything
this manifest has ever produced for that destination; `scaffold`
refuses to touch it and exits 1 rather than overwrite a hand edit.
A `uses:` pin (commit SHA and version comment), an exact `==` version
and a hook's `rev:` are each compared as a placeholder, so a Dependabot
pin bump is no drift, and a file that differs from its stamp only in
those pins keeps them. Each of these forms reads as a placeholder: a
quoted `rev:` value, a frozen `rev:` (a commit SHA with a `# frozen:`
comment), a single-number version such as `v2` or `==10`, and a quoted
`uses:` value.
