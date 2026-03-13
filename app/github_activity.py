# tentative for now, confirm with hazel/ta if its correct
# imports only NEW github public activity (after last sync) and creates public entries; no backfill of old activity.
# run via: python manage.py sync_github_activity [--author-id=uuid]

import re
import requests
from django.utils import timezone

# GitHub API (public events, no auth required; rate limit 60/hr per IP without token)
GITHUB_EVENTS_URL = "https://api.github.com/users/{username}/events/public"


def _github_username_from_url(github_url):
    """Extract username from author.github URL e.g. https://github.com/foo or https://github.com/foo/repo -> foo."""
    if not github_url or not isinstance(github_url, str):
        return None
    github_url = github_url.strip().rstrip("/")
    # first segment after github.com/ is the username (works for profile or repo URLs)
    m = re.search(r"github\.com/([^/#?]+)", github_url, re.I)
    return m.group(1).strip("/") if m else None


def _format_event_as_entry(event):
    """Turn a GitHub event dict into (title, content) for an Entry."""
    etype = event.get("type") or ""
    payload = event.get("payload") or {}
    repo = (event.get("repo") or {}).get("name") or "repository"
    actor = (event.get("actor") or {}).get("display_login") or event.get("actor", {}).get("login") or "user"
    created = event.get("created_at") or ""

    if etype == "PushEvent":
        commits = payload.get("commits") or []
        count = len(commits)
        ref = (payload.get("ref") or "").replace("refs/heads/", "")
        msg = (commits[0].get("message", "").split("\n")[0][:80] + "…") if commits else ""
        title = f"Pushed {count} commit(s) to {repo}"
        content = f"Branch: {ref}\n\n{msg}" if msg else f"Branch: {ref}"
    elif etype == "CreateEvent":
        ref_type = payload.get("ref_type") or "resource"
        ref = payload.get("ref") or ""
        title = f"Created {ref_type} in {repo}"
        content = f"{ref_type}: {ref}" if ref else repo
    elif etype == "PullRequestEvent":
        action = payload.get("action") or "opened"
        pr = payload.get("pull_request") or {}
        num = pr.get("number", "")
        title_str = (pr.get("title") or "")[:60]
        title = f"Pull request #{num} {action} in {repo}"
        content = title_str or str(num)
    elif etype == "IssuesEvent":
        action = payload.get("action") or "opened"
        issue = payload.get("issue") or {}
        num = issue.get("number", "")
        title_str = (issue.get("title") or "")[:60]
        title = f"Issue #{num} {action} in {repo}"
        content = title_str or str(num)
    elif etype == "WatchEvent":
        title = f"Starred {repo}"
        content = repo
    else:
        title = f"GitHub activity: {etype} in {repo}"
        content = repo

    return title, content.strip() or title


def sync_author_github_activity(author, max_events=30, first_sync_grace_minutes=10):
    """
    Fetch public GitHub events for this author and create PUBLIC entries only for NEW events
    (events after author.github_activity_synced_at). First run: use a short grace window
    (default 10 min) so very recent activity (e.g. a push just before opening the app) shows up.
    Returns (entries_created, error_message).
    """
    from datetime import datetime, timedelta
    from .models import Author, Entry, GitHubSyncedEvent

    username = _github_username_from_url(author.github)
    if not username:
        return 0, None

    # First sync: only consider events from the last grace window (so recent push shows up)
    if author.github_activity_synced_at is None:
        author.github_activity_synced_at = timezone.now() - timedelta(minutes=first_sync_grace_minutes)
        author.save(update_fields=["github_activity_synced_at"])

    try:
        resp = requests.get(
            GITHUB_EVENTS_URL.format(username=username),
            headers={"Accept": "application/vnd.github.v3+json"},
            timeout=10,
        )
    except requests.RequestException as e:
        return 0, str(e)

    if resp.status_code != 200:
        return 0, f"github api returned {resp.status_code}"

    try:
        events = resp.json()
    except Exception as e:
        return 0, str(e)

    if not isinstance(events, list):
        return 0, "github api did not return a list"

    cutoff = author.github_activity_synced_at
    created_count = 0

    for event in events[:max_events]:
        event_id = str(event.get("id", ""))
        if not event_id:
            continue
        if GitHubSyncedEvent.objects.filter(author=author, event_id=event_id).exists():
            continue

        published_str = event.get("created_at")
        try:
            published = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
            if published.tzinfo is None:
                published = timezone.make_aware(published)
        except Exception:
            published = timezone.now()

        # CONFIRM WITH TA/HAZEL , Only including events that happened after last sync (new activity only)
        if published <= cutoff:
            continue

        title, content = _format_event_as_entry(event)
        Entry.objects.create(
            author=author,
            title=title[:200],
            content=content[:10000],
            content_type=Entry.TEXT_PLAIN,
            visibility="PUBLIC",
            published=published,
        )
        GitHubSyncedEvent.objects.create(author=author, event_id=event_id)
        created_count += 1

    author.github_activity_synced_at = timezone.now()
    author.save(update_fields=["github_activity_synced_at"])

    return created_count, None
