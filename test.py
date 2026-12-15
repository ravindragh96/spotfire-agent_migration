SN_INSTANCE_URL=https://geaerospaceqa.service-now.com

SN_FUNCTIONAL_SSO=your_fsso_username

SN_PASSWORD=your_fsso_password


import os
import requests
from dotenv import load_dotenv
from requests.auth import HTTPBasicAuth

load_dotenv()

BASE_URL = os.getenv("SN_INSTANCE_URL")
USERNAME = os.getenv("SN_FUNCTIONAL_SSO")
PASSWORD = os.getenv("SN_PASSWORD")

if not all([BASE_URL, USERNAME, PASSWORD]):
    raise RuntimeError("Missing connection configuration")

# Read-only REST API test
URL = BASE_URL.rstrip("/") + "/api/now/table/task"

headers = {
    "Accept": "application/json"
}

params = {
    "sysparm_limit": 1,
    "sysparm_fields": "number,active,state"
}

try:
    print("Connecting to ServiceNow Non-Prod...")

    response = requests.get(
        URL,
        auth=HTTPBasicAuth(USERNAME, PASSWORD),
        headers=headers,
        params=params,
        timeout=30,
        allow_redirects=False
    )

    print("Status Code:", response.status_code)

    if response.status_code == 200:
        print("ServiceNow connection successful!")
        print("Response:", response.json())

    elif response.status_code == 401:
        print("Authentication failed")

    elif response.status_code == 403:
        print("Access forbidden - check permissions")

    else:
        print("Connection test unsuccessful")

except requests.exceptions.RequestException as e:
    print("Connection Error:", type(e).__name__)
