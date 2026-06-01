"""
Transika Payment Collections & Conversion API

A RESTful API implementing two of Transika's core product flows:
- Collecting funds from a sender
- Converting between currency corridors
"""

import uuid
from datetime import datetime, timezone, timedelta

from flask import Flask, request, jsonify

# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------

app = Flask(__name__)

# ---------------------------------------------------------------------------
# In-memory data stores
# ---------------------------------------------------------------------------

collections: dict = {}
quotes: dict = {}

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SUPPORTED_CURRENCIES = {"GHS", "NGN", "KES", "ZAR", "USD"}
VALID_PAYMENT_METHODS = {"mobile_money", "bank_transfer"}

# Hardcoded exchange rates – keyed by (from_currency, to_currency)
# Covers at least four corridors as required.
EXCHANGE_RATES: dict[tuple[str, str], float] = {
    ("GHS", "NGN"): 113.50,     # 1 GHS ≈ 113.50 NGN
    ("NGN", "GHS"): 0.00881,    # 1 NGN ≈ 0.00881 GHS
    ("GHS", "USD"): 0.063,      # 1 GHS ≈ 0.063 USD
    ("USD", "GHS"): 15.87,      # 1 USD ≈ 15.87 GHS
    ("KES", "USD"): 0.0065,     # 1 KES ≈ 0.0065 USD
    ("USD", "KES"): 153.85,     # 1 USD ≈ 153.85 KES
    ("ZAR", "USD"): 0.053,      # 1 ZAR ≈ 0.053 USD
    ("USD", "ZAR"): 18.87,      # 1 USD ≈ 18.87 ZAR
    ("GHS", "KES"): 9.69,       # 1 GHS ≈ 9.69 KES
    ("KES", "GHS"): 0.1032,     # 1 KES ≈ 0.1032 GHS
    ("NGN", "USD"): 0.00056,    # 1 NGN ≈ 0.00056 USD
    ("USD", "NGN"): 1785.71,    # 1 USD ≈ 1785.71 NGN
    ("ZAR", "NGN"): 94.74,      # 1 ZAR ≈ 94.74 NGN
    ("NGN", "ZAR"): 0.01056,    # 1 NGN ≈ 0.01056 ZAR
}

# Fee configuration
FEE_PERCENTAGE = 0.012  # 1.2%
MINIMUM_FEE_USD = 0.50

# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------


def error_response(code: str, message: str, details: str | None = None, http_status: int = 400):
    """Return a consistent JSON error response.

    Every error response follows the shape:
        { "code": "<MACHINE_CODE>", "message": "<Human message>", "details": "<extra info>" }
    """
    payload = {
        "code": code,
        "message": message,
        "details": details or "",
    }
    return jsonify(payload), http_status


def _resolve_collection_status(collection: dict) -> str:
    """Simulate async payment partner behaviour.

    Status progression based on time elapsed since creation:
        - < 10 s  →  pending
        - 10–20 s →  processing
        - > 20 s  →  completed
    """
    elapsed = (datetime.now(timezone.utc) - collection["created_at"]).total_seconds()
    if elapsed > 20:
        return "completed"
    elif elapsed > 10:
        return "processing"
    return "pending"


def _calculate_fee_usd(amount: float, from_currency: str) -> float:
    """Calculate the fee in USD.

    Fee is 1.2% of the *amount* (interpreted in the source currency),
    converted to USD for the fee figure – with a minimum of $0.50.
    """
    # If the source currency is already USD, the fee is straightforward.
    if from_currency == "USD":
        amount_in_usd = amount
    else:
        # Convert the source amount to USD using the hardcoded rates.
        rate_to_usd = EXCHANGE_RATES.get((from_currency, "USD"))
        if rate_to_usd is None:
            # Fallback: if no direct rate to USD, approximate via 1/rate.
            usd_to_source = EXCHANGE_RATES.get(("USD", from_currency))
            rate_to_usd = 1.0 / usd_to_source if usd_to_source else 1.0
        amount_in_usd = amount * rate_to_usd

    fee = amount_in_usd * FEE_PERCENTAGE
    return round(max(fee, MINIMUM_FEE_USD), 2)


# ---------------------------------------------------------------------------
# Routes — Collections
# ---------------------------------------------------------------------------


