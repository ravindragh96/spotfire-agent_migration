"""Phase 1: fetch Spotfire migration tickets from ServiceNow and store folder paths.

Setup
    pip install requests python-dotenv
    Keep servicenow_client.py and the .env file in this folder.

Usage
    python fetch_migration_tickets.py --task SCTASK00201581   # check one ticket, save nothing
    python fetch_migration_tickets.py                         # fetch the last 24 hours and save
    python fetch_migration_tickets.py --hours 72              # catch up after downtime
"""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from servicenow_client import ServiceNowClient

# ---------------------------------------------------------------- settings
ASSIGNMENT_GROUP = "@Aerospace spotfire ops"
ITEM_NAME = "Spotfire Migration Request"
STATE_OPEN = "1"  # ServiceNow's standard value for "Open" on catalog tasks
SHORT_DESCRIPTIONS = [
    "Spotfire Migration - Non-Vault: Non-Prod to Prod",
]

# Internal name(s) or on-screen label(s) of the form field(s) holding the folder
# path. Run with --task to list every field on a ticket, then fill this in.
FOLDER_PATH_FIELDS = []

OUTPUT_FILE = Path(__file__).with_name("migration_tickets.json")
# -------------------------------------------------------------------------

TASK_FIELDS = [
    "sys_id", "number", "state", "short_description", "sys_created_on",
    "assignment_group.name", "request.number", "request_item",
    "request_item.number", "request_item.cat_item.name",
    "request_item.approval", "opened_by.name",
]


def same(a, b):
    return (a or "").strip().lower() == (b or "").strip().lower()


def created_at(task):
    """The Table API returns raw date values in UTC."""
    return datetime.strptime(task["sys_created_on"], "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc)


def check_filters(task):
    """ServiceNow can silently ignore a bad filter and return extra tickets,
    so every condition is checked again here."""
    return {
        "state is Open": task.get("state") == STATE_OPEN,
        "assignment group": same(task.get("assignment_group.name"), ASSIGNMENT_GROUP),
        "item": same(task.get("request_item.cat_item.name"), ITEM_NAME),
        "short description": any(same(task.get("short_description"), s)
                                 for s in SHORT_DESCRIPTIONS),
    }


def fetch_tasks(client, hours):
    query = "^".join([
        f"state={STATE_OPEN}",
        f"assignment_group.name={ASSIGNMENT_GROUP}",
        f"request_item.cat_item.name={ITEM_NAME}",
        f"short_descriptionIN{','.join(SHORT_DESCRIPTIONS)}",
        f"sys_created_on>=javascript:gs.hoursAgoStart({hours})",
    ])
    tasks = client.get_records("sc_task", query, TASK_FIELDS)
    for task in tasks:
        failed = [name for name, ok in check_filters(task).items() if not ok]
        if failed:
            raise RuntimeError(f"{task.get('number')} came back but does not match: "
                               f"{', '.join(failed)}. Nothing was saved. The login may "
                               "not be able to read those fields.")
    # hoursAgoStart rounds down to the hour, so trim to the exact window.
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    return [t for t in tasks if created_at(t) >= cutoff]


def fetch_form_fields(client, ritm_sys_id):
    """Return the request's form fields as a list of name, label and value."""
    if not ritm_sys_id:
        raise RuntimeError("Ticket has no readable request item.")
    prefix = "sc_item_option.item_option_new"
    single = client.get_records("sc_item_option_mtom", f"request_item={ritm_sys_id}",
        [f"{prefix}.name", f"{prefix}.question_text", "sc_item_option.value"])
    fields = [{"name": r.get(f"{prefix}.name", ""),
               "label": r.get(f"{prefix}.question_text", ""),
               "value": r.get("sc_item_option.value", "")} for r in single]
    # Fields laid out as a table on the form are stored separately.
    try:
        grid = client.get_records("sc_multi_row_question_answer", f"parent_id={ritm_sys_id}",
            ["item_option_new.name", "item_option_new.question_text", "value"])
    except RuntimeError as error:
        print(f"WARNING: could not read table-style form fields: {error}", file=sys.stderr)
        grid = []
    fields += [{"name": r.get("item_option_new.name", ""),
                "label": r.get("item_option_new.question_text", ""),
                "value": r.get("value", "")} for r in grid]
    return fields


def find_folder_paths(fields):
    paths = []
    for field in fields:
        if any(same(field["name"], f) or same(field["label"], f) for f in FOLDER_PATH_FIELDS):
            for path in re.split(r"[\r\n;]+", field["value"] or ""):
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
    tasks = client.get_records("sc_task", f"number={number}", TASK_FIELDS)
    if len(tasks) != 1 or tasks[0].get("number") != number:
        raise RuntimeError(f"{number} was not found, or this login cannot see it.")
    task = tasks[0]
    print(f"{number}  created {task['sys_created_on']} UTC\n\nFilters:")
    for name, ok in check_filters(task).items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print("\nForm fields (name | label | value):")
    fields = fetch_form_fields(client, task.get("request_item"))
    for f in fields:
        if f["value"]:
            print(f"  {f['name']} | {f['label']} | {f['value']}")
    print(f"\nFolder paths found: {find_folder_paths(fields) or 'none'}")


def run(client, hours):
    if not FOLDER_PATH_FIELDS:
        raise RuntimeError("FOLDER_PATH_FIELDS is empty. Run with --task <number> to see "
                           "the field names, then fill it in at the top of this script.")
    records = json.loads(OUTPUT_FILE.read_text(encoding="utf-8")) if OUTPUT_FILE.exists() else {}
    tasks = fetch_tasks(client, hours)
    added = 0
    for task in tasks:
        number = task["number"]
        # Leave tickets that phase 2 may already be working on; retry missing paths.
        if number in records and records[number]["status"] != "path_missing":
            continue
        fields = fetch_form_fields(client, task.get("request_item"))
        paths = find_folder_paths(fields)
        records[number] = {
            "status": "pending" if paths else "path_missing",
            "folder_paths": paths,
            "migration": task["short_description"],
            "request_item": task.get("request_item.number"),
            "request": task.get("request.number"),
            "approval": task.get("request_item.approval"),
            "opened_by": task.get("opened_by.name"),
            "created_utc": task["sys_created_on"],
            "task_sys_id": task["sys_id"],
            "form_fields": fields,
        }
        save(records)
        added += 1
        print(f"{number}: {', '.join(paths) or 'NO FOLDER PATH FOUND'}")
    print(f"{len(tasks)} matching ticket(s), {added} saved to {OUTPUT_FILE.name}")


def main():
    parser = argparse.ArgumentParser(description="Fetch Spotfire migration tickets.")
    parser.add_argument("--task", help="check one ticket without saving anything")
    parser.add_argument("--hours", type=int, default=24, help="how far back to look")
    args = parser.parse_args()
    if args.hours < 1:
        parser.error("--hours must be at least 1")

    try:
        client = ServiceNowClient()
        if args.task:
            inspect_task(client, args.task.strip().upper())
        else:
            run(client, args.hours)
    except (RuntimeError, ValueError, requests.RequestException) as error:
        sys.exit(f"ERROR: {error}")


if __name__ == "__main__":
    main()
