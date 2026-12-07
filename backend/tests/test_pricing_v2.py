"""Pricing v2 (2026-12-07): quarterly plans, 商家版, retired legacy pack and
the first-membership bonus."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app import credit_payment_routes
from app.credit_memberships import aware
from app.models import CreditGrantRecord, CreditPurchaseRecord
from tests.test_credit_payments import (
    BASE,
    NOTIFY,
    balance,
    paid_fields,
)
from tests.test_credit_payments import (
    pilot_client as pilot_client,
)


def order(client, product):
    response = client.post(
        BASE + "/purchases",
        headers={"Idempotency-Key": str(uuid4())},
        json={"package_id": product},
    )
    return response


def pay(client, product):
    response = order(client, product)
    assert response.status_code == 201, response.text
    created = response.json()
    fields = paid_fields(
        created, trade="P" + uuid4().hex, money=f"{created['amount_fen'] / 100:.2f}"
    )
    assert client.get(NOTIFY, params=fields).status_code == 200
    return created


def test_retired_legacy_pack_refuses_new_orders(pilot_client, monkeypatch):
    monkeypatch.setattr(
        credit_payment_routes, "RETIRED_PRODUCT_IDS", frozenset({"credits_1500"})
    )
    response = order(pilot_client, "credits_1500")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_CREDIT_PACKAGE"


def test_catalog_has_quarterly_plans_and_merchant_plan(pilot_client):
    catalog = pilot_client.get(BASE + "/packages?include_memberships=true").json()
    plans = {
        row["id"]: (row["name"], row["amount_fen"], row["credits"], row["months"])
        for row in catalog["packages"]
        if row["kind"] == "membership"
    }
    assert plans["light_quarterly"] == ("轻享版 · 季付", 13900, 600, 3)
    assert plans["pro_quarterly"] == ("专业版 · 季付", 27900, 1500, 3)
    assert plans["team_quarterly"] == ("商家版 · 季付", 84900, 5000, 3)
    assert plans["team_monthly"][0] == "商家版 · 月付"
    assert len(plans) == 9


def test_first_membership_gets_30_percent_bonus_once(pilot_client):
    first = pay(pilot_client, "pro_monthly")
    assert balance(pilot_client) == 1500 + 450
    with pilot_client.app.state.session_factory() as session:
        lots = {
            lot.kind: lot
            for lot in session.scalars(
                select(CreditGrantRecord).where(
                    CreditGrantRecord.source_key.startswith(first["id"])
                )
            )
        }
        assert lots["first_month_bonus"].amount == 450
        # The bonus expires together with the first period's credits.
        assert abs(
            aware(lots["first_month_bonus"].expires_at)
            - aware(lots["membership"].expires_at)
        ) < timedelta(seconds=5)
    # A second membership (a renewal, queued after the first period) gets none.
    second = pay(pilot_client, "pro_quarterly")
    with pilot_client.app.state.session_factory() as session:
        terms = session.get(CreditPurchaseRecord, second["id"]).product_snapshot
        assert "first_month_bonus" not in terms
    assert balance(pilot_client) == 1950


def test_packs_do_not_get_the_membership_bonus(pilot_client):
    created = pay(pilot_client, "pack_medium")
    assert balance(pilot_client) == 1000
    with pilot_client.app.state.session_factory() as session:
        terms = session.get(CreditPurchaseRecord, created["id"]).product_snapshot
        assert "first_month_bonus" not in terms


def test_catalog_shows_first_month_bonus_until_first_membership(pilot_client):
    def bonuses():
        rows = pilot_client.get(BASE + "/packages?include_memberships=true").json()
        return {row["id"]: row["first_month_bonus"] for row in rows["packages"]}

    before = bonuses()
    assert before["pro_monthly"] == 450
    assert before["team_annual"] == 1500
    assert before["pack_medium"] == 0
    pay(pilot_client, "light_monthly")
    assert set(bonuses().values()) == {0}
