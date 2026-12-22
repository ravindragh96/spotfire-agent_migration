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
from urllib.parse import unquote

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

# Only tickets in these states are saved, written as shown in ServiceNow.
STATES = ["Open", "Work in Progress", "Pending"]

ENCODED_QUERY = (
    f"assignment_group.name={ASSIGNMENT_GROUP}"
    f"^request_item.cat_item.name={ITEM_NAME}"
    f"^short_description={SHORT_DESCRIPTION}"
)

TASK_FIELDS = (
    "number,request_item,request,short_description,state,"
    "assignment_group,assigned_to,opened_by,requested_for,opened_at,sys_updated_on,sys_id"
)

# The form field "Library Path of dxp/dashboard" is found automatically. If the
# script picks nothing, put the field's name from the --task output here.
DXP_PATH_FIELD = ""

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


def keys_of(field):
    return simplify(field["name"]), simplify(field["label"])


def has_path(text):
    return bool(re.search(r"(?m)^\s*/\S", text or ""))


def find_include_objects(fields):
    """The question "Does this migration include Spotfire Objects?"."""
    for f in fields:
        if f["value"] and any("includespotfireobjects" in k for k in keys_of(f)):
            return f["value"]
    return ""


def find_dxp_text(fields):
    """Text typed in "Library Path of dxp/dashboard". Ticked boxes hold "true",
    not a path, so only fields containing a path are considered."""
    if DXP_PATH_FIELD:
        matches = [f for f in fields if simplify(DXP_PATH_FIELD) in keys_of(f)]
    else:
        matches = [f for f in fields
                   if any("dxp" in k or "dashboard" in k for k in keys_of(f))]
    matches = [f for f in matches if has_path(f["value"])]
    exact = [f for f in matches if "librarypathofdxpdashboard" in keys_of(f)]
    values = {f["value"] for f in (exact or matches)}
    if len(values) > 1:
        print("WARNING: more than one dxp path field was found, so none was used:",
              ", ".join(f["name"] for f in matches))
        return ""
    return values.pop() if values else ""


def split_dxp_text(text):
    """Split the typed text into folder paths and report names."""
    paths, reports = [], []
    for line in text.splitlines():
        line = line.strip()
        report = re.match(r"(?i)report\s*names?\s*[:=-]\s*(.+)", line)
        if report:
            reports.append(report.group(1).strip())
        elif line.startswith("/"):
            paths.append(unquote(line))  # %20 becomes a space
    return paths, reports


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
    dxp_text = find_dxp_text(fields)
    paths, reports = split_dxp_text(dxp_text)
    record = {
        "Ticket_Number": val_str(task.get("number")),
        "Parent_RITM_Number": val_str(task.get("request_item")),
        "Parent_REQ_Number": val_str(task.get("request")),
        "Catalog_Item": detail["item"],
        "Short_Description": val_str(task.get("short_description")),
    }
    record["Include_Spotfire_Objects"] = find_include_objects(fields)
    record["Library_Path_Of_DXP_Dashboard"] = dxp_text
    record["Folder_Paths"] = paths
    record["Report_Names"] = reports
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


def add_missing_form_fields(token, number, ritm, fields):
    """If the request item did not include the dxp path, look in the two other
    places ServiceNow can return form fields from."""
    if find_dxp_text(fields):
        return fields
    prefix = "sc_item_option.item_option_new"
    names = (f"{prefix}.name", f"{prefix}.question_text", "sc_item_option.value")
    try:
        for rec in fetch_records(token, "sc_task", f"number={number}"):
            fields = fields + parse_variables(rec.get("variables") or rec)
        if not find_dxp_text(fields):
            rows = fetch_records(token, "sc_item_option_mtom",
                                 f"request_item.number={ritm}", ",".join(names))
            fields = fields + [{"name": val_str(row.get(names[0])),
                                "label": val_str(row.get(names[1])),
                                "value": val_str(row.get(names[2]))} for row in rows]
    except RuntimeError as error:
        print(f"WARNING: could not look further for the form fields of {number}: {error}")
    return fields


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
        detail["fields"] = add_missing_form_fields(
            token, val_str(task.get("number")), ritm, detail["fields"])
        filters = {**check_filters(task), "item": same(detail["item"], ITEM_NAME)}
        output.append((build_record(task, detail), detail["fields"], filters))
    return output


def fetch_and_save(token, hours):

    query = ENCODED_QUERY
    if hours:
        query += f"^sys_updated_on>=javascript:gs.hoursAgoStart({hours})"
    tasks = fetch_records(token, "sc_task", query, TASK_FIELDS)

    # States are matched by the name shown on screen, not by internal code.
    wanted = [t for t in tasks
              if any(same(val_str(t.get("state")), state) for state in STATES)]
    skipped = [t for t in tasks if t not in wanted]
    results = get_records_for(token, wanted)

    for record, _, filters in results:
        failed = [name for name, ok in filters.items() if not ok]
        if failed:
            raise RuntimeError(f"{record['Ticket_Number']} came back but does not match: "
                               f"{', '.join(failed)}. Nothing was saved.")

    # Keep earlier tickets, refresh the ones fetched again, add the new ones,
    # and drop any that have since moved to another state, such as closed.
    saved = {}
    if OUTPUT_FILE.exists():
        for old in json.loads(OUTPUT_FILE.read_text(encoding="utf-8")):
            saved[old["Ticket_Number"]] = old
    for record, _, _ in results:
        saved[record["Ticket_Number"]] = record
    for task in skipped:
        saved.pop(val_str(task.get("number")), None)
    save(list(saved.values()))

    print(json.dumps([record for record, _, _ in results], indent=2, ensure_ascii=False))
    print("\nMatching tickets fetched:", len(results))
    for state, count in Counter(record["State"] for record, _, _ in results).items():
        print(f"  {state or '(no state)'}: {count}")
    if skipped:
        print("Left out because of their state:", len(skipped))
        for state, count in Counter(val_str(t.get("state")) for t in skipped).items():
            print(f"  {state or '(no state)'}: {count}")
    print("Total tickets in file:", len(saved))
    print("Saved to:", OUTPUT_FILE)
    if not results:
        print("No tickets matched the filters.")
    missing = [record["Ticket_Number"] for record, _, _ in results if not record["Folder_Paths"]]
    if missing:
        print("No dxp path found for:", ", ".join(missing))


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

    print("\nFields that contain a path:")
    possible = [f for f in filled if has_path(f["value"])]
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
