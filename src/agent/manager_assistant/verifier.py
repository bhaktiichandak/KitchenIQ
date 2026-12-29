"""Strict numeric grounding verifier, secret redaction & answer-length guard.

INVARIANTS:
- Every number in an LLM reply MUST match a number returned by **current-turn tool outputs**
  (never numbers from chat history, never invented or recalculated figures).
- Dates and times appearing in tool outputs (e.g. ``2026-12-23``, ``23 Dec``, ``11:32``)
  are explicitly allowed.
- Benign markdown list ordinals (``1.``, ``2.``) are ignored.
- On ANY mismatch, callers discard the LLM text and fall back to a deterministic plain template.
"""

from __future__ import annotations

import re
from typing import Any

MAX_ANSWER_CHARS: int = 2400

_SECRET_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z_\-]{25,}"),
    re.compile(r"\bsk-[0-9A-Za-z_\-]{18,}"),
    re.compile(r"\b(ghp|gho|ghs|github_pat)_[0-9A-Za-z_]{18,}"),
    re.compile(r"\$argon2id\$[^\s'\"]+"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
)

_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b")
_LIST_ORDINAL_RE = re.compile(r"(?m)^\s*\d{1,2}\.\s+")
_CODE_ID_RE = re.compile(r"\b(?:OUT|ING|SUP|ORD|INV|PO8?|EML|BASEV3|M)\d[A-Za-z0-9_\-]*\b", re.I)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])([0-9][0-9,]*(?:\.[0-9]+)?)(?![A-Za-z0-9_])")
_SIGNED_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:(?P<pre_sign>[+\-\u2212])(?:₹|\$|INR\s?)?|(?:₹|\$|INR\s?)(?P<post_sign>[+\-\u2212])?)?"
    r"(?P<num>[0-9][0-9,]*(?:\.[0-9]+)?)"
    r"(?![A-Za-z0-9_])"
)
_CLAUSE_SPLIT_RE = re.compile(r"[.;!?\n|—–]")
_SUP_SEC_RE = re.compile(r"SUP\d{2}\.md", re.I)


def redact_secrets(text: str) -> str:
    """Redact any accidental API key, token, or password hash pattern."""
    out = text or ""
    for pat in _SECRET_REDACT_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def enforce_max_length(text: str, max_chars: int = MAX_ANSWER_CHARS) -> tuple[str, bool]:
    """Clamp assistant answer length cleanly at a line/word boundary."""
    cleaned = redact_secrets((text or "").strip())
    if len(cleaned) <= max_chars:
        return cleaned, False
    cut = cleaned[: max_chars - 24]
    # Prefer cutting at last newline or space so words/numbers don't break mid-token
    last_nl = cut.rfind("\n")
    last_sp = cut.rfind(" ")
    idx = max(last_nl, last_sp)
    if idx > max_chars // 2:
        cut = cut[:idx]
    return cut.rstrip() + "\n… (answer truncated)", True


