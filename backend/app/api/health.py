from fastapi import APIRouter

from app.core.config import get_settings

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check() -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "service": settings.service_name,
        "max_file_size_mb": settings.max_file_size_mb,
        "max_pages": settings.max_pages,
    }
