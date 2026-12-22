
import argparse
import json
from pathlib import Path

from servicenow_client import ServiceNowClient


# ==================================================
# 1. CONFIGURATION
# ==================================================

TABLE_NAME = "sc_task"

PAGE_SIZE = 100
MAX_PAGES = 100

OUTPUT_DIR = Path(__file__).resolve().parent / "output"

ASSIGNMENT_GROUP = "@Aerospace spotfire ops"

ITEM_NAME = "Spotfire Migration Request"

SHORT_DESCRIPTION = (
    "Spotfire Migration - Non-Vault: Non-Prod to Prod"
)


# ==================================================
# 2. BUILD ENCODED QUERY
# ==================================================

def build_query(hours=24):

    return (
        f"assignment_group.name={ASSIGNMENT_GROUP}"
        f"^request_item.cat_item.name={ITEM_NAME}"
        f"^short_description={SHORT_DESCRIPTION}"
        f"^sys_updated_on>=javascript:gs.hoursAgoStart({hours})"
    )


# ==================================================
# 3. FETCH RECORDS
# ==================================================

def fetch_records(client, query):

    records = []
    offset = 0

    for _ in range(MAX_PAGES):

        session = client.get_session()

        params = {
            "sso": client.functional_sso,
            "table": TABLE_NAME,
            "encoded_query": query,
            "offset": offset,
            "limit": PAGE_SIZE,
            "view_type": "display"
        }

        print("\nFetching ServiceNow records...")
        print("Table:", TABLE_NAME)
        print("Offset:", offset)
        print("Query:", query)

        response = session.get(
            client.query_url,
            params=params,
            timeout=60,
            allow_redirects=False
        )

        print("GET API Status:", response.status_code)

        if response.status_code != 200:

            print(
                "Allowed Methods:",
                response.headers.get("Allow")
            )

            raise RuntimeError(
                f"GET request failed: {response.status_code}"
            )

        data = response.json()

        page = data.get("results")

        if not isinstance(page, list):
            raise RuntimeError(
                "Expected results list in API response"
            )

        records.extend(page)

        pagination = data.get("pagination") or {}
        next_offset = pagination.get("next_offset")

        if next_offset is None:

            if not pagination and len(page) >= PAGE_SIZE:
                raise RuntimeError(
                    "Pagination metadata missing"
                )

            return records

        next_offset = int(next_offset)

        if next_offset <= offset:
            raise RuntimeError(
                "Invalid pagination offset"
            )

        offset = next_offset

    raise RuntimeError("Maximum page limit reached")


# ==================================================
# 4. VALIDATE RETURNED RECORDS
# ==================================================

def validate_records(records):

    eligible = []

    for record in records:

        number = record.get("number")

        state = str(
            record.get("state", "")
        ).strip().lower()

        group = str(
            record.get("assignment_group", "")
        ).strip()

        description = str(
            record.get("short_description", "")
        ).strip()

        if (
            state == "open"
            and group.casefold() == ASSIGNMENT_GROUP.casefold()
            and description == SHORT_DESCRIPTION
        ):
            eligible.append(record)

        else:
            print(f"Skipping ticket: {number}")

    return eligible


# ==================================================
# 5. SAVE JSON OUTPUT
# ==================================================

def save_json(records, filename):

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    file_path = OUTPUT_DIR / filename

    temp_path = file_path.with_suffix(".tmp")

    with open(temp_path, "w", encoding="utf-8") as file:

        json.dump(
            records,
            file,
            indent=4,
            ensure_ascii=False
        )

    temp_path.replace(file_path)

    print("\nJSON saved successfully")
    print("File:", file_path)
    print("Total records:", len(records))


# ==================================================
# 6. MAIN EXECUTION
# ==================================================

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--task")

    parser.add_argument(
        "--hours",
        type=int,
        default=24
    )

    args = parser.parse_args()

    if args.hours < 1:
        parser.error("--hours must be positive")

    client = ServiceNowClient()

    try:

        if args.task:

            import re

            number = args.task.strip().upper()

            if not re.fullmatch(r"SCTASK\d+", number):
                raise RuntimeError("Invalid task number")

            query = f"number={number}"

            records = fetch_records(client, query)

            if (
                len(records) != 1
                or records[0].get("number") != number
            ):
                raise RuntimeError(
                    "Reference ticket not found"
                )

            save_json(
                records,
                "reference_ticket.json"
            )

        else:

            query = build_query(args.hours)

            records = fetch_records(client, query)

            save_json(
                records,
                "raw_tickets.json"
            )

            eligible = validate_records(records)

            save_json(
                eligible,
                "migration_candidates.json"
            )

            print("\nEXECUTION SUMMARY")
            print("=" * 40)
            print("Fetched:", len(records))
            print("Candidates:", len(eligible))

    finally:

        client.close()


