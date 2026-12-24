# Feature map

Each user-visible feature of projects-orchestrator and the one step that proves it works; the `verify-feature` skill runs these. Add a row before the feature's code.

| feature | proof | expect | reset |
|---|---|---|---|
| _example: login_ | `curl -fsS -o /dev/null -w '%{http_code}' localhost:8000/login` | `200` | `just db-reset` |
