from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, HttpUrl
from typing import List, Optional
import httpx
from bs4 import BeautifulSoup
import feedparser
from pathlib import Path
import json

APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
DATA_DIR = ROOT_DIR / "app" / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
SUBSCRIPTIONS_FILE = DATA_DIR / "subscriptions.json"

app = FastAPI(title="Web Scraper & RSS Reader")

app.mount("/static", StaticFiles(directory=str(ROOT_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(ROOT_DIR / "templates"))


class ScrapeRequest(BaseModel):
    url: HttpUrl
    css_selector: Optional[str] = None


class FeedSubscription(BaseModel):
    url: HttpUrl
    title: Optional[str] = None


class FeedItem(BaseModel):
    title: str
    link: str
    summary: Optional[str] = None


def load_subscriptions() -> List[FeedSubscription]:
    if SUBSCRIPTIONS_FILE.exists():
        try:
            data = json.loads(SUBSCRIPTIONS_FILE.read_text("utf-8"))
            return [FeedSubscription(**item) for item in data]
        except Exception:
            return []
    return []


def save_subscriptions(subs: List[FeedSubscription]) -> None:
    # Ensure JSON-serializable payload (convert HttpUrl to str)
    payload = [{"url": str(s.url), "title": s.title} for s in subs]
    SUBSCRIPTIONS_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), "utf-8"
    )


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    subs = load_subscriptions()
    return templates.TemplateResponse("index.html", {"request": request, "subscriptions": subs})


@app.post("/scrape", response_class=HTMLResponse)
async def scrape_submit(request: Request, url: str = Form(...), css_selector: Optional[str] = Form(None)):
    result = await scrape_url(url, css_selector)
    return templates.TemplateResponse("scrape_result.html", {"request": request, **result})


@app.post("/api/scrape")
async def scrape_api(payload: ScrapeRequest):
    return await scrape_url(str(payload.url), payload.css_selector)


async def scrape_url(url: str, css_selector: Optional[str]):
    async with httpx.AsyncClient(follow_redirects=True, timeout=20) as client:
        resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; CursorBot/1.0)"})
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")
        text = resp.text

    if "html" in content_type or ("<html" in text.lower()):
        soup = BeautifulSoup(text, "lxml")
        if css_selector:
            elements = soup.select(css_selector)
            extracted = [el.get_text(strip=True) for el in elements[:50]]
        else:
            # fallback: extract title and first paragraphs
            title = (soup.title.string.strip() if soup.title and soup.title.string else "")
            paragraphs = [p.get_text(strip=True) for p in soup.find_all("p")[:5]]
            extracted = [title] + paragraphs
        return {"url": url, "extracted": extracted}
    else:
        # Non-HTML content
        return {"url": url, "extracted": ["Non-HTML content (content-type: %s)" % content_type]}


@app.post("/rss/subscribe")
async def subscribe(url: str = Form(...)):
    subs = load_subscriptions()
    # Prevent duplicates
    if not any(str(s.url) == url for s in subs):
        # Try to resolve feed title for nicer display, but do not fail if unavailable
        feed_title: Optional[str] = None
        try:
            parsed = feedparser.parse(url)
            feed_title = getattr(getattr(parsed, "feed", object()), "title", None)
        except Exception:
            feed_title = None
        subs.append(FeedSubscription(url=url, title=feed_title))
        save_subscriptions(subs)
    return RedirectResponse(url="/", status_code=303)


@app.post("/rss/unsubscribe")
async def unsubscribe(url: str = Form(...)):
    subs = load_subscriptions()
    subs = [s for s in subs if str(s.url) != url]
    save_subscriptions(subs)
    return RedirectResponse(url="/", status_code=303)


@app.get("/rss/items", response_model=List[FeedItem])
async def rss_items():
    subs = load_subscriptions()
    items: List[FeedItem] = []
    for sub in subs:
        try:
            feed = feedparser.parse(str(sub.url))
        except Exception:
            continue
        for entry in getattr(feed, "entries", [])[:20]:
            items.append(
                FeedItem(
                    title=getattr(entry, "title", "(no title)"),
                    link=getattr(entry, "link", ""),
                    summary=getattr(entry, "summary", None),
                )
            )
    return items
