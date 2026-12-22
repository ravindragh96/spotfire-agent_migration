"""Fetch Spotfire migration tickets from ServiceNow and save them to JSON.

    python fetch_migration_tickets.py --task SCTASK00201581   # check one ticket, save nothing
    python fetch_migration_tickets.py                         # all migration tickets, save to JSON
    python fetch_migration_tickets.py --hours 24              # only those updated in the last 24 hours

.env needs: SN_CLIENT_ID, SN_CLIENT_SECRET, SN_FUNCTIONAL_SSO
"""
import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

# ==========================================================
# CONNECTION CONFIGURATION
# ==========================================================

TOKEN_URL = "https://stageauth.sso.geaerospace.com/fss/as/token.oauth2"
QUERY_URL = "https://api-ext.stage.apps.geaerospace.com/aerospace/servicenowqa/v1/custom_get_requests/query"

CLIENT_ID = os.getenv("SN_CLIENT_ID")
CLIENT_SECRET = os.getenv("SN_CLIENT_SECRET")
FUNCTIONAL_SSO = os.getenv("SN_FUNCTIONAL_SSO")

# ==========================================================
# TICKET FILTERS
# ==========================================================

ASSIGNMENT_GROUP = "@Aerospace spotfire ops"
ITEM_NAME = "Spotfire Migration Request"
SHORT_DESCRIPTION = "Spotfire Migration - Non-Vault: Non-Prod to Prod"

ENCODED_QUERY = (
    f"assignment_group.name={ASSIGNMENT_GROUP}"
    f"^request_item.cat_item.name={ITEM_NAME}"
    f"^short_description={SHORT_DESCRIPTION}"
)

TASK_FIELDS = (
    "number,request_item,request,short_description,state,"
    "assignment_group,assigned_to,opened_by,requested_for,opened_at,sys_updated_on,sys_id"
)

# Form fields to save: output name -> name or on-screen label on the form.
# Capitals, spaces and underscores do not matter.
FORM_FIELDS = {
    "Include_Spotfire_Objects": "Include Spotfire Objects",
    "Library_Path_Of_DXP_Dashboard": "Library Path Of DXP Dashboard",
}

# Name or label of the form field holding the real folder path (text like
# /Folder/Report). Run with --task to find it. Saved as "Folder_Path".
FOLDER_PATH_FIELD = ""

OUTPUT_FILE = Path(__file__).with_name("spotfire_migration_tickets.json")
PAGE_SIZE = 100
RITMS_PER_CALL = 50

# ==========================================================
# STEP 1: GENERATE ACCESS TOKEN
# ==========================================================


def get_token():

    response = requests.post(
        TOKEN_URL,
        params={"grant_type": "client_credentials", "scope": "api"},
        auth=(CLIENT_ID, CLIENT_SECRET),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded"
        },
        timeout=30,
        allow_redirects=False
    )

    print("Token API Status:", response.status_code)

    if response.status_code != 200:
        raise RuntimeError(
            f"Token generation failed: {response.status_code} {response.text[:500]}"
        )

    token = response.json().get("access_token")

    if not token:
        raise RuntimeError("Access token not found")

    print("Access token generated successfully")

    return token


# ==========================================================
# STEP 2: FETCH RECORDS FROM ANY TABLE
# ==========================================================


def val_str(v):
    if isinstance(v, dict):
        return str(v.get("display_value") or v.get("value") or "")
    return "" if v is None else str(v)


