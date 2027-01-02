# T-3235 work in progress (delete tests/preme/wip/ before the pull request)

state.tar.gz: helper scripts (preme-tools/), partial results and refusal logs (preme-run/),
the earlier cause texts (rec/02341.Write). Paths assume /workspace and /tmp/rec.

Left:
1. Full run: stopped at 6114 of 16,733 (tests.preme.full run, 2 shards, from scratch or only the missing ids with again.py).
2. Rerun with the final adapter the refusals "needs N card(s) chosen, 0 given" and the scry.each scenarios.
3. Classify (unclassified.tsv), then make.py for full-run.md and full-run-failures.tsv (both now PARTIAL).
4. First 100: run, update passes.json (still the old 37), README counts next to old 37/4/59.
5. pytest tests/test_preme.py (not rerun since the last adapter changes), ruff, gitleaks.
6. Report the wrong scenarios upstream.
