"""Installable web app (PWA): web manifest, service worker and offline page.

The service worker is served from the site root so it can control every page. It
caches only public, versioned static assets and an offline page; signed-in pages are
always fetched from the network and never stored, so private data stays off the device.
"""
import hashlib
import json

from flask import Blueprint, Response, current_app, g, render_template, url_for

bp = Blueprint("pwa", __name__)

PRECACHE = ["css/site.css", "js/app.js", "favicon.svg", "icons/icon-192.png"]


@bp.get("/manifest.webmanifest")
def manifest():
    data = {
        "name": current_app.config["SITE_NAME"],
        "short_name": "SumanAI",
        "description": "Learn AI, Python and Web Development with Suman Karki: live cohorts and self-paced courses.",
        "start_url": url_for("student.dashboard") + "?source=pwa",
        "scope": "/",
        "display": "standalone",
        "background_color": "#F3F4F6",
        "theme_color": "#1E3A8A",
        "icons": [
            {"src": url_for("static", filename="icons/icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": url_for("static", filename="icons/icon-512.png"), "sizes": "512x512", "type": "image/png"},
            {"src": url_for("static", filename="icons/maskable-512.png"), "sizes": "512x512", "type": "image/png",
             "purpose": "maskable"},
        ],
        "shortcuts": [
            {"name": "My Courses", "url": url_for("student.dashboard")},
            {"name": "Notifications", "url": url_for("notifications.index")},
            {"name": "Browse courses", "url": url_for("public.courses")},
        ],
    }
    return Response(json.dumps(data), mimetype="application/manifest+json", headers={"Cache-Control": "public, max-age=3600"})


@bp.get("/sw.js")
def service_worker():
    assets = [url_for("static", filename=f) for f in PRECACHE]
    logo = g.get("site_settings", {}).get("logo")
    if logo:  # the offline page shows the uploaded logo; a new logo changes the cache version
        assets.append(url_for("site.media", name=logo))
    offline = url_for("pwa.offline")
    # The cache name changes whenever an asset's fingerprint changes, so old caches are cleaned up.
    version = hashlib.sha1("|".join(assets).encode(), usedforsecurity=False).hexdigest()[:10]  # stable across workers
    body = render_template("pwa/sw.js", assets=json.dumps(assets + [offline]), offline=json.dumps(offline), version=version)
    return Response(body, mimetype="application/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@bp.get("/offline")
def offline():
    return render_template("pwa/offline.html")
