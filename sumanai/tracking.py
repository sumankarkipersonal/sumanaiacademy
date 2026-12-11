"""Referral and campaign attribution with cookie consent.

* `?ref=CODE` (affiliate link) and `?utm_source=…` (campaign link) are remembered in the
  session for the current visit; that's needed to credit a purchase made right now.
* Persisting them across visits needs a non-essential cookie, so the 30-day cookies
  (`sa_ref`, `sa_utm`) are only set after the visitor accepts the consent banner, which
  appears only to visitors who arrived through such a link (UK PECR / GDPR).
* Attribution is last-click for affiliates and first-touch for campaigns.
"""
from flask import Blueprint, current_app, g, redirect, request, session, url_for

from .db import execute, query
from .security import safe_next_url
from .timeutil import utcnow

bp = Blueprint("tracking", __name__)

CONSENT_COOKIE, REF_COOKIE, UTM_COOKIE = "sa_consent", "sa_ref", "sa_utm"
SESSION_KEYS = ("ref", "utm", "ref_counted")  # survive login (see security.login_user)


def _clean(value: str, n: int = 60) -> str:
    return "".join(ch for ch in (value or "") if ch.isalnum() or ch in "-_. ")[:n].strip()


def consent() -> str | None:
    value = request.cookies.get(CONSENT_COOKIE)
    return value if value in {"yes", "no"} else None


@bp.before_app_request
def capture():
    if request.endpoint == "static" or request.method != "GET":
        return
    code = _clean(request.args.get("ref", ""), 32)
    if code:
        aff = query("SELECT id, user_id, code FROM affiliates WHERE code = ? AND status = 'approved'", (code,), one=True)
        if aff and not (g.get("user") and g.user["id"] == aff["user_id"]):  # no self-referrals
            session["ref"] = aff["code"]
            if session.get("ref_counted") != aff["code"]:  # one click per visit
                session["ref_counted"] = aff["code"]
                execute("INSERT INTO affiliate_clicks (affiliate_id, day, clicks) VALUES (?, ?, 1) "
                        "ON CONFLICT(affiliate_id, day) DO UPDATE SET clicks = clicks + 1",
                        (aff["id"], utcnow().date().isoformat()))
            g.persist_ref = aff["code"]
    source = _clean(request.args.get("utm_source", ""))
    if source and not session.get("utm") and not request.cookies.get(UTM_COOKIE):  # first touch wins
        session["utm"] = "|".join([source, _clean(request.args.get("utm_medium", "")),
                                   _clean(request.args.get("utm_campaign", ""))])
        g.persist_utm = session["utm"]


@bp.after_app_request
def persist(response):
    if consent() == "yes":
        days = current_app.config["AFFILIATE_COOKIE_DAYS"] * 86400
        secure = current_app.config["SESSION_COOKIE_SECURE"]
        for name, value in ((REF_COOKIE, g.get("persist_ref")), (UTM_COOKIE, g.get("persist_utm"))):
            if value:
                response.set_cookie(name, value, max_age=days, httponly=True, samesite="Lax", secure=secure)
    return response


def needs_consent_banner() -> bool:
    return consent() is None and bool(session.get("ref") or session.get("utm"))


def current_ref_code() -> str | None:
    code = session.get("ref") or (request.cookies.get(REF_COOKIE) if consent() == "yes" else None)
    return _clean(code, 32) or None


def current_utm() -> tuple[str, str, str]:
    raw = session.get("utm") or (request.cookies.get(UTM_COOKIE) if consent() == "yes" else "") or ""
    parts = (raw.split("|") + ["", "", ""])[:3]
    return tuple(_clean(p) for p in parts)


@bp.app_context_processor
def banner_context():
    from .settings import get_setting
    analytics_on = bool(get_setting("ga_measurement_id"))
    return {"cookie_banner": needs_consent_banner() or (analytics_on and consent() is None),
            "analytics_consent": consent() == "yes"}


@bp.post("/privacy/cookies")
def cookie_choice():
    choice = "yes" if request.form.get("choice") == "accept" else "no"
    response = redirect(safe_next_url(request.form.get("next")) or url_for("public.home"))
    secure = current_app.config["SESSION_COOKIE_SECURE"]
    response.set_cookie(CONSENT_COOKIE, choice, max_age=365 * 86400, httponly=True, samesite="Lax", secure=secure)
    if choice == "yes":
        days = current_app.config["AFFILIATE_COOKIE_DAYS"] * 86400
        if session.get("ref"):
            response.set_cookie(REF_COOKIE, session["ref"], max_age=days, httponly=True, samesite="Lax", secure=secure)
        if session.get("utm"):
            response.set_cookie(UTM_COOKIE, session["utm"], max_age=days, httponly=True, samesite="Lax", secure=secure)
    else:
        response.delete_cookie(REF_COOKIE)
        response.delete_cookie(UTM_COOKIE)
    return response
