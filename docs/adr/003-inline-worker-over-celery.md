# ADR 003: Inline Async Worker Over Celery / Redis

## Status
Accepted

## Context
Our MVP targets $0 hosting tiers (Render/Railway + Vercel) with single-document, text-based extractions under 15 pages and a 25-second timeout. Running Redis + separate Celery workers adds deployment cost and operational complexity without helping this workload.

## Decision
Execute the 4-tool extraction pipeline inline inside FastAPI `async` endpoints wrapped in `asyncio.wait_for(..., timeout=25)`.

## Consequences
- One lightweight container (`backend/Dockerfile`) deploys cleanly on free tiers.
- If volume later grows to large multi-document OCR batches, a queue worker can be introduced behind the same `POST /v1/extract` contract.
