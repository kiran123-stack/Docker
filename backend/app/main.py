import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.extract import router as extract_router
from app.api.health import router as health_router
from app.core.config import get_settings
from app.core.errors import AppError

logging.basicConfig(level=logging.INFO, format="%(message)s")

settings = get_settings()

app = FastAPI(
    title=settings.service_name,
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # Log only the exception class name (never str(exc), which may contain user data)
    # so you can identify unexpected bugs in logs while keeping the response safe.
    logging.getLogger("doc_extractor.error").error(
        "Unhandled exception on %s: %s", request.url.path, type(exc).__name__
    )
    err = AppError(
        500,
        "EXTRACTION_FAILED",
        "An unexpected error occurred while processing the request.",
    )
    return JSONResponse(status_code=err.http_status, content=err.to_payload())


app.include_router(health_router, prefix=settings.api_prefix)
app.include_router(extract_router, prefix=settings.api_prefix)
