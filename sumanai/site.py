"""Site-wide settings, CMS pages (legal pages etc.), email templates, integrations status,
public media, sitemap.xml and robots.txt.

Branding and regional settings edited in Admin → Settings override the .env defaults
on every request (cached for 30 seconds). API keys and secrets deliberately stay in
.env and are only *shown* (configured / not configured) on the integrations page.
"""
from datetime import date

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, send_from_directory, url_for

from .cache import cached
from .cache import clear as clear_cache
from .db import execute, query
from .emails import TEMPLATES
from .emails import render as render_email
from .lms import render_markdown
from .security import admin_required
from .settings import get_setting, set_setting
from .timeutil import COMMON_TIMEZONES, is_valid_timezone, utcnow_iso
from .uploads import FAVICON_EXTS, IMAGE_EXTS, LOGO_EXTS, folder, remove, save

bp = Blueprint("site", __name__)

CONFIG_KEYS = {"site_name": "SITE_NAME", "support_email": "SUPPORT_EMAIL", "currency": "CURRENCY",
               "default_timezone": "DEFAULT_TIMEZONE", "instructor_name": "INSTRUCTOR_NAME"}
SOCIAL = [("social_linkedin", "LinkedIn", "LINKEDIN_URL"), ("social_github", "GitHub", "GITHUB_URL"),
          ("social_youtube", "YouTube", "YOUTUBE_URL"), ("social_twitter", "X (Twitter)", "TWITTER_URL"),
          ("social_instagram", "Instagram", "INSTAGRAM_URL"), ("social_facebook", "Facebook", "FACEBOOK_URL")]
TEXT_SETTINGS = ["site_name", "tagline", "support_email", "instructor_name", "about_video_url", "research_links",
                 "ga_measurement_id"] + [k for k, _, _ in SOCIAL]
CURRENCIES = ["GBP", "USD", "EUR", "INR", "NPR", "AUD", "CAD"]

LEGAL_PAGES = {
    "privacy": ("Privacy Policy", """> **Template: have this reviewed by a qualified adviser before relying on it.**

## Who we are
{site} ("we") runs this website and its online courses. Contact: {email}.

## What we collect and why
- **Account details** (name, email, password hash, time zone, optional country and photo) to run your account and show live class times correctly. Lawful basis: contract.
- **Learning records** (progress, quiz answers, assignments, grades, certificates, forum and blog posts) to deliver your courses. Lawful basis: contract.
- **Payments** are processed by Stripe or PayPal. We never see or store your card details. We keep order records for tax purposes (legal obligation).
- **Marketing emails** only if you opt in. You can unsubscribe at any time with one click. Lawful basis: consent.
- **Referral & analytics cookies** only if you accept them (see the Cookie Policy). Lawful basis: consent.
- **Login records** (time, browser, a shortened IP address) to keep accounts secure. Lawful basis: legitimate interests.

## Who we share data with
Payment processors (Stripe, PayPal), our email provider, Zoom for live classes, and, if enabled, Mailchimp and our CRM. Each acts on our instructions.

## How long we keep data
Account and learning records for as long as your account is open; order records for 6 years; login records for 12 months.

## Your rights
You can ask to access, correct, export or delete your data, or object to processing, by emailing {email}. You can also complain to the Information Commissioner's Office (ico.org.uk).
"""),
    "terms": ("Terms of Service", """> **Template: have this reviewed by a qualified adviser before relying on it.**

## Using {site}
By creating an account you agree to these terms. Keep your login details private; accounts are for one person.

## Courses and live cohorts
- Self-paced courses give you access for as long as the course is offered.
- Live cohorts run on the dates shown. If we have to reschedule a session we'll tell you and share a recording where possible.
- The All-Access plan renews automatically until you cancel; you keep access until the end of the paid period.

## Payments and refunds
Prices are shown before you pay. Contact {email} before a cohort starts for a full refund. Self-paced courses can be refunded within 14 days if you've completed less than 20% of the lessons.

## Your content
You keep the rights to work you submit. You give us permission to display posts you publish on the platform. Don't post anything unlawful, abusive or that infringes someone else's rights.

## Our content
Course materials are for your personal learning. Please don't share or resell them.

## Liability
We work hard to keep the platform available and accurate, but courses are educational and provided without guarantees of specific outcomes.

## Contact
{email}
"""),
    "cookies": ("Cookie Policy", """> **Template: have this reviewed by a qualified adviser before relying on it.**

## Essential cookies (always on)
- **session**: keeps you logged in and protects forms against forgery.
- **sa_consent**: remembers your cookie choice for a year.

## Optional cookies (only if you click Accept)
- **sa_ref / sa_utm** (30 days): remember the partner link or campaign that brought you here, so we can credit affiliates and see which campaigns work.
- **Google Analytics** (if enabled): anonymous usage statistics.

You can change your mind at any time by clearing cookies for this site.

## Device storage
If you install the app, your device keeps copies of our stylesheet, scripts and an offline page. Never your personal data.
"""),
}


