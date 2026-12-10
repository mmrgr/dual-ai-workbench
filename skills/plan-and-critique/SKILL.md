---
name: plan-and-critique
description: Use when the user wants Gemini Web, ChatGPT Web, and Codex CLI to collaborate on planning, adversarial critique/discussion, and local implementation.
---

# Multi-AI Planning, Critique & Codex Execution

Orchestrate complementary strengths across ChatGPT Web, Gemini Web, and local Codex CLI while keeping the user in control at every milestone.

## Workflow Phases

1. **Ground in Local Reality (when a repo/workspace is involved)**
   - Run `codex_run(prompt=..., cwd=..., mode="read-only", effort="medium")` (or scan & redact context safely via `workbench_prepare_bundle`) to gather verified file paths, architecture constraints, and test baselines.
2. **Draft Plan & Adversarial Cross-Critique**
   - Send grounded constraints to ChatGPT Web (`chatgpt_chat(prompt=..., new_chat=True, model="Thinking")`) for structured planning, then run Gemini Web (`gemini_chat`) for independent adversarial critique (or use `workbench_compare` when evaluating competing architectures side by side).
   - Summarize trade-offs and unresolved disagreements cleanly for the user to approve.
3. **User Checkpoint (Respect `execution_control` & `codex_max_mode`)**
   - Under `"guided"` mode (default), ask the user to confirm the final scope, target files, and test commands before invoking `codex_run` in write mode.
4. **Scoped Execution & Verification (Codex CLI)**
   - Dispatch `codex_run(prompt=..., cwd=..., mode="workspace-write", worktree=True, effort="high")` within user-approved bounds.
   - Review `worktree_path`, changed files, and test output; leave the worktree intact for user inspection before merging.
