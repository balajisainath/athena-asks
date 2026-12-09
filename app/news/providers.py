"""Free news sources for *curators* building context packs.

The mentor never reads live news: a curator picks a story, pulls candidate
articles here, writes short summaries, adds at least one promotional or
one-sided source, and reviews the pack before students see it.

Providers
  rss       no key; any RSS/Atom feed (Indian Express, BBC, ... listed in settings.news.rss_feeds)
  gnews     gnews.io free tier, secret 'gnews-api-key'
  guardian  The Guardian Open Platform, secret 'guardian-api-key'
"""

from __future__ import annotations

import html
import re
from dataclasses import asdict, dataclass

import feedparser
import httpx

_TAG = re.compile(r"<[^>]+>")


def clean_html(text: str | None) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", text or "")).split())


@dataclass
class NewsArticle:
    title: str
    url: str
    published: str
    summary: str
    outlet: str
    provider: str

    def to_dict(self) -> dict:
        return asdict(self)


class NewsProviderError(RuntimeError):
    pass


class RSSProvider:
    name = "rss"

    def __init__(self, feeds: dict[str, str], user_agent: str):
        self.feeds = feeds
        self.user_agent = user_agent

    async def headlines(self, feed: str, query: str | None = None, limit: int = 15) -> list[NewsArticle]:
        url = self.feeds.get(feed, feed)
        if not url.startswith("http"):
            raise NewsProviderError(f"unknown feed '{feed}'. Known feeds: {', '.join(self.feeds)}")
        async with httpx.AsyncClient(timeout=15, headers={"User-Agent": self.user_agent},
                                     follow_redirects=True) as client:
            resp = await client.get(url)
        if resp.status_code >= 400:
            raise NewsProviderError(f"feed returned HTTP {resp.status_code}")
        parsed = feedparser.parse(resp.content)
        outlet = clean_html(parsed.feed.get("title", feed))
        items = []
        for entry in parsed.entries:
            art = NewsArticle(
                title=clean_html(entry.get("title")), url=entry.get("link", ""),
                published=entry.get("published", entry.get("updated", "")),
                summary=clean_html(entry.get("summary") or entry.get("description")), outlet=outlet, provider=self.name,
            )
            if query and not _matches(art, query):
                continue
            items.append(art)
        return items[:limit]


class GNewsProvider:
    name = "gnews"
    URL = "https://gnews.io/api/v4/search"

    def __init__(self, api_key: str | None):
        if not api_key:
            raise NewsProviderError("gnews needs the 'gnews-api-key' secret")
        self.api_key = api_key

    async def headlines(self, feed: str | None = None, query: str | None = None, limit: int = 10) -> list[NewsArticle]:
        params = {"q": query or "education", "lang": "en", "max": min(limit, 10), "apikey": self.api_key}
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(self.URL, params=params)
        if resp.status_code >= 400:
            raise NewsProviderError(f"gnews returned HTTP {resp.status_code}")
        return [NewsArticle(title=a.get("title", ""), url=a.get("url", ""), published=a.get("publishedAt", ""),
                            summary=clean_html(a.get("description")), outlet=(a.get("source") or {}).get("name", ""),
                            provider=self.name) for a in resp.json().get("articles", [])]


class GuardianProvider:
    name = "guardian"
    URL = "https://content.guardianapis.com/search"

    def __init__(self, api_key: str | None):
        if not api_key:
            raise NewsProviderError("guardian needs the 'guardian-api-key' secret")
        self.api_key = api_key

    async def headlines(self, feed: str | None = None, query: str | None = None, limit: int = 10) -> list[NewsArticle]:
        params = {"q": query or "", "api-key": self.api_key, "page-size": min(limit, 50),
                  "show-fields": "trailText", "order-by": "newest"}
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(self.URL, params=params)
        if resp.status_code >= 400:
            raise NewsProviderError(f"guardian returned HTTP {resp.status_code}")
        results = (resp.json().get("response") or {}).get("results", [])
        return [NewsArticle(title=r.get("webTitle", ""), url=r.get("webUrl", ""),
                            published=r.get("webPublicationDate", ""),
                            summary=clean_html((r.get("fields") or {}).get("trailText")), outlet="The Guardian",
                            provider=self.name) for r in results]


def _matches(article: NewsArticle, query: str) -> bool:
    hay = f"{article.title} {article.summary}".lower()
    return all(word in hay for word in query.lower().split())


def get_provider(name: str, settings, secrets):
    if name == "rss":
        return RSSProvider(settings.news.rss_feeds, settings.news.user_agent)
    if name == "gnews":
        return GNewsProvider(secrets.get(settings.news.gnews_api_key_secret))
    if name == "guardian":
        return GuardianProvider(secrets.get(settings.news.guardian_api_key_secret))
    raise NewsProviderError(f"unknown news provider '{name}' (rss | gnews | guardian)")
