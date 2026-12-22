"""Phase 1: fetch Spotfire migration tickets from ServiceNow and store folder paths.

Setup
    pip install requests python-dotenv
    Keep servicenow_connector.py and the .env file in this folder.

Usage
    python fetch_migration_tickets.py --task SCTASK00201581   # check one ticket, save nothing
    python fetch_migration_tickets.py                         # fetch the last 24 hours and save
    python fetch_migration_tickets.py --hours 72              # catch up after downtime
"""
import argparse
import json
import re
import sys
from pathlib import Path

import requests

from servicenow_connector import ServiceNowClient, ServiceNowError

# ---------------------------------------------------------------- settings
ASSIGNMENT_GROUP = "@Aerospace spotfire ops"
ITEM_NAME = "Spotfire Migration Request"
SHORT_DESCRIPTION = "Spotfire Migration - Non-Vault: Non-Prod to Prod"

ENCODED_QUERY = (
    "state=1"  # Open
    f"^assignment_group.name={ASSIGNMENT_GROUP}"
    f"^request_item.cat_item.name={ITEM_NAME}"
    f"^short_description={SHORT_DESCRIPTION}"
    "^sys_updated_on>=javascript:gs.hoursAgoStart({hours})"
)

TASK_FIELDS = (
    "number,request_item,request,parent,short_description,state,"
    "assignment_group,assigned_to,opened_by,requested_for,opened_at,sys_updated_on,sys_id"
)

# Name(s) or on-screen label(s) of the form field(s) holding the folder path.
# Run with --task to list every field on a ticket, then fill this in.
FOLDER_PATH_FIELDS = []

OUTPUT_FILE = Path(__file__).with_name("migration_tickets.json")
RITMS_PER_CALL = 50
QUERY_TIMEOUT_SECONDS = 120
# -------------------------------------------------------------------------


def fetch_records(client, table, query, fields=""):
    """Read every matching row of a table through the gateway."""
    params = {
        "sso": client.functional_sso,
        "table": table,
        "view_type": "display",
        "limit": 1000,
        "paging": "cursor",
        "cursor_order": "asc",
        "encoded_query": query,
    }
    if fields:
        params["fields"] = fields

    records = []
    while True:
        # get_session() renews the token when it is about to expire.
        resp = client.get_session().get(client.query_url, params=params,
                                        timeout=QUERY_TIMEOUT_SECONDS)
        if resp.status_code != 200:
            raise ServiceNowError(f"Query on table '{table}' failed (HTTP {resp.status_code}). "
                                  f"Server said: {resp.text[:500].strip() or '(nothing)'}")
        body = resp.json()
        result = body.get("result") if isinstance(body, dict) else None
        if not isinstance(result, dict) or not isinstance(result.get("results"), list):
            raise ServiceNowError(f"Unexpected reply for '{table}': {resp.text[:500]}")
        records.extend(result["results"])
        paging = result.get("pagination") or {}
        cursor = paging.get("next_cursor")
        if not paging.get("has_more") or not cursor:
            return records
        if cursor == params.get("cursor"):
            raise ServiceNowError(f"Paging is stuck on table '{table}'.")
        params["cursor"] = cursor


def val_str(v):
    if isinstance(v, dict):
        return str(v.get("display_value") or v.get("value") or "")
    return "" if v is None else str(v)


def same(a, b):
    return (a or "").strip().lower() == (b or "").strip().lower()


def check_filters(task):
    """A bad filter can be silently ignored and return extra tickets, so the
    conditions are checked again here."""
    return {
        "state is Open": val_str(task.get("state")).strip().lower() in ("open", "1"),
        "assignment group": same(val_str(task.get("assignment_group")), ASSIGNMENT_GROUP),
        "short description": same(val_str(task.get("short_description")), SHORT_DESCRIPTION),
    }


def parse_variables(raw_vars):
    """Turn form fields into a list of name, label and value, whether the API
    sends them as {name: value} or as a list of field objects."""
    if isinstance(raw_vars, dict):
        fields = []
        for name, v in raw_vars.items():
            label = v.get("label") or v.get("question_text") or "" if isinstance(v, dict) else ""
            fields.append({"name": name, "label": val_str(label), "value": val_str(v)})
        return fields
    if not isinstance(raw_vars, list):
        return []
    fields = []
    for v in raw_vars:
        if isinstance(v, dict):
            fields.append({
                "name": val_str(v.get("name")),
                "label": val_str(v.get("label") or v.get("question_text")),
                "value": val_str(v),
            })
    return fields


