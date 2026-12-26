"""Retrieve robot credentials from the iRobot cloud API.

Uses YOUR OWN iRobot account to fetch YOUR robots' MQTT passwords.
Same API the official iRobot Home app calls — no hacking involved.

Auth flow:
  1. Discover endpoints (get dynamic Gigya API key + iRobot httpBase)
  2. Gigya accounts.login → UID, UIDSignature, signatureTimestamp
  3. iRobot v2/login with Gigya signature → robots dict (with passwords)
"""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request

DISCOVERY_URL = (
    "https://disc-prod.iot.irobotapi.com/v1/discover/endpoints?country_code=US"
)
APP_ID = "ANDROID-C7FB240E-DF34-42D7-AE4E-A8C17079A294"


class CloudError(Exception):
    """Failure while talking to the iRobot/Gigya cloud APIs.

    ``status`` carries the HTTP status code when one was received, and
    ``auth_failed`` records whether the failure was an authentication
    rejection (``True``), clearly not one (``False``), or unknown (``None``).
    """

    def __init__(
        self,
        message: str = "",
        *,
        status: int | None = None,
        auth_failed: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.auth_failed = auth_failed


def _request_json(
    url: str, req: urllib.request.Request, *, timeout: float = 15
) -> dict:
    """Execute *req* and parse a JSON object, normalising every error."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:  # pragma: no cover - defensive body read
            detail = ""
        suffix = f" — {detail}" if detail else ""
        raise CloudError(
            f"HTTP {exc.code} from {url}{suffix}",
            status=exc.code,
            auth_failed=exc.code in (401, 403),
        ) from exc
    except urllib.error.URLError as exc:
        raise CloudError(
            f"Network error contacting {url}: {exc.reason}", auth_failed=False
        ) from exc
    except OSError as exc:
        raise CloudError(
            f"Network error contacting {url}: {exc}", auth_failed=False
        ) from exc
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CloudError(
            f"Invalid JSON response from {url}: {exc}", auth_failed=False
        ) from exc
    if not isinstance(data, dict):
        raise CloudError(
            f"Unexpected JSON response from {url}: expected an object",
            auth_failed=False,
        )
    return data


def _post_form(url: str, data: dict) -> dict:
    """POST url-encoded form data, return parsed JSON."""
    encoded = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=encoded)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    return _request_json(url, req)


def _post_json(url: str, body: dict, headers: dict | None = None) -> dict:
    """POST JSON body, return parsed JSON."""
    encoded = json.dumps(body).encode()
    req = urllib.request.Request(url, data=encoded, headers=headers or {})
    req.add_header("Content-Type", "application/json")
    return _request_json(url, req)


def _get_json(url: str) -> dict:
    """GET and return parsed JSON."""
    req = urllib.request.Request(url)
    return _request_json(url, req)


def discover_endpoints() -> dict:
    """Fetch iRobot discovery endpoint to get dynamic Gigya key and API base.

    Returns dict with keys: gigya_api_key, gigya_base, http_base,
    mqtt_endpoint, deployments.

    ``deployments`` maps each ``svcDeplId`` to its endpoint set
    (httpBase, httpBaseAuth, mqtt, etc.).  ``http_base`` is the latest
    deployment's unauth base (used for ``/v2/login``).
    """
    try:
        data = _get_json(DISCOVERY_URL)
    except CloudError as e:
        raise CloudError(
            f"Failed to fetch discovery endpoints: {e}",
            status=e.status,
            auth_failed=e.auth_failed,
        ) from e
    except Exception as e:
        raise CloudError(
            f"Failed to fetch discovery endpoints: {e}", auth_failed=False
        ) from e

    gigya = data.get("gigya", {})
    api_key = gigya.get("api_key")
    datacenter = gigya.get("datacenter_domain")

    if not api_key:
        raise CloudError("No Gigya API key in discovery response")
    if not datacenter:
        raise CloudError("No Gigya datacenter in discovery response")

    # Index deployments by svcDeplId and pick latest for login base
    raw_deployments = data.get("deployments", {})
    deployments: dict[str, dict] = {}
    http_base = None
    mqtt_endpoint = None
    for ver in sorted(raw_deployments.keys(), reverse=True):
        dep = raw_deployments[ver]
        svc_id = dep.get("svcDeplId", ver)
        deployments[svc_id] = dep
        if not http_base:
            http_base = dep.get("httpBase")
        if not mqtt_endpoint:
            mqtt_endpoint = dep.get("mqtt")

    if not http_base:
        raise CloudError("No httpBase found in discovery deployments")

    return {
        "gigya_api_key": api_key,
        "gigya_base": f"https://accounts.{datacenter}",
        "http_base": http_base,
        "mqtt_endpoint": mqtt_endpoint,
        "deployments": deployments,
    }


def login_gigya(email: str, password: str, api_key: str, gigya_base: str) -> dict:
    """Login to Gigya. Returns dict with uid, uid_signature, signature_timestamp."""
    try:
        resp = _post_form(
            f"{gigya_base}/accounts.login",
            {
                "apiKey": api_key,
                "loginID": email,
                "password": password,
                "targetEnv": "mobile",
            },
        )
    except CloudError as exc:
        raise CloudError(
            f"Gigya login failed: {exc}",
            status=exc.status,
            auth_failed=exc.auth_failed,
        ) from exc
    if resp.get("errorCode", 0) != 0:
        raise CloudError(
            f"Gigya login failed: {resp.get('errorMessage', resp.get('errorDetails', 'unknown'))}",
            auth_failed=True,
        )

    uid = resp.get("UID")
    uid_sig = resp.get("UIDSignature")
    sig_ts = resp.get("signatureTimestamp")

    if not uid or not uid_sig or not sig_ts:
        raise CloudError(
            "Missing UID/UIDSignature/signatureTimestamp in Gigya response"
        )

    return {
        "uid": uid,
        "uid_signature": uid_sig,
        "signature_timestamp": sig_ts,
    }


def login_irobot(gigya_data: dict, http_base: str) -> dict:
    """Login to iRobot API with Gigya signature. Returns full response with robots."""
    body = {
        "app_id": APP_ID,
        "assume_robot_ownership": "0",
        "gigya": {
            "signature": gigya_data["uid_signature"],
            "timestamp": gigya_data["signature_timestamp"],
            "uid": gigya_data["uid"],
        },
    }
    try:
        resp = _post_json(f"{http_base}/v2/login", body)
    except CloudError as e:
        raise CloudError(
            f"iRobot login failed: {e}",
            status=e.status,
            auth_failed=e.auth_failed,
        ) from e

    return resp


def get_robots(
    login_response: dict,
    deployments: dict[str, dict] | None = None,
) -> list[dict]:
    """Extract robot list from iRobot login response.

    Returns list of dicts with keys: blid, password, name, sku,
    softwareVer, svcDeplId, http_base_auth.

    When *deployments* (from :func:`discover_endpoints`) is provided,
    each robot's ``svcDeplId`` is resolved to its authenticated REST
    base URL (``httpBaseAuth``).
    """
    robots_data = login_response.get("robots", {})

    robots: list[dict] = []

    def _build(blid: str, info: dict) -> dict:
        svc = info.get("svcDeplId", "")
        http_base_auth = ""
        irbt_topics = ""
        if deployments and svc and svc in deployments:
            http_base_auth = deployments[svc].get("httpBaseAuth", "")
            irbt_topics = deployments[svc].get("irbtTopics", "")
        return {
            "blid": blid,
            "password": info.get("password", ""),
            "name": info.get("name", ""),
            "sku": info.get("sku", ""),
            "softwareVer": info.get("softwareVer", ""),
            "svcDeplId": svc,
            "http_base_auth": http_base_auth,
            "irbtTopics": irbt_topics,
        }

    if isinstance(robots_data, dict):
        for blid, info in robots_data.items():
            if isinstance(info, dict):
                robots.append(_build(blid, info))
    elif isinstance(robots_data, list):
        for info in robots_data:
            blid = info.get("blid", info.get("robotid", ""))
            robots.append(_build(blid, info))
    return robots


def get_iot_credentials(login_response: dict, mqtt_endpoint: str | None) -> dict:
    """Extract IoT MQTT credentials from iRobot login response.

    Handles both legacy flat format (``iot_token``, ``iot_signature``, …)
    and the newer ``connection_tokens`` array returned when the login
    request includes ``multiple_authorizer_token_support: true``.

    Returns dict with keys: iot_token, iot_clientid, iot_signature,
    iot_authorizer_name, token_expires_ts, cognito_credentials, mqtt_endpoint.
    """
    # Prefer connection_tokens (new format) over flat fields
    conn_tokens = login_response.get("connection_tokens")
    if conn_tokens and isinstance(conn_tokens, list) and conn_tokens:
        ct = conn_tokens[0]
        iot_token = ct.get("iot_token", "")
        iot_clientid = ct.get("client_id", "")
        iot_signature = ct.get("iot_signature", "")
        iot_authorizer_name = ct.get("iot_authorizer_name", "")
    else:
        iot_token = login_response.get("iot_token", "")
        iot_clientid = login_response.get("iot_clientid", "")
        iot_signature = login_response.get("iot_signature", "")
        iot_authorizer_name = login_response.get("iot_authorizer_name", "")

    token_expires_ts = None
    if iot_token:
        try:
            decoded = base64.b64decode(iot_token).decode()
            parsed = json.loads(decoded)
            token_expires_ts = parsed.get("expires_ts")
        except Exception:
            pass

    creds = login_response.get("credentials", {})
    cognito_credentials = {
        "AccessKeyId": creds.get("AccessKeyId", ""),
        "SecretKey": creds.get("SecretKey", ""),
        "SessionToken": creds.get("SessionToken", ""),
        "Expiration": creds.get("Expiration", ""),
    }

    return {
        "iot_token": iot_token,
        "iot_clientid": iot_clientid,
        "iot_signature": iot_signature,
        "iot_authorizer_name": iot_authorizer_name,
        "token_expires_ts": token_expires_ts,
        "cognito_credentials": cognito_credentials,
        "mqtt_endpoint": mqtt_endpoint,
    }


def fetch_robot_credentials(email: str, password: str) -> tuple[list[dict], dict]:
    """Full flow: discover → gigya login → irobot login → extract robots + IoT creds.

    Returns (robots, iot_credentials) tuple.
    """
    endpoints = discover_endpoints()
    gigya_data = login_gigya(
        email,
        password,
        endpoints["gigya_api_key"],
        endpoints["gigya_base"],
    )
    login_resp = login_irobot(gigya_data, endpoints["http_base"])
    robots = get_robots(login_resp, endpoints.get("deployments"))
    iot_creds = get_iot_credentials(login_resp, endpoints.get("mqtt_endpoint"))
    # The command topic prefix comes from the deployment, not the login
    # response. Expose it on the shared IoT credentials as a fallback and
    # keep the per-robot value resolved by get_robots().
    irbt_topics = next(
        (robot.get("irbtTopics", "") for robot in robots if robot.get("irbtTopics")),
        "",
    )
    if irbt_topics:
        iot_creds["irbtTopics"] = irbt_topics
    return robots, iot_creds