@app.route("/collections/initiate", methods=["POST"])
def initiate_collection():
    """Accept a payment collection request.

    Required JSON body fields:
        sender_id, amount, currency, payment_method
    """
    data = request.get_json(silent=True)
    if data is None:
        return error_response(
            code="INVALID_REQUEST_BODY",
            message="Request body must be valid JSON.",
            details="Could not parse the request body as JSON.",
        )

    # --- Field presence validation ---
    required_fields = ["sender_id", "amount", "currency", "payment_method"]
    missing = [f for f in required_fields if f not in data or data[f] is None]
    if missing:
        return error_response(
            code="MISSING_FIELDS",
            message="One or more required fields are missing.",
            details=f"Missing fields: {', '.join(missing)}",
        )

    sender_id = data["sender_id"]
    amount = data["amount"]
    currency = str(data["currency"]).upper()
    payment_method = data["payment_method"]

    # --- Type / value validation ---
    if not isinstance(sender_id, str) or not sender_id.strip():
        return error_response(
            code="INVALID_SENDER_ID",
            message="sender_id must be a non-empty string.",
        )

    try:
        amount = float(amount)
    except (ValueError, TypeError):
        return error_response(
            code="INVALID_AMOUNT",
            message="amount must be a numeric value.",
        )

    if amount <= 0:
        return error_response(
            code="INVALID_AMOUNT",
            message="amount must be greater than zero.",
            details=f"Received: {amount}",
        )

    if currency not in SUPPORTED_CURRENCIES:
        return error_response(
            code="UNSUPPORTED_CURRENCY",
            message=f"Currency '{currency}' is not supported.",
            details=f"Supported currencies: {', '.join(sorted(SUPPORTED_CURRENCIES))}",
        )

    if payment_method not in VALID_PAYMENT_METHODS:
        return error_response(
            code="INVALID_PAYMENT_METHOD",
            message=f"Payment method '{payment_method}' is not valid.",
            details=f"Valid methods: {', '.join(sorted(VALID_PAYMENT_METHODS))}",
        )

    # --- Build the collection object ---
    collection_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    collection = {
        "collection_id": collection_id,
        "sender_id": sender_id,
        "amount": amount,
        "currency": currency,
        "payment_method": payment_method,
        "status": "pending",
        "created_at": now,
    }

    collections[collection_id] = collection

    return jsonify({
        "collection_id": collection_id,
        "sender_id": sender_id,
        "amount": amount,
        "currency": currency,
        "payment_method": payment_method,
        "status": "pending",
        "created_at": now.isoformat(),
    }), 201


@app.route("/collections/<collection_id>", methods=["GET"])
def get_collection(collection_id: str):
    """Return the current state of a collection with simulated status progression."""
    collection = collections.get(collection_id)
    if collection is None:
        return error_response(
            code="COLLECTION_NOT_FOUND",
            message=f"No collection found with id '{collection_id}'.",
            http_status=404,
        )

    current_status = _resolve_collection_status(collection)

    return jsonify({
        "collection_id": collection["collection_id"],
        "sender_id": collection["sender_id"],
        "amount": collection["amount"],
        "currency": collection["currency"],
        "payment_method": collection["payment_method"],
        "status": current_status,
        "created_at": collection["created_at"].isoformat(),
    }), 200


# ---------------------------------------------------------------------------
# Routes — Conversions
# ---------------------------------------------------------------------------


@app.route("/conversions/quote", methods=["POST"])
def create_conversion_quote():
    """Generate a conversion quote between two currency corridors.

    Required JSON body fields:
        from_currency, to_currency, amount
    """
    data = request.get_json(silent=True)
    if data is None:
        return error_response(
            code="INVALID_REQUEST_BODY",
            message="Request body must be valid JSON.",
            details="Could not parse the request body as JSON.",
        )

    required_fields = ["from_currency", "to_currency", "amount"]
    missing = [f for f in required_fields if f not in data or data[f] is None]
    if missing:
        return error_response(
            code="MISSING_FIELDS",
            message="One or more required fields are missing.",
            details=f"Missing fields: {', '.join(missing)}",
        )

    from_currency = str(data["from_currency"]).upper()
    to_currency = str(data["to_currency"]).upper()
    amount = data["amount"]

    # --- Validate currencies ---
    for label, cur in [("from_currency", from_currency), ("to_currency", to_currency)]:
        if cur not in SUPPORTED_CURRENCIES:
            return error_response(
                code="UNSUPPORTED_CURRENCY",
                message=f"Currency '{cur}' ({label}) is not supported.",
                details=f"Supported currencies: {', '.join(sorted(SUPPORTED_CURRENCIES))}",
            )

    if from_currency == to_currency:
        return error_response(
            code="SAME_CURRENCY",
            message="from_currency and to_currency must be different.",
        )

    # --- Validate amount ---
    try:
        amount = float(amount)
    except (ValueError, TypeError):
        return error_response(
            code="INVALID_AMOUNT",
            message="amount must be a numeric value.",
        )

    if amount <= 0:
        return error_response(
            code="INVALID_AMOUNT",
            message="amount must be greater than zero.",
            details=f"Received: {amount}",
        )

    # --- Look up exchange rate ---
    rate = EXCHANGE_RATES.get((from_currency, to_currency))
    if rate is None:
        return error_response(
            code="UNSUPPORTED_CORRIDOR",
            message=f"No exchange rate available for {from_currency} → {to_currency}.",
            details="This currency corridor is not currently supported.",
        )

    converted_amount = round(amount * rate, 2)
    fee_usd = _calculate_fee_usd(amount, from_currency)
    corridor = f"{from_currency}-{to_currency}"
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=60)
    quote_id = str(uuid.uuid4())

    quote = {
        "quote_id": quote_id,
        "from_currency": from_currency,
        "to_currency": to_currency,
        "amount": amount,
        "exchange_rate": rate,
        "converted_amount": converted_amount,
        "fee_usd": fee_usd,
        "corridor": corridor,
        "created_at": now,
        "rate_expires_at": expires_at,
    }

    quotes[quote_id] = quote

    return jsonify({
        "quote_id": quote_id,
        "from_currency": from_currency,
        "to_currency": to_currency,
        "amount": amount,
        "exchange_rate": rate,
        "converted_amount": converted_amount,
        "fee_usd": fee_usd,
        "corridor": corridor,
        "rate_expires_at": expires_at.isoformat(),
    }), 201


