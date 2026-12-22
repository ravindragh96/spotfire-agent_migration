import json
import pandas as pd
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

TOKEN_URL = "https://stageauth.sso.geaerospace.com/fss/as/token.oauth2"
API_URL = "https://api-ext.stage.apps.geaerospace.com/aerospace/servicenowqa/v1/custom_get_requests/query"
CLIENT_ID = globals().get("client_id") or "MJ0vVO3aG7quaBAGXn52rFuDE95HPR3K3xtF2ijxLPhCb9bN"
CLIENT_SECRET = globals().get("client_secret") or "Fu2GrgNDb8wosBJWPwAFM0Ze8bRdzMaKeWrVMKhJi4RqGDfRAlZIBnPhV8jNo687"
FSSO = "770000175"

ENCODED_QUERY = globals().get("encoded_query") or (
    "assignment_group.name=@Aerospace spotfire ops"
    "^request_item.cat_item.name=Spotfire Migration Request"
    "^short_description=Spotfire Migration - Non-Vault: Non-Prod to Prod"
    "^sys_updated_on>=javascript:gs.hoursAgoStart(24)"
)

TASK_FIELDS = (
    "number,request_item,request,parent,short_description,state,"
    "assignment_group,assigned_to,opened_by,requested_for,opened_at,sys_updated_on,sys_id"
)


def get_token():
    resp = requests.post(
        TOKEN_URL,
        params={"scope": "api", "grant_type": "client_credentials", "responsetype": "json"},
        auth=(CLIENT_ID, CLIENT_SECRET),
        headers={"Accept": "application/json"},
        timeout=120,
        verify=False,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def fetch_records(token, table, query, fields=""):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    params = {
        "sso": FSSO,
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
        resp = requests.get(API_URL, headers=headers, params=params, timeout=120, verify=False)
        resp.raise_for_status()
        result = resp.json().get("result", {})
        records.extend(result.get("results", []))
        paging = result.get("pagination", {})
        if not paging.get("has_more") or not paging.get("next_cursor"):
            break
        params["cursor"] = paging["next_cursor"]
    return records


def val_str(v):
    if isinstance(v, dict):
        return str(v.get("display_value") or v.get("value") or "")
    return "" if v is None else str(v)


def get_ritm_details(token, ritm_numbers):
    ritms = sorted({r for r in ritm_numbers if r})
    if not ritms:
        return {}

    # Leave fields empty on RITM so the API returns standard fields + catalog variables
    rows = fetch_records(token, "sc_req_item", f"numberIN{','.join(ritms)}")
    details = {}

    for rec in rows:
        num = val_str(rec.get("number"))
        raw_vars = rec.get("variables") or rec
        items = raw_vars.values() if isinstance(raw_vars, dict) else (raw_vars if isinstance(raw_vars, list) else [])

        flat = {}
        if isinstance(raw_vars, dict):
            for k, v in raw_vars.items():
                if isinstance(v, dict):
                    label = v.get("question_text") or v.get("label") or k
                    flat[str(label).lower()] = val_str(v)
                    flat[str(k).lower()] = val_str(v)
                else:
                    flat[str(k).lower()] = val_str(v)
        elif isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    val = val_str(item)
                    for key in (item.get("question_text"), item.get("label"), item.get("name")):
                        if key:
                            flat[str(key).lower()] = val

        details[num] = {
            "req": val_str(rec.get("request")),
            "cat_item": val_str(rec.get("cat_item")),
            "opened_by": val_str(rec.get("opened_by")),
            "requested_for": val_str(rec.get("requested_for")),
            "include_objects": next(
                (v for k, v in flat.items() if ("spotfire" in k and "object" in k) or k in ("yes", "no")),
                "",
            ),
            "library_path": next(
                (v for k, v in flat.items() if "library" in k or "path" in k or "dxp" in k or ("/" in v and len(v) > 2)),
                "",
            ),
        }
    return details


token = get_token()
tasks = fetch_records(token, "sc_task", ENCODED_QUERY, TASK_FIELDS)

cols = [
    "Ticket_Number", "Parent_RITM_Number", "Parent_REQ_Number", "Catalog_Item",
    "Short_Description", "Include_Spotfire_Objects", "Library_Path_Of_DXP_Dashboard",
    "State", "Assignment_Group", "Assigned_To", "Opened_By", "Requested_For",
    "Opened_At", "Updated_On", "Sys_ID",
]

if not tasks:
    snow_df = pd.DataFrame(columns=cols)
else:
    rows_out = []
    ritm_list = [val_str(t.get("request_item") or t.get("parent")) for t in tasks]
    ritm_map = get_ritm_details(token, ritm_list)

    for t in tasks:
        ritm = val_str(t.get("request_item") or t.get("parent"))
        r_info = ritm_map.get(ritm, {})
        rows_out.append({
            "Ticket_Number": val_str(t.get("number")),
            "Parent_RITM_Number": ritm,
            "Parent_REQ_Number": val_str(t.get("request")) or r_info.get("req", ""),
            "Catalog_Item": r_info.get("cat_item", ""),
            "Short_Description": val_str(t.get("short_description")),
            "Include_Spotfire_Objects": r_info.get("include_objects", ""),
            "Library_Path_Of_DXP_Dashboard": r_info.get("library_path", ""),
            "State": val_str(t.get("state")),
            "Assignment_Group": val_str(t.get("assignment_group")),
            "Assigned_To": val_str(t.get("assigned_to")),
            "Opened_By": val_str(t.get("opened_by")) or r_info.get("opened_by", ""),
            "Requested_For": val_str(t.get("requested_for")) or r_info.get("requested_for", ""),
            "Opened_At": val_str(t.get("opened_at")),
            "Updated_On": val_str(t.get("sys_updated_on")),
            "Sys_ID": val_str(t.get("sys_id")),
        })

    snow_df = pd.DataFrame(rows_out, columns=cols)

if __name__ == "__main__":
    print(json.dumps(snow_df.to_dict(orient="records"), indent=2))
 
