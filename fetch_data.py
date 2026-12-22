"""Read-only Spotfire migration candidate retrieval from ServiceNow QA.

Keep this file beside servicenow_connector.py and .env.
Run: python fetch_tickets.py
Optional: python fetch_tickets.py --hours 72
Output: output/migration_tickets.json (candidate snapshot, not an execution queue).
"""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import requests

from servicenow_connector import ServiceNowClient, ServiceNowError

TABLE = "sc_req_item"
ASSIGNMENT_GROUP = "@Aerospace spotfire ops"
CATALOG_ITEM = "Spotfire Migration Request"
SHORT_DESCRIPTION = "Spotfire Migration - Non-Vault: Non-Prod to Prod"
OPEN_STATE = "Open"  # Display label; verify on QA RITM records.
PAGE_LIMIT = 100
MAX_PAGES = 100
TIMEOUT_SECONDS = 60
OUTPUT_FILE = Path(__file__).resolve().parent / "output" / "migration_tickets.json"


def build_query(hours=24):
    """Use the custom gateway's encoded query, rooted at sc_req_item."""
    if hours < 1:
        raise ValueError("Lookback hours must be positive.")
    return "^".join([
        f"assignment_group.name={ASSIGNMENT_GROUP}",
        f"cat_item.name={CATALOG_ITEM}",
        f"short_description={SHORT_DESCRIPTION}",
        f"sys_updated_on>=javascript:gs.hoursAgoStart({hours})",
        "ORDERBYsys_id",
    ])


def display_value(value):
    """Handle plain display strings and reference/display objects."""
    if isinstance(value, dict):
        value = value.get("display_value")
    return str(value or "").strip()


def same(value, expected):
    return display_value(value).casefold() == expected.casefold()


def get_page(client, query, offset):
    params = {
        "sso": client.functional_sso,
        "table": TABLE,
        "encoded_query": query,
        "offset": offset,
        "limit": PAGE_LIMIT,
        "view_type": "display",
    }
    # The connector supplies and refreshes the Bearer token.
    response = client.get_session().get(
        client.query_url,
        params=params,
        timeout=TIMEOUT_SECONDS,
        allow_redirects=False,
    )
    print(f"GET {TABLE}, offset={offset}: HTTP {response.status_code}")
    if response.status_code != 200:
        print("Allowed methods:", response.headers.get("Allow", "Not supplied"))
        if response.status_code == 403:
            print("Check QA authorization for the table, fields and query.")
        raise ServiceNowError(f"ServiceNow GET failed (HTTP {response.status_code}).")
    body = response.json()
    if not isinstance(body, dict):
        raise ServiceNowError("Unexpected API response: expected a JSON object.")
    rows = body.get("results", body.get("result"))
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ServiceNowError("Expected a list of records in results or result.")
    return body, rows


def next_page_offset(body, rows, offset):
    """Prefer gateway pagination information; otherwise advance by page size."""
    pagination = body.get("pagination")
    if pagination is not None and not isinstance(pagination, dict):
        raise ServiceNowError("Unexpected pagination metadata.")
    metadata = pagination or {}
    if "next_offset" in metadata:
        next_offset = metadata["next_offset"]
    elif "next_offset" in body:
        next_offset = body["next_offset"]
    else:
        if len(rows) < PAGE_LIMIT:
            return None
        next_offset = offset + len(rows)
    if next_offset is None:
        return None
    next_offset = int(next_offset)
    if not rows or next_offset <= offset:
        raise ServiceNowError("Invalid pagination: offset did not advance.")
    return next_offset


def fetch_tickets(client, hours=24):
    query = build_query(hours)
    print("Table:", TABLE)
    print("Encoded query:", query)

    records = []
    seen = set()
    offset = 0

    for page in range(1, MAX_PAGES + 1):
        print(f"\nFetching page {page}")
        body, rows = get_page(client, query, offset)
        print("Records on page:", len(rows))

        for row in rows:
            number = display_value(row.get("number"))
            if not number:
                raise ServiceNowError("Record has no readable request number.")
            if number in seen:
                raise ServiceNowError(
                    "Duplicate record encountered; check gateway pagination."
                )
            seen.add(number)
            records.append(row)

        next_offset = next_page_offset(body, rows, offset)
        if next_offset is None:
            return records
        offset = next_offset

    raise ServiceNowError("Maximum page count reached. No partial snapshot saved.")


def filter_open_requests(records):
    """Recheck the returned display values; do not assume Open's raw numeric code."""
    candidates = []
    for row in records:
        checks = {
            "state": (row.get("state"), OPEN_STATE),
            "assignment_group": (
                row.get("assignment_group.name") or row.get("assignment_group"),
                ASSIGNMENT_GROUP,
            ),
            "cat_item": (
                row.get("cat_item.name") or row.get("cat_item"),
                CATALOG_ITEM,
            ),
            "short_description": (row.get("short_description"), SHORT_DESCRIPTION),
        }

        missing = [name for name, (value, _) in checks.items()
                   if not display_value(value)]
        if missing:
            raise ServiceNowError(
                f"{display_value(row.get('number'))}: missing readable field(s): "
                + ", ".join(missing)
            )

        if all(same(value, expected) for value, expected in checks.values()):
            candidates.append(row)
        else:
            print("Skipping nonmatching request:", display_value(row.get("number")))

    return candidates


def save_json(records, fetched_count, hours):
    """Atomically replace a read-only candidate snapshot after successful retrieval."""
    payload = {
        "table": TABLE,
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
        "encoded_query": build_query(hours),
        "lookback_hours": hours,
        "total_fetched": fetched_count,
        "total_records": len(records),
        "results": records,
    }
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_file = OUTPUT_FILE.with_suffix(".tmp")
    temp_file.write_text(json.dumps(payload, indent=4, ensure_ascii=False),
                         encoding="utf-8")
    temp_file.replace(OUTPUT_FILE)
    print("JSON saved:", OUTPUT_FILE)


def main():
    parser = argparse.ArgumentParser(description="Fetch QA Spotfire migration requests.")
    parser.add_argument("--hours", type=int, default=24, help="Update lookback window")
    args = parser.parse_args()
    if args.hours < 1:
        parser.error("--hours must be positive")

    client = None
    try:
        client = ServiceNowClient()
        records = fetch_tickets(client, args.hours)
        candidates = filter_open_requests(records)
        save_json(candidates, len(records), args.hours)
        print("\nTotal fetched:", len(records))
        print("Matching open migration requests:", len(candidates))
        return 0
    except (ServiceNowError, ValueError, requests.RequestException, OSError) as error:
        # Do not print credentials, tokens or raw HTTP error bodies.
        print("ERROR:", str(error) if isinstance(error, ServiceNowError)
              else type(error).__name__)
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
