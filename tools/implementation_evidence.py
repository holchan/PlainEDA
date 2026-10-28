"""Small closed vocabulary for independently reported capability dimensions."""

DIMENSIONS = (
    "model",
    "source_read",
    "source_write",
    "validate",
    "native_read",
    "native_build",
    "fresh_reopen",
    "causal_edit",
    "gen2",
    "source_isolation",
    "corpus",
)
STATES = frozenset({"verified", "characterized", "refused", "absent", "not-run", "not-applicable"})


def check(rows: object, areas: set[str]) -> list[str]:
    if not isinstance(rows, list):
        return ["Capability evidence must be an array of records"]
    errors, seen = [], set()
    required = {"id", "area", "scope", "tests", *DIMENSIONS}
    for row in rows:
        if not isinstance(row, dict) or set(row) != required:
            errors.append("Capability evidence must declare every dimension and no extra fields")
            continue
        identity = row["id"]
        if not isinstance(identity, str) or not identity or identity in seen:
            errors.append("Capability evidence identity is invalid or duplicated")
            continue
        seen.add(identity)
        if not isinstance(row["area"], str) or row["area"] not in areas:
            errors.append(f"Unknown capability evidence area: {identity}")
        if not isinstance(row["scope"], str) or not row["scope"].strip():
            errors.append(f"Missing capability evidence scope: {identity}")
        if any(not isinstance(row[key], str) or row[key] not in STATES for key in DIMENSIONS):
            errors.append(f"Unknown capability evidence state: {identity}")
        tests = row["tests"]
        if (
            not isinstance(tests, list)
            or not tests
            or not all(isinstance(value, str) and value for value in tests)
        ):
            errors.append(f"Missing capability evidence test IDs: {identity}")
    return errors
