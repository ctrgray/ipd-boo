"""Synthetic data only: inspect values, step into helpers, or try --fail."""

import sys


def main():
    # Keep this call small enough to inspect every intermediate value.
    records = [{"name": "alpha", "value": 2}, {"name": "beta", "value": 3}]
    if "--fail" in sys.argv[1:]:
        records[1]["value"] = "invalid"
    # DEBUG_START
    result = summarize(records, scale=2)
    print(result)


def summarize(records, scale=1):
    """Calculate a subtotal and a scaled total from the current record values."""
    values = [record["value"] for record in records]
    subtotal = sum(values)
    total = multiply(subtotal, scale)
    return {"values": values, "subtotal": subtotal, "total": total}


def multiply(value, factor):
    return value * factor


if __name__ == "__main__":
    main()