def fetch_records(token, table, query, fields=""):
    """Read every matching record, page by page."""

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json"
    }

    records, seen, offset = [], set(), 0

    while True:

        params = {
            "sso": FUNCTIONAL_SSO,
            "table": table,
            "encoded_query": query,
            "offset": offset,
            "limit": PAGE_SIZE,
            "view_type": "display",
        }
        if fields:
            params["fields"] = fields

        response = requests.get(
            url=QUERY_URL,
            headers=headers,
            params=params,
            timeout=60,
            allow_redirects=False
        )

        print(f"ServiceNow API Status ({table}):", response.status_code)

        if response.status_code != 200:
            raise RuntimeError(
                f"GET on table '{table}' failed: {response.status_code}, "
                f"allowed methods: {response.headers.get('Allow')}, "
                f"server said: {response.text[:500]}"
            )

        # Records may be at the top level or inside "result".
        body = response.json()
        if isinstance(body, dict) and "results" not in body:
            body = body.get("result")
        page = body.get("results") if isinstance(body, dict) else body
        if not isinstance(page, list):
            raise RuntimeError(f"Unexpected reply for '{table}': {response.text[:500]}")

        new = []
        for rec in page:
            key = val_str(rec.get("number")) or json.dumps(rec, sort_keys=True)
            if key not in seen:
                seen.add(key)
                new.append(rec)
        records.extend(new)

        paging = body.get("pagination") if isinstance(body, dict) else None
        if not new or (isinstance(paging, dict) and paging.get("has_more") is False):
            if page and not new and len(page) >= PAGE_SIZE:
                raise RuntimeError(f"Paging is not working on '{table}'; records may be missing.")
            return records

        offset += len(page)


# ==========================================================
# STEP 3: READ FORM FIELDS AND FOLDER PATH
# ==========================================================


def same(a, b):
    return (a or "").strip().lower() == (b or "").strip().lower()


