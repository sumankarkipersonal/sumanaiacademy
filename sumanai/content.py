"""Editable site copy for the public pages (Phase 1).

Kept in one file so Suman can update wording without touching templates.
Phase 2 moves this into the admin panel / a CMS table.

Testimonials are intentionally empty: add only real feedback from real students
(with their permission). The homepage hides the section while the list is empty.
"""

HERO = {
    "headline": "Master AI, Python & Web Development — live, with Suman Karki",
    "subheadline": (
        "Small live online cohorts, hands-on projects and clear resources. "
        "Learn by building, ask questions in real time, and leave with work you can show."
    ),
}

ABOUT_SHORT = (
    "I'm Suman Karki — an educator and technologist. I taught computing as an IT Academician, "
    "ran operations as a COO in the digital sector, and I'm now deepening my expertise with an "
    "MSc in Artificial Intelligence at Ulster University. I teach the way I like to learn: live, "
    "practical and project-first."
)

ABOUT_BIO = [
    "My path into teaching started in the classroom at Itahari International College, where I worked "
    "as an IT Academician helping students turn programming theory into working software.",
    "I then served as Chief Operating Officer at SERA Digital Hub, which taught me how technology "
    "projects succeed or fail in the real world: clear goals, good communication, and shipping.",
    "I've also built things outside tech — I ran my own restaurant, Code Crave, and organised "
    "TEDx Kamal Pokhari — so I care a lot about practical, people-centred problem solving.",
    "Today I'm studying for an MSc in Artificial Intelligence at Ulster University in Belfast, "
    "and SumanAI Academy is where I share what I know with learners everywhere.",
]

TEACHING_PHILOSOPHY = [
    ("Live and interactive", "Small cohorts mean you can ask questions, get unstuck and have your code reviewed in the session."),
    ("Project-first", "Every module ends with something you build, so your learning turns into a portfolio."),
    ("Clear foundations", "We cover the why as well as the how, so you can keep learning on your own after the course."),
]

CREDENTIALS = [
    "MSc Artificial Intelligence — Ulster University, Belfast (in progress)",
    "BSc (Hons) Computing — Softwarica College / Coventry University",
    "Former IT Academician — Itahari International College",
    "Former Chief Operating Officer — SERA Digital Hub",
    "Organiser — TEDx Kamal Pokhari",
]

# Set real URLs via environment (see .env.example); empty links are hidden.
SOCIAL_ENV_KEYS = {"LinkedIn": "LINKEDIN_URL", "GitHub": "GITHUB_URL", "YouTube": "YOUTUBE_URL"}

TESTIMONIALS: list[dict] = []  # e.g. {"quote": "...", "name": "...", "course": "..."}

FAQ = [
    ("How do live classes work?", "Classes run on Zoom at the times shown on each cohort page. Your join links appear in My Courses once you're enrolled, and the Join button unlocks shortly before each session."),
    ("What if I miss a session?", "Supplementary materials for every chapter stay available in your course area, so you can catch up and bring questions to the next class."),
    ("Which time zone are class times in?", "Times are shown in the time zone saved on your account. You choose it when you register."),
    ("How do I pay?", "Payments are processed securely by our payment provider. We never see or store your card details."),
    ("Can I get a refund?", "Get in touch through the contact form before the cohort starts and we'll help."),
]
