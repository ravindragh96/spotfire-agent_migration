
import json
import argparse
import re
import requests

from pathlib import Path

from servicenow_client import (
    get_token,
    QUERY_URL,
    FUNCTIONAL_SSO
)


# ==========================================================
# CONFIGURATION
# ==========================================================

ASSIGNMENT_GROUP = "@Aerospace spotfire ops"

ITEM_NAME = "Spotfire Migration Request"

SHORT_DESCRIPTION = (
    "Spotfire Migration - Non-Vault: Non-Prod to Prod"
)

REFERENCE_TASK = "SCTASK00201581"

PAGE_LIMIT = 100
MAX_PAGES = 100

OUTPUT_DIR = Path(__file__).resolve().parent / "output"


# ==========================================================
# GENERIC GET REQUEST
# ==========================================================

def fetch_records(
    token,
    table,
    encoded_query,
    fields=None,
    limit=100,
    offset=0
):

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json"
    }

    params = {
        "sso": FUNCTIONAL_SSO,
        "table": table,
        "encoded_query": encoded_query,
        "offset": offset,
        "limit": limit,
        "view_type": "display"
    }

    if fields:
        params["fields"] = ",".join(fields)

    response = requests.get(
        url=QUERY_URL,
        headers=headers,
        params=params,
        timeout=60,
        allow_redirects=False
    )

    print("\nTable:", table)
    print("Encoded Query:", encoded_query)
    print("ServiceNow API Status:", response.status_code)
    print("Endpoint:", QUERY_URL)
    print("Allowed Methods:", response.headers.get("Allow"))

    if response.status_code != 200:

        if response.status_code == 403:
            print(
                "Access forbidden. Verify gateway "
                "permissions and table access."
            )

        raise RuntimeError(
            f"GET request failed: HTTP {response.status_code}"
        )

    print("ServiceNow QA request successful")

    data = response.json()

    if not isinstance(data.get("results"), list):
        raise RuntimeError(
            "Expected results list in API response"
        )

    return data


# ==========================================================
# TEST 1: EXISTING WORKING TABLE
# ==========================================================

def test_request_item(token):

    return fetch_records(
        token=token,
        table="sc_req_item",
        encoded_query=(
            f"assignment_group.name={ASSIGNMENT_GROUP}"
        ),
        limit=1
    )


# ==========================================================
# TEST 2: FETCH REFERENCE CATALOG TASK
# ==========================================================

def fetch_reference_task(token, number):

    data = fetch_records(
        token=token,
        table="sc_task",
        encoded_query=f"number={number}",
        limit=1
    )

    records = data["results"]

    if len(records) != 1:
        raise RuntimeError("Reference ticket not found")

    if records[0].get("number") != number:
        raise RuntimeError("Unexpected ticket returned")

    return data


# ==========================================================
# BUILD KUSHAL'S MIGRATION FILTER
# ==========================================================

def build_migration_query(hours=24):

    return (
        f"assignment_group.name={ASSIGNMENT_GROUP}"
        f"^request_item.cat_item.name={ITEM_NAME}"
        f"^short_description={SHORT_DESCRIPTION}"
        f"^sys_updated_on>=javascript:gs.hoursAgoStart({hours})"
    )


# ==========================================================
# FETCH ALL MIGRATION CANDIDATES
# ==========================================================

def fetch_migration_tickets(token, hours=24):

    query = build_migration_query(hours)

    all_records = []
    offset = 0

    for page in range(MAX_PAGES):

        print(f"\nFetching page {page + 1}")

        data = fetch_records(
            token=token,
            table="sc_task",
            encoded_query=query,
            limit=PAGE_LIMIT,
            offset=offset
        )

        records = data["results"]

        all_records.extend(records)

        pagination = data.get("pagination") or {}

        next_offset = pagination.get("next_offset")

        if next_offset is None:

            if not pagination and len(records) >= PAGE_LIMIT:
                raise RuntimeError(
                    "Pagination metadata missing"
                )

            break

        next_offset = int(next_offset)

        if next_offset <= offset:
            raise RuntimeError("Invalid pagination offset")

        offset = next_offset

    else:
        raise RuntimeError("Maximum page limit reached")

    # Validate Open state, group and migration description.
    eligible = []

    for record in all_records:

        state = str(
            record.get("state", "")
        ).strip().casefold()

        group = str(
            record.get("assignment_group", "")
        ).strip().casefold()

        description = str(
            record.get("short_description", "")
        ).strip()

        if (
            state == "open"
            and group == ASSIGNMENT_GROUP.casefold()
            and description == SHORT_DESCRIPTION
        ):
            eligible.append(record)

    return {
        "table": "sc_task",
        "encoded_query": query,
        "total_fetched": len(all_records),
        "total_candidates": len(eligible),
        "results": eligible
    }


# ==========================================================
# SAVE RESULTS IN JSON
# ==========================================================

def save_json(data, filename):

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    file_path = OUTPUT_DIR / filename
    temp_path = file_path.with_suffix(".tmp")

    with open(
        temp_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )

    temp_path.replace(file_path)

    print("\nJSON saved successfully")
    print("File:", file_path)


# ==========================================================
# MAIN EXECUTION
# ==========================================================

def main():

    parser = argparse.ArgumentParser()

    mode = parser.add_mutually_exclusive_group()

    mode.add_argument(
        "--test",
        action="store_true"
    )

    mode.add_argument("--task")

    parser.add_argument(
        "--hours",
        type=int,
        default=24
    )

    args = parser.parse_args()

    if args.hours < 1:
        parser.error("--hours must be positive")

    if args.task:
        args.task = args.task.strip().upper()

        if not re.fullmatch(r"SCTASK\d+", args.task):
            parser.error("Invalid Catalog Task number")

    try:

        print("=" * 50)
        print("STEP 1: OAuth Authentication")
        print("=" * 50)

        token = get_token()

        print("\n" + "=" * 50)
        print("STEP 2: ServiceNow Record Retrieval")
        print("=" * 50)

        if args.test:

            result = test_request_item(token)

            save_json(
                result,
                "request_item_test.json"
            )

        elif args.task:

            result = fetch_reference_task(
                token,
                args.task
            )

            save_json(
                result,
                "reference_ticket.json"
            )

        else:

            result = fetch_migration_tickets(
                token,
                args.hours
            )

            save_json(
                result,
                "migration_tickets.json"
            )

        print(
            "\nTotal records:",
            len(result.get("results", []))
        )

        print("Execution completed successfully")

    except Exception as error:

        print("\nExecution failed:", error)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
