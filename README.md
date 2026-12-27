# DocExtract v2 — Zero-Storage Document-to-Structured-Data App

Lightweight, RAM-only web app and hybrid Python + AI extraction API built strictly to match [PRD.md](PRD.md).

- **Zero Storage:** No database, no login, no disk temp files. Everything runs in RAM and is discarded immediately.
- **Zero Cost ($0):** Free-tier ready (Vercel frontend + Render/Railway backend + optional Gemini Flash / Groq free tier).
- **Safe Client-Side Exports:** Generates `.xlsx` (SheetJS), `.csv`, and `.json` in the browser with formula-injection protection (`=`, `+`, `-`, `@` prefixed with `'`).

## Local Setup

**Backend (`http://127.0.0.1:8000/v1`):**
```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --reload
```

**Frontend (`http://localhost:3000`):**
```powershell
cd frontend
npm run dev
```

## API Endpoints
- `GET /v1/health` — status & active limits (`10 MB`, `15 pages`)
- `POST /v1/extract` — `multipart/form-data` (`file`, `schema`, optional `password`, `page_range`, `date_format`)

## Tests & Docs
- Run backend PRD v2 test suite: `cd backend; .\.venv\Scripts\python.exe -m tests.test_prd_v2`
- Architecture Decision Records: [docs/adr/](docs/adr/)
- Backend container: [backend/Dockerfile](backend/Dockerfile)
