# State

`.ossemble/state.json`, committed and holding nothing private (CI reads
its opt-ins), holds only what the repo itself cannot answer. Whenever
the state file and the repo disagree about something the repo can
answer for itself, the repo wins.

| Key | Holds |
|---|---|
| `scope` | the value sentence, the one user, the one output, the refusal list |
| `shapes` | the distribution shapes chosen, with the reason |
| `optins` | tokens and counters the owner opted into |
| `prior_art` | the outcome and the evidence links |
| `gos` | each outward-facing step the owner approved, with the date |
| `lowered` | gates lowered temporarily: gate, from, to, why |
| `findings` | the audit ledger: id, severity, confirmed or plausible, the fixing pull request |
| `checks` | for each expensive model check: the commit it ran at and a hash of the files it read. `checks.audit` also holds `rules`, the rule ids scored, and `gaps`, the rule ids that failed at that commit; a regression is a gap present now and absent there whose rule was scored there too |
| `noreply_since` | the commit id (7 to 40 hex characters, upper or lower case; anything else is a state error) after which every commit must carry a no-reply author email (a GitHub no-reply address, or one under a reserved top-level domain such as `.invalid`); PRV-001 checks the whole history when it is unset |

`resume` and `audit` read it through one reader that checks its shape,
down to the entries of `lowered`, `optins` and `checks`; a bad entry
stops either command with one stderr line and exit 1.
`resume` runs a live audit and reports the stage, any
regression (a gap absent at the recorded baseline but present now),
any new-rule gap (when the rules hash differs, a gap from a rule the
baseline did not score), every entry in `lowered`, and the next step,
which names each lowered gate until its entry is removed; it then writes
the new baseline back. With no stored audit, regressions read
"no baseline".
