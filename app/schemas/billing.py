import uuid
from datetime import datetime

from pydantic import BaseModel


class Entitlements(BaseModel):
    free_available: bool
    available_pack_credits: int
    pending_reservations: int
    unlimited_until: datetime | None
    subscription_id: uuid.UUID | None
