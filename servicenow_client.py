"""ServiceNow connection: OAuth token and record queries through the gateway.

Needs these values in the .env file:
    SN_TOKEN_URL, SN_BASE_URL       (you already have these)
    SN_CLIENT_ID, SN_CLIENT_SECRET
    SN_SCOPE                        (only if your token server needs one)

Run this file directly to test connectivity and login:
    python servicenow_client.py
"""
import os
import time

import requests
from dotenv import load_dotenv

load_dotenv()

TIMEOUT_SECONDS = 30
PAGE_SIZE = 500


class ServiceNowError(RuntimeError):
    pass


def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise ServiceNowError(f"{name} is missing from the .env file.")
    return value


class ServiceNowClient:
    def __init__(self):
        self.token_url = required("SN_TOKEN_URL")
        self.query_url = f"{required('SN_BASE_URL').rstrip('/')}/query"
        self.client_id = required("SN_CLIENT_ID")
        self.client_secret = required("SN_CLIENT_SECRET")
        self.scope = os.getenv("SN_SCOPE", "").strip()
        self.session = requests.Session()
        self.token = None
        self.token_expires = 0

    def get_token(self):
        """Return a valid token, asking for a new one shortly before expiry."""
        if self.token and time.time() < self.token_expires:
            return self.token
        data = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        }
        if self.scope:
            data["scope"] = self.scope
        response = self.session.post(
            self.token_url, data=data, headers={"Accept": "application/json"},
            timeout=TIMEOUT_SECONDS, allow_redirects=False)
        if response.status_code != 200:
            raise ServiceNowError(f"Login failed (HTTP {response.status_code}). Check "
                                  "the client ID, secret and scope.")
        body = response.json()
        if not body.get("access_token"):
            raise ServiceNowError("The token server's reply had no access_token.")
        self.token = body["access_token"]
        self.token_expires = time.time() + int(body.get("expires_in", 300)) - 30
        return self.token

    def build_params(self, table, query, fields, offset):
        """ASSUMPTION: the gateway's /query accepts a table name plus the standard
        ServiceNow parameters. If its documentation differs, change only this."""
        return {
            "table": table,
            "sysparm_query": f"{query}^ORDERBYsys_id",
            "sysparm_fields": ",".join(fields),
            "sysparm_display_value": "false",
            "sysparm_exclude_reference_link": "true",
            "sysparm_limit": PAGE_SIZE,
            "sysparm_offset": offset,
        }

    def _get(self, params):
        return self.session.get(
            self.query_url, params=params,
            headers={"Accept": "application/json",
                     "Authorization": f"Bearer {self.get_token()}"},
            timeout=TIMEOUT_SECONDS, allow_redirects=False)

    def get_records(self, table, query, fields):
        """Read every matching row of a table, page by page."""
        rows, offset, previous = [], 0, None
        while True:
            params = self.build_params(table, query, fields, offset)
            response = self._get(params)
            if response.status_code == 401:  # token rejected: log in again, once
                self.token = None
                response = self._get(params)
            if response.status_code != 200:
                raise ServiceNowError(f"Query on '{table}' failed (HTTP "
                                      f"{response.status_code}): {response.text[:300]}")
            body = response.json()
            page = body.get("result") if isinstance(body, dict) else None
            if not isinstance(page, list):
                found = list(body) if isinstance(body, dict) else type(body).__name__
                raise ServiceNowError(f"Unexpected reply for '{table}': expected a "
                                      f"'result' list, got {found}.")
            if page and page == previous:
                raise ServiceNowError("The gateway is ignoring the page offset.")
            rows.extend(page)
            if len(page) < PAGE_SIZE:
                return rows
            previous = page
            offset += PAGE_SIZE


def test_connection(name, url, method):
    print(f"\nConnecting to {name}...")
    try:
        response = requests.request(
            method=method, url=url, headers={"Accept": "application/json"},
            timeout=TIMEOUT_SECONDS, allow_redirects=False)
        print("HTTP Status:", response.status_code)
        print("Response received from server")
        print("Response Time:", response.elapsed.total_seconds(), "seconds")
    except requests.exceptions.SSLError:
        print("SSL certificate verification failed")
    except requests.exceptions.ConnectionError:
        print("Network connection failed")
    except requests.exceptions.Timeout:
        print("Connection timed out")
    except requests.exceptions.RequestException:
        print("Request failed")


if __name__ == "__main__":
    print("SERVICENOW QA CONNECTIVITY TEST")
    print("=" * 40)
    try:
        test_connection("GE OAuth Token Server", required("SN_TOKEN_URL"), "POST")
        test_connection("ServiceNow QA Gateway",
                        f"{required('SN_BASE_URL').rstrip('/')}/query", "GET")
        print("\nLogging in...")
        ServiceNowClient().get_token()
        print("Login OK, token received")
    except (ServiceNowError, ValueError, requests.RequestException) as error:
        raise SystemExit(f"ERROR: {error}")
