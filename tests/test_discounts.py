import pytest

from app.database import SessionLocal
from app.models import UserDB

STAFF = {"email": "deals@example.com", "password": "dealspass123"}
SHOPPER = {"email": "saver@example.com", "password": "saverpass123"}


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
def shopper(client):
    return register_and_login(client, SHOPPER)


def make_product(client, admin, **fields):
    body = {"name": "Deal item", "price": 10.0, "stock": 20}
    body.update(fields)
    response = client.post("/products", json=body, headers=admin)
    assert response.status_code == 201, response.text
    return response.json()


def make_category(client, admin, name):
    response = client.post(
        "/categories", json={"name": name, "icon": "🏷️", "option_label": "Size"}, headers=admin
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_a_product_without_a_deal_keeps_its_price(client, admin):
    product = make_product(client, admin)
    assert product["discount_percent"] == 0
    assert product["sale_price"] == 10.0


def test_a_discount_lowers_the_sale_price(client, admin):
    product = make_product(client, admin, discount_percent=25)
    assert product["price"] == 10.0
    assert product["discount_percent"] == 25
    assert product["sale_price"] == 7.5


def test_discounts_apply_to_options_with_their_own_price(client, admin):
    product = make_product(
        client,
        admin,
        price=50.0,
        stock=0,
        discount_percent=20,
        sizes=[
            {"label": "500 g", "stock": 5, "price": 30.0},
            {"label": "2 kg", "stock": 5},
        ],
    )
    sale = {s["label"]: s["sale_price"] for s in product["sizes"]}
    assert sale == {"500 g": 24.0, "2 kg": 40.0}
    assert product["sale_price"] == 40.0


def test_a_discount_must_be_between_0_and_90(client, admin):
    for bad in (-1, 91):
        body = {"name": "Bad", "price": 5.0, "stock": 1, "discount_percent": bad}
        assert client.post("/products", json=body, headers=admin).status_code == 422


def test_a_discount_can_be_changed_and_removed(client, admin):
    product = make_product(client, admin)
    body = {"name": "Deal item", "price": 10.0, "stock": 20, "discount_percent": 40}
    sale = client.put(f"/products/{product['id']}", json=body, headers=admin).json()
    assert sale["sale_price"] == 6.0

    body["discount_percent"] = 0
    back = client.put(f"/products/{product['id']}", json=body, headers=admin).json()
    assert back["sale_price"] == 10.0


def test_the_cart_and_the_order_use_the_discounted_price(client, admin, shopper):
    client.delete("/cart", headers=shopper)
    product = make_product(client, admin, price=20.0, discount_percent=10)
    added = client.post(
        "/cart/items", json={"product_id": product["id"], "quantity": 3}, headers=shopper
    )
    assert added.status_code == 201, added.text

    cart = added.json()
    line = cart["items"][0]
    assert line["price"] == 18.0
    assert line["original_price"] == 20.0
    assert line["discount_percent"] == 10
    assert line["subtotal"] == 54.0
    assert cart["total"] == 54.0

    placed = client.post("/orders", headers=shopper)
    assert placed.status_code == 201, placed.text
    order = placed.json()
    assert order["total"] == 54.0
    assert order["items"][0]["unit_price"] == 18.0


def test_option_prices_are_discounted_in_the_cart(client, admin, shopper):
    client.delete("/cart", headers=shopper)
    product = make_product(
        client,
        admin,
        price=5.0,
        stock=0,
        discount_percent=50,
        sizes=[{"label": "1 kg", "stock": 10, "price": 8.0}],
    )
    cart = client.post(
        "/cart/items",
        json={"product_id": product["id"], "quantity": 2, "size": "1 kg"},
        headers=shopper,
    ).json()
    assert cart["items"][0]["original_price"] == 8.0
    assert cart["items"][0]["price"] == 4.0
    assert cart["total"] == 8.0


def test_a_whole_category_can_be_put_on_sale(client, admin, shopper):
    category = make_category(client, admin, "Pantry Sale")
    one = make_product(client, admin, price=10.0, category_id=category["id"])
    two = make_product(client, admin, price=4.0, category_id=category["id"])
    other = make_product(client, admin, price=10.0)

    response = client.put(
        f"/categories/{category['id']}/discount", json={"percent": 30}, headers=admin
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"updated": 2, "percent": 30}

    assert client.get(f"/products/{one['id']}").json()["sale_price"] == 7.0
    assert client.get(f"/products/{two['id']}").json()["sale_price"] == 2.8
    assert client.get(f"/products/{other['id']}").json()["sale_price"] == 10.0

    # 0 takes the sale off again
    client.put(f"/categories/{category['id']}/discount", json={"percent": 0}, headers=admin)
    assert client.get(f"/products/{one['id']}").json()["sale_price"] == 10.0


def test_only_admins_can_set_discounts(client, admin, shopper):
    category = make_category(client, admin, "Members Only")
    url = f"/categories/{category['id']}/discount"
    assert client.put(url, json={"percent": 10}, headers=shopper).status_code == 403
    assert client.put(url, json={"percent": 10}).status_code == 401
    assert client.put(url, json={"percent": 95}, headers=admin).status_code == 422
    assert (
        client.put("/categories/999999/discount", json={"percent": 10}, headers=admin).status_code
        == 404
    )