# --- Applying settings ---------------------------------------------------------------------------

def _all_settings() -> dict:
    return cached("site_settings", 30, lambda: {r["key"]: r["value"] for r in query("SELECT key, value FROM site_settings")})[0]


def apply_site_settings() -> None:
    """Overlay admin-edited settings onto app.config (defaults come from .env)."""
    defaults = current_app.extensions.setdefault("site_defaults", {k: current_app.config[v] for k, v in CONFIG_KEYS.items()})
    try:
        values = _all_settings()
    except Exception:  # e.g. before the first migration
        values = {}
    for key, cfg in CONFIG_KEYS.items():
        current_app.config[cfg] = values.get(key) or defaults[key]
    g.site_settings = values


@bp.before_app_request
def _before():
    if request.endpoint != "static":
        apply_site_settings()
        from .tracking import consent
        g.ga_enabled = bool(g.site_settings.get("ga_measurement_id")) and consent() == "yes"


def social_links() -> list[tuple[str, str]]:
    import os
    values = g.get("site_settings", {})
    return [(label, values.get(key) or os.environ.get(env, "")) for key, label, env in SOCIAL
            if values.get(key) or os.environ.get(env)]


def media_url(name: str) -> str:
    return url_for("site.media", name=name) if name else ""


@bp.app_context_processor
def site_context():
    values = g.get("site_settings", {})
    research = []
    for line in (values.get("research_links") or "").splitlines():
        if "|" in line:
            title, url = (p.strip() for p in line.split("|", 1))
            if url.startswith(("https://", "http://")):
                research.append((title, url))
    return {"site": {
        "name": current_app.config["SITE_NAME"], "tagline": values.get("tagline", ""),
        "logo": media_url(values.get("logo", "")), "favicon": media_url(values.get("favicon", "")),
        "photo": media_url(values.get("instructor_photo", "")),
        "about_video": values.get("about_video_url", ""), "research": research,
        "ga_id": values.get("ga_measurement_id", ""), "social": social_links() if request else [],
    }}


# --- Public ------------------------------------------------------------------------------------

def get_page(slug: str):
    row = query("SELECT * FROM pages WHERE slug = ?", (slug,), one=True)
    if row:
        return {"title": row["title"], "body": row["body"], "updated_at": row["updated_at"]}
    if slug in LEGAL_PAGES:
        title, body = LEGAL_PAGES[slug]
        return {"title": title, "body": body.format(site=current_app.config["SITE_NAME"],
                                                    email=current_app.config["SUPPORT_EMAIL"]), "updated_at": None}
    return None


@bp.get("/p/<slug>")
@bp.get("/privacy", defaults={"slug": "privacy"}, endpoint="privacy")
@bp.get("/terms", defaults={"slug": "terms"}, endpoint="terms")
@bp.get("/cookies", defaults={"slug": "cookies"}, endpoint="cookies")
def page(slug):
    p = get_page(slug)
    if p is None:
        abort(404)
    return render_template("site/page.html", page=p, body=render_markdown(p["body"]))


@bp.get("/media/<name>")
def media(name):
    response = send_from_directory(folder("public"), name, max_age=31536000)
    if name.lower().endswith(".svg"):
        # Opened directly, an SVG is a document: forbid scripts, plugins and network loads in it.
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
    return response


@bp.get("/robots.txt")
def robots():
    body = ("User-agent: *\nDisallow: /admin/\nDisallow: /dashboard/\nDisallow: /learn/\nDisallow: /account/\n"
            "Disallow: /checkout/\nDisallow: /notifications/\nDisallow: /affiliate/\n"
            f"Sitemap: {url_for('site.sitemap', _external=True)}\n")
    return Response(body, mimetype="text/plain")