def simplify(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def parse_variables(raw, name=""):
    """Turn form fields into a list of name, label and value, including nested ones."""
    if isinstance(raw, dict):
        if "value" in raw or "display_value" in raw:
            return [{
                "name": val_str(raw.get("name")) or name,
                "label": val_str(raw.get("label") or raw.get("question_text")),
                "value": val_str(raw),
            }]
        return [f for key, v in raw.items() for f in parse_variables(v, key)]
    if isinstance(raw, list):
        return [f for v in raw for f in parse_variables(v, name)]
    return [{"name": name, "label": "", "value": val_str(raw)}]


def form_value(fields, wanted):
    """Value of the field whose name or label matches; joined if there are several."""
    if not wanted:
        return ""
    values = []
    for f in fields:
        name = re.sub(r"^variables\.", "", f["name"])
        if simplify(wanted) in (simplify(name), simplify(f["label"])):
            if f["value"] and f["value"] not in values:
                values.append(f["value"])
    return "; ".join(values)


def get_ritm_details(token, ritm_numbers):
    ritms = sorted({r for r in ritm_numbers if r})
    details = {}
    for start in range(0, len(ritms), RITMS_PER_CALL):
        chunk = ritms[start:start + RITMS_PER_CALL]
        # No "fields" here, so the API returns standard fields + form fields
        for rec in fetch_records(token, "sc_req_item", f"numberIN{','.join(chunk)}"):
            details[val_str(rec.get("number"))] = {
                "item": val_str(rec.get("cat_item")),
                "requested_for": val_str(rec.get("requested_for")),
                "fields": parse_variables(rec.get("variables") or rec),
            }
    return details


def check_filters(task):
    """Check the conditions again, in case the API ignored a filter."""
    return {
        "assignment group": same(val_str(task.get("assignment_group")), ASSIGNMENT_GROUP),
        "short description": same(val_str(task.get("short_description")), SHORT_DESCRIPTION),
    }


# ==========================================================
# STEP 4: SAVE TO JSON
# ==========================================================


def build_record(task, detail):
    """One ticket in the agreed output format."""
    fields = detail["fields"]
    record = {
        "Ticket_Number": val_str(task.get("number")),
        "Parent_RITM_Number": val_str(task.get("request_item")),
        "Parent_REQ_Number": val_str(task.get("request")),
        "Catalog_Item": detail["item"],
        "Short_Description": val_str(task.get("short_description")),
    }
    for output_name, form_name in FORM_FIELDS.items():
        record[output_name] = form_value(fields, form_name)
    record["Folder_Path"] = form_value(fields, FOLDER_PATH_FIELD)
    record.update({
        "State": val_str(task.get("state")),
        "Assignment_Group": val_str(task.get("assignment_group")),
        "Assigned_To": val_str(task.get("assigned_to")),
        "Opened_By": val_str(task.get("opened_by")),
        "Requested_For": val_str(task.get("requested_for")) or detail["requested_for"],
        "Opened_At": val_str(task.get("opened_at")),
        "Updated_On": val_str(task.get("sys_updated_on")),
        "Sys_ID": val_str(task.get("sys_id")),
    })
    return record


def save(records):
    # Write to a temporary file first so a crash cannot corrupt the saved data.
    temp = OUTPUT_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(OUTPUT_FILE)


def get_records_for(token, tasks):
    """Return (record, form fields, filter results) for each task."""
    details = get_ritm_details(token, [val_str(t.get("request_item")) for t in tasks])
    output = []
    for task in tasks:
        ritm = val_str(task.get("request_item"))
        if ritm not in details:
            raise RuntimeError(f"Request item '{ritm}' of {val_str(task.get('number'))} "
                               "could not be read. Nothing was saved.")
        detail = details[ritm]
        filters = {**check_filters(task), "item": same(detail["item"], ITEM_NAME)}
        output.append((build_record(task, detail), detail["fields"], filters))
    return output


def fetch_and_save(token, hours):

    query = ENCODED_QUERY
    if hours:
        query += f"^sys_updated_on>=javascript:gs.hoursAgoStart({hours})"
    tasks = fetch_records(token, "sc_task", query, TASK_FIELDS)
    results = get_records_for(token, tasks)

    for record, _, filters in results:
        failed = [name for name, ok in filters.items() if not ok]
        if failed:
            raise RuntimeError(f"{record['Ticket_Number']} came back but does not match: "
                               f"{', '.join(failed)}. Nothing was saved.")

    # Keep earlier tickets, refresh the ones fetched again, add the new ones.
    saved = {}
    if OUTPUT_FILE.exists():
        for old in json.loads(OUTPUT_FILE.read_text(encoding="utf-8")):
            saved[old["Ticket_Number"]] = old
    for record, _, _ in results:
        saved[record["Ticket_Number"]] = record
    save(list(saved.values()))

    print(json.dumps([record for record, _, _ in results], indent=2, ensure_ascii=False))
    print("\nMatching tickets fetched:", len(results))
    for state, count in Counter(record["State"] for record, _, _ in results).items():
        print(f"  {state or '(no state)'}: {count}")
    print("Total tickets in file:", len(saved))
    print("Saved to:", OUTPUT_FILE)
    if not results:
        print("No tickets matched the filters.")
    if not FOLDER_PATH_FIELD:
        print("NOTE: Folder_Path is empty because FOLDER_PATH_FIELD is not set. "
              "Run with --task to find it.")


def check_one_task(token, number):

    if not re.fullmatch(r"SCTASK\d+", number):
        raise RuntimeError("Task number should look like SCTASK00201581.")

    tasks = fetch_records(token, "sc_task", f"number={number}", TASK_FIELDS)
    if len(tasks) != 1 or val_str(tasks[0].get("number")) != number:
        raise RuntimeError(f"{number} was not found, or this login cannot see it.")

    record, fields, filters = get_records_for(token, tasks)[0]

    print("\nFilters:")
    for name, ok in filters.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")

    filled = [f for f in fields if f["value"]]
    print("\nAll form fields (name | label | value):")
    for f in filled:
        print(f"  {f['name']} | {f['label']} | {f['value']}")

    print("\nFields that look like a folder path:")
    possible = [f for f in filled if re.search(r"(^|\s)/\w", f["value"])]
    for f in possible:
        print(f"  {f['name']} | {f['label']} | {f['value']}")
    if not possible:
        print("  none")

    print("\nRecord that would be saved:")
    print(json.dumps(record, indent=2, ensure_ascii=False))


# ==========================================================
# MAIN EXECUTION
# ==========================================================

if __name__ == "__main__":

    parser = argparse.ArgumentParser(description="Fetch Spotfire migration tickets.")
    parser.add_argument("--task", help="check one ticket without saving anything")
    parser.add_argument("--hours", type=int, help="only tickets updated in the last N hours")
    args = parser.parse_args()

    try:

        if args.hours is not None and args.hours < 1:
            raise RuntimeError("--hours must be at least 1")
        if not (CLIENT_ID and CLIENT_SECRET and FUNCTIONAL_SSO):
            raise RuntimeError(
                "SN_CLIENT_ID, SN_CLIENT_SECRET or SN_FUNCTIONAL_SSO is missing from .env"
            )

        print("=" * 50)
        print("STEP 1: OAuth Authentication")
        print("=" * 50)
        access_token = get_token()

        print("\n" + "=" * 50)
        print("STEP 2: Fetch Migration Tickets")
        print("=" * 50)
        if args.task:
            check_one_task(access_token, args.task.strip().upper())
        else:
            fetch_and_save(access_token, args.hours)

    except (RuntimeError, ValueError, requests.RequestException) as e:

        print("\nExecution failed:", e)
        raise SystemExit(1)

############################################========================================================################################################







[
  {
    "Ticket_Number": "SCTASK00201581",
    "Parent_RITM_Number": "RITM00240664",
    "Parent_REQ_Number": "REQ00231141",
    "Catalog_Item": "Spotfire Migration Request",
    "Short_Description": "Spotfire Migration - Non-Vault: Non-Prod to Prod",
    "Include_Spotfire_Objects": "Yes",
    "Library_Path_Of_DXP_Dashboard": "true",
    "State": "Open",
    "Assignment_Group": "@Aerospace spotfire ops",
    "Assigned_To": "",
    "Opened_By": "Shinde, Kushal (503277007)",
    "Requested_For": "Shinde, Kushal (503277007)",
    "Opened_At": "12/21/2026 03:06:26 PM",
    "Updated_On": "12/21/2026 03:06:26 PM",
    "Sys_ID": "5101d66dc3915f142599d9deb001310c"
  }
]





"""Fetch Spotfire migration tickets from ServiceNow and save them to JSON.

    python fetch_migration_tickets.py --task SCTASK00201581   # check one ticket, save nothing
    python fetch_migration_tickets.py                         # last 24 hours, save to JSON
    python fetch_migration_tickets.py --hours 72              # look further back

.env needs: SN_CLIENT_ID, SN_CLIENT_SECRET, SN_FUNCTIONAL_SSO
"""
import argparse
import json
import os
import re
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

# ==========================================================
# CONNECTION CONFIGURATION
# ==========================================================

TOKEN_URL = "https://stageauth.sso.geaerospace.com/fss/as/token.oauth2"
QUERY_URL = "https://api-ext.stage.apps.geaerospace.com/aerospace/servicenowqa/v1/custom_get_requests/query"

CLIENT_ID = os.getenv("SN_CLIENT_ID")
CLIENT_SECRET = os.getenv("SN_CLIENT_SECRET")
FUNCTIONAL_SSO = os.getenv("SN_FUNCTIONAL_SSO")

# ==========================================================
# TICKET FILTERS
# ==========================================================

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
    "number,request_item,request,short_description,state,"
    "assignment_group,opened_by,opened_at,sys_updated_on,sys_id"
)

