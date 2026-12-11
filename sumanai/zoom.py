"""Zoom integration using a Server-to-Server OAuth app (no user login flow needed).

Create one in the Zoom App Marketplace ("Server-to-Server OAuth"), grant the
meeting:write / meeting:read scopes, and set ZOOM_ACCOUNT_ID, ZOOM_CLIENT_ID and
ZOOM_CLIENT_SECRET. Without them the admin falls back to pasting links by hand.
"""
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from flask import current_app

TOKEN_URL = "https://zoom.us/oauth/token"
API = "https://api.zoom.us/v2"


class ZoomError(RuntimeError):
    pass


class ZoomClient:
    def __init__(self, account_id: str, client_id: str, client_secret: str, host_user: str = "me"):
        self.account_id, self.client_id, self.client_secret = account_id, client_id, client_secret
        self.host_user = host_user
        self._token, self._token_expiry = None, 0.0

    def _request(self, method: str, url: str, body: dict | None = None, headers: dict | None = None,
                 form: bool = False) -> dict:
        data = None
        hdrs = dict(headers or {})
        if body is not None:
            data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
            hdrs["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raise ZoomError(f"Zoom API {exc.code}: {exc.read()[:300]!r}") from exc
        except urllib.error.URLError as exc:
            raise ZoomError(f"Could not reach Zoom: {exc.reason}") from exc

    def _auth(self) -> dict:
        if not self._token or time.time() > self._token_expiry - 60:
            basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
            tok = self._request("POST", TOKEN_URL, {"grant_type": "account_credentials", "account_id": self.account_id},
                                headers={"Authorization": f"Basic {basic}"}, form=True)
            self._token, self._token_expiry = tok["access_token"], time.time() + int(tok.get("expires_in", 3600))
        return {"Authorization": f"Bearer {self._token}"}

    @staticmethod
    def _payload(topic: str, starts_at_utc: str, duration_minutes: int, agenda: str = "") -> dict:
        return {
            "topic": topic[:200],
            "type": 2,  # scheduled meeting
            "start_time": starts_at_utc.replace("+00:00", "Z"),
            "duration": duration_minutes,
            "timezone": "UTC",
            "agenda": agenda[:2000],
            "settings": {"join_before_host": False, "waiting_room": True, "mute_upon_entry": True,
                         "auto_recording": "none"},
        }

    def create_meeting(self, topic: str, starts_at_utc: str, duration_minutes: int, agenda: str = "") -> dict:
        m = self._request("POST", f"{API}/users/{self.host_user}/meetings",
                          self._payload(topic, starts_at_utc, duration_minutes, agenda), headers=self._auth())
        return {"id": str(m["id"]), "join_url": m["join_url"]}

    def update_meeting(self, meeting_id: str, topic: str, starts_at_utc: str, duration_minutes: int, agenda: str = "") -> None:
        self._request("PATCH", f"{API}/meetings/{urllib.parse.quote(meeting_id)}",
                      self._payload(topic, starts_at_utc, duration_minutes, agenda), headers=self._auth())

    def delete_meeting(self, meeting_id: str) -> None:
        self._request("DELETE", f"{API}/meetings/{urllib.parse.quote(meeting_id)}", headers=self._auth())


def get_zoom_client():
    """Return a configured client, or None when Zoom isn't set up. Tests inject a fake via ZOOM_CLIENT."""
    cfg = current_app.config
    if cfg.get("ZOOM_CLIENT") is not None:
        return cfg["ZOOM_CLIENT"]
    if cfg.get("ZOOM_ACCOUNT_ID") and cfg.get("ZOOM_CLIENT_ID") and cfg.get("ZOOM_CLIENT_SECRET"):
        return ZoomClient(cfg["ZOOM_ACCOUNT_ID"], cfg["ZOOM_CLIENT_ID"], cfg["ZOOM_CLIENT_SECRET"],
                          cfg.get("ZOOM_HOST_USER") or "me")
    return None


# --- Phase 5: attendance import and host links ----------------------------------------------------

def _past_participants(self, meeting_id: str) -> list[dict]:
    """Everyone who joined a finished meeting: [{email, name, minutes}]. Needs the
    report:read / meeting:read:past_meeting scope (Pro accounts and above)."""
    out, token = [], ""
    while True:
        url = f"{API}/past_meetings/{urllib.parse.quote(meeting_id)}/participants?page_size=300"
        if token:
            url += f"&next_page_token={urllib.parse.quote(token)}"
        data = self._request("GET", url, headers=self._auth())
        for p in data.get("participants", []):
            out.append({"email": (p.get("user_email") or "").lower(), "name": p.get("name", ""),
                        "minutes": int(p.get("duration", 0)) // 60})
        token = data.get("next_page_token") or ""
        if not token:
            return out


def _start_url(self, meeting_id: str) -> str:
    """The host's start link (short-lived, so fetched when the instructor clicks)."""
    return self._request("GET", f"{API}/meetings/{urllib.parse.quote(meeting_id)}", headers=self._auth())["start_url"]


ZoomClient.participants = _past_participants
ZoomClient.start_url = _start_url
