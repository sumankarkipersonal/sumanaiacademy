"""Role-based access control for staff accounts.

Roles: admin (super admin, everything) · instructor · ta (teaching assistant, limited to
assigned courses) · content_manager · support · student.

Every admin endpoint maps to one permission below. Anything not listed is admin-only,
so a new page is locked down until someone deliberately opens it to other roles.
"""
STAFF_ROLES = ("admin", "instructor", "ta", "content_manager", "support")
ROLE_LABELS = {"student": "Student", "admin": "Super admin", "instructor": "Instructor", "ta": "Teaching assistant",
               "content_manager": "Content manager", "support": "Support"}

PERMISSION_LABELS = {
    "dashboard": "Admin dashboard", "content": "Courses, lessons, quizzes, assignments & instructor blog",
    "grading": "Grading, quiz results & certificates", "live": "Cohorts, live sessions, attendance, events & coaching bookings",
    "students": "Student directory, notes & manual enrollment", "community": "Forums, comments, student posts & reviews",
    "comms": "Announcements, notices, newsletter, email templates & lead magnets", "analytics": "Analytics",
    "finance": "Orders, refunds, coupons, affiliates, bundles & subscriptions", "orders_view": "View orders",
    "messages": "Contact inbox", "settings": "Site settings, pages & staff roles",
}

ROLE_PERMISSIONS = {
    "admin": set(PERMISSION_LABELS),
    "instructor": {"dashboard", "content", "grading", "live", "students", "community", "comms", "analytics", "messages",
                   "orders_view"},
    "ta": {"dashboard", "grading", "community", "students"},          # scoped to assigned courses
    "content_manager": {"dashboard", "content", "community"},
    "support": {"dashboard", "students", "messages", "orders_view"},
    "student": set(),
}
COURSE_SCOPED_ROLES = {"ta"}

# endpoint (or "blueprint.") -> permission. Exact names win over blueprint prefixes.
ENDPOINT_PERMISSIONS = {
    "admin.index": "dashboard", "admin.courses": "dashboard",
    # content
    "admin.course_form": "content", "admin.course_manage": "content", "admin.course_publish": "content",
    "admin.course_delete": "content", "admin.chapter_create": "content",
    "admin.chapter_move": "content", "admin.chapter_delete": "content", "admin.material_create": "content",
    "admin.material_delete": "content", "admin_lms.lesson_create": "content", "admin_lms.lesson_edit": "content",
    "admin_lms.lesson_move": "content", "admin_lms.lesson_delete": "content", "admin_lms.quiz_manage": "content",
    "admin_lms.question_create": "content", "admin_lms.question_delete": "content", "admin_lms.quiz_delete": "content",
    "admin_lms.assignment_form": "content", "admin_lms.blog_list": "content", "admin_lms.blog_form": "content",
    "admin_lms.blog_delete": "content", "content_tools.": "content",
    # grading
    "admin_lms.submissions": "grading", "admin_lms.grade_submission": "grading", "admin_lms.submission_download": "grading",
    "admin_lms.quiz_results": "grading", "certificates.admin_issue": "grading", "certificates.admin_revoke": "grading",
    "grading_tools.": "grading",
    # live
    "admin.cohort_form": "live", "admin.cohort_manage": "live", "admin.cohort_generate_sessions": "live",
    "admin.cohort_create_zoom": "live", "admin.session_create": "live", "admin.session_update": "live",
    "admin.session_cancel": "live", "admin.session_delete": "live", "live_tools.": "live", "events.admin_": "live", "waitlist.admin_": "live", "coaching.admin_": "live",
    # students
    "admin.enrollment_add": "students", "admin.enrollment_toggle": "students", "admin_lms.course_enrollment_add": "students",
    "admin_lms.course_students": "students", "students.": "students", "students.change_role": "settings",
    "students.delete_account": "settings",
    # community
    "admin_community.blog_review": "community", "admin_community.blog_feature": "community",
    "admin_community.comments": "community", "admin_community.comment_action": "community", "reviews.admin_": "community",
    # comms
    "admin_community.notices": "comms", "admin_community.notice_delete": "comms", "admin_community.announcements": "comms",
    "admin.outbox": "comms", "marketing.admin_newsletter": "comms", "marketing.subscribers_csv": "comms",
    "growth.admin_": "comms", "site.admin_email_templates": "comms", "site.admin_email_template": "comms",
    # analytics / finance
    "analytics.admin_analytics": "analytics", "analytics.transactions_csv": "finance",
    "admin.orders": "orders_view", "admin.order_mark_refunded": "finance", "payments.admin_refund": "finance",
    "admin_community.coupons": "finance", "admin_community.coupon_form": "finance", "admin_community.coupon_toggle": "finance",
    "admin_community.coupon_delete": "finance", "affiliates.admin_": "finance", "shop.admin_": "finance", "subscriptions.admin_": "finance",
    # messages
    "admin.messages": "messages", "admin.message_read": "messages",
    # settings
    "admin_community.settings": "settings", "site.admin_": "settings", "admin.audit_log": "settings",
}


def is_staff(user) -> bool:
    return bool(user) and user["role"] in STAFF_ROLES


def is_learner(user) -> bool:
    """Learner participation is for student accounts only: buying, enrolling, registering,
    booking, joining waitlists, recording progress, taking quizzes, submitting work, claiming
    certificates and reviewing. Staff manage courses in the admin area and open the course
    player as a read-only preview (see lms.can_access_course / learn._player_context), so
    managing a course never turns a staff account into one of its students."""
    return bool(user) and user["role"] == "student"


def has_permission(user, permission: str) -> bool:
    if not user:
        return False
    return permission in ROLE_PERMISSIONS.get(user["role"], set())


def permission_for(endpoint: str | None) -> str:
    """The permission an admin endpoint needs; unknown endpoints are admin-only ('settings')."""
    if not endpoint:
        return "settings"
    if endpoint in ENDPOINT_PERMISSIONS:
        return ENDPOINT_PERMISSIONS[endpoint]
    best = ""
    for key in ENDPOINT_PERMISSIONS:
        if key.endswith((".", "_")) and endpoint.startswith(key) and len(key) > len(best):
            best = key
    return ENDPOINT_PERMISSIONS[best] if best else "settings"
