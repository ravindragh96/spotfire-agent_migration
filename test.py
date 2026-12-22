import os
import json
import requests
from dotenv import load_dotenv

load_dotenv()

# ==========================================================
# CONNECTION CONFIGURATION
# ==========================================================

TOKEN_URL = "https://stageauth.sso.geaerospace.com/fss/as/token.oauth2"
# QUERY_URL = os.getenv("SN_BASE_URL")
url = "https://api-ext.stage.apps.geaerospace.com/aerospace/servicenowqa/v1/custom_get_requests/query"

CLIENT_ID = os.getenv("SN_CLIENT_ID")
CLIENT_SECRET = os.getenv("SN_CLIENT_SECRET")
FUNCTIONAL_SSO = os.getenv("SN_FUNCTIONAL_SSO")
TABLE = os.getenv("SN_TABLE_NAME")

# ==========================================================
# STEP 1: GENERATE ACCESS TOKEN
# ==========================================================

def get_token():

    params = {
        "grant_type": "client_credentials",
        "scope": "api"
    }

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded"
    }

    response = requests.post(
        TOKEN_URL,
        params=params,
        auth=(CLIENT_ID, CLIENT_SECRET),
        headers=headers,
        timeout=30,
        allow_redirects=False
    )

    print("Request Method:", response.request.method)
    print("Endpoint:",response.url)
    print("Status Code:",response.status_code)
    # print("Allowed Methods:", response.headers.get("Allow"))
    # print("ResponseBody:", response.text)


    print("Token API Status:", response.status_code)

   

    if response.status_code != 200:
        raise RuntimeError(
            f"Token generation failed: {response.status_code}{response.text}"
        )

    token = response.json().get("access_token")

    if not token:
        raise RuntimeError("Access token not found")

    print("Access token generated successfully")

    return token


# ==========================================================
# STEP 2: FETCH ACTIVE INCIDENTS
# ==========================================================

def fetch_incidents(token):

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json"
    }

    params = {
        "sso": FUNCTIONAL_SSO,
        "table": "sc_req_item",
        "encoded_query":"assignment_group.name=@Aerospace spotfire ops",
        "fields":["number=RITM00235090","req_id=REQ00225592"],
        "offset": 0,
        "limit": 1,
        "view_type": "display",
    }

    response = requests.get(
        url=url,
        headers=headers,
        params=params,
        timeout=60,
        allow_redirects=False
    )

    print("ServiceNow API Status:", response.status_code)
    print("Request URL:", response.url)
    print("Allowed Methods:", response.headers.get("Allow"))
    print("base url:", url)

    if response.status_code != 200:

        print("Allowed Methods:", response.headers.get("Allow"))

        raise RuntimeError(
            f"GET request failed: {response.status_code}{response.text}"
        )

    print("ServiceNow QA connection successful")

    return response.json()


# ==========================================================
# MAIN EXECUTION
# ==========================================================

if __name__ == "__main__":

    try:

        print("=" * 50)
        print("STEP 1: OAuth Authentication")
        print("=" * 50)

        token = get_token()

        print("\n" + "=" * 50)
        print("STEP 2: Fetch ServiceNow Incidents")
        print("=" * 50)

        result = fetch_incidents(token)

        print("\nIncident Records:")
        print(json.dumps(result, indent=4))

        records = result.get("results", [])

        print("\nTotal records fetched:", len(records))

    except Exception as e:

        print("\nExecution failed:", str(e))