@bp.get("/sitemap.xml")
def sitemap():
    urls = [(url_for(e, _external=True), None) for e in
            ("public.home", "public.courses", "public.about", "public.contact", "blog.index", "events.index",
             "subscriptions.pricing", "shop.bundles", "growth.resources", "coaching.index")]
    for c in query("SELECT slug, updated_at FROM courses WHERE is_published = 1"):
        urls.append((url_for("public.course_detail", slug=c["slug"], _external=True), c["updated_at"][:10]))
    for p in query("SELECT slug, updated_at FROM blog_posts WHERE status = 'published'"):
        urls.append((url_for("blog.post", slug=p["slug"], _external=True), p["updated_at"][:10]))
    for e in query("SELECT slug FROM events WHERE status = 'published'"):
        urls.append((url_for("events.detail", slug=e["slug"], _external=True), None))
    for b in query("SELECT slug FROM bundles WHERE is_published = 1"):
        urls.append((url_for("shop.bundle", slug=b["slug"], _external=True), None))
    for slug in LEGAL_PAGES:
        urls.append((url_for("site.page", slug=slug, _external=True), None))
    xml = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, mod in urls:
        xml.append(f"<url><loc>{loc}</loc>" + (f"<lastmod>{mod}</lastmod>" if mod else "") + "</url>")
    xml.append("</urlset>")
    return Response("\n".join(xml), mimetype="application/xml")


# --- Admin: settings -----------------------------------------------------------------------------

@bp.route("/admin/site", methods=["GET", "POST"])
@admin_required
def admin_settings():
    values = dict(_all_settings())
    errors = {}
    if request.method == "POST":
        f = request.form
        for key in TEXT_SETTINGS:
            v = f.get(key, "").strip()
            if key.startswith("social_") or key == "about_video_url":
                if v and not v.startswith("https://"):
                    errors[key] = "Use a full https:// link."
            if key == "ga_measurement_id" and v and not (v.startswith("G-") and v[2:].isalnum()):
                errors[key] = "Looks like G-XXXXXXXXXX."
            values[key] = v[:2000]
        currency = f.get("currency", "")
        tz = f.get("default_timezone", "")
        if currency not in CURRENCIES:
            errors["currency"] = "Choose a currency."
        if not is_valid_timezone(tz):
            errors["default_timezone"] = "Choose a time zone."
        for plan in ("monthly", "annual"):
            raw = f.get(f"sub_price_{plan}", "").strip() or "0"
            try:
                values[f"sub_price_{plan}"] = str(max(0, round(float(raw) * 100)))
            except ValueError:
                errors[f"sub_price_{plan}"] = "Enter a price like 19 or 19.99 (0 = off)."
        for key in ("instructor_photo",):  # the logo and favicon have their own page: admin_branding
            upload = request.files.get(key)
            if upload and upload.filename:
                stored, _, err = save(upload, "public", IMAGE_EXTS, max_mb=4)
                if err:
                    errors[key] = err
                else:
                    remove("public", values.get(key))
                    values[key] = stored
            elif f.get(f"remove_{key}"):
                remove("public", values.get(key))
                values[key] = ""
        if not errors:
            values["currency"], values["default_timezone"] = currency, tz
            for key, value in values.items():
                set_setting(key, value)
            clear_cache()
            flash("Settings saved.", "success")
            return redirect(url_for("site.admin_settings"))
    current = {k: values.get(k, "") for k in TEXT_SETTINGS + ["instructor_photo"]}
    current["currency"] = values.get("currency") or current_app.config["CURRENCY"]
    current["default_timezone"] = values.get("default_timezone") or current_app.config["DEFAULT_TIMEZONE"]
    current["site_name"] = current["site_name"] or current_app.config["SITE_NAME"]
    current["support_email"] = current["support_email"] or current_app.config["SUPPORT_EMAIL"]
    current["instructor_name"] = current["instructor_name"] or current_app.config["INSTRUCTOR_NAME"]
    for plan in ("monthly", "annual"):
        current[f"sub_price_{plan}"] = f"{int(values.get(f'sub_price_{plan}') or 0) / 100:.2f}"
    return render_template("admin/site_settings.html", form=current, errors=errors, social=SOCIAL,
                           currencies=CURRENCIES, timezones=COMMON_TIMEZONES, media_url=media_url)


