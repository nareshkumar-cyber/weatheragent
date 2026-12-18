import argparse
import json
import re
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from html import escape
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import yaml
from openai import OpenAI, OpenAIError

from agent import build_report, format_html_report, format_text_report, load_settings, send_message

ROOT = Path(__file__).resolve().parent
IST = timezone(timedelta(hours=5, minutes=30), "IST")
NEWS_URL = "https://api.worldnewsapi.com/search-news"
INDIA_RE = re.compile(r"\b(?:india|indian|indians)\b", re.IGNORECASE)


def _parse_publish_date(value):
    published = datetime.fromisoformat(value)
    if published.tzinfo is None:
        return published.replace(tzinfo=timezone.utc)
    return published.astimezone(timezone.utc)


def _summarize_fallback(text, max_chars=280):
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:")
    return f"{cut}..."


def fetch_news_candidates(api_key, now, *, india_only):
    """Fetch recent valid English news articles from World News API."""
    params = {
        "language": "en",
        "sort": "publish-time",
        "sort-direction": "DESC",
        "earliest-publish-date": (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"),
        "latest-publish-date": now.strftime("%Y-%m-%d %H:%M:%S"),
        "categories": "politics,business,technology,health,science,education,environment",
        "number": 20 if india_only else 30,
    }
    if india_only:
        params["source-country"] = "in"

    request = Request(f"{NEWS_URL}?{urlencode(params)}")
    request.add_unredirected_header("x-api-key", api_key)
    for attempt in range(2):
        try:
            with urlopen(request, timeout=20) as response:
                articles = json.load(response).get("news") or []
            break
        except HTTPError as error:
            raise RuntimeError(f"World News API returned HTTP {error.code}. Check your API key and quota.") from error
        except URLError as error:
            if attempt or not isinstance(error.reason, ConnectionResetError):
                raise RuntimeError(f"World News API connection failed: {error.reason}") from error
            sleep(1)

    candidates = []
    seen_urls = set()
    for article in articles:
        title = " ".join((article.get("title") or "").split())
        url = (article.get("url") or "").strip()
        try:
            link = urlsplit(url)
            published = _parse_publish_date(article.get("publish_date") or "")
        except ValueError:
            continue
        if not title or link.scheme not in ("http", "https") or not link.hostname or link.username is not None:
            continue
        if not now - timedelta(days=1) <= published <= now + timedelta(minutes=5):
            continue
        if url in seen_urls:
            continue
        source = (article.get("source_country") or "").lower()
        if india_only and source != "in":
            continue
        if not india_only and (source == "in" or INDIA_RE.search(title)):
            continue
        seen_urls.add(url)
        raw_text = " ".join((article.get("summary") or article.get("text") or "").split())[:800]
        candidates.append({
            "title": title,
            "url": url,
            "source_country": source,
            "published": published.astimezone(IST),
            "snippet": raw_text[:500],
            "summary": _summarize_fallback(raw_text),
        })
    return candidates


def _pick_fallback_india(candidates):
    for rule in (
        lambda c: bool(INDIA_RE.search(c["title"])),
        lambda c: True,
    ):
        for candidate in candidates:
            if rule(candidate):
                return candidate
    raise RuntimeError("No recent India headline with a valid article link. Try again later.")


def _is_distinct(candidate, india_story):
    return (
        candidate["url"] != india_story["url"]
        and candidate["title"].casefold() != india_story["title"].casefold()
    )


def _pick_fallback_world(candidates, india_story):
    for candidate in candidates:
        if _is_distinct(candidate, india_story):
            return candidate
    raise RuntimeError("No recent international headline with a valid article link. Try again later.")


def _clean_text(value):
    return " ".join(str(value or "").split())


def select_and_brief(openai_key, model, report, india_candidates, world_candidates):
    """Pick the top India and international headlines and write a short weather briefing via OpenAI."""
    if not india_candidates:
        raise RuntimeError("No recent India headline with a valid article link. Try again later.")
    if not world_candidates:
        raise RuntimeError("No recent international headline with a valid article link. Try again later.")

    if not openai_key:
        india_story = _pick_fallback_india(india_candidates)
        return india_story, _pick_fallback_world(world_candidates, india_story), ""

    india_pool = india_candidates[:15]
    world_pool = world_candidates[:20]
    payload = {
        "weather": {
            "location": report["location"],
            "time": report["time"],
            "condition": report["weather"],
            "metrics": dict(report["metrics"]),
            "precautions": report["precautions"],
        },
        "india_candidates": [
            {"index": i, "title": c["title"], "snippet": c["snippet"]}
            for i, c in enumerate(india_pool)
        ],
        "world_candidates": [
            {"index": i, "title": c["title"], "source_country": c["source_country"], "snippet": c["snippet"]}
            for i, c in enumerate(world_pool)
        ],
    }
    system_prompt = (
        "You prepare a concise daily weather and two-headline news briefing and return strict JSON only with keys: "
        "india_index (int), india_summary (string), world_index (int), world_summary (string), weather_brief (string). "
        "Pick india_index for the strongest news story happening in India. "
        "Pick world_index for the strongest international news story outside India (different from india_index). "
        "Write 2-3 clear, factual sentences for india_summary and world_summary explaining the news story, and 1-2 sentences for weather_brief."
    )

    try:
        client = OpenAI(api_key=openai_key, timeout=25)
        response = client.chat.completions.create(
            model=model,
            response_format={"type": "json_object"},
            temperature=0.2,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(payload)},
            ],
        )
        data = json.loads(response.choices[0].message.content or "{}")
    except (OpenAIError, json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError, OSError) as error:
        print(f"Warning: OpenAI step skipped ({error}); using fallback selection.")
        india_story = _pick_fallback_india(india_candidates)
        return india_story, _pick_fallback_world(world_candidates, india_story), ""

    idx_in = data.get("india_index")
    if isinstance(idx_in, int) and 0 <= idx_in < len(india_pool):
        chosen_in = india_pool[idx_in]
        india_story = {**chosen_in, "summary": _clean_text(data.get("india_summary")) or chosen_in["summary"]}
    else:
        india_story = _pick_fallback_india(india_candidates)

    idx_world = data.get("world_index")
    world_story = None
    if isinstance(idx_world, int) and 0 <= idx_world < len(world_pool):
        chosen = world_pool[idx_world]
        if _is_distinct(chosen, india_story):
            world_story = {**chosen, "summary": _clean_text(data.get("world_summary")) or chosen["summary"]}
    if world_story is None:
        world_story = _pick_fallback_world(world_candidates, india_story)

    return india_story, world_story, _clean_text(data.get("weather_brief"))


