
import requests

from servicenow_connector import ServiceNowClient

client = ServiceNowClient()

try:

    token = client.get_token()

    print("\nQA Endpoint:", client.query_url)

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json"
    }

    tables = [
        "incident",
        "sc_req_item",
        "sc_task"
    ]

    for table in tables:

        print("\n" + "=" * 50)
        print("Testing Table:", table)

        params = {
            "sso": client.functional_sso,
            "table": table,
            "view_type": "display",
            "limit": 1,
            "fields": "number"
        }

        response = requests.get(
            client.query_url,
            headers=headers,
            params=params,
            timeout=120,
            allow_redirects=False
        )

        print("Status Code:", response.status_code)

        if response.status_code == 200:

            print("Table Access: SUCCESS")

        elif response.status_code == 403:

            print("Table Access: FORBIDDEN")

        else:

            print("Request unsuccessful")

        # Inspect locally; mask sensitive data before sharing.
        print("Response Body:", response.text[:1000])

finally:

    client.close()




"""Read-only QA Spotfire migration candidate retrieval.

Use the existing servicenow_connector.py and authorized .env credentials.
python fetch_tickets.py --tasks-only  # isolate the sc_task request
python fetch_tickets.py               # tasks + parent RITMs
python fetch_tickets.py --hours 72
"""

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import requests

from servicenow_connector import ServiceNowClient, ServiceNowError

ASSIGNMENT_GROUP = "@Aerospace spotfire ops"
ITEM_NAME = "Spotfire Migration Request"
SHORT_DESCRIPTION = "Spotfire Migration - Non-Vault: Non-Prod to Prod"
TASK_FIELDS = (
    "number,request_item,request,parent,short_description,state,"
    "assignment_group,assigned_to,opened_by,requested_for,opened_at,sys_updated_on,sys_id"
)
PAGE_LIMIT = 1000
TIMEOUT_SECONDS = 120
MAX_PAGES = 100
RITM_BATCH_SIZE = 100
OUTPUT_DIR = Path(__file__).resolve().parent / "output"


def build_query(hours=24):
    return (
        f"assignment_group.name={ASSIGNMENT_GROUP}"
        f"^request_item.cat_item.name={ITEM_NAME}"
        f"^short_description={SHORT_DESCRIPTION}"
        f"^sys_updated_on>=javascript:gs.hoursAgoStart({hours})"
    )


def val_str(value):
    if isinstance(value, dict):
        value = value.get("display_value") or value.get("value")
    return "" if value is None else str(value).strip()


def same(value, expected):
    return val_str(value).casefold() == expected.casefold()


def fetch_records(client, table, query, fields=""):
    """Mirror the manager's custom API: cursor paging and nested result object."""
    params = {
        "sso": client.functional_sso,
        "table": table,
        "view_type": "display",
        "limit": PAGE_LIMIT,
        "paging": "cursor",
        "cursor_order": "asc",
        "encoded_query": query,
    }
    if fields:
        params["fields"] = fields

    records = []
    seen_cursors = set()
    seen_records = set()

    for page in range(1, MAX_PAGES + 1):
        headers = {
            "Authorization": f"Bearer {client.get_token()}",
            "Accept": "application/json",
        }

        # Use the existing connector's exact configured URL and cached token.
        # Match the manager's standalone GET, but keep TLS verification enabled.
        response = requests.get(
            client.query_url,
            headers=headers,
            params=params,
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
        )

        print(f"GET {table} | page {page} | HTTP {response.status_code}")
        if response.status_code != 200:
            if response.status_code == 403:
                print("Forbidden: check access for this table and the configured FSSO.")
            for name in ("X-Request-ID", "X-Correlation-ID", "Allow"):
                if response.headers.get(name):
                    print(f"{name}: {response.headers[name]}")
            raise ServiceNowError(f"GET {table} failed: HTTP {response.status_code}")

        body = response.json()
        result = body.get("result") if isinstance(body, dict) else None
        if not isinstance(result, dict):
            raise ServiceNowError(f"{table}: expected response.result object.")

        page_rows = result.get("results")
        paging = result.get("pagination")
        if not isinstance(page_rows, list) or not isinstance(paging, dict):
            raise ServiceNowError(f"{table}: missing results or pagination.")
        if not isinstance(paging.get("has_more"), bool):
            raise ServiceNowError(f"{table}: invalid pagination.has_more.")

        for row in page_rows:
            if not isinstance(row, dict):
                raise ServiceNowError(f"{table}: invalid record.")
            identity = val_str(row.get("sys_id")) or val_str(row.get("number"))
            if not identity or identity in seen_records:
                raise ServiceNowError(f"{table}: missing or duplicate record ID.")
            seen_records.add(identity)
            records.append(row)

        print("Records on page:", len(page_rows))
        if not paging["has_more"]:
            return records

        cursor = paging.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise ServiceNowError(f"{table}: missing or repeated next_cursor.")
        seen_cursors.add(cursor)
        params["cursor"] = cursor

    raise ServiceNowError(f"{table}: page safety limit exceeded; no partial output saved.")


