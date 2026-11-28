"""Demo content so a fresh install has something to click through.
Run with `flask --app sumanai seed-demo`. Safe to re-run: existing demo courses are skipped.

Everything here is sample material for Suman to edit or delete. No testimonials or
video links are invented. The sample blog post is created as a draft for review.
"""
import json
from datetime import date, timedelta

from flask import Flask

from . import db
from .scheduling import generate_occurrences
from .timeutil import utcnow_iso

LESSON_PYTHON_SETUP = """Welcome! In this lesson you'll set up everything we use in the course.

## What you need

1. **Python 3.11 or newer**: download it from python.org.
2. **VS Code** with the Python extension.
3. A terminal you're comfortable opening.

## Check it works

```python
import sys
print(sys.version)
```

If that prints a version number starting with `3.11` or higher, you're ready.

> Tip: create one folder for the whole course and keep every exercise in it.
"""

LESSON_PANDAS = """`pandas` is the workhorse library for tabular data in Python.

```python
import pandas as pd

df = pd.read_csv("students.csv")
print(df.head())          # first five rows
print(df.describe())      # quick statistics
```

| Method | What it does |
|---|---|
| `df.head()` | Preview the first rows |
| `df.info()` | Column types and missing values |
| `df.groupby()` | Aggregate by a column |

Try it with any CSV file you have before the next live class.
"""


def _course(slug, **fields):
    if existing := db.query("SELECT id FROM courses WHERE slug = ?", (slug,), one=True):
        return existing["id"], False
    now = utcnow_iso()
    fields.update(slug=slug, is_published=1, created_at=now, updated_at=now)
    cols, marks = ", ".join(fields), ", ".join("?" for _ in fields)
    return db.execute(f"INSERT INTO courses ({cols}) VALUES ({marks})", tuple(fields.values())), True


def _chapters(course_id, chapters):
    ids = []
    for pos, (title, delivery) in enumerate(chapters, start=1):
        ids.append(db.execute("INSERT INTO chapters (course_id, position, title, delivery) VALUES (?, ?, ?, ?)",
                              (course_id, pos, title, delivery)))
    return ids