# Name or on-screen label of the form field that holds the folder path,
# for example ["folder_path"]. Run with --task to see the names.
FOLDER_PATH_FIELDS = []

OUTPUT_FILE = Path(__file__).with_name("migration_tickets.json")
PAGE_SIZE = 100
RITMS_PER_CALL = 50

# ==========================================================
# STEP 1: GENERATE ACCESS TOKEN
# ==========================================================


def get_token():

    response = requests.post(
        TOKEN_URL,
        params={"grant_type": "client_credentials", "scope": "api"},
        auth=(CLIENT_ID, CLIENT_SECRET),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded"
        },
        timeout=30,
        allow_redirects=False
    )

    print("Token API Status:", response.status_code)

    if response.status_code != 200:
        raise RuntimeError(
            f"Token generation failed: {response.status_code} {response.text[:500]}"
        )

    token = response.json().get("access_token")

    if not token:
        raise RuntimeError("Access token not found")

    print("Access token generated successfully")

    return token


# ==========================================================
# STEP 2: FETCH RECORDS FROM ANY TABLE
# ==========================================================


def val_str(v):
    if isinstance(v, dict):
        return str(v.get("display_value") or v.get("value") or "")
    return "" if v is None else str(v)


def fetch_records(token, table, query, fields=""):
    """Read every matching record, page by page."""

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json"
    }

    records, seen, offset = [], set(), 0

    while True:

        params = {
            "sso": FUNCTIONAL_SSO,
            "table": table,
            "encoded_query": query,
            "offset": offset,
            "limit": PAGE_SIZE,
            "view_type": "display",
        }
        if fields:
            params["fields"] = fields

        response = requests.get(
            url=QUERY_URL,
            headers=headers,
            params=params,
            timeout=60,
            allow_redirects=False
        )

        print(f"ServiceNow API Status ({table}):", response.status_code)

        if response.status_code != 200:
            raise RuntimeError(
                f"GET on table '{table}' failed: {response.status_code}, "
                f"allowed methods: {response.headers.get('Allow')}, "
                f"server said: {response.text[:500]}"
            )

        # Records may be at the top level or inside "result".
        body = response.json()
        if isinstance(body, dict) and "results" not in body:
            body = body.get("result")
        page = body.get("results") if isinstance(body, dict) else body
        if not isinstance(page, list):
            raise RuntimeError(f"Unexpected reply for '{table}': {response.text[:500]}")

        new = []
        for rec in page:
            key = val_str(rec.get("number")) or json.dumps(rec, sort_keys=True)
            if key not in seen:
                seen.add(key)
                new.append(rec)
        records.extend(new)

        paging = body.get("pagination") if isinstance(body, dict) else None
        if not new or (isinstance(paging, dict) and paging.get("has_more") is False):
            if page and not new and len(page) >= PAGE_SIZE:
                raise RuntimeError(f"Paging is not working on '{table}'; records may be missing.")
            return records

        offset += len(page)


