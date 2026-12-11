"""Role-specific navigation for the two signed-in areas.

* The admin area has its own shell (sidebar + top bar, no public marketing chrome). Each
  item names the permission it needs, so a role only sees what it can open. This is
  presentation only: the server enforces the same permissions on every request
  (security.enforce_admin_area and @admin_required).
* The student area ("My learning") has a consistent sub-navigation across its pages.
"""
from flask import g, request, url_for

from .permissions import has_permission

# (group label, [(label, endpoint, permission, endpoint prefixes that mark it active)])
ADMIN_NAV = [
    ("Overview", [
        ("Dashboard", "admin.index", "dashboard", ("admin.index",)),
        ("Analytics", "analytics.admin_analytics", "analytics", ("analytics.admin_",)),
        ("Calendar", "live_tools.calendar_view", "live", ("live_tools.calendar",)),
    ]),
    ("Teaching", [
        ("Courses", "admin.courses", "dashboard", ("admin.course", "admin.chapter", "admin.material", "admin.cohort",
                                                   "admin.session", "admin.enrollment", "admin_lms.lesson", "admin_lms.quiz",
                                                   "admin_lms.question", "admin_lms.assignment", "admin_lms.submission",
                                                   "admin_lms.grade", "admin_lms.course_", "grading_tools.", "certificates.admin_",
                                                   "content_tools.", "live_tools.attendance", "waitlist.admin_")),
        ("Instructor blog", "admin_lms.blog_list", "content", ("admin_lms.blog",)),
    ]),
    ("Live & bookings", [
        ("Events", "events.admin_list", "live", ("events.admin_",)),
        ("Coaching", "coaching.admin_index", "live", ("coaching.admin_",)),
    ]),
    ("People", [
        ("Students", "students.index", "students", ("students.",)),
        ("Messages", "admin.messages", "messages", ("admin.message",)),
    ]),
    ("Community", [
        ("Comments", "admin_community.comments", "community", ("admin_community.comment",)),
        ("Reviews", "reviews.admin_reviews", "community", ("reviews.admin_review",)),
        ("Testimonials", "reviews.admin_testimonials", "community", ("reviews.admin_testimonial",)),
    ]),
    ("Marketing", [
        ("Announcements", "admin_community.announcements", "comms", ("admin_community.announcement",)),
        ("Site notices", "admin_community.notices", "comms", ("admin_community.notice",)),
        ("Newsletter", "marketing.admin_newsletter", "comms", ("marketing.",)),
        ("Free resources", "growth.admin_lead_magnets", "comms", ("growth.admin_lead",)),
        ("Email sequences", "growth.admin_sequences", "comms", ("growth.admin_sequence", "growth.admin_step")),
        ("Email templates", "site.admin_email_templates", "comms", ("site.admin_email_template",)),
        ("Email log", "admin.outbox", "comms", ("admin.outbox",)),
    ]),
    ("Sales", [
        ("Orders", "admin.orders", "orders_view", ("admin.order", "payments.admin_")),
        ("Coupons", "admin_community.coupons", "finance", ("admin_community.coupon",)),
        ("Bundles", "shop.admin_bundles", "finance", ("shop.admin_",)),
        ("Subscriptions", "subscriptions.admin_list", "finance", ("subscriptions.admin_",)),
        ("Affiliates", "affiliates.admin_list", "finance", ("affiliates.admin_",)),
    ]),
    ("System", [
        ("Site settings", "site.admin_settings", "settings", ("site.admin_settings",)),
        ("Logo & branding", "site.admin_branding", "settings", ("site.admin_branding",)),
        ("Features", "admin_community.settings", "settings", ("admin_community.settings",)),
        ("Pages", "site.admin_pages", "settings", ("site.admin_page",)),
        ("Integrations", "site.admin_integrations", "settings", ("site.admin_integrations",)),
        ("Audit log", "admin.audit_log", "settings", ("admin.audit_log",)),
    ]),
]

# (label, endpoint, endpoint prefixes that mark it active)
STUDENT_NAV = [
    ("My courses", "student.dashboard", ("student.dashboard",)),
    ("Progress", "analytics.my_progress", ("analytics.my_progress",)),
    ("Bookings", "coaching.my_bookings", ("coaching.my_bookings",)),
    ("Achievements", "gamification.index", ("gamification.",)),
    ("My blog posts", "myblog.", ("myblog.",)),
    ("Notifications", "notifications.index", ("notifications.",)),
    ("Affiliate", "affiliates.dashboard", ("affiliates.dashboard",)),
    ("Profile & security", "student.profile", ("student.profile",)),
]


def _active(prefixes) -> bool:
    return (request.endpoint or "").startswith(tuple(prefixes))


def admin_nav() -> list[dict]:
    """The admin menu for the signed-in staff member: only groups/items their role may open."""
    groups = []
    for label, items in ADMIN_NAV:
        visible = [{"label": text, "url": url_for(endpoint), "active": _active(prefixes)}
                   for text, endpoint, permission, prefixes in items if has_permission(g.user, permission)]
        if visible:
            groups.append({"label": label, "items": visible})
    return groups


# A staff account's own pages: no learner areas (courses, progress, bookings, achievements...).
STAFF_ACCOUNT_ENDPOINTS = {"notifications.index", "student.profile"}


def student_nav() -> list[dict]:
    from flask import g

    from .permissions import is_learner
    items = STUDENT_NAV if is_learner(g.user) else [i for i in STUDENT_NAV if i[1] in STAFF_ACCOUNT_ENDPOINTS]
    return [{"label": text, "url": url_for("myblog.index" if endpoint == "myblog." else endpoint), "active": _active(prefixes)}
            for text, endpoint, prefixes in items]
