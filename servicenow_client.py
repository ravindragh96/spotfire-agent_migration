
"""
ServiceNow QA connection and OAuth authentication.

Responsibilities:
    1. Load configuration from .env
    2. Generate OAuth access token
    3. Cache and refresh token
    4. Provide authenticated HTTP session
"""

import os
import time

import requests
from dotenv import load_dotenv

load_dotenv()

TIMEOUT_SECONDS = 30


class ServiceNowError(RuntimeError):
    pass


# ==========================================================
# LOAD CONFIGURATION
# ==========================================================

def required(name):

    value = os.getenv(name, "").strip()

    if not value:
        raise ServiceNowError(
            f"{name} is missing from the .env file."
        )

    return value


# ==========================================================
# SERVICENOW CLIENT
# ==========================================================

class ServiceNowClient:

    def __init__(self):

        self.token_url = required("SN_TOKEN_URL")

        # Retain existing base URL
        self.base_url = required("SN_BASE_URL")

        self.query_url = self.base_url.rstrip("/")

        # Prevent duplicate /query
        if not self.query_url.endswith("/query"):
            self.query_url += "/query"

        self.client_id = required("SN_CLIENT_ID")
        self.client_secret = required("SN_CLIENT_SECRET")

        self.functional_sso = required(
            "SN_FUNCTIONAL_SSO"
        )

        self.scope = os.getenv(
            "SN_SCOPE", "api"
        ).strip() or "api"

        self.session = requests.Session()

        self.token = None
        self.token_expires = 0


    # ======================================================
    # GENERATE ACCESS TOKEN
    # ======================================================

    def get_token(self):

        if (
            self.token
            and time.monotonic() < self.token_expires
        ):
            return self.token

        print("\nConnecting to GE OAuth Token Server...")

        payload = {
            "grant_type": "client_credentials",
            "scope": self.scope,
            "response_type": "json"
        }

        headers = {
            "Accept": "application/json",
            "Content-Type":
                "application/x-www-form-urlencoded"
        }

        response = self.session.post(
            self.token_url,
            auth=(
                self.client_id,
                self.client_secret
            ),
            data=payload,
            headers=headers,
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False
        )

        print("Token API Status:", response.status_code)

        print(
            "Response Time:",
            response.elapsed.total_seconds(),
            "seconds"
        )

        if response.status_code != 200:

            print(
                "Allowed Methods:",
                response.headers.get("Allow")
            )

            raise ServiceNowError(
                f"OAuth authentication failed "
                f"(HTTP {response.status_code})"
            )

        body = response.json()

        self.token = body.get("access_token")

        if not self.token:
            raise ServiceNowError(
                "Access token missing in response"
            )

        expires_in = int(body.get("expires_in", 300))

        self.token_expires = (
            time.monotonic()
            + max(expires_in - 30, 0)
        )

        print("OAuth authentication successful")
        print("Access token received")

        return self.token


    # ======================================================
    # AUTHENTICATED SESSION
    # ======================================================

    def get_session(self):

        token = self.get_token()

        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json"
        })

        return self.session


    # ======================================================
    # CLOSE SESSION
    # ======================================================

    def close(self):

        self.session.close()


# ==========================================================
# INDEPENDENT AUTHENTICATION TEST
# ==========================================================

if __name__ == "__main__":

    print("=" * 50)
    print("SERVICENOW QA AUTHENTICATION TEST")
    print("=" * 50)

    client = None

    try:

        client = ServiceNowClient()

        client.get_session()

        print("\nAuthentication Status: SUCCESS")

        print(
            "Configured Query Endpoint:",
            client.query_url
        )

    except requests.exceptions.SSLError:

        print("SSL certificate verification failed")
        raise SystemExit(1)

    except requests.exceptions.ConnectionError:

        print("Network connection failed")
        raise SystemExit(1)

    except requests.exceptions.Timeout:

        print("Connection timed out")
        raise SystemExit(1)

    except (
        ServiceNowError,
        ValueError,
        requests.RequestException
    ) as error:

        print("ERROR:", error)
        raise SystemExit(1)

    finally:

        if client:
            client.close()
