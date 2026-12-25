"""Body route pesan dari situs (M-309)."""
from typing import Literal, Optional

from pydantic import Field

from models.money_in import BodyIn


class SiteMessageStatusIn(BodyIn):
    status: Literal["new", "replied", "done"]
    note: Optional[str] = Field(None, max_length=500)
