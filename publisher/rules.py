"""His article rules, as code.

Every rule here comes from /memory/knowledge/procedures/tech-news-article-guidelines.md,
which records what the editor asked for. The prompt states them for the model; these
functions enforce them on whatever the model returns, so a rule the model ignores
is a rejection, not a published mistake.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

WORD_MIN = 380
WORD_MAX = 700
HEADLINE_MAX_WORDS = 18
BOTTOM_LINE_TITLE = "The bottom line"

# Topics he has ruled out: business and stock-market stories, and health.
BANNED_TOPICS = [
    r"\bshare price\b",
    r"\bshares?\b[^.]{0,40}\b(jump|jumps|rise|rises|fall|falls|drop|drops|slide|slides|surge|surges|plunge|plunges|climb|climbs)\b",
    r"\bstocks?\b[^.]{0,40}\b(jump|jumps|rise|rises|fall|falls|drop|drops|slide|slides|surge|surges|plunge|plunges|climb|climbs)\b",
    r"\bq[1-4] (results|earnings)\b",
    r"\bearnings\b",
    r"\bmarket cap\b",
    r"\bipo\b",
    r"\bnasdaq\b",
    r"\bsensex\b",
    r"\bnifty\b",
    r"\bquarterly (profit|results)\b",
    r"\brevenue (beat|miss)\b",
]

# Comment or advice style headlines he has rejected ("are these headlines or comments?").
ADVICE_HEADLINE = [
    r"^(how|why|what) (to|you) ",
    r"^here'?s ",
    r"^everything you need",
    r"^a guide to",
    r"\btime the\b",
    r"^should you\b",
]

# Attribution tails he has rejected on live posts.
ATTRIBUTION_TAIL = [
    r",\s*(a|an|the)\s+\w+\s+(finds?|says?|shows?|claims?|reports?)$",
    r",\s*(a|an|the)?\s*\w+\s+(says?|said|claims?|reports?|finds?|shows?)$",
]

LINK_RE = re.compile(r"https?://\S+|www\.\S+|\b[\w-]+\.(com|in|org|net|io|ai|co)(/\S*)?", re.I)
HASHTAG_RE = re.compile(r"(^|\s)#[A-Za-z0-9_]+")
HTML_TAG_RE = re.compile(r"<[^>]+>")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
IST_TIME_RE = re.compile(r"\d{1,2}[:.]\d{2}\s*(AM|PM)?\s*IST\s*\(\d{1,2}[:.]\d{2}\s*(AM|PM)?\s*[A-Z]{2,5}\)", re.I)

ALLOWED_CATEGORIES = {"Technology", "Gaming", "AI"}


@dataclass
class DraftedArticle:
    headline: str
    body: str
    category: str
    tags: list[str]
    image_query: str
    event_time_line: str | None = None


def strip_links(text: str) -> str:
    """Remove every link, keeping the words around it. He wants no links at all."""
    text = MD_LINK_RE.sub(r"\1", text)
    text = LINK_RE.sub("", text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text


def strip_hashtags(text: str) -> str:
    return HASHTAG_RE.sub(" ", text)


def clean_headline(headline: str) -> str:
    """Sentence case, no full stop, no attribution tail, no trailing spaces."""
    h = HTML_TAG_RE.sub("", headline).strip().strip("\"'").rstrip(" .")
    for pattern in ATTRIBUTION_TAIL:
        h = re.sub(pattern, "", h, flags=re.I).rstrip(" .")
    h = h.rstrip(" .")
    if not h:
        return h
    h = h[0].upper() + h[1:]
    # Sentence case: lower-case words that are shouting, but keep acronyms.
    words = []
    for word in h.split():
        if word.isupper() and len(word) > 4 and not word.endswith("."):
            words.append(word.capitalize())
        else:
            words.append(word)
    return " ".join(words)


def clean_body(body: str, headline: str) -> str:
    """Normalise the body: plain text, no links, no hashtags, no repeated title."""
    text = HTML_TAG_RE.sub("", body.replace("<br>", "\n").replace("</p>", "\n\n"))
    text = strip_links(text)
    text = strip_hashtags(text)
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    # The title lives in the title field only, never as the first body heading.
    if blocks and headline and blocks[0].lower().strip(" :")[:40] == headline.lower().strip(" :")[:40]:
        blocks = blocks[1:]
    blocks = [b for b in blocks if not re.fullmatch(r"(?i)(source|sources|read more)\s*:?", b)]
    return "\n\n".join(blocks)


def has_bottom_line(body: str) -> bool:
    return bool(re.search(rf"(?im)^\s*{BOTTOM_LINE_TITLE}\s*:?", body))


def word_count(body: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", body))


def issues(
    article: DraftedArticle,
    word_min: int = WORD_MIN,
    word_max: int = WORD_MAX,
    headline_max_words: int = HEADLINE_MAX_WORDS,
    allowed_categories: set[str] | None = None,
) -> list[str]:
    """Everything wrong with a draft, in the order a human would fix it."""
    problems: list[str] = []
    headline = article.headline.strip()
    body = article.body.strip()

    if not headline:
        problems.append("headline is empty")
    if headline.endswith("."):
        problems.append("headline ends with a full stop")
    if len(headline.split()) > headline_max_words:
        problems.append(f"headline is longer than {headline_max_words} words")
    for pattern in ADVICE_HEADLINE:
        if re.search(pattern, headline, re.I):
            problems.append("headline reads as advice or comment, not news")
    for pattern in ATTRIBUTION_TAIL:
        if re.search(pattern, headline, re.I):
            problems.append("headline carries an attribution tail")

    if LINK_RE.search(body):
        problems.append("body contains a link")
    if HASHTAG_RE.search(body):
        problems.append("body contains a hashtag")
    if headline and headline.lower().strip(" :")[:40] in body.lower()[:200]:
        problems.append("headline is repeated at the start of the body")

    words = word_count(body)
    if words < word_min:
        problems.append(f"body is {words} words, under the {word_min} floor")
    if words > word_max:
        problems.append(f"body is {words} words, over the {word_max} ceiling")
    if not has_bottom_line(body):
        problems.append(f'body does not end with a "{BOTTOM_LINE_TITLE}" section')

    categories = allowed_categories or ALLOWED_CATEGORIES
    if article.category not in categories:
        problems.append(f"category {article.category!r} is not one of {sorted(categories)}")
    if not article.tags:
        problems.append("no tags")
    if not article.image_query:
        problems.append("no image query")

    for pattern in BANNED_TOPICS:
        if re.search(pattern, f"{headline}\n{body}", re.I):
            problems.append("topic looks like business or stock-market news, which he has ruled out")
            break
    seen: set[str] = set()
    unique: list[str] = []
    for problem in problems:
        if problem not in seen:
            seen.add(problem)
            unique.append(problem)
    return unique


def topic_banned(text: str) -> bool:
    return any(re.search(p, text, re.I) for p in BANNED_TOPICS)
