---
name: plan-and-critique
description: Use when the user wants Gemini Web, ChatGPT Web, and Codex CLI to collaborate on planning, adversarial critique/discussion, and local implementation.
---

# Multi-AI Planning, Critique & Codex Execution

Orchestrate complementary strengths across ChatGPT Web, Gemini Web, and local Codex CLI while keeping the user in control at every milestone.

## Plan, challenge, decide

1. Use `workbench_collaborate(mode="plan_critique")`. ChatGPT drafts a structured plan (Thinking by default), Gemini critiques its failure modes and validation gaps, and ChatGPT revises the plan. For a two-round argument with cross-rebuttals, use `mode="debate"`.
2. For a local project, set `ground_cwd` only when the user wants to share a read-only Codex repository summary with Gemini and ChatGPT. Otherwise keep local context out of the web workflow.
3. In Guided mode, show the approval summary and ask for a decision in the side pane, or use `workbench_approve` after the user explicitly says approve or reject. Retry exactly the same request with the approved `approval_id`.
4. Present the synthesis and open disagreements. If the user chooses to implement, call `codex_run(mode="workspace-write", worktree=True)` subject to `codex_max_mode` and a separate approval. Review changed files and test outputs; leave the worktree intact for inspection.