@app.route("/conversions/execute", methods=["POST"])
def execute_conversion():
    """Execute a conversion using a quote and a completed collection.

    Required JSON body fields:
        quote_id, collection_id
    """
    data = request.get_json(silent=True)
    if data is None:
        return error_response(
            code="INVALID_REQUEST_BODY",
            message="Request body must be valid JSON.",
            details="Could not parse the request body as JSON.",
        )

    required_fields = ["quote_id", "collection_id"]
    missing = [f for f in required_fields if f not in data or data[f] is None]
    if missing:
        return error_response(
            code="MISSING_FIELDS",
            message="One or more required fields are missing.",
            details=f"Missing fields: {', '.join(missing)}",
        )

    quote_id = data["quote_id"]
    collection_id = data["collection_id"]

    # --- Look up quote ---
    quote = quotes.get(quote_id)
    if quote is None:
        return error_response(
            code="QUOTE_NOT_FOUND",
            message=f"No quote found with id '{quote_id}'.",
            http_status=404,
        )

    # --- Look up collection ---
    collection = collections.get(collection_id)
    if collection is None:
        return error_response(
            code="COLLECTION_NOT_FOUND",
            message=f"No collection found with id '{collection_id}'.",
            http_status=404,
        )

    # --- Check quote expiry ---
    now = datetime.now(timezone.utc)
    if now > quote["rate_expires_at"]:
        return error_response(
            code="QUOTE_EXPIRED",
            message="The conversion quote has expired.",
            details=(
                f"Quote '{quote_id}' expired at {quote['rate_expires_at'].isoformat()}. "
                "Please request a new quote."
            ),
            http_status=409,
        )

    # --- Check collection status ---
    collection_status = _resolve_collection_status(collection)
    if collection_status != "completed":
        return error_response(
            code="COLLECTION_NOT_COMPLETED",
            message="The collection has not yet completed.",
            details=(
                f"Collection '{collection_id}' current status is '{collection_status}'. "
                "The collection must reach 'completed' status before a conversion can be executed."
            ),
            http_status=409,
        )

    # --- Build transfer confirmation ---
    transfer_id = str(uuid.uuid4())

    return jsonify({
        "transfer_id": transfer_id,
        "status": "processing",
        "quote_id": quote_id,
        "collection_id": collection_id,
        "from_currency": quote["from_currency"],
        "to_currency": quote["to_currency"],
        "source_amount": quote["amount"],
        "exchange_rate": quote["exchange_rate"],
        "converted_amount": quote["converted_amount"],
        "fee_usd": quote["fee_usd"],
        "corridor": quote["corridor"],
        "executed_at": now.isoformat(),
    }), 200


# ---------------------------------------------------------------------------
# Global error handlers
# ---------------------------------------------------------------------------


@app.errorhandler(404)
def not_found(e):
    return error_response(
        code="NOT_FOUND",
        message="The requested resource was not found.",
        http_status=404,
    )


@app.errorhandler(405)
def method_not_allowed(e):
    return error_response(
        code="METHOD_NOT_ALLOWED",
        message="The HTTP method is not allowed for this endpoint.",
        http_status=405,
    )


@app.errorhandler(500)
def internal_error(e):
    return error_response(
        code="INTERNAL_SERVER_ERROR",
        message="An unexpected error occurred.",
        details="Please try again later or contact support.",
        http_status=500,
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app.run(debug=True, port=5000)