def _render_news_html(india, world):
    cards = []
    for label, story, accent in (("India", india, "#ffbc6b"), ("International", world, "#50dfc0")):
        date = story["published"].strftime("%d %b, %I:%M %p IST")
        summary_text = story.get("summary") or "Read the full news story at the link below."
        cards.append(
            '<div style="margin-top:12px;padding:14px 16px;background-color:#f8fafc;'
            f'border:1px solid #e2e8f0;border-left:4px solid {accent};border-radius:6px;">'
            '<div style="font-size:12px;color:#475569;margin-bottom:4px;">'
            f'<strong style="color:#0f172a;">{escape(label)}</strong> &middot; {escape(date)}</div>'
            '<div style="font-size:16px;font-weight:700;line-height:1.4;color:#0f172a;">'
            f'{escape(story["title"])}</div>'
            '<div style="font-size:13px;line-height:1.55;color:#334155;margin-top:6px;">'
            f'{escape(summary_text)}</div>'
            '<div style="margin-top:10px;">'
            f'<a href="{escape(story["url"])}" target="_blank" style="display:inline-block;'
            'padding:6px 12px;background-color:#0369a1;color:#ffffff;font-size:12px;'
            'font-weight:700;border-radius:6px;text-decoration:none;">Read Full News &rarr;</a>'
            '<div style="margin-top:6px;font-size:12px;line-height:1.4;color:#475569;word-break:break-all;">'
            f'Link: <a href="{escape(story["url"])}" target="_blank" '
            f'style="color:#0369a1;text-decoration:underline;">{escape(story["url"])}</a></div>'
            "</div>"
            "</div>"
        )
    return (
        '<tr><td style="padding:0 24px 20px 24px;">'
        '<div style="font-size:11px;font-weight:700;letter-spacing:0.8px;'
        'text-transform:uppercase;color:#475569;margin-bottom:4px;">Latest Headlines</div>'
        '<div style="font-size:12px;color:#64748b;margin-bottom:6px;">'
        'India &amp; International top stories</div>'
        f'{"".join(cards)}'
        "</td></tr>"
    )