if __name__ == "__main__":
    main()








"""
Phase 1: Spotfire Migration Ticket Retrieval

Responsibilities:
    1. Connect through ServiceNowClient
    2. Retrieve Catalog Tasks
    3. Apply business filters
    4. Extract folder paths
    5. Save eligible tickets in JSON

Usage:
    python fetch_migration_tickets.py --task SCTASK00201581

    python fetch_migration_tickets.py

    python fetch_migration_tickets.py --hours 72
"""

import os
import argparse
import json
import re
import sys

from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from servicenow_client import ServiceNowClient


# ==========================================================
# 1. BUSINESS CONFIGURATION
# ==========================================================

TABLE_NAME = "sc_task"

ASSIGNMENT_GROUP = "@Aerospace spotfire ops"

ITEM_NAME = "Spotfire Migration Request"

SHORT_DESCRIPTIONS = [
    "Spotfire Migration - Non-Vault: Non-Prod to Prod"
]

# Populate after inspecting the reference ticket.
STATE_OPEN = os.getenv("SN_OPEN_STATE", "").strip()

APPROVED_STATE = os.getenv(
    "SN_APPROVED_STATE", ""
).strip()

ARRIVAL_FIELD = os.getenv(
    "SN_ARRIVAL_FIELD", ""
).strip()

FOLDER_PATH_FIELDS = [
    name.strip()
    for name in os.getenv(
        "SN_FOLDER_PATH_FIELDS", ""
    ).split(",")
    if name.strip()
]

PAGE_SIZE = 100
MAX_PAGES = 100
TIMEOUT_SECONDS = 60

OUTPUT_DIR = Path(__file__).resolve().parent / "output"

OUTPUT_FILE = OUTPUT_DIR / "migration_tickets.json"


# ==========================================================
# 2. HELPER FUNCTIONS
# ==========================================================

def raw_value(value):

    if isinstance(value, dict):
        return value.get("sys_id", "")

    return value


def display_value(value):

    if isinstance(value, dict):
        return value.get("display_value", "")

    return value


def same(a, b):

    return (
        str(a or "").strip().casefold()
        ==
        str(b or "").strip().casefold()
    )


def parse_datetime(value):

    value = raw_value(value)

    if not value:
        raise RuntimeError(
            "Assignment arrival timestamp is missing"
        )

    parsed = datetime.fromisoformat(
        str(value).replace("Z", "+00:00")
    )

    # Assumes timezone-naive raw API timestamps are UTC.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc)


# ==========================================================
# 3. GENERIC SERVICENOW CUSTOM GET API
# ==========================================================

def get_records(
    client,
    table,
    query,
    fields=None,
    page_size=PAGE_SIZE,
    view_type="both"
):

    rows = []
    offset = 0
    seen_ids = set()

    for page_number in range(MAX_PAGES):

        session = client.get_session()

        params = {
            "sso": client.functional_sso,
            "table": table,
            "encoded_query": query,
            "offset": offset,
            "limit": page_size,
            "view_type": view_type
        }

        if fields:
            params["fields"] = ",".join(fields)

        print(f"\nFetching table: {table}")
        print(f"Page: {page_number + 1}")
        print(f"Offset: {offset}")

        response = session.get(
            client.query_url,
            params=params,
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False
        )

        print("GET API Status:", response.status_code)

        # Refresh rejected token once.
        if response.status_code == 401:

            client.token = None

            session = client.get_session()

            response = session.get(
                client.query_url,
                params=params,
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False
            )

            print(
                "Retry API Status:",
                response.status_code
            )

        if response.status_code != 200:

            print(
                "Allowed Methods:",
                response.headers.get("Allow")
            )

            print(
                "Content Type:",
                response.headers.get("Content-Type")
            )

            raise RuntimeError(
                f"GET request failed: "
                f"HTTP {response.status_code}"
            )

        body = response.json()

        if not isinstance(body, dict):
            raise RuntimeError(
                "Unexpected API response format"
            )

        records = body.get("results")

        if not isinstance(records, list):
            raise RuntimeError(
                "Expected 'results' list in API response"
            )

        for record in records:

            record_id = raw_value(
                record.get("sys_id")
            )

            if record_id:

                if record_id in seen_ids:
                    raise RuntimeError(
                        "Duplicate record detected "
                        "during pagination"
                    )

                seen_ids.add(record_id)

            rows.append(record)

        print("Records on page:", len(records))

        pagination = body.get("pagination")

        if pagination is None:

            if len(records) < page_size:
                return rows

            raise RuntimeError(
                "Pagination metadata missing "
                "from a full page"
            )

        next_offset = pagination.get("next_offset")

        if next_offset is None:
            return rows

        next_offset = int(next_offset)

        if next_offset <= offset:
            raise RuntimeError(
                "Invalid pagination offset"
            )

        offset = next_offset

    raise RuntimeError(
        "Maximum pagination limit reached"
    )


