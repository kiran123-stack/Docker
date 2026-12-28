from fastapi import APIRouter

from app.core.config import get_settings

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check() -> dict:
    settings = get_settings()
    ai_enabled = (
        (settings.ai_provider == "gemini" and bool(settings.gemini_api_key))
        or (settings.ai_provider == "groq" and bool(settings.groq_api_key))
    )
    return {
        "status": "ok",
        "service": settings.service_name,
        "max_file_size_mb": settings.max_file_size_mb,
        "max_pages": settings.max_pages,
        "max_table_rows": settings.max_table_rows,
        "modes": ["auto", "summary", "table"],
        "ai_enabled": ai_enabled,
        "ai_provider": settings.ai_provider if ai_enabled else "none",
    }