# ==========================================================
# STEP 3: READ FORM FIELDS AND FOLDER PATH
# ==========================================================


def same(a, b):
    return (a or "").strip().lower() == (b or "").strip().lower()


def parse_variables(raw_vars):
    """Turn form fields into a list of name, label and value."""
    if isinstance(raw_vars, dict):
        items = [(name, v) for name, v in raw_vars.items()]
    elif isinstance(raw_vars, list):
        items = [(val_str(v.get("name")), v) for v in raw_vars if isinstance(v, dict)]
    else:
        items = []
    fields = []
    for name, v in items:
        label = (v.get("label") or v.get("question_text")) if isinstance(v, dict) else ""
        fields.append({"name": name, "label": val_str(label), "value": val_str(v)})
    return fields


def get_ritm_details(token, ritm_numbers):
    ritms = sorted({r for r in ritm_numbers if r})
    details = {}
    for start in range(0, len(ritms), RITMS_PER_CALL):
        chunk = ritms[start:start + RITMS_PER_CALL]
        # No "fields" here, so the API returns standard fields + form fields
        for rec in fetch_records(token, "sc_req_item", f"numberIN{','.join(chunk)}"):
            details[val_str(rec.get("number"))] = {
                "item": val_str(rec.get("cat_item")),
                "approval": val_str(rec.get("approval")),
                "fields": parse_variables(rec.get("variables") or rec),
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


def check_filters(task):
    """Check the conditions again, in case the API ignored a filter."""
    return {
        "state is Open": val_str(task.get("state")).strip().lower() in ("open", "1"),
        "assignment group": same(val_str(task.get("assignment_group")), ASSIGNMENT_GROUP),
        "short description": same(val_str(task.get("short_description")), SHORT_DESCRIPTION),
    }


# ==========================================================
# STEP 4: SAVE TO JSON
# ==========================================================


def load_saved():
    if OUTPUT_FILE.exists():
        return json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
    return {}


def save(records):
    # Write to a temporary file first so a crash cannot corrupt the saved data.
    temp = OUTPUT_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(records, indent=4, ensure_ascii=False), encoding="utf-8")
    temp.replace(OUTPUT_FILE)


