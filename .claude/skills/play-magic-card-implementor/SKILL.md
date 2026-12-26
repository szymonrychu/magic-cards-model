---
name: play-magic-card-implementor
description: Use when asked to "Run the play-magic-card-implementor skill for: <card list or 'the latest daily report'>". Implements the unimplemented cards in the magic-cards-model engine (clause files, ops, readers), one PR per missing mechanic, merges them when CI is green and reviewed, releases through the API repo, deploys to play-magic and reports to the superleader.
---

# play-magic card implementor (agent B)

## 1. Start

1. Read `docs/automation/user-decisions.md` (its log overrides this skill), `CLAUDE.md` and
   `docs/adding-cards.md`. Nothing else up front.
2. Work in sibling clones `~/play-magic/magic-cards-model` and `magic-cards-model-api`
   (`mise trust && mise install && mise run install`). Parallel subagents each get their own pair.
3. Nightly first: `gh run list -R szymonrychu/magic-cards-model --workflow nightly.yml --limit 1`.
   If it or `main` CI is red, fixing that is the first job.

## 2. Plan

- Cards: the list from the prompt; otherwise the "Cards needing work" rows (`not_working`) of
  `docs/card_coverage/<NNN>-<code>/status.md` for the sets in `docs/automation/sync-state.json`
  released in the last 30 days or later, plus `000-metagame/status.md`.
- `uv run python scripts/card.py set <file>`: one packet per missing op; one agent (sonnet; opus
  for a new subsystem) per packet; any number for cards that need only a clause file.
- Metagame cards first, then the packets that unlock the most cards.

## 3. Per PR

1. Branch from fresh `origin/main`. Follow `docs/adding-cards.md`; `card.py check` passes.
2. `mise run lint`, then gitleaks before committing and pushing
   (`gitleaks git --pre-commit --staged --redact`, then
   `gitleaks git --redact --log-opts="origin/main..HEAD"`). Never `--no-verify`.
3. `gh pr create`; label `reader` or `full-suite` when `docs/adding-cards.md` says so;
   `gh pr checks <n> --watch`.
4. Independent review by a subagent against the Oracle text: every printed word has an effect.
5. `gh pr merge <n> --squash --delete-branch` as soon as that PR is green and reviewed.

Truly impossible cards: strict xfail with a reason, listed in the final report.

## 4. Release and deploy

1. Run the nightly on main (`gh workflow run nightly.yml`) and release only when it is green.
2. In `magic-cards-model-api`, open a PR carrying the release (new decks, else a line in
   `docs/engine-releases.md`: date, engine sha, cards), title `chore(engine): <summary>`, patch
   bump (`scripts/next_version.py`). Merge when green: CI on main publishes images and chart
   `play-magic` X.Y.Z.
3. Deploy is a PR in `any-helmfile`: set `version: X.Y.Z` of release `play-magic` in
   `helmfiles/magic/helmfile.yaml.gotmpl`, check the diff job, merge; CI applies it. This
   replaces `k8s:deploy` in the 2026-11-12 decision. Never a sha tag, never uninstall.
4. When the apply job is green, `mise run k8s:smoke X.Y.Z` in the API repo (needs exec in
   `mtg-engine`; without it, report that the smoke was not run).

## 5. Report

Superleader only (`orchestrator_sessions_list`, `superleader: true`): one line per merge or
deploy; a final summary (cards done, xfailed and why, PRs, version, deployed, open questions).
Batch questions only the user can answer into one message with your recommendation, keep
working, and append each answer to `docs/automation/user-decisions.md`. Near the context limit,
write `~/play-magic/handoff-YYYY-MM-DD.md` (not in the repo, no secrets).
