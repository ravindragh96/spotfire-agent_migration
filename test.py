
import os
import requests
from dotenv import load_dotenv

load_dotenv()

TOKEN_URL = os.getenv("SN_TOKEN_URL")
BASE_URL = os.getenv("SN_BASE_URL")

QUERY_URL = BASE_URL.rstrip("/") + "/query"


def test_connection(name, url, method):

    print(f"\nTesting {name}...")

    try:
        response = requests.request(
            method=method,
            url=url,
            timeout=30,
            allow_redirects=False
        )

        print("Status Code:", response.status_code)
        print("HTTP response received")
        print("Response Time:",
              response.elapsed.total_seconds())

    except requests.exceptions.SSLError:
        print("SSL certificate error")

    except requests.exceptions.Timeout:
        print("Connection timed out")

    except requests.exceptions.ConnectionError:
        print("Network connection failed")

    except requests.exceptions.RequestException:
        print("Request failed")


test_connection(
    "OAuth Server",
    TOKEN_URL,
    "POST"
)

test_connection(
    "ServiceNow QA",
    QUERY_URL,
    "GET"
)