# ==========================================================
# 4. BUILD BUSINESS FILTERS
# ==========================================================

def validate_configuration():

    missing = []

    if not STATE_OPEN:
        missing.append("SN_OPEN_STATE")

    if not APPROVED_STATE:
        missing.append("SN_APPROVED_STATE")

    if not ARRIVAL_FIELD:
        missing.append("SN_ARRIVAL_FIELD")

    if not FOLDER_PATH_FIELDS:
        missing.append("SN_FOLDER_PATH_FIELDS")

    if missing:
        raise RuntimeError(
            "Missing verified configuration: "
            + ", ".join(missing)
        )

    if not re.fullmatch(
        r"[a-zA-Z_][a-zA-Z0-9_]*",
        ARRIVAL_FIELD
    ):
        raise RuntimeError(
            "Invalid assignment arrival field name"
        )


def build_query(cutoff):

    cutoff_string = cutoff.strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    conditions = [

        f"state={STATE_OPEN}",

        f"assignment_group.name={ASSIGNMENT_GROUP}",

        f"request_item.cat_item.name={ITEM_NAME}",

        "short_descriptionIN"
        + ",".join(SHORT_DESCRIPTIONS),

        f"request_item.approval={APPROVED_STATE}",

        f"{ARRIVAL_FIELD}>={cutoff_string}"
    ]

    return "^".join(conditions)


# ==========================================================
# 5. VALIDATE RETURNED RECORDS
# ==========================================================

def check_filters(task, cutoff):

    return {

        "State is Open": same(
            raw_value(task.get("state")),
            STATE_OPEN
        ),

        "Assignment group": same(
            display_value(
                task.get("assignment_group.name")
                or task.get("assignment_group")
            ),
            ASSIGNMENT_GROUP
        ),

        "Catalog item": same(
            display_value(
                task.get("request_item.cat_item.name")
            ),
            ITEM_NAME
        ),

        "Migration description": any(
            same(
                display_value(
                    task.get("short_description")
                ),
                description
            )
            for description in SHORT_DESCRIPTIONS
        ),

        "Request approved": same(
            raw_value(
                task.get("request_item.approval")
            ),
            APPROVED_STATE
        ),

        "Assignment arrival window": (
            cutoff
            <= parse_datetime(task.get(ARRIVAL_FIELD))
            <= datetime.now(timezone.utc)
        )
    }


# ==========================================================
# 6. FETCH ELIGIBLE MIGRATION TICKETS
# ==========================================================

def fetch_tasks(client, hours):

    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(hours=hours)
    )

    query = build_query(cutoff)

    print("\nApplying migration filters...")
    print("Lookback hours:", hours)
    print("Encoded Query:", query)

    tasks = get_records(
        client=client,
        table=TABLE_NAME,
        query=query,
        view_type="both"
    )

    for task in tasks:

        checks = check_filters(task, cutoff)

        failed = [
            name
            for name, passed in checks.items()
            if not passed
        ]

        if failed:

            raise RuntimeError(
                f"Ticket {task.get('number')} "
                f"failed validation: "
                f"{', '.join(failed)}. "
                "Nothing from this run was saved."
            )

    print("\nEligible tickets:", len(tasks))

    return tasks


# ==========================================================
# 7. EXTRACT CATALOG VARIABLES
# ==========================================================

def fetch_form_fields(task):

    variables = task.get("variables")

    if not isinstance(variables, dict):

        raise RuntimeError(
            f"Catalog variables unavailable for "
            f"{task.get('number')}"
        )

    return variables


# ==========================================================
# 8. EXTRACT FOLDER PATHS
# ==========================================================

def find_folder_paths(variables):

    paths = []

    for name, value in variables.items():

        matched = any(
            same(name, field)
            for field in FOLDER_PATH_FIELDS
        )

        if not matched:
            continue

        value = display_value(value)

        if isinstance(value, list):
            values = value

        elif isinstance(value, str):
            values = re.split(r"[\r\n;]+", value)

        else:
            continue

        for path in values:

            if not isinstance(path, str):
                continue

            path = path.strip()

            if path and path not in paths:
                paths.append(path)

    return paths


# ==========================================================
# 9. SAVE RESULTS IN JSON
# ==========================================================

