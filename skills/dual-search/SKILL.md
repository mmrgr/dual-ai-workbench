---
name: dual-search
description: Use when the user wants to search, fact-check, or run Deep Research across both Gemini Web and ChatGPT Web subscriptions and synthesize verified results.
---

# Dual-Subscription Search & Deep Research

Leverage both Gemini Web and ChatGPT Web together for higher recall, fresher sources, and cross-checked facts.

## Mode 1: Fast Parallel Dual Search (`workbench_compare`)

1. Formulate a crisp, unambiguous search prompt (timeframe, domain scope, request primary source URLs).
2. Call `workbench_compare(topic=..., use_gemini=True, use_chatgpt=True, new_chat=True, web_search=True)` (respecting the user's `enabled_providers` setting).
3. Synthesize the returned comparison:
   - **Consensus**: Claims corroborated by shared sources (`shared_sources`) or both providers.
   - **Unique Findings**: Valuable signals from `unique_gemini_sources` or `unique_chatgpt_sources`.
   - **Conflicts / Gaps**: Discrepancies in dates, numbers, or claims (flag for verification rather than smoothing over).
   - **Mode Check**: Verify `gemini.model_applied` and `chatgpt.web_search_applied` before claiming web grounding succeeded.

## Evidence audit (research_verify)

Use `workbench_collaborate(mode="research_verify")` when the user wants Gemini to gather dated, cited findings and ChatGPT to check what the sources actually support. In Guided mode, obtain approval before retrying with `approval_id`. Report which claims the audit could not independently verify.

## Mode 2: Dual Deep Research (Async)

1. Under `execution_control: "guided"`, confirm topic scope and timeframe with the user before starting multi-minute Deep Research on both ends.
2. Request both research jobs. In Guided mode, approve each pending request via the side pane or relay the explicit user decision with `workbench_approve`; retry the same call with its approved `approval_id`.
3. Poll non-intrusively via `gemini_research_status` / `chatgpt_research_status` (or let the user respond directly inside the Dual AI Workbench side pane):
   - On `awaiting_confirmation` (Gemini): user can confirm via the side pane or `gemini_confirm_research(job_id=...)`.
   - On `awaiting_clarification` (ChatGPT): present `clarification_questions` or relay the user's `clarification_reply` via side pane or `chatgpt_research_status`.
4. Once both complete, synthesize corroborated facts, unresolved discrepancies, and a deduplicated bibliography.
