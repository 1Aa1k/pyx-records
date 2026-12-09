# Contributing

## Submitting a record
Follow [README.md](README.md#how-to-submit). One PR can hold up to 10 submissions (a `.solution` and a `.json` each).
Only new files under `submissions/` are accepted; a PR that touches anything else is not merged automatically.

Before you open the PR you can check a solution yourself:

    git clone https://github.com/ianh/omsim && make -C omsim omsim
    ./omsim/omsim -p <puzzle file> -m cost -m cycles -m area -m instructions <your.solution>

## Rules
- Submit your own solutions, or ones whose author gave permission. Solutions copied from other leaderboards without
  the author's permission are removed.
- Be honest in `ai_assisted`.

## Changing the tooling
`tools/` and `.github/` are MIT licensed. Fixes are welcome as a normal PR from a fork; these are reviewed and merged
by a maintainer, not by the intake automation. Run `python3 -m pytest tools/tests` (needs pytest) before sending one.
Do not weaken the split between the `verify` job (hostile data, read-only token, no network) and the `merge` job (write token,
never runs omsim or anything from the PR), and never check out PR code in a `pull_request_target` workflow.

## Licenses
Tooling is MIT. A submitted solution stays under its author's terms; by submitting you allow this repo and Pyx to
redistribute the file and display its metrics.
