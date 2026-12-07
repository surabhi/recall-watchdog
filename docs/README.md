# Docs

| Doc | What it's for |
|---|---|
| [ONBOARDING.md](ONBOARDING.md) | **Start here if you're new:** the domain, the tech, a file-by-file walkthrough of one run, rules of the road and a first-week plan |
| [USAGE.md](USAGE.md) | Quickstart, the watchlist, receipts and settings |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Agents and tools, privacy, design decisions and trade-offs, project layout |
| [PLAN.md](PLAN.md) | The design: goals, decisions log, architecture, agents, tools, data, safety gates, risks |
| [USE_CASES.md](USE_CASES.md) | The five most common flows as short sequence diagrams (sources in [`diagrams/`](diagrams/)) |
| [SEQUENCE_DIAGRAMS.md](SEQUENCE_DIAGRAMS.md) | Every step of a run, with the real function names, failure paths and the files each step reads and writes |
| [sample-report.md](sample-report.md) | The unedited report from a real run |
| [../evals/RESULTS.md](../evals/RESULTS.md) | Matching eval results (recall, precision, cost) by model |

## Design reviews

The project was reviewed three times on the day it was built. Each review is kept as written, with a status note at the top, so you can see how the design changed and why.

| Review | Led to |
|---|---|
| [1. First code review](reviews/1-first-code-review.md) | Matches stay visible until dismissed; failures always produce a report; whole-value fact checks; then the **matching redesign** (a code prefilter + 4 parallel judges replaced by one recall-matcher call) |
| [2. Second code review](reviews/2-second-code-review.md) | Booster-seat coverage fix; the medicine rule tightened; free-text watched categories; the open findings still marked `REVIEW(<id>)` in the code |
| [3. Adversarial review](reviews/3-adversarial-review.md) | Bugs, inefficiencies and overkill: one state file, one match list, vehicles from the recall pages instead of a 200 MB CSV, a 30-day receipt lookback, pending write-ups, narrower severity floors |
