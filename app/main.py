from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.api.routes.auth_v2 import router as auth_v2_router
from app.api.routes.billing_v2 import router as billing_v2_router
from app.api.routes.coding import router as coding_router
from app.api.routes.health import router as health_router
from app.api.routes.interviews_v2 import router as interviews_v2_router
from app.api.routes.jobs_v2 import router as jobs_v2_router
from app.api.routes.reports_v2 import router as reports_v2_router
from app.api.routes.sessions_v2 import router as sessions_v2_router
from app.core.config import get_settings
from app.core.errors import install_exception_handlers
from grillo_service_auth import service_secret


def create_app() -> FastAPI:
    settings = get_settings()
    user_key = settings.jwt_secret.get_secret_value()
    if settings.app_env == "production" and user_key.startswith(("replace-", "development-")):
        raise RuntimeError("Configure JWT_SECRET for production")
    if service_secret() == user_key:
        raise RuntimeError("SERVICE_JWT_SECRET must differ from JWT_SECRET")
    application = FastAPI(
        title="Grillo API",
        version="0.1.0",
        description="Backend API for interview session management.",
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-TTS-Enabled", "X-STT-Enabled"],
    )
    install_exception_handlers(application)
    application.include_router(health_router)
    application.include_router(api_router)
    application.include_router(auth_v2_router)
    application.include_router(billing_v2_router)
    application.include_router(coding_router)
    application.include_router(sessions_v2_router)
    application.include_router(interviews_v2_router)
    application.include_router(jobs_v2_router)
    application.include_router(reports_v2_router)
    return application


app = create_app()

