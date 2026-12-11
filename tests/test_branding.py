"""Admin → Logo & branding (upload, replace and remove the site logo and browser icon) and the
brand colour palette from the SumanAI Academy Logo Design Plan. Each change is checked where
visitors see it (public header and footer, admin bar, favicon link, offline page, service
worker), on disk and in the database; every refusal is checked too."""
import io
import re
from pathlib import Path

import pytest

from sumanai import db
from sumanai.uploads import svg_is_safe

from .conftest import Client, make_user

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
ICO = b"\x00\x00\x01\x00" + b"\x00" * 64
SAFE_SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 100"><circle cx="50" cy="50" r="40" '
            b'fill="none" stroke="#1E3A8A" stroke-width="6"/><text x="110" y="60" fill="#1E3A8A">SumanAI</text></svg>')


def _admin(app, role="admin"):
    make_user(app, f"{role}@brand.test", role)
    c = Client(app)
    c.login(f"{role}@brand.test")
    return c


def _setting(app, key):
    with app.app_context():
        row = db.query("SELECT value FROM site_settings WHERE key = ?", (key,), one=True)
    return row["value"] if row else ""


def _upload(c, kind, data, filename):
    return c.post(f"/admin/branding/{kind}", {kind: (io.BytesIO(data), filename)}, content_type="multipart/form-data")


def _public(app, name):
    return Path(app.config["UPLOAD_FOLDER"]) / "public" / name


def test_logo_upload_shows_everywhere_and_replacing_or_removing_cleans_up(app):
    admin = _admin(app)
    page = admin.get("/admin/branding").get_data(as_text=True)
    assert "You're using the built-in SumanAI Academy logo" in page
    assert 'href="/admin/branding"' in page                       # in the admin menu

    r = _upload(admin, "logo", PNG, "my-logo.png")
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/branding#logo")
    first = _setting(app, "logo")
    assert first.endswith(".png") and _public(app, first).read_bytes() == PNG
    assert "Logo updated" in admin.get("/admin/branding").get_data(as_text=True)

    src = f'src="/media/{first}"'
    home = Client(app).get("/").get_data(as_text=True)              # anonymous visitor, fresh settings cache
    assert home.count(src) == 2                                    # header and footer
    assert "brand-lockup" not in home
    assert src in admin.get("/admin/").get_data(as_text=True)      # admin bar
    assert src in Client(app).get("/offline").get_data(as_text=True)
    assert f"/media/{first}" in Client(app).get("/sw.js").get_data(as_text=True)  # cached for offline use
    assert Client(app).get(f"/media/{first}").status_code == 200

    _upload(admin, "logo", PNG + b"v2", "new-logo.png")            # replace: old file deleted
    second = _setting(app, "logo")
    assert second != first and _public(app, second).exists() and not _public(app, first).exists()

    r = admin.post("/admin/branding/logo/remove")                 # remove: back to the built-in logo
    assert r.status_code == 302 and _setting(app, "logo") == "" and not _public(app, second).exists()
    home = Client(app).get("/").get_data(as_text=True)
    assert "/media/" + second not in home and home.count("brand-lockup") == 2
    assert "built-in SumanAI Academy logo is shown instead" in admin.get("/admin/branding").get_data(as_text=True)


def test_logo_refusals_leave_the_current_logo_alone(app):
    admin = _admin(app)
    _upload(admin, "logo", PNG, "keep.png")
    kept = _setting(app, "logo")
    for data, name, message in [
        (b"not an image", "fake.png", "doesn&#39;t look like a valid .png"),
        (PNG, "logo.gif", "Please upload one of"),
        (PNG + b"\x00" * (2 * 1024 * 1024), "huge.png", "up to 2 MB"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "x.svg", "That SVG can&#39;t be used"),
    ]:
        r = _upload(admin, "logo", data, name)
        assert r.status_code == 302
        assert message in admin.get("/admin/branding").get_data(as_text=True), name
        assert _setting(app, "logo") == kept and _public(app, kept).exists()
    r = admin.post("/admin/branding/logo", {}, content_type="multipart/form-data")
    assert "Choose a file first" in admin.get("/admin/branding").get_data(as_text=True)
    assert _setting(app, "logo") == kept
    assert admin.post("/admin/branding/banner").status_code == 404   # only logo and favicon exist
    files = sorted(p.name for p in (Path(app.config["UPLOAD_FOLDER"]) / "public").iterdir())
    assert files == [kept]                                          # no stray files from refused uploads


def test_svg_logo_is_accepted_and_served_sandboxed(app):
    admin = _admin(app)
    _upload(admin, "logo", SAFE_SVG, "logo.svg")
    name = _setting(app, "logo")
    assert name.endswith(".svg")
    r = Client(app).get(f"/media/{name}")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml"
    assert "sandbox" in r.headers["Content-Security-Policy"] and "default-src 'none'" in r.headers["Content-Security-Policy"]


