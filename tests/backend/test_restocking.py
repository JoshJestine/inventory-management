"""
Tests for restocking API endpoints (recommendations and restock orders).
"""
from datetime import datetime, timedelta

import pytest

import main


@pytest.fixture(autouse=True)
def clear_restock_orders():
    """Restock orders are stored in process memory; isolate each test."""
    main.restock_orders.clear()
    yield
    main.restock_orders.clear()


def positive_gap_forecasts(client):
    """Forecasts that need restocking (forecasted demand above current demand)."""
    forecasts = client.get("/api/demand").json()
    return [f for f in forecasts if f["forecasted_demand"] > f["current_demand"]]


class TestRestockRecommendations:
    """Test suite for GET /api/restock/recommendations."""

    def test_get_recommendations_structure(self, client):
        """Test the recommendation response structure."""
        response = client.get("/api/restock/recommendations?budget=5000")
        assert response.status_code == 200

        data = response.json()
        for key in ["budget", "items", "total_cost", "remaining_budget",
                    "lead_time_days", "max_useful_budget"]:
            assert key in data

        assert len(data["items"]) > 0
        for item in data["items"]:
            for key in ["sku", "name", "quantity", "unit_cost", "line_total",
                        "lead_time_days", "trend"]:
                assert key in item
            assert isinstance(item["quantity"], int)
            assert item["quantity"] > 0
            assert abs(item["line_total"] - item["quantity"] * item["unit_cost"]) < 0.01

    def test_zero_budget_returns_no_items(self, client):
        """Test that a zero budget recommends nothing."""
        data = client.get("/api/restock/recommendations?budget=0").json()
        assert data["items"] == []
        assert data["total_cost"] == 0
        assert data["lead_time_days"] == 0

    def test_large_budget_fills_every_gap(self, client):
        """Test that an ample budget restocks every positive gap in full."""
        data = client.get("/api/restock/recommendations?budget=1000000").json()
        expected = {f["item_sku"]: f["forecasted_demand"] - f["current_demand"]
                    for f in positive_gap_forecasts(client)}

        got = {i["sku"]: i["quantity"] for i in data["items"]}
        assert got == expected
        # MTR-304 has decreasing demand (forecast below current), so it is excluded
        assert "MTR-304" not in got
        assert abs(data["total_cost"] - data["max_useful_budget"]) < 0.01

    def test_total_cost_never_exceeds_budget(self, client):
        """Test the budget cap across a range of budgets."""
        for budget in [1, 10, 99.99, 500, 2500, 5000, 9000, 9741.98, 20000]:
            data = client.get(f"/api/restock/recommendations?budget={budget}").json()
            assert data["total_cost"] <= budget + 1e-9
            assert abs(data["remaining_budget"] - (budget - data["total_cost"])) < 0.01

    def test_mid_budget_partially_fills_an_item(self, client):
        """Test that a mid budget buys only part of some item's gap."""
        data = client.get("/api/restock/recommendations?budget=5000").json()
        gaps = {f["item_sku"]: f["forecasted_demand"] - f["current_demand"]
                for f in positive_gap_forecasts(client)}

        partial = [i for i in data["items"] if i["quantity"] < gaps[i["sku"]]]
        assert len(partial) >= 1

    def test_increasing_trend_ranked_before_stable(self, client):
        """Test that items with increasing demand come before stable ones."""
        data = client.get("/api/restock/recommendations?budget=1000000").json()
        trends = [i["trend"] for i in data["items"]]
        assert "increasing" in trends and "stable" in trends
        last_increasing = max(idx for idx, t in enumerate(trends) if t == "increasing")
        first_stable = min(idx for idx, t in enumerate(trends) if t == "stable")
        assert last_increasing < first_stable

    def test_lead_time_is_slowest_item(self, client):
        """Test that the recommendation lead time is the max item lead time."""
        data = client.get("/api/restock/recommendations?budget=1000000").json()
        assert data["lead_time_days"] == max(i["lead_time_days"] for i in data["items"])

    def test_negative_budget_rejected(self, client):
        """Test that a negative budget fails validation."""
        response = client.get("/api/restock/recommendations?budget=-1")
        assert response.status_code == 422


class TestRestockOrders:
    """Test suite for /api/restock-orders."""

    def test_get_restock_orders_empty(self, client):
        """Test that no orders exist initially."""
        response = client.get("/api/restock-orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_restock_order(self, client):
        """Test submitting a restock order."""
        recommendation = client.get("/api/restock/recommendations?budget=5000").json()

        response = client.post("/api/restock-orders", json={"budget": 5000})
        assert response.status_code == 201

        order = response.json()
        assert order["order_number"] == "RST-0001"
        assert order["status"] == "Submitted"
        assert order["budget"] == 5000
        assert order["items"] == recommendation["items"]
        assert abs(order["total_cost"] - recommendation["total_cost"]) < 0.01
        assert order["lead_time_days"] == max(i["lead_time_days"] for i in order["items"])

    def test_expected_delivery_is_submitted_plus_lead_time(self, client):
        """Test the expected delivery date calculation."""
        order = client.post("/api/restock-orders", json={"budget": 5000}).json()
        submitted = datetime.fromisoformat(order["submitted_date"])
        expected = datetime.fromisoformat(order["expected_delivery"])
        assert expected - submitted == timedelta(days=order["lead_time_days"])

    def test_created_orders_listed_newest_first(self, client):
        """Test that submitted orders are listed, newest first."""
        client.post("/api/restock-orders", json={"budget": 1000})
        client.post("/api/restock-orders", json={"budget": 2000})

        data = client.get("/api/restock-orders").json()
        assert [o["order_number"] for o in data] == ["RST-0002", "RST-0001"]

    def test_zero_budget_order_rejected(self, client):
        """Test that an order with nothing to restock is rejected."""
        response = client.post("/api/restock-orders", json={"budget": 0})
        assert response.status_code == 400
        assert "detail" in response.json()
        assert client.get("/api/restock-orders").json() == []

    def test_negative_budget_order_rejected(self, client):
        """Test that a negative budget fails validation."""
        response = client.post("/api/restock-orders", json={"budget": -50})
        assert response.status_code == 422

    def test_missing_budget_rejected(self, client):
        """Test that the budget field is required."""
        response = client.post("/api/restock-orders", json={})
        assert response.status_code == 422
