from pathlib import Path

from app.scraper import parse

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://novelfull.net/the-lamplighter-of-low-harbour/chapter-1-the-unlit-street.html"


def test_novelfull_chapter():
    page = parse((FIXTURES / "novelfull_ch1.html").read_text(), URL)
    assert "The Unlit Street" in page.title
    assert page.novel_title == "The Lamplighter of Low Harbour"
    assert page.text.startswith("The Unlit Street")
    assert "Tomas Reed" in page.text
    assert "must not reach" not in page.text and "Sponsored" not in page.text
    assert "If you find any errors" not in page.text
    assert len(page.text) > 3000
    assert page.next_url == (
        "https://novelfull.net/the-lamplighter-of-low-harbour/chapter-2-a-borrowed-flame.html"
    )


def test_novelfull_novel_page():
    from app.scraper import parse_description

    html = """<html><head><meta property="og:description" content="Read X on NovelFull. Blurb."></head>
    <body><h3 class="title">Warlock of the Magus World</h3>
    <div class="desc-text"><p>A scientist reincarnates</p><p>in a world of magic.</p></div>
    <ul class="list-chapter"><li><a href="/warlock/chapter-1-reincarnation.html">Chapter 1</a></li>
    <li><a href="/warlock/chapter-2.html">Chapter 2</a></li></ul></body></html>"""
    url = "https://novelfull.com/warlock-of-the-magus-world.html"
    page = parse(html, url)
    assert page.novel_title == "Warlock of the Magus World"
    assert page.description == "A scientist reincarnates\n\nin a world of magic."
    assert page.first_chapter_url == "https://novelfull.com/warlock/chapter-1-reincarnation.html"
    assert page.text == ""

    # Chapter pages aren't mistaken for novel pages; meta fallback strips boilerplate.
    assert parse((FIXTURES / "novelfull_ch1.html").read_text(), URL).first_chapter_url is None
    assert parse_description('<meta property="og:description" content="Read X on NovelFull. Blurb.">', url) == "Blurb."
