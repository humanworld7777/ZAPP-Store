import pytest

from app.database import SessionLocal
from app.models import OrderDB, UserDB

STAFF = {"email": "invoice-admin@example.com", "password": "invoiceadmin123"}
BUYER = {"email": "invoice-buyer@example.com", "password": "invoicebuyer123"}
OTHER = {"email": "invoice-other@example.com", "password": "invoiceother123"}

ADDRESS = {
    "recipient_name": "Invoice Buyer",
    "phone": "9999999999",
    "address_line1": "5 Bill Street",
    "address_line2": None,
    "city": "Hyderabad",
    "state": "Telangana",
    "postal_code": "500001",
    "country": "India",
}


def register_and_login(client, creds):
    response = client.post("/auth/register", json=creds)
    assert response.status_code == 201, response.text
    response = client.post(
        "/auth/login",
        data={"username": creds["email"], "password": creds["password"]},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture(scope="module")
def admin(client):
    headers = register_and_login(client, STAFF)
    # Promote straight in the test database, so these tests do not depend on
    # the admin account that test_shop.py creates.
    with SessionLocal() as db:
        user = db.query(UserDB).filter(UserDB.email == STAFF["email"]).first()
        user.is_admin = True
        db.commit()
    return headers


@pytest.fixture(scope="module")
def buyer(client):
    return register_and_login(client, BUYER)


@pytest.fixture(scope="module")
def other(client):
    return register_and_login(client, OTHER)


def make_product(client, admin, **fields):
    body = {"name": "Widget", "price": 20.0, "stock": 50}
    body.update(fields)
    response = client.post("/products", json=body, headers=admin)
    assert response.status_code == 201, response.text
    return response.json()


def place_order(client, headers, product_id, quantity=1, size=None):
    client.delete("/cart", headers=headers)
    item = {"product_id": product_id, "quantity": quantity}
    if size is not None:
        item["size"] = size
    added = client.post("/cart/items", json=item, headers=headers)
    assert added.status_code == 201, added.text
    placed = client.post("/orders", headers=headers)
    assert placed.status_code == 201, placed.text
    return placed.json()["id"]


def set_status(order_id, status):
    with SessionLocal() as db:
        order = db.get(OrderDB, order_id)
        order.status = status
        db.commit()


def test_a_paid_order_has_an_invoice(client, admin, buyer):
    product = make_product(client, admin)
    order_id = place_order(client, buyer, product["id"], quantity=2)
    set_status(order_id, "paid")

    response = client.get(f"/orders/{order_id}/invoice", headers=buyer)
    assert response.status_code == 200, response.text
    invoice = response.json()

    year = invoice["issued_at"][:4]
    assert invoice["number"] == f"INV-{year}-{order_id:05d}"
    assert invoice["order_id"] == order_id
    assert invoice["payment_status"] == "Paid"
    assert invoice["customer_email"] == BUYER["email"]
    assert invoice["seller"]["name"] == "ZAPP Store"
    assert invoice["currency"] == "USD"
    assert invoice["lines"] == [
        {"description": "Widget", "quantity": 2, "unit_price": 20.0, "total": 40.0}
    ]
    assert invoice["subtotal"] == 40.0
    assert invoice["total"] == 40.0


def test_the_invoice_shows_the_price_after_a_discount(client, admin, buyer):
    product = make_product(client, admin, price=20.0, discount_percent=25)
    order_id = place_order(client, buyer, product["id"], quantity=2)
    set_status(order_id, "paid")

    invoice = client.get(f"/orders/{order_id}/invoice", headers=buyer).json()
    assert invoice["lines"][0]["unit_price"] == 15.0
    assert invoice["total"] == 30.0


def test_the_invoice_names_the_chosen_size_or_pack(client, admin, buyer):
    product = make_product(
        client, admin, stock=0, sizes=[{"label": "1 kg", "stock": 10, "price": 8.0}]
    )
    order_id = place_order(client, buyer, product["id"], quantity=3, size="1 kg")
    set_status(order_id, "paid")

    invoice = client.get(f"/orders/{order_id}/invoice", headers=buyer).json()
    assert invoice["lines"][0]["description"] == "Widget (1 kg)"
    assert invoice["lines"][0]["total"] == 24.0


def test_the_invoice_includes_the_delivery_address_when_there_is_one(client, admin, buyer):
    product = make_product(client, admin)
    order_id = place_order(client, buyer, product["id"])
    set_status(order_id, "paid")

    without = client.get(f"/orders/{order_id}/invoice", headers=buyer).json()
    assert without["ship_to"] is None

    saved = client.put(f"/orders/{order_id}/delivery", json=ADDRESS, headers=buyer)
    assert saved.status_code == 200, saved.text
    with_address = client.get(f"/orders/{order_id}/invoice", headers=buyer).json()
    assert with_address["ship_to"]["city"] == "Hyderabad"


def test_shipped_and_delivered_orders_keep_their_invoice(client, admin, buyer):
    product = make_product(client, admin)
    for status in ("shipped", "delivered"):
        order_id = place_order(client, buyer, product["id"])
        set_status(order_id, status)
        assert client.get(f"/orders/{order_id}/invoice", headers=buyer).status_code == 200


def test_unpaid_and_cancelled_orders_have_no_invoice(client, admin, buyer):
    product = make_product(client, admin)
    unpaid = place_order(client, buyer, product["id"])
    assert client.get(f"/orders/{unpaid}/invoice", headers=buyer).status_code == 409

    cancelled = place_order(client, buyer, product["id"])
    set_status(cancelled, "cancelled")
    assert client.get(f"/orders/{cancelled}/invoice", headers=buyer).status_code == 409


def test_invoices_are_private_but_admins_can_see_them(client, admin, buyer, other):
    product = make_product(client, admin)
    order_id = place_order(client, buyer, product["id"])
    set_status(order_id, "paid")
    url = f"/orders/{order_id}/invoice"

    assert client.get(url).status_code == 401
    assert client.get(url, headers=other).status_code == 404
    assert client.get(url, headers=admin).status_code == 200
    assert client.get("/orders/999999/invoice", headers=buyer).status_code == 404


def test_seller_details_come_from_the_settings(client, admin, buyer, monkeypatch):
    monkeypatch.setenv("STORE_NAME", "Test Shop")
    monkeypatch.setenv("STORE_ADDRESS", "1 Main Street")
    monkeypatch.setenv("STORE_EMAIL", "hello@test.shop")
    monkeypatch.setenv("STORE_TAX_ID", "TAX-12345")
    product = make_product(client, admin)
    order_id = place_order(client, buyer, product["id"])
    set_status(order_id, "paid")

    seller = client.get(f"/orders/{order_id}/invoice", headers=buyer).json()["seller"]
    assert seller == {
        "name": "Test Shop",
        "address": "1 Main Street",
        "email": "hello@test.shop",
        "tax_id": "TAX-12345",
    }
