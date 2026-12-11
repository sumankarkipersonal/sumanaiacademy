"""Affiliate programme: applications, referral links, click tracking, commissions with a
refund hold, the affiliate dashboard and admin approval & payouts.

Lifecycle of a commission: created `pending` when a referred order is paid → `approved`
by `run-jobs` once the refund window (AFFILIATE_HOLD_DAYS) passes with the order still
paid → `paid` when the admin records a payout. Refunded orders `void` their commission.
"""
import re
import secrets
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .db import execute, query, sql_int, transaction
from .notifications import admin_ids, notify, path_for
from .security import admin_required, login_required
from .timeutil import utcnow, utcnow_iso
from .tracking import current_ref_code

bp = Blueprint("affiliates", __name__)
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{3,24}$")


# --- Domain ---------------------------------------------------------------------------------

def referrer_for(buyer_id: int):
    """The approved affiliate credited for this visitor's purchase, or None (never themselves)."""
    code = current_ref_code()
    if not code:
        return None
    aff = query("SELECT * FROM affiliates WHERE code = ? AND status = 'approved'", (code,), one=True)
    return aff if aff and aff["user_id"] != buyer_id else None


def record_commission(order) -> None:
    """Called after an order is paid. Idempotent (one commission per order)."""
    if not order["affiliate_id"] or order["amount_pence"] <= 0:
        return
    aff = query("SELECT * FROM affiliates WHERE id = ?", (order["affiliate_id"],), one=True)
    if aff is None or aff["status"] != "approved" or aff["user_id"] == order["user_id"]:
        return
    if query("SELECT 1 FROM commissions WHERE order_id = ?", (order["id"],), one=True):
        return
    amount = round(order["amount_pence"] * aff["commission_percent"] / 100)
    execute("INSERT OR IGNORE INTO commissions (affiliate_id, order_id, amount_pence, created_at) VALUES (?, ?, ?, ?)",
            (aff["id"], order["id"], amount, utcnow_iso()))
    if amount:
        notify(aff["user_id"], "affiliate", "You earned a commission 🎉",
               f"A purchase through your link earned you {current_app.config['CURRENCY']} {amount / 100:.2f}. "
               f"It's confirmed after the {current_app.config['AFFILIATE_HOLD_DAYS']}-day refund window.",
               path_for("affiliates.dashboard"))


def void_commission(order_id: int) -> str | None:
    """Void a commission when its order is refunded. Returns the previous status."""
    c = query("SELECT * FROM commissions WHERE order_id = ?", (order_id,), one=True)
    if c is None:
        return None
    if c["status"] in {"pending", "approved"}:
        execute("UPDATE commissions SET status = 'void' WHERE id = ?", (c["id"],))
    return c["status"]


def approve_due_commissions(now=None) -> int:
    """run-jobs: approve pending commissions whose refund window has passed."""
    now = now or utcnow()
    cutoff = (now - timedelta(days=current_app.config["AFFILIATE_HOLD_DAYS"])).isoformat(timespec="seconds")
    due = query("SELECT c.id FROM commissions c JOIN orders o ON o.id = c.order_id "
                "WHERE c.status = 'pending' AND c.created_at <= ? AND o.status = 'paid'", (cutoff,))
    for c in due:
        execute("UPDATE commissions SET status = 'approved', approved_at = ? WHERE id = ?", (utcnow_iso(), c["id"]))
    return len(due)


def affiliate_stats(aff_id: int) -> dict:
    since = (utcnow() - timedelta(days=30)).date().isoformat()
    clicks = query("SELECT COALESCE(SUM(clicks), 0) total, COALESCE(SUM(CASE WHEN day >= ? THEN clicks END), 0) recent "
                   "FROM affiliate_clicks WHERE affiliate_id = ?", (since, aff_id), one=True)
    money = {r["status"]: r for r in query("SELECT status, COUNT(*) n, SUM(amount_pence) total FROM commissions "
                                           "WHERE affiliate_id = ? GROUP BY status", (aff_id,))}
    sales = query("SELECT COUNT(*) n, COALESCE(SUM(amount_pence), 0) revenue FROM orders "
                  "WHERE affiliate_id = ? AND status = 'paid'", (aff_id,), one=True)
    total = lambda s: money[s]["total"] if s in money else 0  # noqa: E731
    return {"clicks": clicks["total"], "clicks_30d": clicks["recent"], "sales": sales["n"], "revenue": sales["revenue"],
            "pending": total("pending"), "approved": total("approved"), "paid": total("paid"),
            "conversion": round(sales["n"] * 100 / clicks["total"], 1) if clicks["total"] else None}


