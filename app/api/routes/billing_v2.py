from fastapi import APIRouter

from app.api.dependencies import DbSession, V2User
from app.core.errors import error_responses
from app.schemas.billing import Entitlements
from app.services.attempts import get_entitlements

router = APIRouter(prefix="/api/v2/billing", tags=["billing"])


@router.get("/entitlements", operation_id="getEntitlements", responses=error_responses(401))
def entitlements(db: DbSession, user: V2User) -> Entitlements:
    return get_entitlements(db, user.id)
