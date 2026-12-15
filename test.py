
import os
import requests
from dotenv import load_dotenv
from requests.auth import HTTPBasicAuth

load_dotenv()

TOKEN_URL = os.getenv("SN_TOKEN_URL")
BASE_URL = os.getenv("SN_INSTANCE_URL")
FSSO = os.getenv("SN_FUNCTIONAL_SSO")
PASSWORD = os.getenv("SN_PASSWORD")

# ==========================================
# TEST 1: TOKEN SERVER CONNECTIVITY
# ==========================================

def test_token_server():

    print("\nTesting Token Server...")

    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "grant_type": "client_credentials",
                "scope": "api"
            },
            timeout=30,
            allow_redirects=False
        )

        print("Token Server Status:",
              response.status_code)

        print("Token server HTTP response received")

    except requests.exceptions.RequestException as e:
        print("Token Server Error:", type(e).__name__)


# ==========================================
# TEST 2: SERVICENOW CONNECTION
# ==========================================

def test_servicenow():

    print("\nTesting ServiceNow Connection...")

    if not FSSO or not PASSWORD:
        print("FSSO credentials missing")
        return

    url = BASE_URL.rstrip("/") + "/api/now/table/task"

    try:
        response = requests.get(
            url,
            auth=HTTPBasicAuth(FSSO, PASSWORD),
            headers={
                "Accept": "application/json"
            },
            params={
                "sysparm_limit": 1,
                "sysparm_fields": "number"
            },
            timeout=30,
            allow_redirects=False
        )

        print("ServiceNow Status:",
              response.status_code)

        if response.status_code == 200:
            data = response.json()

            if "result" in data:
                print("ServiceNow API connection successful")
                print("Records received:",
                      len(data["result"]))
            else:
                print("Unexpected response format")

        elif response.status_code == 401:
            print("Authentication failed")

        elif response.status_code == 403:
            print("Access denied")

        else:
            print("API connection unsuccessful")

    except (requests.exceptions.RequestException,
            ValueError) as e:
        print("ServiceNow Error:", type(e).__name__)


# ==========================================
# MAIN EXECUTION
# ==========================================

if __name__ == "__main__":

    print("=" * 50)
    print("SERVICENOW NON-PROD CONNECTION TEST")
    print("=" * 50)

    test_token_server()
    test_servicenow()
