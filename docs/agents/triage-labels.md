# Triage labels

The skills speak in terms of five canonical triage labels. This repo's Forgejo tracker uses the
same strings.

| Label             | Meaning                                              |
| ----------------- | ---------------------------------------------------- |
| `needs-triage`    | Waiting for the triage job to evaluate this issue    |
| `needs-info`      | Waiting on the owner for more information            |
| `ready-for-agent` | Fully specified, ready for an agent                  |
| `ready-for-human` | Needs the owner: to implement it or to close it      |
| `wontfix`         | Will not be actioned                                 |

Only `ready-for-agent` starts a run. The software-factory repo's `docs/agents/triage-labels.md`
says what the factory does with the others.
