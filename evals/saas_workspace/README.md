# SaaS / Workspace / MiuLife

Two separate modes, never mixed in one score:

- **Offline verifier-outcome fixture** (`fixtures.py`, default): deterministic
  scoring-logic regression over `saas_bench` / `workspace_bench` /
  `miulife_bench`. No real agent, container, or simulator runs; the report marks
  `kind="offline verifier-outcome fixture"` and `metrics_applicable`.
- **Real-agent office mode** (`real_tasks.py`, `--real`): drives the real main
  agent in a throwaway workspace with `EvalSandbox`, verifies saved artifacts
  (exists, format header, required text) without trusting the agent's report,
  and writes a separate report under `evals/results/saas_workspace_real/` with
  `kind="real agent execution"`.

```bash
# Offline scoring logic
uv run --no-sync python evals/evals.py saas_bench
uv run --no-sync python evals/evals.py workspace_bench --dataset tasks.jsonl

# Real agent office task (built-in or --dataset JSON/JSONL)
SHERRY_EVAL_ISOLATED=1 uv run --no-sync python evals/saas_workspace/suite.py \
  --real --real-task office-quarterly-pdf
```

`--dataset` for `--real` uses records with `task_id`, `bench`, `instruction`,
`artifacts` (`[{"path", "format": "pdf|docx|xlsx|pptx|text", "contains": [...]}]`),
and optional `timeout_s`. Real runs skip loudly (exit 3) without
`MAIN_LLM_API_KEY`. The built-in `office-quarterly-pdf` task verifies a saved
PDF with `%PDF` header and exact report text; office document skills live under
`skills/builtin/office/{docx,xlsx,pptx,pdf}` and the `email` tool supports
IMAP/SMTP or a local mock mailbox (`SHERRY_EMAIL_BACKEND=mock`).
