# AegisGate — Agent rules
Read this file, docs/STATUS.md and the assigned tasks/TASK-NNN.md. Read only relevant headings in docs/CONTRACTS.md, ARCHITECTURE.md, DATABASE.md and TEST_STRATEGY.md. Do not scan the whole repository by default.
- Implement only the assigned task; verify dependencies are merged and the worktree is clean. Never edit another agent's worktree or reset existing changes.
- Respect task file ownership. If a shared file or contract must change, report the proposed change and stop for owner approval. No new dependencies without justification and approval.
- Use targeted search, concise output and relevant tests first. Do not repeat setup or successful work. After two materially different failed attempts on the same blocker, record evidence and stop. Never pretend a test passed.
- No secrets in Git, logs or fixtures. No real external API calls during automated tests/load tests. Never weaken tests to pass.
- Preserve tenant isolation, deadlines, contracts and V1 scope. No autonomous deployment, push, merge, destructive Git commands or unrelated refactor.
- Update only your task card and its short handoff (status, changed files, commands/results, remaining work). Commit scoped changes on your assigned branch; do not commit secrets. Owner merges and updates ROADMAP/STATUS. A partial checkpoint commit is allowed, explicitly labeled WIP.
- On takeover inspect git status, git diff, recent commits and task handoff; do not redo completed work. If test evidence is missing, rerun targeted tests.
- Final report <= 12 lines: summary, files, test command and actual outcome, risks/blockers, commit hash, next action. Stop at acceptance criteria.
