"""Fetch a web-novel chapter: title, paragraphs, next-chapter URL.

Known sites get exact selectors; everything else falls back to heuristics
(rel=next / "next chapter" link text, trafilatura for the body).
"""

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from selectolax.parser import HTMLParser

from . import config


@dataclass
class ChapterPage:
    url: str
    title: str
    text: str
    next_url: str | None
    novel_title: str = ""
    novel_url: str | None = None  # the novel's info page (has the description)
    # Set when `url` is the novel's info page rather than a chapter:
    description: str = ""
    first_chapter_url: str | None = None


# host suffix -> selectors
SITES = {
    "novelfull.net": {
        "content": "#chapter-content",
        "title": ".chapter-title",
        "novel": ".truyen-title",
        "next": "a[data-nav=next], a#next_chap",
        "description": "#novel-summary-inner, .desc-text",
        "first_chapter": "#idData a, .list-chapter a",
        "novel_page_title": "h1.tit, h3.title",
    },
    "novelfull.com": {
        "content": "#chapter-content",
        "title": ".chapter-title",
        "novel": ".truyen-title",
        "next": "a#next_chap",
        "description": "#novel-summary-inner, .desc-text",
        "first_chapter": ".list-chapter a",
        "novel_page_title": "h3.title",
    },
}

NEXT_TEXT = re.compile(r"^\s*next(\s+chapter)?\s*[>»→]*\s*$", re.I)
JUNK_LINE = re.compile(
    r"(novelfull|read (latest|more) chapters|if you find any errors|"
    r"translator:|editor:|sponsored content)",
    re.I,
)


def _site(url: str) -> dict | None:
    host = urlparse(url).hostname or ""
    for suffix, sel in SITES.items():
        if host == suffix or host.endswith("." + suffix):
            return sel
    return None


def _clean_lines(lines: list[str]) -> str:
    out = []
    for line in lines:
        line = re.sub(r"\s+", " ", line).strip()
        if line and not JUNK_LINE.search(line):
            out.append(line)
    return "\n\n".join(out)


def _find_next(tree: HTMLParser, base: str, selector: str | None) -> str | None:
    candidates = tree.css(selector) if selector else []
    candidates += tree.css("a[rel=next], link[rel=next]")
    if not candidates:
        candidates = [a for a in tree.css("a") if NEXT_TEXT.match(a.text() or "")]
    for node in candidates:
        href = node.attributes.get("href")
        if href and not href.startswith(("javascript:", "#")):
            return urljoin(base, href)
    return None


def parse(html: str, url: str) -> ChapterPage:
    tree = HTMLParser(html)
    sel = _site(url)

    title = ""
    novel = ""
    novel_url = None
    text = ""
    if sel and not tree.css_first(sel["content"]) and (first := tree.css_first(sel["first_chapter"])):
        # Novel info page: blurb + link to chapter 1, no chapter text.
        node = tree.css_first(sel["novel_page_title"])
        return ChapterPage(
            url=url,
            title="",
            text="",
            next_url=None,
            novel_title=node.text(strip=True) if node else "",
            novel_url=url,
            description=parse_description(html, url),
            first_chapter_url=urljoin(url, first.attributes.get("href") or ""),
        )
    if sel:
        if node := tree.css_first(sel["title"]):
            title = node.text(strip=True)
        if node := tree.css_first(sel["novel"]):
            novel = node.text(strip=True)
            if href := node.attributes.get("href"):
                novel_url = urljoin(url, href)
        if content := tree.css_first(sel["content"]):
            for bad in content.css("script, style, ins, iframe, .ads, div[align=center]"):
                bad.decompose()
            paras = [p.text() for p in content.css("p")] or content.text().splitlines()
            text = _clean_lines(paras)

    if not text:
        extracted = trafilatura.extract(html, url=url, include_comments=False) or ""
        text = _clean_lines(extracted.splitlines())
    if not title:
        node = tree.css_first("h1") or tree.css_first("title")
        title = node.text(strip=True) if node else ""

    return ChapterPage(
        url=url,
        title=title,
        text=text,
        next_url=_find_next(tree, url, sel["next"] if sel else None),
        novel_title=novel,
        novel_url=novel_url,
    )


def parse_description(html: str, url: str) -> str:
    """The novel's blurb from its info page (site selector, else meta description)."""
    tree = HTMLParser(html)
    sel = _site(url)
    if sel and (node := tree.css_first(sel["description"])):
        paras = [p.text() for p in node.css("p")] or node.text().splitlines()
        if text := _clean_lines(paras):
            return text
    for q in ("meta[property='og:description']", "meta[name=description]"):
        if (node := tree.css_first(q)) and (content := node.attributes.get("content")):
            # Drop site boilerplate like "Read <title> on NovelFull."
            return re.sub(r"^Read .*? on \w+\.\s*", "", content.strip())
    return ""


async def _get(url: str) -> httpx.Response:
    async with httpx.AsyncClient(
        headers={"User-Agent": config.USER_AGENT},
        follow_redirects=True,
        timeout=30,
    ) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp


async def fetch(url: str) -> ChapterPage:
    resp = await _get(url)
    return parse(resp.text, str(resp.url))


async def fetch_description(url: str) -> str:
    resp = await _get(url)
    return parse_description(resp.text, str(resp.url))
