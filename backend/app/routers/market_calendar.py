"""Market holiday calendar for the holiday tile at the top of every page: NSE's trading and
settlement holidays (see app/nse_holiday_client.py)."""

from fastapi import APIRouter, HTTPException

from app import nse_holiday_client as holidays

router = APIRouter(prefix="/api/market-calendar", tags=["market-calendar"])


@router.get("/holidays")
def holiday_calendar() -> dict:
    try:
        return holidays.holiday_calendar()
    except holidays.NseUnavailable as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