def _suggest_code(user) -> str:
    base = re.sub(r"[^A-Za-z0-9]", "", user["first_name"]).upper()[:10] or "FRIEND"
    code = base
    while query("SELECT 1 FROM affiliates WHERE code = ?", (code,), one=True) or len(code) < 3:
        code = f"{base}{secrets.randbelow(900) + 100}"
    return code


# --- Affiliate pages --------------------------------------------------------------------------

@bp.route("/affiliate/", methods=["GET", "POST"])
@login_required
def dashboard():
    aff = query("SELECT * FROM affiliates WHERE user_id = ?", (g.user["id"],), one=True)
    errors, form = {}, request.form
    if request.method == "POST" and aff is None:
        code = form.get("code", "").strip()
        if not CODE_RE.match(code):
            errors["code"] = "3–24 letters, numbers, - or _."
        elif query("SELECT 1 FROM affiliates WHERE code = ?", (code,), one=True):
            errors["code"] = "That code is taken. Try another."
        if not form.get("pitch", "").strip():
            errors["pitch"] = "Tell us briefly how you'll share SumanAI Academy."
        if not form.get("agree"):
            errors["agree"] = "Please accept the programme terms."
        if not errors:
            execute("INSERT INTO affiliates (user_id, code, commission_percent, website, pitch, payout_details, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (g.user["id"], code, current_app.config["AFFILIATE_DEFAULT_PERCENT"], form.get("website", "").strip()[:200],
                     form.get("pitch", "").strip()[:2000], form.get("payout_details", "").strip()[:500], utcnow_iso()))
            notify(admin_ids(), "affiliate", "New affiliate application",
                   f"{g.user['first_name']} {g.user['last_name']} applied to the affiliate programme.",
                   url_for("affiliates.admin_list", status="pending"))
            flash("Application received! You'll get a notification once it's reviewed.", "success")
            return redirect(url_for("affiliates.dashboard"))
    if aff is None:
        return render_template("affiliates/apply.html", errors=errors,
                               form=form if request.method == "POST" else {"code": _suggest_code(g.user)})
    if request.method == "POST":  # payout details update
        execute("UPDATE affiliates SET payout_details = ? WHERE id = ?", (form.get("payout_details", "").strip()[:500], aff["id"]))
        flash("Payout details saved.", "success")
        return redirect(url_for("affiliates.dashboard"))
    commissions = query("SELECT c.*, o.created_at AS order_date, co.title AS course_title FROM commissions c "
                        "JOIN orders o ON o.id = c.order_id JOIN courses co ON co.id = o.course_id "
                        "WHERE c.affiliate_id = ? ORDER BY c.id DESC LIMIT 200", (aff["id"],))
    courses = query("SELECT slug, title FROM courses WHERE is_published = 1 ORDER BY title")
    base = request.host_url.rstrip("/")
    return render_template("affiliates/dashboard.html", aff=aff, stats=affiliate_stats(aff["id"]), commissions=commissions,
                           courses=courses, base=base)


# --- Admin -------------------------------------------------------------------------------------

