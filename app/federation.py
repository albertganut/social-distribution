"""
Federation helpers: push entries to remote followers, handle inbound entries.
"""
import base64
import logging
from urllib.parse import urlparse, quote

import requests
from django.conf import settings
from django.utils import timezone

from .models import Author, Entry, Node

logger = logging.getLogger(__name__)


def _normalize_host(url_or_fqid: str) -> str:
    """Normalize URL to API base (e.g. https://node.com/api/)."""
    parsed = urlparse(url_or_fqid)
    base = f"{parsed.scheme}://{parsed.netloc}"
    if not base.endswith("/"):
        base += "/"
    if "/api/" not in base and "/api" not in (parsed.path or ""):
        base = base.rstrip("/") + "/api/"
    elif not base.endswith("/"):
        base += "/"
    return base


def _extract_author_id_from_fqid(author_fqid: str):
    """Extract author identifier from /authors/{id} style path."""
    if not author_fqid:
        return None
    try:
        parsed = urlparse(str(author_fqid))
        path_parts = parsed.path.rstrip("/").split("/")
        idx = path_parts.index("authors")
        if idx + 1 < len(path_parts):
            return path_parts[idx + 1]
    except (ValueError, IndexError, AttributeError):
        return None
    return None


def get_node_for_host(host_base: str):
    """
    Find Node record for a remote host. Tries exact match and variants.
    host_base: e.g. https://other-node.com/api/
    """
    normalized = _normalize_host(host_base)
    # try exact match first
    node = Node.objects.filter(host=normalized, is_active=True).first()
    if node:
        return node
    # try without trailing slash
    node = Node.objects.filter(host=normalized.rstrip("/"), is_active=True).first()
    if node:
        return node
    # try with /api/ appended if missing
    if not normalized.endswith("/api/") and not normalized.endswith("/api"):
        alt = normalized.rstrip("/") + "/api/"
        node = Node.objects.filter(host=alt, is_active=True).first()
        if node:
            return node
    return None


def post_to_remote_inbox(node: Node, inbox_url: str, payload: dict) -> bool:
    """
    POST payload to remote inbox with Basic Auth.
    Returns True if 200/201, False otherwise.
    Logs failures for debugging.
    """
    if not node:
        logger.warning("post_to_remote_inbox: no Node configured, skipping %s", inbox_url)
        return False
    password = node.get_password_for_outbound()
    if not password:
        logger.warning("Node %s: no outbound password configured, skipping push", node.host)
        return False
    try:
        timeout = getattr(settings, "FEDERATION_INBOX_TIMEOUT", 15)
        response = requests.post(
            inbox_url,
            json=payload,
            headers={"Content-Type": "application/json"},
            auth=(node.username, password),
            timeout=timeout,
        )
        if response.status_code in (200, 201):
            return True
        logger.warning(
            "Node %s inbox push failed: %s %s - %s",
            node.host, response.status_code, response.reason,
            response.text[:200] if response.text else ""
        )
        return False
    except requests.Timeout:
        logger.warning("Node %s inbox push timeout for %s", node.host, inbox_url)
        return False
    except requests.RequestException as e:
        logger.warning("Node %s inbox push error: %s", node.host, str(e))
        return False
    except Exception as e:
        logger.exception("Node %s inbox push unexpected error: %s", node.host, str(e))
        return False


def push_entry_to_remote_followers(entry, request):
    """
    Push current entry JSON to each remote follower's inbox (node-to-node).
    Call after create, after edit (PUT / web), or after soft-delete so remotes get updates/tombstones.
    """
    from .api_views import get_author_fqid, get_entry_fqid, serialize_entry

    from .models import Follow

    author = entry.author
    author_fqid = author.fqid or get_author_fqid(author, request)
    base_url = request.scheme + "://" + request.get_host()

    follower_fqids = set(
        Follow.objects.filter(followee_fqid=author_fqid).values_list("follower_fqid", flat=True)
    )
    follower_fqids.discard(None)

    if entry.visibility == "FRIENDS":
        following_fqids = set(
            Follow.objects.filter(follower_fqid=author_fqid).values_list("followee_fqid", flat=True)
        )
        following_fqids.discard(None)
        recipient_fqids = follower_fqids & following_fqids
    else:
        recipient_fqids = follower_fqids

    # Group by remote host
    host_to_follower_ids = {}
    for fqid in recipient_fqids:
        if not fqid:
            continue
        parsed = urlparse(fqid)
        remote_base = f"{parsed.scheme}://{parsed.netloc}"
        if base_url in remote_base or remote_base in base_url:
            continue
        host = _normalize_host(remote_base)
        if host not in host_to_follower_ids:
            host_to_follower_ids[host] = []
        author_id = _extract_author_id_from_fqid(fqid)
        if not author_id:
            logger.warning("Skipping federation push to malformed follower fqid: %s", fqid)
            continue
        host_to_follower_ids[host].append((author_id, fqid))

    entry_payload = serialize_entry(entry, request, for_remote=True)
    entry_payload["type"] = "entry"

    for host, follower_list in host_to_follower_ids.items():
        node = get_node_for_host(host)
        if not node:
            logger.debug("No Node configured for host %s, skipping %d follower(s)", host, len(follower_list))
            continue
        host_clean = host.rstrip("/")
        if not host_clean.startswith("http"):
            host_clean = "https://" + host_clean
        for author_id, _ in follower_list:
            inbox_url = f"{host_clean}/authors/{author_id}/inbox"
            post_to_remote_inbox(node, inbox_url, entry_payload)


def try_push_entry_to_remote_followers(entry, request):
    """
    Re-push entry state to remote followers (create, edit, or delete).
    Used so remotes receive updates and DELETED tombstones. Logs failures, never raises.
    """
    try:
        push_entry_to_remote_followers(entry, request)
    except Exception:
        logger.exception(
            "Federation push failed for entry %s (re-sync after create/edit/delete)",
            getattr(entry, "uuid", entry),
        )


def get_remote_author(foreign_author_id):

    try:
        parsed = urlparse(foreign_author_id)
        node_base = f"{parsed.scheme}://{parsed.netloc}"

        encoded = quote(foreign_author_id, safe='')
        url = foreign_author_id

        node = get_node_for_host(node_base)
        if not node:
            logger.debug("get_remote_author: no Node for host %s (%s)", node_base, foreign_author_id)
            return False

        username, password = node.username, node.get_password_for_outbound()
        if not password:
            logger.debug(
                "get_remote_author: node %s has no outbound password, skip %s",
                node.host,
                foreign_author_id,
            )
            return False

        timeout = getattr(settings, "FEDERATION_REMOTE_TIMEOUT", 5)
        resp = requests.get(
            foreign_author_id,
            headers={"Accept": "application/json"},
            auth=(username, password),
            timeout=timeout,
        )
        if resp.status_code in [200, 201]:
            return resp.json()
        else:
            return False

    except Exception as e:
        logger.warning(f"Error on GET request on foreign author single api {foreign_author_id}")
        return False