def save(records, output_file=OUTPUT_FILE):

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    temp_file = output_file.with_suffix(".tmp")

    temp_file.write_text(
        json.dumps(
            records,
            indent=4,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )

    temp_file.replace(output_file)

    print("\nJSON saved successfully")
    print("File:", output_file)


# ==========================================================
# 10. INSPECT ONE REFERENCE TICKET
# ==========================================================

def inspect_task(client, number, save_reference=False):

    if not re.fullmatch(r"SCTASK\d+", number):
        raise RuntimeError(
            "Invalid Catalog Task number"
        )

    tasks = get_records(
        client=client,
        table=TABLE_NAME,
        query=f"number={number}",
        page_size=1,
        view_type="both"
    )

    if (
        len(tasks) != 1
        or not same(tasks[0].get("number"), number)
    ):
        raise RuntimeError(
            f"Reference ticket {number} not found "
            "or unexpected records returned"
        )

    task = tasks[0]

    print("\nREFERENCE TICKET")
    print("=" * 50)

    print("Number:", task.get("number"))

    print("State:", task.get("state"))

    print(
        "Assignment Group:",
        task.get("assignment_group")
    )

    print(
        "Short Description:",
        task.get("short_description")
    )

    print(
        "Request Item:",
        task.get("request_item")
    )

    print(
        "Catalog Item:",
        task.get("request_item.cat_item.name")
    )

    print(
        "Approval:",
        task.get("request_item.approval")
    )

    print("\nAVAILABLE RECORD FIELDS")
    print("=" * 50)

    for key in task.keys():
        print(key)

    variables = task.get("variables")

    print("\nAVAILABLE CATALOG VARIABLES")
    print("=" * 50)

    if isinstance(variables, dict):

        for name in variables:
            print(name)

        print(
            "\nConfigured folder paths:",
            find_folder_paths(variables)
        )

    else:
        print("Nested variables object not available")

    if save_reference:

        save(
            task,
            OUTPUT_DIR / "reference_ticket.json"
        )


# ==========================================================
# 11. PROCESS AND STORE MIGRATION TICKETS
# ==========================================================

def run(client, hours):

    validate_configuration()

    if OUTPUT_FILE.exists():

        records = json.loads(
            OUTPUT_FILE.read_text(encoding="utf-8")
        )

        if not isinstance(records, dict):
            raise RuntimeError(
                "Invalid existing JSON store"
            )

    else:
        records = {}

    tasks = fetch_tasks(client, hours)

    added = 0

    for task in tasks:

        number = task.get("number")

        if not number:
            raise RuntimeError(
                "Catalog Task number missing"
            )

        # Preserve tickets already being processed.
        if (
            number in records
            and records[number].get("status")
            != "path_missing"
        ):
            print(f"{number}: Already stored")
            continue

        variables = fetch_form_fields(task)

        paths = find_folder_paths(variables)

        records[number] = {

            "status": (
                "pending" if paths else "path_missing"
            ),

            "folder_paths": paths,

            "migration": display_value(
                task.get("short_description")
            ),

            "assignment_group": display_value(
                task.get("assignment_group")
            ),

            "request_item": display_value(
                task.get("request_item.number")
                or task.get("request_item")
            ),

            "request": display_value(
                task.get("request.number")
            ),

            "approval": raw_value(
                task.get("request_item.approval")
            ),

            "assigned_at_utc": parse_datetime(
                task.get(ARRIVAL_FIELD)
            ).isoformat(),

            "task_sys_id": raw_value(
                task.get("sys_id")
            ),

            "fetched_at_utc": datetime.now(
                timezone.utc
            ).isoformat()
        }

        added += 1

        print(
            f"{number}: "
            f"{len(paths)} folder path(s) found"
        )

    # Save only after the complete retrieval and
    # validation process succeeds.
    save(records)

    print("\nEXECUTION SUMMARY")
    print("=" * 50)

    print("Matching tickets:", len(tasks))
    print("New or updated tickets:", added)
    print("Total stored tickets:", len(records))


# ==========================================================
# 12. MAIN EXECUTION
# ==========================================================

def main():

    parser = argparse.ArgumentParser(
        description="Spotfire Migration Automation"
    )

    parser.add_argument(
        "--task",
        help="Inspect one Catalog Task"
    )

    parser.add_argument(
        "--hours",
        type=int,
        default=24
    )

    parser.add_argument(
        "--save-reference",
        action="store_true",
        help="Save inspected ticket as JSON"
    )

    args = parser.parse_args()

    if args.hours < 1:
        parser.error(
            "--hours must be at least 1"
        )

    if args.save_reference and not args.task:
        parser.error(
            "--save-reference requires --task"
        )

    client = None

    try:

        client = ServiceNowClient()

        if args.task:

            inspect_task(
                client,
                args.task.strip().upper(),
                args.save_reference
            )

        else:

            run(client, args.hours)

    except (
        RuntimeError,
        ValueError,
        requests.RequestException
    ) as error:

        print(
            f"\nERROR: {error}",
            file=sys.stderr
        )

        return 1

    finally:

        if client:
            client.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
