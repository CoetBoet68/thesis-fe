"""One mTLS transport for the workspace's five private services."""

from pathlib import Path

import requests
from config import BERT_ORIGIN, HISTORY_ORIGIN, LLM_ORIGIN, MAPPER_ORIGIN, PROVIDER_API_ORIGIN

TLS_CA = "/run/assistant-api-tls/ca.crt"
TLS_CLIENT = ("/run/assistant-api-tls/tls.crt", "/run/assistant-api-tls/tls.key")
_ORIGINS = frozenset((BERT_ORIGIN, HISTORY_ORIGIN, LLM_ORIGIN, MAPPER_ORIGIN, PROVIDER_API_ORIGIN))


def _tls_files_present() -> bool:
    # Check at call time so a missing or rotating Secret cannot break app startup.
    try:
        return all(Path(path).is_file() for path in (TLS_CA, *TLS_CLIENT))
    except OSError:
        return False


def available(origin: str, configured: str) -> bool:
    return origin in _ORIGINS and configured == origin and _tls_files_present()


def internal_request(origin: str, configured: str, method: str, path: str, **kwargs) -> requests.Response:
    """Only build the URL from a fixed service origin and an internal route."""
    if not available(origin, configured):
        raise requests.RequestException("Secure service configuration unavailable")
    with requests.Session() as session:
        # Ignore ambient proxies, .netrc and CA overrides for private services.
        session.trust_env = False
        try:
            return session.request(
                method=method, url=origin + path, verify=TLS_CA, cert=TLS_CLIENT,
                allow_redirects=False, **kwargs,
            )
        except requests.RequestException:
            raise
        except OSError:
            # A certificate mount may have changed between the check and handshake.
            raise requests.RequestException("Secure service configuration unavailable") from None


def model_headers(name: str, token: str | None) -> dict[str, str]:
    if not token or name.lower() != "x-api-key":
        raise requests.RequestException("Model service authentication unavailable")
    return {"X-API-Key": token}


def require_success(response: requests.Response) -> None:
    # raise_for_status alone would treat a login redirect as a successful write.
    if not 200 <= response.status_code < 300:
        raise requests.HTTPError("Unexpected internal service response", response=response)
