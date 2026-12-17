
import os
import json
import requests
from dotenv import load_dotenv

load_dotenv()

# ==========================================================
# CONNECTION CONFIGURATION
# ==========================================================

TOKEN_URL = os.getenv("SN_TOKEN_URL")
QUERY_URL = os.getenv("SN_BASE_URL")

CLIENT_ID = os.getenv("SN_CLIENT_ID")
CLIENT_SECRET = os.getenv("SN_CLIENT_SECRET")
FUNCTIONAL_SSO = os.getenv("SN_FUNCTIONAL_SSO")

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

    print("Token API Status:", response.status_code)

    if response.status_code != 200:
        raise RuntimeError(
            f"Token generation failed: {response.status_code}"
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
        "table": "incident",
        "encoded_query": "active=true",
        "offset": 0,
        "limit": 5,
        "view_type": "display",
        "fields": "number,short_description,state,active"
    }

    response = requests.get(
        QUERY_URL,
        headers=headers,
        params=params,
        timeout=60,
        allow_redirects=False
    )

    print("ServiceNow API Status:", response.status_code)

    if response.status_code != 200:

        print("Allowed Methods:", response.headers.get("Allow"))

        raise RuntimeError(
            f"GET request failed: {response.status_code}"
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
######################################################




SN_TOKEN_URL=https://stageauth.sso.geaerospace.com/fss/as/token.oauth2

SN_BASE_URL=https://api-ext.stage.apps.geaerospace.com/aerospace/servicenowqa/v1/custom_get_requests/query

SN_FUNCTIONAL_SSO=your_functional_sso

SN_CLIENT_ID=your_client_id

SN_CLIENT_SECRET=your_client_secret


#config.py
import os
from dotenv import load_dotenv

load_dotenv()

TOKEN_URL = os.getenv("SN_TOKEN_URL")
CUSTOM_GET_QUERY_URL = os.getenv("SN_BASE_URL")
FUNCTIONAL_SSO = os.getenv("SN_FUNCTIONAL_SSO")

CLIENT_ID = os.getenv("SN_CLIENT_ID")
CLIENT_SECRET = os.getenv("SN_CLIENT_SECRET")

PAGE_LIMIT = 100
MAX_PAGES = 10

required_config = {
    "SN_TOKEN_URL": TOKEN_URL,
    "SN_BASE_URL": CUSTOM_GET_QUERY_URL,
    "SN_FUNCTIONAL_SSO": FUNCTIONAL_SSO,
    "SN_CLIENT_ID": CLIENT_ID,
    "SN_CLIENT_SECRET": CLIENT_SECRET
}

for key, value in required_config.items():
    if not value:
        raise RuntimeError(f"Missing configuration: {key}")


#servicenow_connect.py
import requests
from datetime import datetime, timedelta, timezone

from config import (
    TOKEN_URL,
    CUSTOM_GET_QUERY_URL,
    FUNCTIONAL_SSO,
    CLIENT_ID,
    CLIENT_SECRET,
    PAGE_LIMIT
)

_token = None
_token_expiry = datetime.min.replace(tzinfo=timezone.utc)


# ==========================================================
# GENERATE ACCESS TOKEN
# ==========================================================

def get_token():

    global _token, _token_expiry

    if _token and datetime.now(timezone.utc) < _token_expiry:
        return _token

    payload = {
        "grant_type": "client_credentials",
        "scope": "api",
        "response_type": "json"
    }

    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json"
    }

    print("Requesting OAuth access token...")

    response = requests.post(
        TOKEN_URL,
        auth=(CLIENT_ID, CLIENT_SECRET),
        data=payload,
        headers=headers,
        timeout=30,
        allow_redirects=False
    )

    print("Token API status code:", response.status_code)

    if response.status_code != 200:
        raise RuntimeError(
            f"OAuth token request failed: {response.status_code}"
        )

    token_json = response.json()
    access_token = token_json.get("access_token")

    if not access_token:
        raise RuntimeError("Access token not found")

    expires = int(token_json.get("expires_in", 3600))

    _token = access_token

    _token_expiry = datetime.now(timezone.utc) + timedelta(
        seconds=max(expires - 60, 0)
    )

    print("Access token generated successfully")

    return _token


# ==========================================================
# BUILD HEADERS
# ==========================================================

def get_headers(token):

    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json"
    }


# ==========================================================
# SERVICENOW QUERY
# ==========================================================

def run_query(table, encoded_query="", fields=None,
              offset=0, limit=PAGE_LIMIT):

    token = get_token()

    params = {
        "sso": FUNCTIONAL_SSO,
        "table": table,
        "offset": offset,
        "limit": limit,
        "view_type": "display"
    }

    if encoded_query:
        params["encoded_query"] = encoded_query

    if fields:
        params["fields"] = ",".join(fields)

    print("Connecting to QA ServiceNow...")
    print("Table:", table)

    response = requests.get(
        CUSTOM_GET_QUERY_URL,
        headers=get_headers(token),
        params=params,
        timeout=60,
        allow_redirects=False
    )

    print("ServiceNow API status code:", response.status_code)

    if response.status_code != 200:
        raise RuntimeError(
            f"ServiceNow API request failed: {response.status_code}"
        )

    return response.json()


#test_connection.py
from servicenow_connect import get_token

try:

    print("Starting ServiceNow authentication test")
    print("-" * 50)

    token = get_token()

    if token:
        print("OAuth authentication: SUCCESS")
        print("Access token received")

except Exception as e:

    print("Authentication: FAILED")
    print("Error:", str(e))



#test_connection.py
from servicenow_connect import get_token, run_query

try:

    print("STEP 1: OAuth Authentication")

    get_token()

    print("\nSTEP 2: QA ServiceNow Connectivity")

    result = run_query(
        table="sc_task",
        fields=["number"],
        limit=1
    )

    print("\nAPI Connection: SUCCESS")
    print("Response:", result)

except Exception as e:

    print("\nConnection: FAILED")
    print("Error:", str(e))
