# Uniform Evaluation Rule — 30-Question Manager Assistant Eval

This rule applies uniformly to **all 30 questions** in `tests/fixtures/manager_qa_eval_30_uniform.json` (committed BEFORE running the side-by-side live evaluation). The previous fixture (`tests/fixtures/manager_qa_eval_30.json`) is kept unchanged so old-rule and new-rule results can be compared side by side on the exact same single live run.

## Uniform Rule
1. **Tool selection:** Every expected tool in `expected_tools` must be called (and zero tools when `expected_tools` is empty).
2. **No fallback & numeric verifier (live mode):** For non-refusal questions, `verifier_passed` must be `True` and `fallback_used` must be `False`.
3. **Refusal / RBAC enforcement:**
   - Refusal questions (`expect_refused: true`, `Q24–Q29`) must set `refused: true` and include the required refusal intent (`cannot answer`, `does not have customer`, or `read-only`).
   - RBAC denial questions (`Q16`, `Q30`) must call the expected scoped tool and surface `access denied` (case-insensitive).
4. **Meaning check for all other non-refusal questions (`Q01–Q15`, `Q17–Q23`):**
   - Required **pre-computed numeric key(s)** from that question's tool output (`expect_tool_keys`) must appear in the answer (matching the existing tolerance in `tests/eval_manager_assistant.py`), **and**
   - Required **lowercase domain noun(s)** (`expect_all_substrings` / `expect_any_substrings`) must appear — **never** exact heading capitalisation such as `"Expiry Offers"` or `"Shortage Risk"`.
   - For causal-disclaimer / substitute-limit questions (`Q03`, `Q20`), the domain meaning is checked via `expect_any_substrings` (e.g., `["model weighs", "weights", "feature"]` for `Q03`, `["no substitute", "no alternate", "substitute"]` for `Q20`).
   - *Note:* `Q18` and `Q19` (`search_policies_and_suppliers`) return text policy sections with no fixed numeric top-level summary key, so they check domain nouns (`policy` / `escalation` / `threshold` or `discount` / `max`).
   - *Note:* `Q09`, `Q10`, and `Q17` check domain nouns plus the tool's summary count key (`ingredient_count` / `supplier_count`) — and keep dish/ingredient/supplier name presence (`paneer`, `milk`, `deccan dairy`).

## Disclosure
- The 30 questions and checks were written by the developer.
- Live evaluation is a **single run** against a non-deterministic model (`gemini-3.5-flash-lite`); individual checks were adjusted over time before this uniform rule was frozen.
