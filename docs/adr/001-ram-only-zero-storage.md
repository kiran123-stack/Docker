# ADR 001: RAM-Only, Zero-Storage Processing

## Status
Accepted

## Context
Users upload sensitive invoices, resumes, and bank statements. Storing files on disk or in a database creates breach liability, retention overhead, GDPR/privacy friction, and hosting costs.

## Decision
Process every uploaded file strictly in RAM (`io.BytesIO` / in-memory byte buffers), return extracted JSON directly to the browser, and discard references immediately. Keep active review edits in browser `sessionStorage` only and wipe them on download or tab close.

## Consequences
- **$0 storage cost** and zero database breach surface.
- No login, history, or multi-session recovery by design.
- Files larger than 10 MB or 15 pages are bounded via gatekeeper checks and the Page Range Picker.