# --- Admin: logo & browser icon ---------------------------------------------------------------

BRAND_ASSETS = {
    "logo": {"label": "Logo", "exts": LOGO_EXTS, "max_mb": 2},
    "favicon": {"label": "Browser icon", "exts": FAVICON_EXTS, "max_mb": 1},
}


@bp.get("/admin/branding")
@admin_required
def admin_branding():
    return render_template("admin/branding.html", logo=media_url(get_setting("logo")),
                           favicon=media_url(get_setting("favicon")), assets=BRAND_ASSETS)


@bp.post("/admin/branding/<kind>")
@admin_required
def admin_branding_upload(kind):
    asset = BRAND_ASSETS.get(kind) or abort(404)
    upload = request.files.get(kind)
    if not upload or not upload.filename:
        flash(f"Choose a file first. Your current {asset['label'].lower()} hasn't changed.", "error")
        return redirect(url_for("site.admin_branding") + f"#{kind}")
    stored, _, err = save(upload, "public", asset["exts"], max_mb=asset["max_mb"])
    if err:
        flash(f"{asset['label']} not changed: {err}", "error")
        return redirect(url_for("site.admin_branding") + f"#{kind}")
    old = get_setting(kind)  # uncached: the file to delete must be the one really replaced
    set_setting(kind, stored)
    clear_cache()
    remove("public", old)
    flash(f"{asset['label']} updated. It now shows across the website.", "success")
    return redirect(url_for("site.admin_branding") + f"#{kind}")


@bp.post("/admin/branding/<kind>/remove")
@admin_required
def admin_branding_remove(kind):
    asset = BRAND_ASSETS.get(kind) or abort(404)
    old = get_setting(kind)  # uncached: the file to delete must be the one really replaced
    if old:
        set_setting(kind, "")
        clear_cache()
        remove("public", old)
        flash(f"{asset['label']} removed. The built-in SumanAI Academy {asset['label'].lower()} is shown instead.", "success")
    else:
        flash(f"The built-in {asset['label'].lower()} is already in use.", "info")
    return redirect(url_for("site.admin_branding") + f"#{kind}")


@bp.get("/admin/integrations")
@admin_required
def admin_integrations():
    cfg = current_app.config
    gateways = [n.strip() for n in cfg["PAYMENT_GATEWAY"].split(",")]
    rows = [
        ("Payments", ", ".join(gateways), "PAYMENT_GATEWAY", True),
        ("Stripe", "configured" if cfg["STRIPE_SECRET_KEY"] else "not set", "STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET",
         bool(cfg["STRIPE_SECRET_KEY"]) or "stripe" not in gateways),
        ("Stripe webhook", "configured" if cfg["STRIPE_WEBHOOK_SECRET"] else "not set", "STRIPE_WEBHOOK_SECRET",
         bool(cfg["STRIPE_WEBHOOK_SECRET"]) or "stripe" not in gateways),
        ("PayPal", f"configured ({cfg.get('PAYPAL_MODE')})" if cfg.get("PAYPAL_CLIENT_ID") else "not set",
         "PAYPAL_CLIENT_ID, PAYPAL_CLIENT_SECRET, PAYPAL_MODE", bool(cfg.get("PAYPAL_CLIENT_ID")) or "paypal" not in gateways),
        ("Email (SMTP)", cfg["MAIL_SERVER"] or "not set: emails stay in the Email log", "MAIL_SERVER, MAIL_PORT, MAIL_USERNAME…",
         bool(cfg["MAIL_SERVER"])),
        ("Zoom", "configured" if cfg["ZOOM_ACCOUNT_ID"] else "not set: paste links by hand", "ZOOM_ACCOUNT_ID, ZOOM_CLIENT_ID…",
         bool(cfg["ZOOM_ACCOUNT_ID"])),
        ("Mailchimp", "configured" if cfg["MAILCHIMP_API_KEY"] else "off", "MAILCHIMP_API_KEY, MAILCHIMP_AUDIENCE_ID", True),
        ("CRM webhook", "configured" if cfg["CRM_WEBHOOK_URL"] else "off", "CRM_WEBHOOK_URL, CRM_WEBHOOK_SECRET", True),
        ("Google Analytics", g.site_settings.get("ga_measurement_id") or "off", "Admin → Settings", True),
        ("Site URL", cfg["SITE_URL"], "SITE_URL", cfg["SITE_URL"].startswith("https://") or cfg["TESTING"] or True),
    ]
    return render_template("admin/integrations.html", rows=rows)


