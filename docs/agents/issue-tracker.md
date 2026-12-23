# Issue tracker: Forgejo

Issues and PRs for this repo live in the private Forgejo project `jprevc/debate-skill`. Use the
`fj` CLI, run from the checkout; it infers the repo from `origin`. On the desktop use
`fj -H bosgame.tail5f8724.ts.net:9443` in place of `fj`, and pass `-r jprevc/debate-skill` to the
subcommand.

- Find work with `fj issue search --state open`.
- Read both `fj issue view N` and `fj issue view N comments`. Follow linked decisions.
- Create an issue with `fj issue create "Title" --body "Details"`.
- Comment with `fj issue comment N "Message"`.
- Read a PR with `fj pr view N`, `fj pr view N comments` and `fj pr view N diff`.

Report access failures explicitly. An unreadable discussion is different from an empty one.

## Labels

`fj` cannot edit labels. From the software-factory checkout, use
`uv run --locked python -m factory.forgejo_label add N LABEL --repo jprevc/debate-skill` and
`... remove N LABEL --repo jprevc/debate-skill`, as its `docs/agents/issue-tracker.md` says.

`ready-for-agent` is the owner's start signal. Never add or remove it, or any other triage label,
unless the issue says so in as many words. See [triage-labels.md](triage-labels.md).

## Pull requests as a triage surface

**PRs as a request surface: no.** _(`/triage` reads this flag.)_

## When a skill says "publish to the issue tracker"

Create a Forgejo issue with `fj issue create`.

## When a skill says "fetch the relevant ticket"

Read it with `fj issue view N` and `fj issue view N comments`.
