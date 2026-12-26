"""Common response checks for internal services."""

import requests


def require_success(response: requests.Response) -> None:
    # raise_for_status alone would treat a login redirect as a successful write.
    if not 200 <= response.status_code < 300:
        raise requests.HTTPError("Unexpected internal service response", response=response)