def _lesson(chapter_id, pos, title, body, minutes, preview=False):
    now = utcnow_iso()
    return db.execute("INSERT INTO lessons (chapter_id, position, title, body, duration_minutes, is_preview, created_at, updated_at) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (chapter_id, pos, title, body, minutes, int(preview), now, now))


def _quiz(course_id, chapter_id, title, questions):
    qid = db.execute("INSERT INTO quizzes (course_id, chapter_id, title, pass_percent, max_attempts, is_published, created_at) "
                     "VALUES (?, ?, ?, 70, 3, 1, ?)", (course_id, chapter_id, title, utcnow_iso()))
    for pos, (kind, prompt, options, answer) in enumerate(questions, start=1):
        db.execute("INSERT INTO quiz_questions (quiz_id, position, kind, prompt, options, answer, points) VALUES (?, ?, ?, ?, ?, ?, 1)",
                   (qid, pos, kind, prompt, json.dumps(options), answer))
    return qid


def seed_demo_course(app: Flask, start: date | None = None) -> int:
    """Create the flagship live cohort course and a self-paced course. Returns the cohort course id."""
    # 1. Flagship scheduled cohort course -----------------------------------------------
    course_id, created = _course(
        "ai-foundations-live",
        title="AI Foundations with Python — Live Cohort",
        subtitle="Go from Python basics to your first working machine-learning models in 6 weeks",
        summary="A small-group, live online course covering Python for data, core machine-learning ideas and a portfolio project.",
        description="This course is for people who want to understand how modern AI works and build with it, not just read about it.\n\n"
                    "Over six weeks of live classes we go from Python and data handling to training, evaluating and explaining "
                    "machine-learning models. Every week ends with a hands-on exercise, and you finish with a portfolio project "
                    "you can show employers.",
        objectives="Write clean Python for data analysis with NumPy and pandas\nExplain supervised vs unsupervised learning and when to use each\n"
                   "Train and evaluate models with scikit-learn\nAvoid common pitfalls like data leakage and overfitting\n"
                   "Present a complete end-to-end ML project",
        audience="Beginners and career-changers who want a guided, practical start in AI; students who want projects for their CV.",
        prerequisites="Basic computer skills. Some exposure to any programming language helps but isn't required.",
        topic="Foundations of AI", skill_level="Beginner", course_type="cohort",
        live_platform="Interactive live sessions via Zoom",
        tpl_weekdays="1,3", tpl_start_time="19:00", tpl_duration_minutes=120, tpl_weeks=6, default_capacity=25,
    )
    if created:
        ch = _chapters(course_id, [
            ("Python for data: the essentials", "live"), ("Working with data: NumPy & pandas", "live"),
            ("How machine learning works", "live"), ("Supervised learning in practice", "live"),
            ("Evaluating and improving models", "live"), ("Portfolio project & demo day", "live"),
            ("Reading list and practice notebooks", "supplementary"),
        ])
        _lesson(ch[0], 1, "Set up your Python environment", LESSON_PYTHON_SETUP, 15, preview=True)
        _lesson(ch[1], 1, "pandas in 10 minutes", LESSON_PANDAS, 10)
        _quiz(course_id, ch[0], "Week 1 check-in", [
            ("mcq", "Which command prints the installed Python version from inside Python?",
             ["print(python.version)", "import sys; print(sys.version)", "python --version()"], "1"),
            ("true_false", "A pandas DataFrame can hold columns of different data types.", [], "true"),
            ("short_answer", "Which pandas method shows the first five rows of a DataFrame? (method name only)", [], "head|df.head|head()|df.head()"),
        ])
        db.execute("INSERT INTO assignments (course_id, chapter_id, title, instructions, due_days, max_points, allowed_types, "
                   "is_published, created_at) VALUES (?, ?, ?, ?, 7, 100, 'py,ipynb,zip', 1, ?)",
                   (course_id, ch[1], "Explore a dataset",
                    "Pick any CSV dataset you find interesting and write a short notebook that:\n\n"
                    "1. Loads it with pandas\n2. Shows `info()` and `describe()`\n3. Answers **one question** about the data with a groupby\n\n"
                    "Upload your `.ipynb` (or a `.zip` with your data).", utcnow_iso()))

        start = start or (date.today() + timedelta(days=21))
        while start.weekday() != 1:  # align to a Tuesday
            start += timedelta(days=1)
        occ = generate_occurrences(start, [1, 3], "19:00", 120, 6, app.config["DEFAULT_TIMEZONE"])
        cohort_id = db.execute(
            "INSERT INTO cohorts (course_id, name, start_date, end_date, capacity, price_pence, schedule_summary, status, created_at) "
            "VALUES (?, ?, ?, ?, 25, 24900, ?, 'open', ?)",
            (course_id, f"AI Foundations — {start.strftime('%b %Y')} Cohort", start.isoformat(), occ[-1][0][:10],
             "Live online classes: Tuesdays & Thursdays, 7:00–9:00 PM UK time, for 6 weeks", utcnow_iso()))
        for i, (s_utc, e_utc) in enumerate(occ):
            db.execute("INSERT INTO live_sessions (cohort_id, title, starts_at, ends_at) VALUES (?, ?, ?, ?)",
                       (cohort_id, f"Week {i // 2 + 1} · Class {i + 1}", s_utc, e_utc))

    # 2. Self-paced course ---------------------------------------------------------------
    sp_id, created = _course(
        "python-essentials",
        title="Python Essentials (Self-Paced)",
        subtitle="Learn Python at your own pace with short lessons and quick quizzes",
        summary="Short text lessons, code you can run, and quizzes to check your understanding. Start any time.",
        description="A friendly, self-paced introduction to Python. Work through bite-sized lessons whenever suits you, "
                    "test yourself with quizzes, and build confidence before joining a live cohort.",
        objectives="Install Python and run your first programs\nUse variables, lists and dictionaries\nWrite functions and loops\nRead and analyse a CSV with pandas",
        audience="Complete beginners, or anyone who wants a refresher before a live cohort.",
        prerequisites="None.", topic="Python for Data Science", skill_level="Beginner",
        course_type="self_paced", price_pence=4900, est_hours=8,
    )
    if created:
        ch = _chapters(sp_id, [("Getting started", "supplementary"), ("Working with data", "supplementary")])
        _lesson(ch[0], 1, "Set up your Python environment", LESSON_PYTHON_SETUP, 15, preview=True)
        _lesson(ch[0], 2, "Variables and types",
                "Python figures out types for you:\n\n```python\nname = \"Suman\"   # str\ncohort = 2027    # int\nprice = 49.0     # float\n```\n\n"
                "Use `type(x)` to check any value's type.", 10)
        _lesson(ch[1], 1, "pandas in 10 minutes", LESSON_PANDAS, 10)
        _quiz(sp_id, ch[0], "Getting started quiz", [
            ("mcq", "What is the type of `49.0` in Python?", ["int", "float", "str"], "1"),
            ("true_false", "`type(x)` tells you the type of a value.", [], "true"),
        ])

    # 3. Demo coupon: 10% off anything, once per student (deactivate or delete before launch).
    if not db.query("SELECT 1 FROM coupons WHERE code = 'WELCOME10'", one=True):
        db.execute("INSERT INTO coupons (code, description, discount_type, discount_value, per_user_limit, is_active, created_at) "
                   "VALUES ('WELCOME10', 'Demo: 10% off any course', 'percent', 10, 1, 1, ?)", (utcnow_iso(),))

    # 4. Draft blog post (needs an author, so only once an admin exists) -------------------
    admin = db.query("SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1", one=True)
    if admin and not db.query("SELECT 1 FROM blog_posts WHERE slug = 'how-to-start-learning-ai'", one=True):
        now = utcnow_iso()
        db.execute("INSERT INTO blog_posts (author_id, slug, title, excerpt, body, category, tags, status, created_at, updated_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)",
                   (admin["id"], "how-to-start-learning-ai", "How to start learning AI (without getting overwhelmed)",
                    "A practical path from zero to your first machine-learning project: what to learn first, and what to skip for now.",
                    "Starting with AI can feel like drinking from a firehose. Here's the order I recommend.\n\n"
                    "## 1. Get comfortable with Python\n\nYou don't need to be an expert, but you should be able to write "
                    "functions, use lists and dictionaries, and read errors calmly.\n\n"
                    "## 2. Learn to handle data\n\n`pandas` and a little plotting go a long way. Most real AI work is data work.\n\n"
                    "## 3. Train a simple model end to end\n\nPick a small dataset, train a model with scikit-learn, and evaluate it honestly.\n\n"
                    "## 4. Then go deeper\n\nNeural networks, LLMs and the rest make far more sense once the basics are solid.",
                    "Learning paths", "ai, python, beginners", now, now))
    return course_id
