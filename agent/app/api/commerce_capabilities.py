"""Read-only discovery plus explicitly confirmed one-per-user flash purchase."""
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from uuid import UUID
from .commerce_workspace import _identity
from . import browser_identity as auth

router = APIRouter(prefix="/api/commerce-demo/workspace/benefits")


def ids(value):
    # Preserve Java BIGINT identifiers before the browser parses JSON numbers.
    if isinstance(value, list):
        return [ids(v) for v in value]
    if isinstance(value, dict):
        return {k: str(v) if k in {"id", "itemId", "campaignId", "templateId", "orderId"} and v is not None else ids(v)
                for k, v in value.items()}
    return value


@router.get("")
async def benefits(request: Request, response: Response):
    from .browser_proxy import forward
    return await forward(request, request.url.path.removeprefix('/api/commerce-demo'))


class Purchase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: str


@router.post("/{campaign_id}/purchase")
async def purchase(campaign_id: str, body: Purchase, request: Request, response: Response):
    from .browser_proxy import forward
    return await forward(request, request.url.path.removeprefix('/api/commerce-demo'), body.model_dump())


@router.post("/orders/{order_id}/{action}")
async def order_action(order_id: UUID, action: str, body: Purchase, request: Request, response: Response):
    from .browser_proxy import forward
    return await forward(request, request.url.path.removeprefix('/api/commerce-demo'), body.model_dump())