# --- Admin: pages -----------------------------------------------------------------------------------

@bp.get("/admin/pages")
@admin_required
def admin_pages():
    stored = {r["slug"]: r for r in query("SELECT * FROM pages ORDER BY slug")}
    pages = [{"slug": s, "title": (stored[s]["title"] if s in stored else LEGAL_PAGES[s][0]),
              "updated_at": stored[s]["updated_at"] if s in stored else None, "legal": True} for s in LEGAL_PAGES]
    pages += [{"slug": s, "title": r["title"], "updated_at": r["updated_at"], "legal": False}
              for s, r in stored.items() if s not in LEGAL_PAGES]
    return render_template("admin/pages.html", pages=pages)


@bp.route("/admin/pages/new", methods=["GET", "POST"])
@bp.route("/admin/pages/<slug>", methods=["GET", "POST"])
@admin_required
def admin_page(slug=None):
    from .admin import slugify
    existing = get_page(slug) if slug else None
    if slug and existing is None:
        abort(404)
    errors = {}
    if request.method == "POST":
        title, body = request.form.get("title", "").strip(), request.form.get("body", "")
        new_slug = slug or slugify(request.form.get("slug") or title)
        if not title:
            errors["title"] = "Title is required."
        if not slug and (get_page(new_slug) or new_slug in {"new"}):
            errors["slug"] = "That address is taken."
        if not errors:
            execute("INSERT INTO pages (slug, title, body, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(slug) DO UPDATE "
                    "SET title = excluded.title, body = excluded.body, updated_at = excluded.updated_at",
                    (new_slug, title, body, utcnow_iso()))
            flash("Page saved.", "success")
            return redirect(url_for("site.admin_page", slug=new_slug))
        form = request.form
    else:
        form = existing or {"title": "", "body": ""}
    return render_template("admin/page_form.html", slug=slug, form=form, errors=errors,
                           preview=render_markdown(form.get("body", "") if hasattr(form, "get") else form["body"]))


@bp.post("/admin/pages/<slug>/delete")
@admin_required
def admin_page_delete(slug):
    execute("DELETE FROM pages WHERE slug = ?", (slug,))
    flash("Page reset to the default." if slug in LEGAL_PAGES else "Page deleted.", "info")
    return redirect(url_for("site.admin_pages"))


# --- Admin: email templates ---------------------------------------------------------------------------

@bp.get("/admin/email-templates")
@admin_required
def admin_email_templates():
    custom = {r["key"]: r["updated_at"] for r in query("SELECT key, updated_at FROM email_templates")}
    return render_template("admin/email_templates.html", templates=TEMPLATES, custom=custom)


@bp.route("/admin/email-templates/<key>", methods=["GET", "POST"])
@admin_required
def admin_email_template(key):
    if key not in TEMPLATES:
        abort(404)
    label, default_subject, default_body, placeholders = TEMPLATES[key]
    if request.method == "POST":
        if request.form.get("action") == "reset":
            execute("DELETE FROM email_templates WHERE key = ?", (key,))
            flash("Template reset to the default.", "info")
        else:
            subject, body = request.form.get("subject", "").strip(), request.form.get("body", "").strip()
            if not subject or not body:
                flash("Subject and body are both required.", "error")
                return redirect(url_for("site.admin_email_template", key=key))
            execute("INSERT INTO email_templates (key, subject, body, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE "
                    "SET subject = excluded.subject, body = excluded.body, updated_at = excluded.updated_at",
                    (key, subject, body, utcnow_iso()))
            flash("Template saved.", "success")
        return redirect(url_for("site.admin_email_template", key=key))
    row = query("SELECT * FROM email_templates WHERE key = ?", (key,), one=True)
    sample = {p: f"[{p}]" for p in placeholders}
    sample.update(first_name="Asha", link=url_for("public.home", _external=True))
    preview_subject, preview_body = render_email(key, **sample)
    return render_template("admin/email_template_form.html", key=key, label=label, placeholders=placeholders + ["site_name"],
                           subject=row["subject"] if row else default_subject, body=row["body"] if row else default_body,
                           custom=bool(row), preview_subject=preview_subject, preview_body=preview_body,
                           today=date.today())
