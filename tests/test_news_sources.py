"""More news sources: RSS feeds in five languages, each article remembers its source, foreign-language scoring."""

from backend.core.settings import cfg
from backend.scraping.news_analysis import analyse
from backend.scraping.news_loader import news_sources
from backend.scraping.spiders.rss_news import clean_text, parse_date, parse_feed


def test_sources_cover_every_league_and_language_without_relying_on_espn() -> None:
    sources = news_sources()
    names = [s["name"] for s in sources]
    assert names[0] == "espn" and len(names) == len(set(names))
    assert {s["language"] for s in sources} >= {"en", "es", "it", "de", "fr"}
    leagues = {s["league"] for s in sources if s.get("league")}
    assert leagues == {lg["code"] for lg in cfg("leagues")}  # a dedicated feed for each of the 10 leagues
    for s in sources:
        assert s["label"] and s["url"].startswith("https://")
        if s["language"] != "en":  # every non-English feed has its own word lists
            assert cfg(f"news.languages.{s['language']}.positive") and cfg(f"news.languages.{s['language']}.injury")


def test_feed_items_keep_their_source_league_and_language_and_lose_html() -> None:
    feed = {"name": "marca_primera", "label": "Marca · Primera", "language": "es", "league": "ESP1"}
    items = [
        {"title": "El Bar&ccedil;a gana", "description": "<p>Gran <b>victoria</b> &amp;amp; liderato</p>",
         "link": "https://x/1", "guid": "1", "pubDate": "Sun, 29 Nov 2026 10:00:00 +0100"},
        {"title": "ISO dated", "description": "", "link": "https://x/2", "guid": "", "date": "2026-11-29T09:00:00Z"},
        {"title": "", "pubDate": "Sun, 29 Nov 2026 10:00:00 +0100"},          # no headline: skipped
        {"title": "No date", "pubDate": "not a date"},                        # unreadable date: skipped
    ]
    first, second = parse_feed(items, feed)
    assert first["headline"] == "El Barça gana" and first["summary"] == "Gran victoria & liderato"
    assert (first["source"], first["league"], first["language"]) == ("marca_primera", "ESP1", "es")
    assert first["published"] == "2026-11-29T10:00:00+01:00" and first["id"].startswith("marca_primera:")
    assert second["published"] == "2026-11-29T09:00:00+00:00" and second["summary"] is None
    # A feed given by name only (old items) still works, as English with no league.
    [old] = parse_feed(items[:1], "bbc")
    assert (old["source"], old["league"], old["language"]) == ("bbc", None, "en")


def test_clean_text_and_dates() -> None:
    assert clean_text("Piove sul bagnato &amp;egrave; <br/>  vero") == "Piove sul bagnato è vero"
    assert parse_date("2026-11-29 12:00:00") == "2026-11-29T12:00:00+00:00"
    assert parse_date("") is None


def test_foreign_language_articles_are_scored_with_their_own_words() -> None:
    cases = {
        "es": ("Goleada y remontada: el Betis, invicto, asciende a líder", "Lesión de rodilla: Pedri, baja tres semanas"),
        "it": ("Vittoria e rimonta, il Napoli capolista", "Infortunio al ginocchio, Lukaku out: stop di un mese"),
        "de": ("Kantersieg! Bayern bleibt ungeschlagen Tabellenführer", "Kreuzbandriss: Musiala fällt monatelang aus"),
        "fr": ("Large victoire, le PSG s'impose et reste invaincu", "Blessure au genou : Dembélé forfait"),
    }
    for language, (good, hurt) in cases.items():
        g, h = analyse(good, None, language), analyse(hurt, None, language)
        assert g["sentiment"] > 0.3, (language, g)
        assert h["sentiment"] < 0 and h["injury"], (language, h)
        assert g["signals"]["language"] == language and g["signals"]["vader_score"] is None  # VADER is English-only


def test_foreign_betting_words_do_not_score() -> None:
    scored = analyse("Pronostici e quote: le scommesse del weekend", None, "it")
    assert scored["signals"]["words_score"] == 0


def test_the_same_story_from_two_feeds_has_one_key() -> None:
    from backend.scraping.news_loader import story_key

    bbc = "https://www.bbc.com/sport/football/articles/c123"
    assert story_key(bbc + "?at_medium=RSS&at_campaign=rss") == story_key(bbc + "/#comments") == story_key(bbc)
    assert story_key("https://www.espn.com/video/clip?id=1") != story_key("https://www.espn.com/video/clip?id=2")
    assert story_key(None) is None


def test_atom_entries_read_like_rss_items() -> None:
    from scrapy.http import XmlResponse

    from backend.scraping.spiders.rss_news import atom_entry

    body = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title type="html"><![CDATA[Squad list]]></title>
      <link rel="alternate" type="text/html" href="https://example.com/a/1" /><id>https://example.com/?p=1</id>
      <published>2026-12-02T07:43:06-05:00</published><summary>Team news</summary></entry></feed>"""
    response = XmlResponse(url="https://example.com/rss", body=body)
    response.selector.remove_namespaces()
    [item] = [atom_entry(node) for node in response.xpath("//entry")]
    [article] = parse_feed([item], {"name": "fan", "kind": "fan", "team": "Barcelona"})
    assert article["headline"] == "Squad list" and article["url"] == "https://example.com/a/1"
    assert article["published"] == "2026-12-02T07:43:06-05:00" and article["team_hint"] == "Barcelona"