def open_tasks(tasks):
    """Apply Open state locally, without assuming a raw numeric state."""
    candidates = []
    for task in tasks:
        if not all(val_str(task.get(k)) for k in
                   ("number", "state", "assignment_group", "short_description")):
            raise ServiceNowError("Task is missing required readable filter fields.")
        if (same(task.get("state"), "Open")
                and same(task.get("assignment_group"), ASSIGNMENT_GROUP)
                and same(task.get("short_description"), SHORT_DESCRIPTION)):
            candidates.append(task)
    return candidates


def parent_ritm(task):
    for field in ("request_item", "parent"):
        number = val_str(task.get(field))
        if re.fullmatch(r"RITM\d+", number, re.IGNORECASE):
            return number.upper()
    return ""


def flatten_variables(record):
    """Read the two variable layouts in the manager's example."""
    variables = record.get("variables")
    if not isinstance(variables, (dict, list)):
        return {}
    flat = {}
    if isinstance(variables, dict):
        entries = variables.items()
    else:
        entries = (("", value) for value in variables)
    for key, value in entries:
        names = [key]
        if isinstance(value, dict):
            names.extend(value.get(name) for name in
                         ("question_text", "label", "name"))
        for name in names:
            if name:
                flat[str(name).strip().casefold()] = val_str(value)
    return flat


def get_ritm_details(client, tasks):
    numbers = sorted({parent_ritm(t) for t in tasks} - {""})
    details = {}
    for i in range(0, len(numbers), RITM_BATCH_SIZE):
        batch = numbers[i:i + RITM_BATCH_SIZE]
        query = "numberIN" + ",".join(batch)
        # Do not restrict fields; catalog variables may be present on RITMs.
        for row in fetch_records(client, "sc_req_item", query):
            number = val_str(row.get("number")).upper()
            if number not in batch or number in details:
                raise ServiceNowError("RITM query returned an unexpected record.")
            details[number] = row
    return details


def configured_fields(name):
    return {part.strip().casefold() for part in os.getenv(name, "").split(",")
            if part.strip()}


def library_paths(flat):
    """Extract only path-like values from relevant variables, never true/false."""
    allowed = configured_fields("SN_FOLDER_PATH_FIELDS")
    paths = []
    for key, value in flat.items():
        if allowed:
            matches = key in allowed
        else:
            matches = ("path" in key and ("library" in key or "dxp" in key
                                          or "spotfire" in key))
        if not matches:
            continue
        for path in re.split(r"[\r\n;]+", value):
            path = path.strip()
            if (path.casefold() in {"true", "false", "yes", "no", ""}
                    or path.startswith(("http://", "https://"))
                    or not ("/" in path or "\\" in path)):
                continue
            if path not in paths:
                paths.append(path)
    return paths