@bp.get("/admin/affiliates")
@admin_required
def admin_list():
    status = request.args.get("status", "")
    sql = ("SELECT a.*, u.first_name, u.last_name, u.email, "
           "(SELECT COALESCE(SUM(clicks), 0) FROM affiliate_clicks k WHERE k.affiliate_id = a.id) clicks, "
           "(SELECT COUNT(*) FROM orders o WHERE o.affiliate_id = a.id AND o.status = 'paid') sales, "
           "(SELECT COALESCE(SUM(amount_pence), 0) FROM commissions c WHERE c.affiliate_id = a.id AND c.status = 'approved') owed, "
           "(SELECT COALESCE(SUM(amount_pence), 0) FROM commissions c WHERE c.affiliate_id = a.id AND c.status = 'pending') pending, "
           "(SELECT COALESCE(SUM(amount_pence), 0) FROM commissions c WHERE c.affiliate_id = a.id AND c.status = 'paid') paid "
           "FROM affiliates a JOIN users u ON u.id = a.user_id")
    params = []
    if status in {"pending", "approved", "rejected", "suspended"}:
        sql += " WHERE a.status = ?"
        params.append(status)
    rows = query(sql + " ORDER BY a.status = 'pending' DESC, a.created_at DESC", params)
    counts = {r["status"]: r["n"] for r in query("SELECT status, COUNT(*) n FROM affiliates GROUP BY status")}
    return render_template("admin/affiliates.html", rows=rows, status=status, counts=counts)


@bp.route("/admin/affiliates/<int:aff_id>", methods=["GET", "POST"])
@admin_required
def admin_detail(aff_id):
    aff = query("SELECT a.*, u.first_name, u.last_name, u.email FROM affiliates a JOIN users u ON u.id = a.user_id "
                "WHERE a.id = ?", (aff_id,), one=True)
    if aff is None:
        abort(404)
    if request.method == "POST":
        action = request.form.get("action")
        if action in {"approve", "reject", "suspend"}:
            new = {"approve": "approved", "reject": "rejected", "suspend": "suspended"}[action]
            execute("UPDATE affiliates SET status = ?, approved_at = CASE WHEN ? = 'approved' THEN COALESCE(approved_at, ?) "
                    "ELSE approved_at END WHERE id = ?", (new, new, utcnow_iso(), aff_id))
            if new == "approved":
                notify(aff["user_id"], "affiliate", "You're an approved affiliate!",
                       f"Share your link and earn {aff['commission_percent']}% on every course purchased through it.",
                       url_for("affiliates.dashboard"), email=True)
            elif new == "rejected":
                notify(aff["user_id"], "affiliate", "Affiliate application update",
                       "Thanks for applying. We're not able to approve your application right now.", "")
            flash(f"Affiliate {new}.", "success")
        elif action == "rate":
            pct = request.form.get("commission_percent", type=sql_int)
            if pct is None or not 0 <= pct <= 90:
                flash("Commission must be between 0 and 90%.", "error")
            else:
                execute("UPDATE affiliates SET commission_percent = ? WHERE id = ?", (pct, aff_id))
                flash("Commission rate updated (applies to new sales).", "success")
        elif action == "payout":
            with transaction():
                owed = query("SELECT COALESCE(SUM(amount_pence), 0) n, COUNT(*) c FROM commissions "
                             "WHERE affiliate_id = ? AND status = 'approved'", (aff_id,), one=True)
                execute("UPDATE commissions SET status = 'paid', paid_at = ? WHERE affiliate_id = ? AND status = 'approved'",
                        (utcnow_iso(), aff_id))
            if owed["c"]:
                notify(aff["user_id"], "affiliate", "Commission payout sent",
                       f"We've paid out {current_app.config['CURRENCY']} {owed['n'] / 100:.2f} for {owed['c']} sale(s).",
                       url_for("affiliates.dashboard"))
                flash(f"Recorded payout for {owed['c']} commission(s). Send the money via your usual payment method.", "success")
            else:
                flash("Nothing approved to pay out yet.", "info")
        return redirect(url_for("affiliates.admin_detail", aff_id=aff_id))
    commissions = query("SELECT c.*, o.amount_pence AS order_amount, o.status AS order_status, u.email AS buyer, "
                        "co.title AS course_title FROM commissions c JOIN orders o ON o.id = c.order_id "
                        "JOIN users u ON u.id = o.user_id JOIN courses co ON co.id = o.course_id "
                        "WHERE c.affiliate_id = ? ORDER BY c.id DESC", (aff_id,))
    return render_template("admin/affiliate_detail.html", aff=aff, stats=affiliate_stats(aff_id), commissions=commissions)
