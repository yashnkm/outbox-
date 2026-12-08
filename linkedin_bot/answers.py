"""Maps Easy Apply questions to answers from config/answers.yaml.

Returns None when there is no confident answer, so the caller can skip the
application instead of guessing.
"""
from __future__ import annotations

import re

YEARS_RE = re.compile(r"how many years|years of (?:[\w+#./ -]+ )?experience")
# "years of <X> experience" / "experience (do you have) with|in|using <X>"
SKILL_BEFORE_RE = re.compile(r"years of (.+?) experience")
SKILL_AFTER_RE = re.compile(r"experience (?:do you have |have you )?(?:with|in|using|on|of)\s+(.+?)\s*\??$")
GENERIC_WORDS = {"work", "professional", "relevant", "total", "overall", "industry",
                 "full-time", "full time", "paid", "it", "the industry"}


def norm(text: str) -> str:
    text = (text or "").replace(" ", " ").replace("’", "'").lower()
    return re.sub(r"\s+", " ", text).strip()


def clean_question(text: str) -> str:
    """First non-empty line of a label, without the 'Required' marker or trailing '*'."""
    for line in (text or "").splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        line = re.sub(r"\s*(\*|required)\s*$", "", line, flags=re.I).strip()
        if line:
            return line
    return ""


def pick_option(answer: str | None, options: list[str]) -> str | None:
    """Choose the option that best matches the answer text, or None."""
    if answer is None or not options:
        return None
    a = norm(answer)
    if not a:
        return None
    normed = [(o, norm(o)) for o in options if norm(o)]
    for o, n in normed:
        if n == a:
            return o
    for o, n in normed:  # "yes" -> "Yes, I am authorized ..."
        if re.match(rf"{re.escape(a)}\b", n):
            return o
    for o, n in normed:  # "linkedin" -> "Social media - LinkedIn"
        if re.search(rf"\b{re.escape(a)}\b", n):
            return o
    return None


def skill_subject(question: str) -> str | None:
    """'How many years of experience do you have with Power BI?' -> 'power bi' (None if generic)."""
    q = norm(question)
    if not YEARS_RE.search(q):
        return None
    for m in (SKILL_AFTER_RE.search(q), SKILL_BEFORE_RE.search(q)):
        if m:
            s = m.group(1).strip(" ?.")
            if s and s not in GENERIC_WORDS:
                return s
    return None


def exact_pattern(question: str) -> str:
    """Regex that matches exactly this question (after normalisation)."""
    return "^" + re.escape(norm(question)).replace("\\ ", " ") + "$"


def _to_number(value) -> str | None:
    m = re.search(r"\d+(?:\.\d+)?", str(value))
    return m.group(0) if m else None


class AnswerBank:
    def __init__(self, answers: dict):
        self.profile: dict = answers.get("profile") or {}
        self.skills = {norm(k): v for k, v in (answers.get("skills_experience") or {}).items()}
        self.use_default_years = bool(answers.get("use_default_years_for_unknown_skills", False))
        self.rules: list[tuple[list[re.Pattern], str]] = []
        for rule in answers.get("rules") or []:
            self._add_rule(rule.get("match") or [], rule.get("answer"))
        for patterns, field in self._builtin_rules():
            self._add_rule(patterns, self.profile.get(field))

    def _add_rule(self, patterns: list[str], answer) -> None:
        compiled = [re.compile(str(p), re.I) for p in patterns]
        if isinstance(answer, bool):  # unquoted Yes/No in YAML loads as a boolean
            answer = "Yes" if answer else "No"
        # An empty answer stays in the list so it still "wins" over later rules,
        # but resolves to None (= unknown) instead of a guess.
        self.rules.append((compiled, "" if answer is None else str(answer).strip()))

    @staticmethod
    def _builtin_rules() -> list[tuple[list[str], str]]:
        return [
            ([r"^first name"], "first_name"),
            ([r"^last name", r"^surname"], "last_name"),
            ([r"e-?mail"], "email"),
            ([r"country code"], "phone_country_code"),
            ([r"(mobile|phone)( number)?"], "phone"),
            ([r"^(city|location|current location)\b"], "city"),
            ([r"linkedin"], "linkedin_url"),
            ([r"website|portfolio|github"], "website"),
            ([r"salary|compensation|\bctc\b|pay expectation"], "salary_expectation"),
            ([r"notice period"], "notice_period_days"),
            ([r"current (company|employer)"], "current_company"),
            ([r"current (job )?title|current (role|position)"], "current_title"),
            ([r"cover letter"], "cover_letter"),
        ]

    def answer(self, question: str, numeric: bool = False) -> str | None:
        q = norm(question)
        if not q:
            return None

        # Years-of-experience questions first: they are the most common and
        # would otherwise be caught by broad rules (e.g. "experience in SQL" ≠ salary).
        if YEARS_RE.search(q):
            years = self._years(q)
            if years is not None:
                return str(years)

        for patterns, ans in self.rules:
            if any(p.search(q) for p in patterns):
                if not ans:
                    return None
                return _to_number(ans) if numeric else ans

        return None

    def _years(self, q: str):
        for skill in sorted(self.skills, key=len, reverse=True):
            if re.search(rf"(?<![a-z0-9]){re.escape(skill)}(?![a-z0-9])", q):
                return self.skills[skill]
        default = self.profile.get("years_of_experience_default")
        subjects = [m.group(1).strip() for m in (SKILL_BEFORE_RE.search(q), SKILL_AFTER_RE.search(q)) if m]
        generic = all(s in GENERIC_WORDS for s in subjects)  # no subjects at all -> generic too
        if generic or self.use_default_years:
            return default if default not in (None, "") else None
        return None