def map_task(task, ritm_map):
    number = parent_ritm(task)
    ritm = ritm_map.get(number, {})
    flat = flatten_variables(ritm)
    paths = library_paths(flat)
    # Never guess approval, Goal ID, or a path from unrelated form fields.
    goals = configured_fields("SN_GOAL_ID_FIELDS") or {"goal id", "goal_id"}
    goal_values = sorted({v for k, v in flat.items() if k in goals and v})
    goal_id = goal_values[0] if len(goal_values) == 1 else ""
    include = next((value for key, value in flat.items()
                    if "spotfire" in key and "object" in key), "")
    item_verified = same(ritm.get("cat_item"), ITEM_NAME)
    return {
        "Ticket_Number": val_str(task.get("number")),
        "Parent_RITM_Number": number,
        "Parent_REQ_Number": val_str(task.get("request")) or val_str(ritm.get("request")),
        "Catalog_Item": val_str(ritm.get("cat_item")),
        "Catalog_Item_Verified": item_verified,
        "Short_Description": val_str(task.get("short_description")),
        "Include_Spotfire_Objects": include,
        "Library_Path_Of_DXP_Dashboard": paths[0] if len(paths) == 1 else "",
        "Folder_Paths": paths,
        "Goal_ID": goal_id,
        "State": val_str(task.get("state")),
        "Approval": val_str(ritm.get("approval")),
        "Assignment_Group": val_str(task.get("assignment_group")),
        "Assigned_To": val_str(task.get("assigned_to")),
        "Opened_By": val_str(task.get("opened_by")) or val_str(ritm.get("opened_by")),
        "Requested_For": val_str(task.get("requested_for")) or val_str(ritm.get("requested_for")),
        "Opened_At": val_str(task.get("opened_at")),
        "Updated_On": val_str(task.get("sys_updated_on")),
        "Sys_ID": val_str(task.get("sys_id")),
        "Status": "candidate_only",
        "Validation_Issues": [
            message for condition, message in [
                (not ritm, "Parent RITM details unavailable"),
                (not item_verified, "Catalog item not verified"),
                (not paths, "DXP library path missing or unrecognized"),
                (len(paths) > 1, "Multiple paths require review"),
                (not goal_id, "Goal ID unavailable"),
                (not same(ritm.get("approval"), "Approved"), "Approval not verified"),
            ] if condition
        ],
    }


def save_json(filename, payload):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / filename
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)
    print("JSON saved:", path)


def main():
    parser = argparse.ArgumentParser(description="Retrieve QA migration candidates.")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--tasks-only", action="store_true",
                        help="Test sc_task independently; skip RITM enrichment.")
    args = parser.parse_args()
    if args.hours < 1:
        parser.error("--hours must be positive")
    client = None
    try:
        client = ServiceNowClient()
        query = build_query(args.hours)
        print("STEP 1: Fetch Catalog Tasks (sc_task)")
        tasks = fetch_records(client, "sc_task", query, TASK_FIELDS)
        print("Catalog Tasks returned:", len(tasks))
        candidates = open_tasks(tasks)
        print("Matching Open Tasks:", len(candidates))

        snapshot = {
            "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
            "encoded_query": query,
            "total_fetched": len(tasks),
            "total_records": len(candidates),
        }
        if args.tasks_only:
            snapshot["results"] = candidates
            save_json("catalog_tasks.json", snapshot)
            return 0

        print("\nSTEP 2: Fetch parent RITMs (sc_req_item)")
        ritms = get_ritm_details(client, candidates)
        print("Parent RITMs returned:", len(ritms))
        snapshot["results"] = [map_task(task, ritms) for task in candidates]
        snapshot["total_ritms"] = len(ritms)
        save_json("migration_tickets.json", snapshot)
        print("Candidate snapshot only; no migration triggered.")
        return 0
    except requests.exceptions.SSLError:
        print("ERROR: TLS certificate validation failed. Use the approved corporate CA.")
    except (ServiceNowError, ValueError, OSError, requests.RequestException) as error:
        print("ERROR:", str(error) if isinstance(error, ServiceNowError)
              else type(error).__name__)
    finally:
        if client is not None:
            client.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
