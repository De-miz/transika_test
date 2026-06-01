"""
Test suite for the Transika Payment Collections & Conversion API.

Covers the five required test scenarios:
    1. Successful collection initiation
    2. Rejection of an unsupported currency
    3. A valid conversion quote
    4. An expired quote being correctly rejected on execute
    5. A collection that is not yet completed being correctly rejected on execute
"""

import time
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import pytest

from app import app, collections, quotes


@pytest.fixture(autouse=True)
def clear_stores():
    """Clear in-memory stores before each test to ensure isolation."""
    collections.clear()
    quotes.clear()
    yield
    collections.clear()
    quotes.clear()


@pytest.fixture
def client():
    """Create a Flask test client."""
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client


# ---------------------------------------------------------------------------
# Helper to create a collection quickly
# ---------------------------------------------------------------------------

def _create_collection(client, **overrides):
    """Post a valid collection and return the response JSON."""
    payload = {
        "sender_id": "user_001",
        "amount": 100.0,
        "currency": "GHS",
        "payment_method": "mobile_money",
    }
    payload.update(overrides)
    return client.post("/collections/initiate", json=payload)


def _create_quote(client, **overrides):
    """Post a valid conversion quote and return the response JSON."""
    payload = {
        "from_currency": "GHS",
        "to_currency": "NGN",
        "amount": 100.0,
    }
    payload.update(overrides)
    return client.post("/conversions/quote", json=payload)


# ===========================================================================
# Test 1: Successful collection initiation
# ===========================================================================

class TestSuccessfulCollectionInitiation:
    """Verify that a valid collection request is accepted and returns the
    correct shape with a generated collection_id, status of 'pending',
    and a created_at timestamp."""

    def test_returns_201_with_correct_payload(self, client):
        resp = _create_collection(client)
        assert resp.status_code == 201

        data = resp.get_json()
        assert "collection_id" in data
        assert data["status"] == "pending"
        assert data["sender_id"] == "user_001"
        assert data["amount"] == 100.0
        assert data["currency"] == "GHS"
        assert data["payment_method"] == "mobile_money"
        assert "created_at" in data

        # The created_at should be a valid ISO timestamp
        created = datetime.fromisoformat(data["created_at"])
        assert created.tzinfo is not None  # timezone-aware


# ===========================================================================
# Test 2: Rejection of an unsupported currency
# ===========================================================================

class TestUnsupportedCurrencyRejection:
    """Verify that a collection request with an unsupported currency
    returns a structured error response with the correct code."""

    def test_rejects_unsupported_currency(self, client):
        resp = _create_collection(client, currency="EUR")
        assert resp.status_code == 400

        data = resp.get_json()
        assert data["code"] == "UNSUPPORTED_CURRENCY"
        assert "message" in data
        assert "details" in data
        assert "EUR" in data["message"]


# ===========================================================================
# Test 3: A valid conversion quote
# ===========================================================================

class TestValidConversionQuote:
    """Verify that a conversion quote request returns the correct shape
    including exchange_rate, converted_amount, fee_usd, corridor, and
    rate_expires_at."""

    def test_returns_201_with_quote_details(self, client):
        resp = _create_quote(client, from_currency="GHS", to_currency="NGN", amount=100.0)
        assert resp.status_code == 201

        data = resp.get_json()
        assert "quote_id" in data
        assert data["from_currency"] == "GHS"
        assert data["to_currency"] == "NGN"
        assert data["amount"] == 100.0
        assert data["corridor"] == "GHS-NGN"

        # Exchange rate should match the hardcoded value
        assert data["exchange_rate"] == 113.50
        assert data["converted_amount"] == 11350.0  # 100 * 113.50

        # Fee must be at least $0.50
        assert data["fee_usd"] >= 0.50

        # rate_expires_at should be a valid ISO timestamp ~60s from now
        expires = datetime.fromisoformat(data["rate_expires_at"])
        assert expires.tzinfo is not None
        # Expiry should be roughly 60 seconds from now (allow a 5-second tolerance)
        now = datetime.now(timezone.utc)
        diff = (expires - now).total_seconds()
        assert 55 <= diff <= 65


# ===========================================================================
# Test 4: Expired quote correctly rejected on execute
# ===========================================================================

class TestExpiredQuoteRejection:
    """Verify that executing a conversion with an expired quote returns
    a descriptive error, not a generic 400."""

    def test_rejects_expired_quote(self, client):
        # 1. Create a collection and set it to completed (backdate created_at)
        resp = _create_collection(client)
        collection_id = resp.get_json()["collection_id"]
        # Backdate so status resolves to 'completed'
        collections[collection_id]["created_at"] = datetime.now(timezone.utc) - timedelta(seconds=30)

        # 2. Create a quote
        resp = _create_quote(client)
        quote_id = resp.get_json()["quote_id"]

        # 3. Manually expire the quote by backdating rate_expires_at
        quotes[quote_id]["rate_expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=10)

        # 4. Attempt to execute
        resp = client.post("/conversions/execute", json={
            "quote_id": quote_id,
            "collection_id": collection_id,
        })

        assert resp.status_code == 409
        data = resp.get_json()
        assert data["code"] == "QUOTE_EXPIRED"
        assert "expired" in data["message"].lower()
        assert "details" in data


# ===========================================================================
# Test 5: Collection not completed correctly rejected on execute
# ===========================================================================

class TestCollectionNotCompletedRejection:
    """Verify that executing a conversion with a collection that hasn't
    reached 'completed' status returns a descriptive error."""

    def test_rejects_pending_collection(self, client):
        # 1. Create a fresh collection (status will be 'pending' — just created)
        resp = _create_collection(client)
        collection_id = resp.get_json()["collection_id"]

        # 2. Create a valid, non-expired quote
        resp = _create_quote(client)
        quote_id = resp.get_json()["quote_id"]

        # 3. Attempt to execute immediately (collection is still 'pending')
        resp = client.post("/conversions/execute", json={
            "quote_id": quote_id,
            "collection_id": collection_id,
        })

        assert resp.status_code == 409
        data = resp.get_json()
        assert data["code"] == "COLLECTION_NOT_COMPLETED"
        assert "not" in data["message"].lower() and "completed" in data["message"].lower()
        assert "details" in data
        assert "pending" in data["details"]
