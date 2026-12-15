"""Calls for your capital: the ranked list of contracts to trade with the budget you enter."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import current_user
from ..config import get_settings
from ..market.base import now_ist, today_ist
from ..models import User
from ..picks import find_picks, remember
from ..state import services

router = APIRouter()


class PicksIn(BaseModel):
    capital: float = Field(gt=0)
    risk_pct: float = Field(gt=0, le=100)
    target_r: float = Field(default=2.0, gt=0, le=10)
    hold_days: int = Field(default=3, ge=1, le=30)
    tolerance_pct: float = Field(default=0, ge=0, le=100)
    allow_stocks: bool = True
    allow_stock_options: bool = True
    allow_index_options: bool = True
    universe: list[str] = Field(default_factory=list, max_length=60)


@router.post("/picks")
def picks(body: PicksIn, user: User = Depends(current_user)):
    if not (body.allow_stocks or body.allow_stock_options or body.allow_index_options):
        raise HTTPException(422, "Tick cash stocks, stock options or index options to get calls.")
    s = get_settings()
    C = services().ctx(user.id)
    inp = body.model_dump()
    res = find_picks(C.md, s, inp, today_ist())
    remember(user.id, inp, res)
    return {**res, "as_of": now_ist().isoformat(timespec="seconds"), "data_mode": C.data_mode, "broker_live": bool(C.broker.live)}
