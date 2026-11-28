# app/validators/money.py
import re

CURRENCIES = ("USD", "CAD", "EUR", "GBP", "AUD")


def parse_cents(value):
    if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Enter an amount with up to two decimal places.")
    whole, _, fractional = value.partition(".")
    cents = int(whole) * 100 + int(fractional.ljust(2, "0"))
    if cents <= 0:
        raise ValueError("Enter an amount greater than zero.")
    return cents


def money_text(cents):
    sign = "-" if cents < 0 else ""
    whole, remainder = divmod(abs(cents), 100)
    return f"{sign}{whole}.{remainder:02}"


def financial_fields(values, errors):
    amounts = {}
    for field in ("expected_cents", "obligation_cents"):
        amounts[field] = None
        if values[field]:
            try:
                amounts[field] = parse_cents(values[field])
            except ValueError as error:
                errors[field] = str(error)
    if amounts["obligation_cents"] is not None and amounts["expected_cents"] is None:
        errors.setdefault("expected_cents", "Enter an expected payment for an installment plan.")
    currency = values["currency"] or "USD"
    if currency not in CURRENCIES:
        errors["currency"] = "Choose a listed currency."
    return {**amounts, "currency": currency}