def fetch_and_save(token, hours):

    tasks = fetch_records(token, "sc_task", ENCODED_QUERY.format(hours=hours), TASK_FIELDS)

    for task in tasks:
        failed = [name for name, ok in check_filters(task).items() if not ok]
        if failed:
            raise RuntimeError(
                f"{val_str(task.get('number'))} came back but does not match: "
                f"{', '.join(failed)}. Nothing was saved."
            )

    saved = load_saved()

    # Skip tickets already saved with a path.
    todo = [t for t in tasks
            if saved.get(val_str(t.get("number")), {}).get("status", "path_missing")
            == "path_missing"]
    details = get_ritm_details(token, [val_str(t.get("request_item")) for t in todo])

    for task in todo:
        ritm = val_str(task.get("request_item"))
        detail = details.get(ritm, {"approval": "", "fields": []})
        saved[val_str(task.get("number"))] = {
            "status": "path_missing",
            "folder_paths": [],
            "migration": val_str(task.get("short_description")),
            "request_item": ritm,
            "request": val_str(task.get("request")),
            "approval": detail["approval"],
            "opened_by": val_str(task.get("opened_by")),
            "opened_at": val_str(task.get("opened_at")),
            "task_sys_id": val_str(task.get("sys_id")),
            "form_fields": detail["fields"],
        }

    # Fill in paths, including for tickets saved before FOLDER_PATH_FIELDS was set.
    for number, record in saved.items():
        if record["status"] == "path_missing":
            record["folder_paths"] = find_folder_paths(record["form_fields"])
            if record["folder_paths"]:
                record["status"] = "pending"
            print(f"{number}: {', '.join(record['folder_paths']) or 'NO FOLDER PATH FOUND'}")

    save(saved)

    print("\nMatching tickets fetched:", len(tasks))
    print("Total tickets in file:", len(saved))
    print("Saved to:", OUTPUT_FILE)
    if not FOLDER_PATH_FIELDS:
        print("NOTE: FOLDER_PATH_FIELDS is empty, so no folder path was picked. "
              "Find the field name under form_fields, set it, and run again.")


def check_one_task(token, number):

    if not re.fullmatch(r"SCTASK\d+", number):
        raise RuntimeError("Task number should look like SCTASK00201581.")

    tasks = fetch_records(token, "sc_task", f"number={number}", TASK_FIELDS)
    if len(tasks) != 1 or val_str(tasks[0].get("number")) != number:
        raise RuntimeError(f"{number} was not found, or this login cannot see it.")

    ritm = val_str(tasks[0].get("request_item"))
    detail = get_ritm_details(token, [ritm]).get(ritm)
    if not detail:
        raise RuntimeError(f"Request item '{ritm}' of {number} could not be read.")

    print("\nFilters:")
    for name, ok in {**check_filters(tasks[0]), "item": same(detail["item"], ITEM_NAME)}.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")

    print("\nForm fields (name | label | value):")
    for f in detail["fields"]:
        if f["value"]:
            print(f"  {f['name']} | {f['label']} | {f['value']}")

    print("\nFolder paths found:", find_folder_paths(detail["fields"]) or "none")


# ==========================================================
# MAIN EXECUTION
# ==========================================================

if __name__ == "__main__":

    parser = argparse.ArgumentParser(description="Fetch Spotfire migration tickets.")
    parser.add_argument("--task", help="check one ticket without saving anything")
    parser.add_argument("--hours", type=int, default=24, help="how far back to look")
    args = parser.parse_args()

    try:

        if args.hours < 1:
            raise RuntimeError("--hours must be at least 1")
        if not (CLIENT_ID and CLIENT_SECRET and FUNCTIONAL_SSO):
            raise RuntimeError(
                "SN_CLIENT_ID, SN_CLIENT_SECRET or SN_FUNCTIONAL_SSO is missing from .env"
            )

        print("=" * 50)
        print("STEP 1: OAuth Authentication")
        print("=" * 50)
        access_token = get_token()

        print("\n" + "=" * 50)
        print("STEP 2: Fetch Migration Tickets")
        print("=" * 50)
        if args.task:
            check_one_task(access_token, args.task.strip().upper())
        else:
            fetch_and_save(access_token, args.hours)

    except (RuntimeError, ValueError, requests.RequestException) as e:

        print("\nExecution failed:", e)
        raise SystemExit(1)