def _collect_allowed_numbers_and_tokens(obj: Any, nums: set[float], date_time_strs: set[str]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        val = float(obj)
        nums.add(val)
        for dp in (0, 1, 2, 3):
            nums.add(round(val, dp))
        return
    if isinstance(obj, str):
        for m in _ISO_DATE_RE.finditer(obj):
            date_time_strs.add(m.group(0))
            for g in m.groups():
                nums.add(float(int(g)))
        for m in _TIME_RE.finditer(obj):
            date_time_strs.add(m.group(0))
            nums.add(float(int(m.group(1))))
            nums.add(float(int(m.group(2))))
        # Allow numbers appearing verbatim inside tool string excerpts, preserving sign
        cleaned_str = _CODE_ID_RE.sub(" ", obj)
        for m in _SIGNED_NUMBER_RE.finditer(cleaned_str):
            raw = m.group("num")
            sign = m.group("pre_sign") or m.group("post_sign")
            try:
                v = float(raw.replace(",", ""))
                if sign in ("-", "\u2212"):
                    v = -v
                nums.add(v)
                nums.add(round(v, 2))
            except ValueError:
                pass
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            # Include string keys only if they aren't arbitrary noise; recurse on values
            if isinstance(k, str) and _ISO_DATE_RE.search(k):
                _collect_allowed_numbers_and_tokens(k, nums, date_time_strs)
            _collect_allowed_numbers_and_tokens(v, nums, date_time_strs)
        return
    if isinstance(obj, (list, tuple, set)):
        for item in obj:
            _collect_allowed_numbers_and_tokens(item, nums, date_time_strs)


def _is_number_allowed(val: float, allowed: set[float]) -> bool:
    tol = 0.05 if abs(val) < 10.0 else max(0.05, 0.005 * abs(val))
    for a in allowed:
        if abs(val - a) <= tol:
            return True
    return False


_IMMEDIATE_LOSS_PREFIX_RE = re.compile(
    r"(?:^|[\s(,;:])(?:loss|losses|deficit|shortfall|decline|drop|dropped|decrease|decreased|down|lower|negative|minus|losing)"
    r"(?:\s+(?:of|by|is|was|around|about|approx\.?|approximately|roughly|:|-|–))?\s*"
    r"(?:₹|\$|INR\s?)?$",
    re.I,
)


def _clause_prefers_negative(prefix: str) -> bool:
    """True only when a loss/negative phrase immediately governs the unsigned number."""
    window = prefix[-48:]
    parts = _CLAUSE_SPLIT_RE.split(window)
    clause = parts[-1] if parts else window
    return bool(_IMMEDIATE_LOSS_PREFIX_RE.search(clause))


def verify_answer_numbers(
    answer: str,
    tool_results: list[dict[str, Any]],
) -> tuple[bool, list[str]]:
    """Verify every number in ``answer`` matches current-turn ``tool_results`` (never chat history)."""
    allowed_nums: set[float] = {0.0}
    allowed_dt: set[str] = set()
    _collect_allowed_numbers_and_tokens(tool_results, allowed_nums, allowed_dt)

    # Strip harmless structural tokens BEFORE scanning for numeric claims:
    scrubbed = _LIST_ORDINAL_RE.sub("", answer or "")
    scrubbed = _SUP_SEC_RE.sub("SUP_DOC", scrubbed)
    scrubbed = _CODE_ID_RE.sub("ENTITY_ID", scrubbed)

    # Strip exact dates & times that appeared in tool outputs
    for dt_s in sorted(allowed_dt, key=len, reverse=True):
        scrubbed = scrubbed.replace(dt_s, "DATE_TIME")

    # Strip unverified ISO dates/times explicitly so they trigger issues instead of splitting into tiny ints
    unverified_issues: list[str] = []
    for m in _ISO_DATE_RE.finditer(scrubbed):
        unverified_issues.append(f"Unverified date: {m.group(0)}")
    scrubbed = _ISO_DATE_RE.sub(" ", scrubbed)

    for m in _TIME_RE.finditer(scrubbed):
        unverified_issues.append(f"Unverified time: {m.group(0)}")
    scrubbed = _TIME_RE.sub(" ", scrubbed)

    # Allow 1-to-12-month day references only if the day integer is in allowed_nums
    # (already covered if the date appeared in tool output).
    seen_bad: set[str] = set()
    for m in _SIGNED_NUMBER_RE.finditer(scrubbed):
        raw_num = m.group("num")
        raw_token = m.group(0).strip()
        sign = m.group("pre_sign") or m.group("post_sign")
        clean = raw_num.replace(",", "")
        try:
            mag = float(clean)
        except ValueError:
            continue

        if sign in ("-", "\u2212"):
            candidate_vals = [-mag]
        elif sign == "+":
            candidate_vals = [mag]
        else:
            prefix = scrubbed[: m.start()]
            if _clause_prefers_negative(prefix):
                candidate_vals = [-mag]
            else:
                candidate_vals = [mag]

        if any(_is_number_allowed(cv, allowed_nums) for cv in candidate_vals):
            continue
        if raw_token in seen_bad:
            continue
        seen_bad.add(raw_token)
        if any(_is_number_allowed(-cv, allowed_nums) for cv in candidate_vals):
            unverified_issues.append(f"Sign mismatch for number: {raw_token}")
        else:
            unverified_issues.append(f"Unverified number: {raw_token}")

    return len(unverified_issues) == 0, unverified_issues
