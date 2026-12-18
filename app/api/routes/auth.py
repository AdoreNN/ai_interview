from fastapi import APIRouter, status

from app.api.dependencies import DbSession
from app.schemas.auth import AuthResponse, SignInRequest, SignUpRequest
from app.services.auth import authenticate_user, build_auth_response, register_user


router = APIRouter(prefix="/auth", tags=["authentication"])


@router.post("/sign-up", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(payload: SignUpRequest, db: DbSession) -> AuthResponse:
    result = build_auth_response(register_user(db, payload))
    db.commit()
    return result


@router.post("/sign-in", response_model=AuthResponse)
def login(payload: SignInRequest, db: DbSession) -> AuthResponse:
    return build_auth_response(authenticate_user(db, payload))

