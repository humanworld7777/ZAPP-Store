import os
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .auth import get_current_user
from .database import get_db
from .delivery import AddressOut, find_delivery
from .models import OrderDB, UserDB
from .reviews import PURCHASED

router = APIRouter()


# ---------- Schemas ----------
class SellerOut(BaseModel):
    name: str
    address: str
    email: str
    tax_id: str


class InvoiceLineOut(BaseModel):
    description: str
    quantity: int
    unit_price: float
    total: float


class InvoiceOut(BaseModel):
    number: str
    order_id: int
    issued_at: datetime
    payment_status: str
    currency: str
    seller: SellerOut
    customer_email: str
    ship_to: AddressOut | None
    lines: list[InvoiceLineOut]
    subtotal: float
    total: float


# ---------- Helpers ----------
def seller_details() -> SellerOut:
    """Who the invoice is from. Set these in Render's Environment tab to show them."""
    return SellerOut(
        name=os.getenv("STORE_NAME") or "ZAPP Store",
        address=os.getenv("STORE_ADDRESS") or "",
        email=os.getenv("STORE_EMAIL") or "",
        tax_id=os.getenv("STORE_TAX_ID") or "",
    )


# ---------- Route ----------
@router.get("/orders/{order_id}/invoice", response_model=InvoiceOut, tags=["invoices"])
def get_invoice(
    order_id: int,
    db: Session = Depends(get_db),
    user: UserDB = Depends(get_current_user),
):
    order = db.get(OrderDB, order_id)
    allowed = order is not None and (order.user_id == user.id or user.is_admin)
    if not order or not allowed:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status not in PURCHASED:
        raise HTTPException(
            status_code=409, detail="An invoice is available once the order is paid"
        )

    lines = [
        InvoiceLineOut(
            description=item.product_name + (f" ({item.size})" if item.size else ""),
            quantity=item.quantity,
            unit_price=item.unit_price,
            total=round(item.unit_price * item.quantity, 2),
        )
        for item in order.items
    ]
    customer = db.get(UserDB, order.user_id)
    delivery = find_delivery(db, order.id)

    return InvoiceOut(
        number=f"INV-{order.created_at.year}-{order.id:05d}",
        order_id=order.id,
        issued_at=order.created_at,
        payment_status="Paid",
        currency=(os.getenv("STRIPE_CURRENCY") or "usd").upper(),
        seller=seller_details(),
        customer_email=customer.email if customer else "",
        ship_to=AddressOut.model_validate(delivery) if delivery else None,
        lines=lines,
        subtotal=round(sum(line.total for line in lines), 2),
        total=order.total,
    )
