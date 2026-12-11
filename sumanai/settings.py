"""Admin-editable site settings stored in the `site_settings` table."""
from .db import execute, query

DEFAULTS = {
    "student_blogging": "1",           # enrolled students may write posts for review
    "comments_enabled": "1",           # logged-in users may comment on blog posts
    "comments_require_approval": "0",  # hold new comments for moderation
    "reviews_require_approval": "0",   # hold new course reviews for moderation
}
LABELS = {
    "student_blogging": "Student blogging (enrolled students can submit posts for your review)",
    "comments_enabled": "Blog comments (logged-in users can comment on published posts)",
    "comments_require_approval": "Hold new comments for approval before they appear",
    "reviews_require_approval": "Hold new course reviews for approval before they appear",
}


def get_setting(key: str) -> str:
    row = query("SELECT value FROM site_settings WHERE key = ?", (key,), one=True)
    return row["value"] if row else DEFAULTS.get(key, "")


def setting_on(key: str) -> bool:
    return get_setting(key) == "1"


def set_setting(key: str, value: str) -> None:
    execute("INSERT INTO site_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
