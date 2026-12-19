import uuid
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.attempt import AttemptBalance, AttemptReservation
from app.models.interview_session import InterviewSession
from app.models.user import User
from app.schemas.billing import Entitlements


def get_entitlements(db: Session, user_id: uuid.UUID) -> Entitlements:
    state = AttemptReservation.status
    usage = (
        select(
            func.count().filter(state == "reserved").label("pending"),
            func.count()
            .filter(
                AttemptReservation.source == "free",
                state.in_(("reserved", "spent")),
            )
            .label("free_allocated"),
        )
        .select_from(AttemptReservation)
        .join(InterviewSession)
        .where(InterviewSession.user_id == user_id)
        .subquery()
    )
    row = db.execute(
        select(
            usage.c.pending,
            usage.c.free_allocated,
            AttemptBalance.available_pack_credits,
            AttemptBalance.subscription_id,
            AttemptBalance.unlimited_until,
            (AttemptBalance.unlimited_until > func.statement_timestamp()).label("unlimited_active"),
        )
        .select_from(usage)
        .outerjoin(AttemptBalance, AttemptBalance.user_id == user_id)
    ).one()
    return Entitlements(
        free_available=row.free_allocated == 0,
        available_pack_credits=row.available_pack_credits or 0,
        pending_reservations=row.pending,
        unlimited_until=row.unlimited_until if row.unlimited_active else None,
        subscription_id=row.subscription_id if row.unlimited_active else None,
    )


def _lock_owner(db: Session, session_id: uuid.UUID) -> uuid.UUID:
    db.flush()
    user_id = db.scalar(
        select(InterviewSession.user_id)
        .where(InterviewSession.id == session_id, InterviewSession.api_version == 2)
        .with_for_update()
    )
    if user_id is None:
        raise HTTPException(404, "Session not found")
    # Serialize account changes while allowing foreign keys to reference the user.
    db.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))
    return user_id


def reserve_attempt(db: Session, session_id: uuid.UUID) -> AttemptReservation:
    user_id = _lock_owner(db, session_id)
    reservation = db.get(AttemptReservation, session_id, populate_existing=True)
    if reservation is not None:
        if reservation.status in ("reserved", "spent"):
            return reservation
        raise HTTPException(409, "The attempt for this session is closed")

    entitlements = get_entitlements(db, user_id)
    if entitlements.unlimited_until is not None:
        source = "unlimited"
    elif entitlements.free_available:
        source = "free"
    elif entitlements.available_pack_credits:
        source = "pack"
        db.get_one(AttemptBalance, user_id, populate_existing=True).available_pack_credits -= 1
    else:
        raise HTTPException(402, "An interview attempt is required")

    reservation = AttemptReservation(session_id=session_id, source=source)
    db.add(reservation)
    db.flush()
    return reservation


def spend_attempt(
    db: Session,
    session_id: uuid.UUID,
    *,
    kind: Literal["answer", "final_code"],
    event_id: uuid.UUID,
) -> AttemptReservation:
    _lock_owner(db, session_id)
    reservation = db.get(AttemptReservation, session_id, populate_existing=True)
    if reservation is None or reservation.status not in ("reserved", "spent"):
        raise HTTPException(409, "No active attempt for this session")
    if reservation.status == "reserved":
        reservation.status = "spent"
        reservation.charge_kind = kind
        reservation.charge_event_id = event_id
        db.flush()
    return reservation


def release_attempt(
    db: Session,
    session_id: uuid.UUID,
    *,
    infrastructure_failure: bool = False,
) -> None:
    user_id = _lock_owner(db, session_id)
    reservation = db.get(AttemptReservation, session_id, populate_existing=True)
    if reservation is None:
        return

    if reservation.status == "reserved":
        reservation.status = "released"
    elif reservation.status == "spent" and infrastructure_failure:
        reservation.status = "compensated"
    else:
        return

    if reservation.source == "pack":
        db.get_one(AttemptBalance, user_id, populate_existing=True).available_pack_credits += 1
    db.flush()