@pytest.mark.parametrize("svg", [
    b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><text>x</text></a></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink"><image x:href="https://evil.test/a.png"/></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject></svg>',
    b'<!DOCTYPE svg [<!ENTITY a "aaaa">]><svg xmlns="http://www.w3.org/2000/svg"><text>&a;</text></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><style>@import url(https://evil.test/x.css);</style></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(https://evil.test/p)"/></svg>',
    b'<html><body>not svg</body></html>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><unclosed></svg>',
    "<svg xmlns='http://www.w3.org/2000/svg'>\udcff</svg>".encode("utf-8", "surrogateescape"),
])
def test_unsafe_or_broken_svg_is_refused(svg):
    assert not svg_is_safe(svg)


def test_safe_svg_features_are_allowed():
    assert svg_is_safe(SAFE_SVG)
    assert svg_is_safe(b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink">'
                       b'<defs><linearGradient id="g"/></defs><rect fill="url(#g)"/><use x:href="#g"/></svg>')


def test_favicon_upload_replaces_the_browser_icon_and_can_be_removed(app):
    admin = _admin(app)
    home = Client(app).get("/").get_data(as_text=True)
    assert re.search(r'<link rel="icon" href="/static/favicon\.svg[^"]*" type="image/svg\+xml">', home)

    _upload(admin, "favicon", ICO, "favicon.ico")
    icon = _setting(app, "favicon")
    assert icon.endswith(".ico")
    assert f'<link rel="icon" href="/media/{icon}">' in Client(app).get("/").get_data(as_text=True)
    assert f'<link rel="icon" href="/media/{icon}">' in Client(app).get("/offline").get_data(as_text=True)

    _upload(admin, "favicon", PNG, "x.jpg")                         # JPG isn't a favicon format here
    assert "Browser icon not changed" in admin.get("/admin/branding").get_data(as_text=True)
    assert _setting(app, "favicon") == icon

    admin.post("/admin/branding/favicon/remove")
    assert _setting(app, "favicon") == "" and not _public(app, icon).exists()
    assert 'href="/static/favicon.svg' in Client(app).get("/").get_data(as_text=True)
    admin.post("/admin/branding/favicon/remove")                    # removing twice is harmless
    assert "already in use" in admin.get("/admin/branding").get_data(as_text=True)


@pytest.mark.parametrize("role", ["instructor", "ta", "content_manager", "support"])
def test_only_settings_admins_can_change_branding(app, role):
    staff = _admin(app, role)
    assert staff.get("/admin/branding").status_code == 403
    assert _upload(staff, "logo", PNG, "x.png").status_code == 403
    assert staff.post("/admin/branding/logo/remove").status_code == 403
    assert _setting(app, "logo") == ""
    assert 'href="/admin/branding"' not in staff.get("/admin/").get_data(as_text=True)


def test_student_and_visitor_cannot_reach_branding(app):
    make_user(app, "kid@brand.test")
    student = Client(app)
    student.login("kid@brand.test")
    assert student.get("/admin/branding").status_code in (302, 403)
    assert _upload(student, "logo", PNG, "x.png").status_code in (302, 403)
    assert _upload(Client(app), "logo", PNG, "x.png").status_code in (302, 403)
    assert _setting(app, "logo") == ""


def test_site_settings_no_longer_takes_the_logo_but_keeps_it(app):
    admin = _admin(app)
    _upload(admin, "logo", PNG, "keep.png")
    kept = _setting(app, "logo")
    page = admin.get("/admin/site").get_data(as_text=True)
    assert 'name="logo"' not in page and 'href="/admin/branding"' in page
    form = {"site_name": "SumanAI Academy", "support_email": "help@example.com", "instructor_name": "Suman",
            "currency": "GBP", "default_timezone": "Europe/London", "sub_price_monthly": "0", "sub_price_annual": "0"}
    assert admin.post("/admin/site", form).status_code == 302
    assert _setting(app, "logo") == kept and _public(app, kept).exists()


def test_brand_palette_is_applied(app):
    c = Client(app)
    css = c.get("/static/css/site.css").get_data(as_text=True)
    for token in ("--deep-blue: #1E3A8A", "--teal: #14B8A6", "--orange: #F97316", "--purple: #8B5CF6",
                  "--light-gray: #F3F4F6", "--dark-gray: #374151", "--near-black: #111827",
                  "--brand: var(--deep-blue)", "--ink: var(--near-black)", "--bg: var(--light-gray)"):
        assert token in css, token
    assert "#3a3dd8" not in css.lower()                             # the old indigo is gone
    home = c.get("/").get_data(as_text=True)
    assert '<meta name="theme-color" content="#1E3A8A">' in home
    assert 'stroke="#1E3A8A"' in home and 'fill="#F97316"' in home and 'fill="#8B5CF6"' in home   # built-in mark
    manifest = c.get("/manifest.webmanifest").get_json()
    assert manifest["theme_color"] == "#1E3A8A" and manifest["background_color"] == "#F3F4F6"
    assert "#1E3A8A" in c.get("/static/favicon.svg").get_data(as_text=True)
