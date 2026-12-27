# ADR 002: Hybrid Regex + Lightweight AI Routing

## Status
Accepted

## Context
Sending every document straight to an LLM wastes free-tier API quotas, increases latency, and risks hallucinating predictable fields like emails, phone numbers, URLs, and GST/PAN identifiers.

## Decision
Run a deterministic 4-tool pipeline:
1. `inspect_document_structure()` (pure Python, RAM-only)
2. `extract_with_regex()` (pure Python, $0 — skips AI for any matched field)
3. `extract_semantic_fields()` (Gemini Flash / Groq JSON mode, called only for remaining missing columns and capped daily)
4. `validate_and_reconcile()` (strict typing, currency strip, date formatting, max 1 bounded retry)

## Consequences
- Significantly lower token usage and faster response times.
- Predictable fields never hallucinate; missing fields stay `null` instead of shifting Excel columns.
