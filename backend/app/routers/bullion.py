"""Bullion benchmark rates for the Calculator page's tiles: IBJA's Gold 999 and Silver 999,
read by the backend from ibjarates.com (see app/ibja_client.py), since the site does not let
the browser fetch it directly."""

from fastapi import APIRouter, HTTPException

from app import ibja_client as ibja

router = APIRouter(prefix="/api/bullion", tags=["bullion"])


@router.get("/ibja")
def ibja_rates() -> dict:
    try:
        return ibja.latest_rates()
    except ibja.IbjaUnavailable as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