def build_email(config, report, india, world, briefing=""):
    now = datetime.now(IST)
    city = report["location"]
    sent = now.strftime("%d %b %Y, %I:%M %p IST")

    news_text_lines = []
    for label, story in (("India", india), ("International", world)):
        date = story["published"].strftime("%d %b, %I:%M %p IST")
        news_text_lines.extend([f"{label} | {date}", story["title"], story["url"]])
        if story.get("summary"):
            news_text_lines.append(story["summary"])
        news_text_lines.append("")

    text_body = format_text_report(
        report,
        title="WEATHER & NEWS REPORT",
        briefing=briefing,
        extra_sections=[("LATEST HEADLINES (INDIA & INTERNATIONAL)", news_text_lines[:-1])],
    )
    html_body = format_html_report(
        report,
        eyebrow="Weather & News",
        header_meta=[f"Sent {sent}"],
        briefing=briefing,
        extra_sections_html=_render_news_html(india, world),
        footer_text="Open-Meteo &middot; World News API &middot; OpenAI",
    )

    message = EmailMessage()
    message["From"] = config["sender"]
    message["To"] = config["receiver"]
    message["Date"] = format_datetime(now)
    message["Subject"] = f"{city.split(',')[0]} weather & two headlines | {now:%d %b %Y}"
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def main():
    parser = argparse.ArgumentParser(description="Email Coimbatore weather and two linked headlines.")
    parser.add_argument("--preview", action="store_true", help="Save an HTML preview without sending email")
    parser.add_argument("--once", action="store_true", help="Send one report and exit (default behavior)")
    args = parser.parse_args()
    settings = load_settings()
    sender = settings["sender"]
    receiver = settings["receiver"]
    password = settings["app_lock"]
    news_key = settings["news_api_key"]
    openai_key = settings["openai_api_key"]
    openai_model = settings["openai_model"]
    config = {"sender": sender, "receiver": receiver, "location": settings["location"]}

    if not sender or not receiver:
        raise SystemExit("Not sent. Set DEFAULT_SENDER and DEFAULT_RECEIVER in .env or environment.")
    if not args.preview and not password:
        raise SystemExit("Not sent. Set app_lock in config.yaml (Gmail App Password) or GMAIL_APP_PASSWORD in .env.")
    if not news_key:
        raise SystemExit("Set news_api_key in config.yaml or WORLD_NEWS_API_KEY in .env.")

    now = datetime.now(timezone.utc)
    print(f'Fetching weather for {config["location"]["full_name"]}...')
    report = build_report(config["location"], hourly=False)
    print("Fetching India headlines...")
    india_candidates = fetch_news_candidates(news_key, now, india_only=True)
    next_request = monotonic() + 1
    # World News API's free tier allows one request per second.
    sleep(max(0, next_request - monotonic()))
    print("Fetching international headlines...")
    world_candidates = fetch_news_candidates(news_key, now, india_only=False)

    if openai_key:
        print(f"Generating briefing & picking 2 headlines with OpenAI ({openai_model})...")
    india, world, briefing = select_and_brief(
        openai_key, openai_model, report, india_candidates, world_candidates
    )
    print(f'  India: {india["title"]}')
    print(f'  International: {world["title"]}')
    message = build_email(config, report, india, world, briefing=briefing)
    if args.preview:
        path = ROOT / "weather-preview.html"
        path.write_text(message.get_body(("html",)).get_content(), encoding="utf-8")
        print(f"Preview saved to {path}. No email sent.")
    else:
        send_message(message, password)
        print(f"Mail sent to {config['receiver']}")


if __name__ == "__main__":
    try:
        main()
    except smtplib.SMTPAuthenticationError:
        raise SystemExit("Gmail login failed. Check the sender and Gmail App Password.")
    except yaml.YAMLError:
        raise SystemExit("Invalid config.yaml. Check the YAML syntax.")
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        raise SystemExit(f"Could not prepare or send the email: {error}")