def get_ritm_details(client, ritm_numbers):
    ritms = sorted({r for r in ritm_numbers if r})
    details = {}
    for start in range(0, len(ritms), RITMS_PER_CALL):
        chunk = ritms[start:start + RITMS_PER_CALL]
        # Leave fields empty on RITM so the API returns standard fields + catalog variables
        rows = fetch_records(client, "sc_req_item", f"numberIN{','.join(chunk)}")
        for rec in rows:
            num = val_str(rec.get("number"))
            raw_vars = rec.get("variables") or rec
            details[num] = {
                "item": val_str(rec.get("cat_item")),
                "approval": val_str(rec.get("approval")),
                "fields": parse_variables(raw_vars),
            }
    return details


def find_folder_paths(fields):
    paths = []
    for field in fields:
        if any(same(field["name"], f) or same(field["label"], f) for f in FOLDER_PATH_FIELDS):
            for path in re.split(r"[\r\n;]+", field["value"]):
                if path.strip() and path.strip() not in paths:
                    paths.append(path.strip())
    return paths


def save(records):
    """Write to a temporary file first so a crash cannot corrupt the store."""
    temp = OUTPUT_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(OUTPUT_FILE)


def inspect_task(client, number):
    if not re.fullmatch(r"SCTASK\d+", number):
        raise RuntimeError("Task number should look like SCTASK00201581.")
    tasks = fetch_records(client, "sc_task", f"number={number}", TASK_FIELDS)
    if len(tasks) != 1 or val_str(tasks[0].get("number")) != number:
        raise RuntimeError(f"{number} was not found, or this login cannot see it.")
    task = tasks[0]
    ritm = val_str(task.get("request_item"))
    detail = get_ritm_details(client, [ritm]).get(ritm)
    if not detail:
        raise RuntimeError(f"Request item '{ritm}' of {number} could not be read.")
    print(f"{number}  updated {val_str(task.get('sys_updated_on'))}\n\nFilters:")
    results = {**check_filters(task), "item": same(detail["item"], ITEM_NAME)}
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print("\nForm fields (name | label | value):")
    for f in detail["fields"]:
        if f["value"]:
            print(f"  {f['name']} | {f['label']} | {f['value']}")
    print(f"\nFolder paths found: {find_folder_paths(detail['fields']) or 'none'}")


def run(client, hours):
    if not FOLDER_PATH_FIELDS:
        raise RuntimeError("FOLDER_PATH_FIELDS is empty. Run with --task <number> to see "
                           "the field names, then fill it in at the top of this script.")
    records = json.loads(OUTPUT_FILE.read_text(encoding="utf-8")) if OUTPUT_FILE.exists() else {}
    tasks = fetch_records(client, "sc_task", ENCODED_QUERY.format(hours=hours), TASK_FIELDS)
    for task in tasks:
        failed = [name for name, ok in check_filters(task).items() if not ok]
        if failed:
            raise RuntimeError(f"{val_str(task.get('number'))} came back but does not match: "
                               f"{', '.join(failed)}. Nothing was saved.")

    # Leave tickets that phase 2 may already be working on; retry missing paths.
    todo = [t for t in tasks
            if records.get(val_str(t.get("number")), {}).get("status", "path_missing")
            == "path_missing"]
    details = get_ritm_details(client, [val_str(t.get("request_item")) for t in todo])
    for task in todo:
        number, ritm = val_str(task.get("number")), val_str(task.get("request_item"))
        detail = details.get(ritm, {"item": "", "approval": "", "fields": []})
        paths = find_folder_paths(detail["fields"])
        records[number] = {
            "status": "pending" if paths else "path_missing",
            "folder_paths": paths,
            "migration": val_str(task.get("short_description")),
            "request_item": ritm,
            "request": val_str(task.get("request")),
            "approval": detail["approval"],
            "opened_by": val_str(task.get("opened_by")),
            "opened_at": val_str(task.get("opened_at")),
            "task_sys_id": val_str(task.get("sys_id")),
            "form_fields": detail["fields"],
        }
        print(f"{number}: {', '.join(paths) or 'NO FOLDER PATH FOUND'}")
    if todo:
        save(records)
    print(f"{len(tasks)} matching ticket(s), {len(todo)} saved to {OUTPUT_FILE.name}")


def main():
    parser = argparse.ArgumentParser(description="Fetch Spotfire migration tickets.")
    parser.add_argument("--task", help="check one ticket without saving anything")
    parser.add_argument("--hours", type=int, default=24, help="how far back to look")
    args = parser.parse_args()
    if args.hours < 1:
        parser.error("--hours must be at least 1")
    client = None
    try:
        client = ServiceNowClient()
        if args.task:
            inspect_task(client, args.task.strip().upper())
        else:
            run(client, args.hours)
    except (RuntimeError, ValueError, requests.RequestException) as error:
        sys.exit(f"ERROR: {error}")
    finally:
        if client:
            client.close()


if __name__ == "__main__":
    main()
