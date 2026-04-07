"""
API views for CMPUT 404 SocialDistribution specification.
Implements comment endpoints, inbox, and stream/entries with visibility rules.
"""
import json, base64, uuid, logging
from datetime import datetime, timedelta
from urllib.parse import urlparse
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from django.db.models import Q
from django.shortcuts import get_object_or_404
from .models import Author, Entry, EntryImage, Comment, Like, Follow, FollowRequest
from urllib.parse import unquote
from rest_framework.decorators import api_view, authentication_classes
from drf_yasg.utils import swagger_auto_schema
from drf_yasg import openapi
from app.federation import (
    post_to_remote_inbox,
    get_node_for_host,
    get_remote_author,
    try_push_entry_to_remote_followers,
)
from app.authentication import get_authenticated_author, get_authenticated_node
from app.serializer import serialize_author, serialize_follow_request, get_base_url

logger = logging.getLogger(__name__)

IMAGE_CONTENT_TYPES = {
    Entry.IMAGE_PNG: "image/png",
    Entry.IMAGE_JPEG: "image/jpeg",
    Entry.APP_BASE64: "application/base64",
}

def _normalize_base64_content(raw_content):
    """
    Normalize an image "content" field to base64-only.

    Accepts either:
      - "<base64...>"
      - "data:image/png;base64,<base64...>"

    Returns base64-only with all whitespace/newlines removed.
    """
    if raw_content is None:
        return ""
    if not isinstance(raw_content, str):
        return raw_content

    s = raw_content.strip()
    if not s:
        return s

    lower = s.lower()
    if lower.startswith("data:") and "," in s:
        comma_idx = s.find(",")
        prefix = lower[:comma_idx]
        if "base64" in prefix:
            s = s[comma_idx + 1 :]

    # base64 shouldnt contain whitespace; remove it to be tolerant of formatting.
    return "".join(s.split())


def _normalize_inbox_content_type(raw):
    """
    Map common remote variants (e.g. image/png without ;base64) to our CONTENT_TYPES values.
    unknown values fall through to text/plain (same as legacy inbox behavior).
    """
    valid = {c[0] for c in Entry.CONTENT_TYPES}
    if raw is None or not isinstance(raw, str):
        return Entry.TEXT_PLAIN
    s = raw.strip()
    if s in valid:
        return s
    low = s.split(";")[0].strip().lower()
    if low == "image/png":
        return Entry.IMAGE_PNG
    if low in ("image/jpeg", "image/jpg"):
        return Entry.IMAGE_JPEG
    return Entry.TEXT_PLAIN

def _normalize_inbox_visibility(raw):
    """Accept aliases such as FRIENDS_ONLY used by other nodes."""
    choices = {v[0] for v in Entry.VISIBILITY_CHOICES}
    if raw is None or not isinstance(raw, str):
        return "PUBLIC"
    v = raw.strip().upper().replace("-", "_")
    if v == "FRIENDS_ONLY":
        return "FRIENDS"
    if v in choices:
        return v
    return "PUBLIC"

def _ingest_inbox_entry_images(entry, entry_obj):
    """
    Optional \"images\" list from remote serialization (same shape as serialize_entry for_remote).
    if \"images\" is present and is a list, replace supplementary EntryImage rows.
    """
    if "images" not in entry_obj:
        return
    images = entry_obj.get("images")
    if not isinstance(images, list):
        return
    entry.entry_images.all().delete()
    for idx, item in enumerate(images):
        if not isinstance(item, dict):
            continue
        ct = item.get("contentType") or item.get("content_type")
        raw = item.get("content", "") or ""
        ct_norm = _normalize_inbox_content_type(ct)
        if ct_norm not in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG):
            continue
        if isinstance(raw, str):
            data = _normalize_base64_content(raw)
        else:
            data = ""
        if not data:
            continue
        EntryImage.objects.create(
            entry=entry,
            image_data=data,
            image_content_type=ct_norm,
            order=idx,
        )

def get_author_fqid(author, request):
    """Get FQID for an author"""
    if author.fqid:
        return author.fqid
    elif author.is_local:
        return f"{get_base_url(request)}/api/authors/{author.id}"
    else:
        logger.warning(f"Remote author {author.id} has no FQID set!")
        return ""


def get_entry_fqid(entry, request):
    """Get FQID for an entry"""
    if entry.fqid:
        return entry.fqid
    # Fallback for entries without fqid (backward compatibility)
    # Use the same format as Entry.save() generates
    if entry.author and entry.author.host:
        base = entry.author.host.rstrip("/") + "/"
        return f"{base}authors/{entry.author.id}/entries/{entry.uuid}"
    # Last resort fallback
    base_url = get_base_url(request)
    return f"{base_url}/api/authors/{entry.author.id}/entries/{entry.uuid}"


def _entry_web_permalink(entry, request):
    """
    Spec-style HTML permalink for an entry (comment.web, comments collection web).
    Prefer the entry id URL's host so remote entries show the source node's path.
    """
    if entry and entry.fqid:
        try:
            parsed = urlparse(str(entry.fqid))
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}/authors/{entry.author.id}/entries/{entry.uuid}/"
        except Exception:
            pass
    base_url = get_base_url(request)
    return f"{base_url}/authors/{entry.author.id}/entries/{entry.uuid}/"


def get_comment_fqid(comment, request):
    """Get FQID for a comment"""
    return comment.id  # Already stored as FQID


def _extract_uuid_from_fqid(fqid, collection_names):
    """Extract a UUID segment that follows one of the given collection names in a URL path."""
    if not fqid:
        return None
    
    path_parts = urlparse(str(fqid)).path.rstrip("/").split("/")
    for idx, part in enumerate(path_parts):
        if part in collection_names and idx + 1 < len(path_parts):
            candidate = path_parts[idx + 1]
            try:
                return uuid.UUID(candidate)
            except Exception:
                continue
    return None


def _resolve_entry_from_fqid(entry_fqid, request):
    """
    Resolve an entry by FQID: exact fqid match first, then path parse for author UUID + entry UUID.
    The path fallback works for any URL host so federated inbox payloads still match local rows.
    Never fallback to entry UUID alone (prevents cross-author confusion).
    """
    if not entry_fqid:
        return None

    canonical = str(entry_fqid).strip().rstrip("/")
    if not canonical:
        return None

    # PRIMARY LOOKUP: Query by FQID (the proper architectural approach)
    by_fqid = Entry.objects.filter(fqid=canonical).first()
    if by_fqid:
        return by_fqid

    # FALLBACK: Extract author_uuid AND entry_uuid from the path (any host).
    # Remote-looking URLs still refer to rows we already have locally (e.g. inbox on the
    # entry author's node); gating on is_local_url caused FQID string mismatches to drop
    # comments/likes even though author_id + entry uuid match.
    entry_uuid = _extract_uuid_from_fqid(canonical, {"entries", "posts"})
    if not entry_uuid:
        return None

    author_uuid = _extract_uuid_from_fqid(canonical, {"authors"})
    if not author_uuid:
        # No author found in URL path - unsafe to query by uuid alone
        # This prevents collisions between local and remote entries
        return None

    # SAFE FALLBACK: Query using BOTH author_id AND entry_uuid
    # This ensures we only get entries owned by the specified author
    return Entry.objects.filter(uuid=entry_uuid, author_id=author_uuid).first()


def _normalize_fqid_url(s):
    if s is None:
        return ""
    return str(s).strip().rstrip("/")


def _as2_link_id(val):
    """String id from ActivityStreams string or Link/object dict (`id`, `url`, `href`)."""
    if val is None:
        return ""
    if isinstance(val, str):
        return _normalize_fqid_url(val)
    if isinstance(val, dict):
        inner = val.get("id") or val.get("url") or val.get("href")
        if isinstance(inner, str) and inner.strip():
            return _normalize_fqid_url(inner)
    return ""


def _activitystreams_object_target_url(val):
    """Like/unlike `object`: string or AS2 object; strip trailing `/likes` when present."""
    s = _as2_link_id(val)
    if not s:
        return ""
    if s.lower().endswith("/likes"):
        s = _normalize_fqid_url(s[: -len("/likes")])
    return s


def _inbox_activity_actor_fqid(obj, *, actor_first=False):
    """Liker FQID from `author` and/or `actor` (string or dict)."""
    def from_actor():
        actor = obj.get("actor")
        if isinstance(actor, str) and actor.strip():
            return _normalize_fqid_url(actor)
        if isinstance(actor, dict):
            aid = actor.get("id")
            if aid:
                return _normalize_fqid_url(str(aid).strip())
        return ""

    def from_author():
        author_obj = obj.get("author")
        if isinstance(author_obj, dict):
            aid = author_obj.get("id")
            if aid:
                return _normalize_fqid_url(str(aid).strip())
        if isinstance(author_obj, str) and author_obj.strip():
            return _normalize_fqid_url(author_obj)
        return ""

    if actor_first:
        return from_actor() or from_author()
    return from_author() or from_actor()


def _canonical_like_object_fqid(object_fqid, request):
    """Normalize liked object URL to the entry/comment FQID we use for storage and listing."""
    raw = _normalize_fqid_url(object_fqid)
    if not raw:
        return raw
    entry = _resolve_entry_from_fqid(raw, request)
    if entry:
        return _normalize_fqid_url(entry.fqid or get_entry_fqid(entry, request))
    comment = Comment.objects.filter(fqid=raw).first()
    if not comment:
        cu = _extract_uuid_from_fqid(raw, {"commented", "comments"})
        if cu:
            comment = Comment.objects.filter(uuid=cu).first()
    if comment and comment.fqid:
        return _normalize_fqid_url(comment.fqid)
    return raw


def _entry_like_object_fqid_aliases(entry, request):
    """Possible Like.object_fqid values for the same logical entry (cross-node / legacy)."""
    if not entry:
        return []
    seen = set()
    out = []

    def add(val):
        t = _normalize_fqid_url(val)
        if t and t not in seen:
            seen.add(t)
            out.append(t)

    add(entry.fqid)
    add(get_entry_fqid(entry, request))
    auth = entry.author
    if auth and auth.host:
        base = auth.host.rstrip("/")
        add(f"{base}/authors/{auth.id}/entries/{entry.uuid}")
        add(f"{base}/authors/{auth.id}/posts/{entry.uuid}")
    base_url = get_base_url(request)
    add(f"{base_url}/api/authors/{entry.author_id}/entries/{entry.uuid}")
    add(f"{base_url}/api/authors/{entry.author_id}/posts/{entry.uuid}")
    return out


def _entry_like_q(entry, request):
    """Match likes on this entry including foreign-host legacy object_fqid strings."""
    aliases = _entry_like_object_fqid_aliases(entry, request)
    q = Q(object_fqid__in=aliases) if aliases else Q(pk__in=[])
    aid = str(entry.author_id)
    eid = str(entry.uuid)
    for tail in (
        f"/authors/{aid}/entries/{eid}",
        f"/authors/{aid}/posts/{eid}",
    ):
        q |= Q(object_fqid__endswith=tail)
    return q


def _comment_like_object_fqid_aliases(comment, request):
    if not comment:
        return []
    seen = set()
    out = []

    def add(val):
        t = _normalize_fqid_url(val)
        if t and t not in seen:
            seen.add(t)
            out.append(t)

    add(comment.fqid)
    auth = comment.author
    if auth and auth.host:
        base = auth.host.rstrip("/")
        add(f"{base}/authors/{auth.id}/commented/{comment.uuid}")
    return out


def _like_object_match_aliases(object_fqid, request):
    """All object_fqid strings that should match the same logical like target."""
    raw = _normalize_fqid_url(object_fqid)
    if not raw:
        return []
    seen = set()
    out = []

    def add(val):
        t = _normalize_fqid_url(val)
        if t and t not in seen:
            seen.add(t)
            out.append(t)

    add(raw)
    entry = _resolve_entry_from_fqid(raw, request)
    if entry:
        for a in _entry_like_object_fqid_aliases(entry, request):
            add(a)
        return out
    comment = Comment.objects.filter(fqid=raw).first()
    if not comment:
        cu = _extract_uuid_from_fqid(raw, {"commented", "comments"})
        if cu:
            comment = Comment.objects.filter(uuid=cu).first()
    if comment:
        for a in _comment_like_object_fqid_aliases(comment, request):
            add(a)
    return out


def _resolve_author_from_identifier(author_identifier, request):
    """
    Resolve an author by identifier using FQID-first architecture.
    
    ARCHITECTURAL FIX:
    1. If identifier is already a UUID object, query by UUID (local reference)
    2. If identifier is a string FQID, query by FQID first
    3. Only fallback to UUID extraction for local URLs
    4. NEVER perform local-only UUID lookups on unknown identifiers (prevents collisions)
    """
    if isinstance(author_identifier, uuid.UUID):
        return Author.objects.filter(id=author_identifier).first()

    identifier = unquote(str(author_identifier or "")).strip().rstrip("/")
    if not identifier:
        return None

    # Try direct UUID lookup first
    try:
        return Author.objects.get(id=identifier)
    except Exception:
        pass

    # PRIMARY LOOKUP: Query by FQID
    author = Author.objects.filter(fqid=identifier).first()
    if author:
        return author

    # FALLBACK: For local URLs, extract UUID from path
    if is_local_url(identifier, request):
        local_author_uuid = _extract_uuid_from_fqid(identifier, {"authors"})
        if local_author_uuid:
            return Author.objects.filter(id=local_author_uuid).first()

    # If we get here, author not found - return None
    # (Callers should handle by fetching from remote or returning 404)
    return None


def serialize_entry(entry, request, for_remote=False):
    """
    Serialize entry to API format.
    for_remote: when True, ensures images are embedded for federation (remote nodes cannot fetch relative URLs).
    """
    # Determine effective content type: if we have image_upload, treat as image when pushing to remote
    content_type = entry.content_type
    has_primary_image = bool(entry.image_upload)

    base_url = get_base_url(request)
    entry_fqid = entry.fqid or f"{base_url}/api/authors/{entry.author_id}/entries/{entry.uuid}"
    entry_web = f"{base_url}/entry/{entry.uuid}"

    data = {
        "type": "entry",
        "id": get_entry_fqid(entry, request),
        "web": entry_web,
        "title": entry.title,
        "description": entry.description,
        "contentType": content_type,
        "author": serialize_author(entry.author, request),
        "published": entry.published.isoformat(),
        "visibility": entry.visibility
    }

    if entry.is_image_entry and entry.content:
        data["content"] = _normalize_base64_content(entry.content)
    elif has_primary_image:
        try:
            with entry.image_upload.open("rb") as f:
                raw = f.read()
            data["content"] = base64.b64encode(raw).decode("utf-8")
            data["contentType"] = Entry.IMAGE_PNG if (entry.image_upload.name or "").lower().endswith(".png") else Entry.IMAGE_JPEG
        except Exception:
            data["content"] = entry.content or ""
    else:
        data["content"] = entry.content or ""

    if for_remote:
        extra_images = []
        for ei in entry.entry_images.order_by("order"):
            if ei.image_data and ei.image_content_type:
                extra_images.append({
                    "contentType": ei.image_content_type,
                    "content": _normalize_base64_content(ei.image_data),
                })
            elif ei.image:
                try:
                    with ei.image.open("rb") as f:
                        raw = f.read()
                    ext = "png" if (ei.image.name or "").lower().endswith(".png") else "jpg"
                    extra_images.append({
                        "contentType": f"image/{ext};base64",
                        "content": base64.b64encode(raw).decode("utf-8"),
                    })
                except Exception:
                    pass
        if extra_images:
            data["images"] = extra_images
    # defaults to 10 comments and 50 likes
    comments = Comment.objects.filter(entry=entry).order_by("-published")[:10]
    comment_count = Comment.objects.filter(entry=entry).count()
    data["comments"] = {
        "type": "comments",
        "id": f"{entry_fqid.rstrip("/")}/comments",
        "web": entry_web,
        "page_number": 1,
        "size": 10,
        "count": comment_count,
        "src": [serialize_comment(c, request, include_likes=True) for c in comments],
    }

    likes = Like.objects.filter(object_fqid=entry_fqid).order_by("-published")[:50]
    like_count = Like.objects.filter(object_fqid=entry_fqid).count()
    data["likes"] = {
        "type": "likes",
        "id": f"{entry_fqid.rstrip("/")}/likes",
        "web": entry_web,
        "page_number": 1,
        "size": 50,
        "count": like_count,
        "src": [serialize_like(l, request) for l in likes],
    }

    return data


def _build_likes_response(
    object_fqid,
    request,
    page=1,
    size=50,
    collection_web=None,
    object_fqids=None,
    entry=None,
):
    """Build likes object for an entry or comment. Optional collection_web for alternate-API compat (HTML permalink)."""
    base_url = get_base_url(request)
    if entry is not None:
        likes = Like.objects.filter(_entry_like_q(entry, request)).order_by("-published")
        fqid_list = _entry_like_object_fqid_aliases(entry, request)
    elif object_fqids is not None:
        fqid_list = []
        seen = set()
        for x in object_fqids:
            t = _normalize_fqid_url(x)
            if t and t not in seen:
                seen.add(t)
                fqid_list.append(t)
        likes = (
            Like.objects.filter(object_fqid__in=fqid_list).order_by("-published")
            if fqid_list
            else Like.objects.none()
        )
    elif object_fqid:
        t = _normalize_fqid_url(object_fqid)
        fqid_list = [t] if t else []
        likes = (
            Like.objects.filter(object_fqid__in=fqid_list).order_by("-published")
            if fqid_list
            else Like.objects.none()
        )
    else:
        fqid_list = []
        likes = Like.objects.none()
    paginator = Paginator(likes, size)
    try:
        page_obj = paginator.page(page)
    except (PageNotAnInteger, EmptyPage):
        page_obj = paginator.page(1)
    
    # Generate the likes collection ID based on the object being liked
    # If it's an entry: {host}/api/authors/{author}/entries/{entry}/likes
    # If it's a comment: {host}/api/authors/{author}/entries/{entry}/comments/{comment}/likes
    primary_fqid = _normalize_fqid_url(object_fqid) or (fqid_list[0] if fqid_list else "")
    likes_id = f"{primary_fqid}/likes" if primary_fqid else f"{base_url}/likes"
    
    out = {
        "type": "likes",
        "id": likes_id,
        "page_number": page_obj.number,
        "size": size,
        "count": paginator.count,
        "src": [serialize_like(l, request) for l in page_obj],
    }
    if collection_web:
        out["web"] = collection_web
    return out


def serialize_like(like, request):
    """Serialize like to API format."""
    return {
        "type": "like",
        "author": serialize_author(like.author, request),
        "published": like.published.isoformat(),
        "id": like.fqid,
        "object": like.object_fqid,
    }


def serialize_comment(comment, request, include_likes=True):
    """Serialize comment to API format with optional embedded likes collection."""
    author_obj = serialize_author(comment.author, request)

    entry_web = _entry_web_permalink(comment.entry, request)
    result = {
        "type": "comment",
        "author": author_obj,
        "comment": comment.comment,
        "contentType": comment.contentType,
        "published": comment.published.isoformat(),
        "id": comment.fqid,
        "entry": get_entry_fqid(comment.entry, request),
        "web": entry_web,
    }

    if include_likes and comment.fqid:
        caliases = _comment_like_object_fqid_aliases(comment, request)
        result["likes"] = _build_likes_response(
            comment.fqid,
            request,
            page=1,
            size=50,
            object_fqids=caliases or [comment.fqid],
            collection_web=entry_web,
        )
    return result

def get_requesting_author(request):
    """Get the author making the request (for access control). Uses session auth."""
    if request.user.is_authenticated and hasattr(request.user, 'author') and request.user.author:
        return request.user.author
    return None


def _resolve_comment_for_author(author, serial_encoded):
    """Resolve a comment by spec COMMENT_SERIAL: full FQID, UUID pk, or tail after /commented/."""
    raw = unquote(str(serial_encoded or "")).strip().rstrip("/")
    if not raw:
        return None
    c = Comment.objects.filter(author=author, fqid=raw).first()
    if c:
        return c
    try:
        u = uuid.UUID(raw)
        return Comment.objects.filter(author=author, pk=u).first()
    except (ValueError, TypeError, AttributeError):
        pass
    return Comment.objects.filter(author=author, fqid__endswith=f"/commented/{raw}").first()


def _json_response_readable_comment(request, comment):
    """Shared GET comment visibility rules (matches get_single_comment)."""
    entry = comment.entry
    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Comment not found"}, status=404)
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)
    if not (requesting_author or requesting_node):
        return JsonResponse({"error": "Unauthorized"}, status=401)
    if entry.visibility == "FRIENDS":
        if requesting_node:
            return JsonResponse({"error": "Forbidden"}, status=403)
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        comments_qs = Comment.objects.filter(pk=comment.pk)
        if not can_access_friends_only_comments(requesting_author, entry, comments_qs, request):
            return JsonResponse({"error": "Forbidden"}, status=403)
    return JsonResponse(serialize_comment(comment, request))


def can_access_friends_only_comments(requester, entry, comments_qs, request):
    """For friends-only entries: requester can see comments iff entry author, friend, or comment author."""
    if not entry or entry.visibility != "FRIENDS":
        return True
    if not requester:
        return False
    if entry.author.id == requester.id:
        return True
    req_fqid = requester.fqid or get_author_fqid(requester, request)
    entry_fqid = entry.author.fqid or get_author_fqid(entry.author, request)
    if are_friends(entry_fqid, req_fqid):
        return True
    # Comment.author FK uses to_field='fqid'; DB column is author_id but stores author FQID strings
    if req_fqid in set(comments_qs.values_list("author_id", flat=True)):
        return True
    return False


def forward_comment_to_inbox(comment, entry, request):
    """
    Fan out new comment to entry author + followers' inboxes (same JSON as local API).
    Skips the comment author's inbox — they already have the row from POST.
    """
    comment_payload = serialize_comment(comment, request, include_likes=False)
    recipients = _collect_entry_activity_recipient_fqids(entry, request)
    commenter_fqid = comment.author.fqid or get_author_fqid(comment.author, request)
    if commenter_fqid:
        recipients.discard(commenter_fqid)
    if recipients:
        _fanout_comment_to_recipients(comment_payload, recipients, request)

def is_local_url(url, request):
    """Check if URL is local to this node"""
    if not isinstance(url, str):
        return False
    base_url = get_base_url(request)
    return url.startswith(base_url)


def _extract_author_id_from_fqid(author_fqid):
    """Extract author id segment from an author FQID-like URL."""
    if not author_fqid:
        return None
    try:
        path_parts = urlparse(str(author_fqid)).path.rstrip("/").split("/")
        idx = path_parts.index("authors")
        if idx + 1 < len(path_parts):
            return path_parts[idx + 1]
    except (ValueError, IndexError, AttributeError):
        return None
    return None


def _fanout_like_to_recipients(like_obj, recipient_author_fqids, request):
    """
    Best-effort delivery of a like object to local/remote recipient inboxes.
    Never raises; logs and continues on failures.
    """
    if not recipient_author_fqids:
        return

    for recipient_fqid in recipient_author_fqids:
        if not recipient_fqid:
            continue
        try:
            local_recipient = Author.objects.filter(fqid=recipient_fqid).first()
            if local_recipient and local_recipient.is_local:
                handle_inbox_like(local_recipient, like_obj, request)
                continue

            parsed = urlparse(str(recipient_fqid))
            if not parsed.scheme or not parsed.netloc:
                logger.warning("Skipping like fanout for malformed recipient FQID: %s", recipient_fqid)
                continue

            remote_author_id = _extract_author_id_from_fqid(recipient_fqid)
            if not remote_author_id:
                logger.warning("Skipping like fanout; cannot parse author id from %s", recipient_fqid)
                continue

            node = get_node_for_host(f"{parsed.scheme}://{parsed.netloc}/api/")
            if not node:
                logger.warning("Skipping like fanout; no node configured for %s", recipient_fqid)
                continue

            inbox_url = f"{parsed.scheme}://{parsed.netloc}/api/authors/{remote_author_id}/inbox"
            post_to_remote_inbox(node, inbox_url, like_obj)
        except Exception:
            logger.exception("Unexpected like fanout error for recipient %s", recipient_fqid)


def _author_fqid_from_entry_object_fqid(object_fqid):
    """Derive entry-author FQID from an entry object URL when no local Entry row exists."""
    if (
        not object_fqid
        or not isinstance(object_fqid, str)
        or ("/entries/" not in object_fqid and "/posts/" not in object_fqid)
    ):
        return None
    try:
        parsed = urlparse(object_fqid)
        parts = parsed.path.strip("/").split("/")
        idx = parts.index("authors")
        if idx + 1 >= len(parts):
            return None
        aid = parts[idx + 1]
        return f"{parsed.scheme}://{parsed.netloc}/api/authors/{aid}"
    except (ValueError, AttributeError):
        return None


def _collect_like_recipient_fqids(target_author_fqids):
    """
    Build recipient set for a like:
    - target object owner(s)
    - any followers of those owners known to this node
    """
    recipients = set(fqid for fqid in (target_author_fqids or set()) if fqid)
    if not recipients:
        return recipients
    follower_fqids = set(
        Follow.objects.filter(followee_fqid__in=list(recipients))
        .exclude(follower_fqid__isnull=True)
        .values_list("follower_fqid", flat=True)
    )
    recipients.update(follower_fqids)
    return recipients


def _collect_entry_activity_recipient_fqids(entry, request):
    """
    Author FQIDs whose inboxes should receive activity (likes/comments) on this entry.
    Matches push_entry_to_remote_followers: entry author plus followers; FRIENDS → mutual only.
    """
    if not entry or entry.visibility == "DELETED":
        return set()
    author = entry.author
    author_fqid = author.fqid or get_author_fqid(author, request)
    recipients = set()
    if author_fqid:
        recipients.add(author_fqid)
    follower_fqids = set(
        Follow.objects.filter(followee_fqid=author_fqid)
        .exclude(follower_fqid__isnull=True)
        .values_list("follower_fqid", flat=True)
    )
    if entry.visibility == "FRIENDS":
        following_fqids = set(
            Follow.objects.filter(follower_fqid=author_fqid).values_list("followee_fqid", flat=True)
        )
        following_fqids.discard(None)
        follower_fqids = follower_fqids & following_fqids
    recipients.update(follower_fqids)
    return recipients


def _resolve_entry_for_like_object(object_fqid, request):
    """Entry that owns the liked object (entry or parent entry of comment)."""
    norm = _normalize_fqid_url(object_fqid)
    if not norm:
        return None
    comment = Comment.objects.filter(fqid=norm).first()
    if not comment:
        c_uuid = _extract_uuid_from_fqid(norm, {"commented", "comments"})
        if c_uuid:
            comment = Comment.objects.filter(uuid=c_uuid).first()
    if comment:
        return comment.entry
    return _resolve_entry_from_fqid(norm, request)


def _fanout_comment_to_recipients(comment_payload, recipient_author_fqids, request):
    """Deliver serialized comment to local/remote follower inboxes (same shape as GET API)."""
    if not comment_payload or not recipient_author_fqids:
        return
    for recipient_fqid in recipient_author_fqids:
        if not recipient_fqid:
            continue
        try:
            local_recipient = Author.objects.filter(fqid=recipient_fqid).first()
            if local_recipient and local_recipient.is_local:
                handle_inbox_comment(local_recipient, comment_payload, request)
                continue
            parsed = urlparse(str(recipient_fqid))
            if not parsed.scheme or not parsed.netloc:
                logger.warning("Skipping comment fanout for malformed recipient FQID: %s", recipient_fqid)
                continue
            remote_author_id = _extract_author_id_from_fqid(recipient_fqid)
            if not remote_author_id:
                logger.warning("Skipping comment fanout; cannot parse author id from %s", recipient_fqid)
                continue
            node = get_node_for_host(f"{parsed.scheme}://{parsed.netloc}/api/")
            if not node:
                logger.warning("Skipping comment fanout; no node configured for %s", recipient_fqid)
                continue
            inbox_url = f"{parsed.scheme}://{parsed.netloc}/api/authors/{remote_author_id}/inbox"
            post_to_remote_inbox(node, inbox_url, comment_payload)
        except Exception:
            logger.exception("Unexpected comment fanout error for recipient %s", recipient_fqid)


def _fanout_unlike_to_recipients(liker_author, like_fqid, object_fqid, recipient_author_fqids, request):
    """Post the same unlike payload to each recipient inbox (mirrors like fanout)."""
    if not liker_author or not object_fqid or not recipient_author_fqids:
        return
    liker_fqid_str = liker_author.fqid or get_author_fqid(liker_author, request)
    if not liker_fqid_str:
        logger.warning("_fanout_unlike_to_recipients: liker has no fqid")
        return
    name = liker_author.display_name or liker_author.username or "Author"
    unlike_payload = {
        "type": "unlike",
        "object": object_fqid,
        "actor": liker_fqid_str,
        "author": serialize_author(liker_author, request),
        "summary": f"{name} removed their like",
    }
    if like_fqid:
        unlike_payload["id"] = like_fqid
    for recipient_fqid in recipient_author_fqids:
        if not recipient_fqid:
            continue
        try:
            local_recipient = Author.objects.filter(fqid=recipient_fqid).first()
            if local_recipient and local_recipient.is_local:
                handle_inbox_unlike(local_recipient, unlike_payload, request)
                continue
            parsed = urlparse(str(recipient_fqid))
            if not parsed.scheme or not parsed.netloc:
                continue
            remote_author_id = _extract_author_id_from_fqid(recipient_fqid)
            if not remote_author_id:
                continue
            node = get_node_for_host(f"{parsed.scheme}://{parsed.netloc}/api/")
            if not node:
                continue
            inbox_url = f"{parsed.scheme}://{parsed.netloc}/api/authors/{remote_author_id}/inbox"
            post_to_remote_inbox(node, inbox_url, unlike_payload)
        except Exception:
            logger.exception("Unexpected unlike fanout error for recipient %s", recipient_fqid)


def _fanout_unlike_after_local_remove(like, liker_author, request):
    """Notify follower inboxes that a like was removed."""
    object_fqid = like.object_fqid
    entry = _resolve_entry_for_like_object(object_fqid, request)
    liker_fqid = liker_author.fqid or get_author_fqid(liker_author, request)
    if entry:
        recipients = _collect_entry_activity_recipient_fqids(entry, request)
        if liker_fqid:
            recipients.discard(liker_fqid)
        _fanout_unlike_to_recipients(liker_author, like.fqid, object_fqid, recipients, request)
    else:
        target = like_activity_target_author(object_fqid, request)
        forward_unlike_inbox(target, liker_author, like.fqid, object_fqid, request)


def handle_inbox_comment(author, comment_obj, request):
    """Handle incoming comment in inbox"""
    comment_fqid = comment_obj.get("id")
    entry_fqid = comment_obj.get("entry")
    author_obj = comment_obj.get("author", {})
    comment_author_fqid = author_obj.get("id")

    if not comment_fqid or not entry_fqid:
        logger.warning("handle_inbox_comment: missing id or entry field")
        return

    if not comment_author_fqid:
        logger.warning("handle_inbox_comment: missing author id")
        return
    
    # prevent duplicates
    if Comment.objects.filter(fqid=comment_fqid).exists():
        return
    
    entry = _resolve_entry_from_fqid(entry_fqid, request)
    if not entry:
        logger.warning("handle_inbox_comment: could not resolve entry for fqid %s", entry_fqid)
        return
    if entry.visibility == "DELETED":
        logger.warning("handle_inbox_comment: entry is DELETED, ignoring comment for %s", entry_fqid)
        return

    # friends-only: only accept comments from friends of entry author
    if entry.visibility == "FRIENDS":
        entry_author_fqid = entry.author.fqid or get_author_fqid(entry.author, request)
        if not are_friends(entry_author_fqid, comment_author_fqid):
            return

    comment_author = Author.objects.filter(fqid=comment_author_fqid).first()
    if not comment_author:
        # store remote author as local copy
        comment_author, _ = Author.objects.get_or_create(
            fqid=comment_author_fqid,
            defaults={
                "username": author_obj.get("displayName") or f"remote-{comment_author_fqid.split('/')[-1][:8]}",
                "display_name": author_obj.get("displayName"),
                "host": author_obj.get("host"),
                "profile_image": author_obj.get("profileImage"),
                "web": author_obj.get("web"),
                "github": author_obj.get("github"),
                "is_local": False,
                "is_approved": True,
            }
        )

    # parse published timestamp
    published_str = comment_obj.get("published")
    try:
        if published_str and published_str.endswith('Z'):
            published_str = published_str.replace('Z', '+00:00')
        published_dt = datetime.fromisoformat(published_str) if published_str else timezone.now()
        if published_dt.tzinfo is None:
            published_dt = timezone.make_aware(published_dt)
    except (ValueError, AttributeError):
        published_dt = timezone.now()

    Comment.objects.create(
        fqid=comment_fqid,
        author=comment_author,
        entry=entry,
        comment=comment_obj.get("comment", ""),
        contentType=comment_obj.get("contentType", Comment.TEXT_PLAIN),
        published=published_dt,
    )


def handle_inbox_delete(author, data, request):
    """
    Inbound federated comment deletion. Inbox owner must be the entry author;
    actor must match the comment author FQID.
    """
    obj_fqid = (data.get("object") or "").strip().rstrip("/")
    actor_obj = data.get("actor", {})
    actor_fqid = actor_obj.get("id") if isinstance(actor_obj, dict) else None
    if not obj_fqid or not actor_fqid:
        logger.warning("handle_inbox_delete: missing object or actor.id")
        return
    comment = Comment.objects.filter(fqid=obj_fqid).first()
    if not comment:
        c_uuid = _extract_uuid_from_fqid(obj_fqid, {"commented", "comments"})
        if c_uuid:
            comment = Comment.objects.filter(uuid=c_uuid).first()
    if not comment:
        return
    if comment.entry.author_id != author.id:
        return
    if comment.author.fqid != actor_fqid:
        return
    caliases = _comment_like_object_fqid_aliases(comment, request)
    if caliases:
        Like.objects.filter(object_fqid__in=caliases).delete()
    else:
        Like.objects.filter(object_fqid=comment.fqid).delete()
    comment.delete()


def forward_comment_delete_to_inbox(comment, request):
    """POST type=delete to entry author's inbox (local or remote)."""
    entry_author = comment.entry.author
    delete_payload = {
        "type": "delete",
        "actor": serialize_author(comment.author, request),
        "object": comment.fqid,
    }
    if entry_author.is_local:
        handle_inbox_delete(entry_author, delete_payload, request)
        return
    if not entry_author.fqid:
        logger.warning("forward_comment_delete_to_inbox: remote entry author has no fqid")
        return
    parsed = urlparse(entry_author.fqid)
    node = get_node_for_host(f"{parsed.scheme}://{parsed.netloc}/api/")
    inbox_url = f"{entry_author.fqid.rstrip('/')}/inbox"
    if node:
        post_to_remote_inbox(node, inbox_url, delete_payload)


def handle_inbox_entry(recipient_author, entry_obj, request=None):
    """
    Store or update an incoming entry pushed from a remote node.
    recipient_author: the local author whose inbox received it (a follower of the post author).
    entry_obj: the entry payload {type, id, title, description, contentType, author, content, published, visibility}.

    - New id: create local copy (as before).
    - Existing id + same author: update (re-send after edit).
    - visibility DELETED + existing id: soft-delete local copy (re-send after delete).
    """
    entry_fqid = entry_obj.get("id")
    if not entry_fqid:
        logger.warning("handle_inbox_entry: missing id field")
        return

    # get or create the entry author as local copy
    author_obj = entry_obj.get("author", {})
    entry_author_fqid = author_obj.get("id")#.strip().rstrip("/")
    if not entry_author_fqid:
        logger.warning("handle_inbox_entry: missing author id")
        return

    entry_author = Author.objects.filter(fqid=entry_author_fqid).first()
    if not entry_author:
        entry_author, _ = Author.objects.get_or_create(
            fqid=entry_author_fqid,
            defaults={
                "username": author_obj.get("displayName") or f"remote-{entry_author_fqid.split('/')[-1][:8]}",
                "display_name": author_obj.get("displayName"),
                "host": author_obj.get("host"),
                "profile_image": author_obj.get("profileImage"),
                "web": author_obj.get("web"),
                "github": author_obj.get("github"),
                "is_local": False,
                "is_approved": True,
            }
        )

    # parse published timestamp
    published_str = entry_obj.get("published")
    try:
        if published_str and published_str.endswith('Z'):
            published_str = published_str.replace('Z', '+00:00')
        published_dt = datetime.fromisoformat(published_str) if published_str else timezone.now()
        if published_dt.tzinfo is None:
            published_dt = timezone.make_aware(published_dt)
    except (ValueError, AttributeError):
        published_dt = timezone.now()

    visibility = _normalize_inbox_visibility(entry_obj.get("visibility", "PUBLIC"))
    content_type = _normalize_inbox_content_type(entry_obj.get("contentType", Entry.TEXT_PLAIN))

    # check if entry already exists - update if so (handles edits and deletes)
    existing = Entry.objects.filter(fqid=entry_fqid).first()
    if "content" in entry_obj:
        content_val = entry_obj.get("content") or ""
        if content_type in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG) and isinstance(content_val, str):
            content_val = _normalize_base64_content(content_val)
    elif existing:
        content_val = existing.content
    else:
        content_val = ""

    if existing:
        existing.title = entry_obj.get("title", existing.title)
        existing.description = entry_obj.get("description", existing.description)
        existing.content = content_val
        existing.content_type = content_type
        existing.visibility = visibility
        existing.published = published_dt
        existing.save()
        logger.debug(f"Updated existing entry {entry_fqid}")
    else:
        create_kw = dict(
            fqid=entry_fqid,
            author=entry_author,
            title=entry_obj.get("title", ""),
            description=entry_obj.get("description", ""),
            content=content_val,
            content_type=content_type,
            visibility=visibility,
            published=published_dt,
        )
        # Use the entry UUID from the remote id URL so local copies match federation paths.
        # Otherwise pk differs from the id in fqid and _resolve_entry_from_fqid(path) breaks
        # on follower nodes; stream/API paths stay consistent with the canonical object URL.
        remote_uuid = _extract_uuid_from_fqid(entry_fqid, {"entries", "posts"})
        if remote_uuid:
            clash = Entry.objects.filter(pk=remote_uuid).first()
            if clash is None:
                create_kw["uuid"] = remote_uuid
            elif clash.fqid != entry_fqid:
                logger.warning(
                    "handle_inbox_entry: entry uuid %s already used by another row; using auto uuid",
                    remote_uuid,
                )
        Entry.objects.create(**create_kw)
        logger.debug(f"Created new entry {entry_fqid}")

    stored = Entry.objects.filter(fqid=entry_fqid).first()
    if stored:
        _ingest_inbox_entry_images(stored, entry_obj)

    # Optional nested collections (MidnightBlue-style payloads):
    # ingest comments and likes contained in the entry representation.
    # Without a request context we skip these to preserve callsites/tests that pass request=None.
    if request is None:
        return

    comments_block = entry_obj.get("comments")
    if isinstance(comments_block, dict):
        comment_items = comments_block.get("src")
        if isinstance(comment_items, list):
            for c in comment_items:
                if not isinstance(c, dict):
                    continue
                if not c.get("entry"):
                    c["entry"] = entry_fqid
                handle_inbox_comment(recipient_author, c, request)

                nested_likes = c.get("likes")
                if isinstance(nested_likes, dict):
                    nested_like_items = nested_likes.get("src")
                    if isinstance(nested_like_items, list):
                        for l in nested_like_items:
                            if isinstance(l, dict):
                                handle_inbox_like(recipient_author, l, request)

    likes_block = entry_obj.get("likes")
    if isinstance(likes_block, dict):
        like_items = likes_block.get("src")
        if isinstance(like_items, list):
            for l in like_items:
                if isinstance(l, dict):
                    handle_inbox_like(recipient_author, l, request)

def handle_inbox_follow(author, follow_obj, request):
    """Handle incoming follow request in inbox"""

    follower_obj = follow_obj.get("actor")
    followee_obj = follow_obj.get("object")

    if isinstance(follower_obj, str):
        follower_obj = {"id": follower_obj}
    if isinstance(followee_obj, str):
        followee_obj = {"id": followee_obj}

    if not isinstance(follower_obj, dict) or not isinstance(followee_obj, dict):
        logger.warning("handle_inbox_follow: missing actor or object field")
        return

    follower_fqid = follower_obj.get("id")
    followee_fqid = followee_obj.get("id")

    if not follower_fqid or not followee_fqid:
        logger.warning("handle_inbox_follow: missing actor or object id")
        return
    
    if author.fqid != followee_fqid:
        logger.warning(f"handle_inbox_follow: object {followee_fqid} does not match author {author.fqid}")
        return
    
    follower_author, _ = Author.objects.get_or_create(
        fqid=follower_fqid,
        defaults={
            "username": follower_obj.get("displayName") or f"remote-{follower_fqid.rstrip('/').split('/')[-1][:8]}",
            "display_name": follower_obj.get("displayName"),
            "host": follower_obj.get("host"),
            "profile_image": follower_obj.get("profileImage"),
            "web": follower_obj.get("web"),
            "github": follower_obj.get("github"),
            "is_local": False,
            "is_approved": True,
        }
    )

    if Follow.objects.filter(follower_fqid=follower_fqid, followee_fqid=followee_fqid).exists():
        logger.debug(f"handle_inbox_follow: {follower_fqid} already follows {followee_fqid}")
        return
    
    Follow.objects.get_or_create(
        follower_fqid=follower_fqid,
        followee_fqid=followee_fqid,
        defaults={
            "followee_id": author.id,
            "follower_id": follower_author.id,
        },
    )
    FollowRequest.objects.filter(requester=follower_author, target=author).delete()
    logger.debug(f"Created follow from {follower_fqid} to {followee_fqid}")

@swagger_auto_schema(
    method='post',
    operation_description=(
        "Like an entry or a comment. You must be authenticated as the author in the URL path.\n\n"
        "**Authentication:** Required. HTTP Basic Auth or session as the author whose ID is in the path.\n\n"
        "**object:** The FQID of the entry or comment to like. Must be accessible (PUBLIC, UNLISTED if you have link, or FRIENDS if you are friends with the author).\n\n"
        "**Idempotent:** If you already liked the object, returns 200 with the existing like."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['object'],
        properties={'object': openapi.Schema(type=openapi.TYPE_STRING, description="Entry or comment FQID to like")},
        example={"object": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890"}
    ),
    responses={
        200: openapi.Response(
            'Already liked — returns existing like',
            examples={"application/json": {
                "type": "like",
                "id": "http://testserver/api/authors/111/liked/abc-123",
                "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                "object": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "published": "2024-03-14T12:00:00.000Z"
            }}
        ),
        201: openapi.Response(
            'Like created',
            examples={"application/json": {
                "type": "like",
                "id": "http://testserver/api/authors/111/liked/abc-123",
                "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                "object": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "published": "2024-03-14T12:00:00.000Z"
            }}
        ),
        401: openapi.Response('Unauthorized', examples={"application/json": {"error": "Unauthorized"}}),
        400: openapi.Response('Bad request', examples={"application/json": {"error": "object is required (valid entry or comment FQID)"}}),
        403: openapi.Response('Forbidden (e.g. friends-only entry and you are not friends)', examples={"application/json": {"error": "Forbidden"}}),
        404: openapi.Response('Object not found', examples={"application/json": {"error": "Object not found"}})
    }
)
@swagger_auto_schema(
    method='delete',
    operation_description=(
        "Remove your like from an entry or comment. Send the same `object` FQID you used when liking.\n\n"
        "Also notifies remote nodes (same recipients as like fanout) with inbox `type: unlike`.\n\n"
        "**Authentication:** Required. Must be the same author who created the like."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['object'],
        properties={'object': openapi.Schema(type=openapi.TYPE_STRING, description="Entry or comment FQID to unlike")},
        example={"object": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890"}
    ),
    responses={
        200: openapi.Response('Like removed or was not present', examples={"application/json": {"message": "Like removed"}}),
        401: openapi.Response('Unauthorized', examples={"application/json": {"error": "Unauthorized"}})
    }
)
@csrf_exempt
@api_view(['POST', 'DELETE'])
def create_like(request, author_serial):
    """
    POST /api/authors/{AUTHOR_SERIAL}/like - Create a like on an entry or comment.
    DELETE /api/authors/{AUTHOR_SERIAL}/like - Remove a like. Body: {"object": "<entry or comment FQID>"}
    """
    requesting_author = get_authenticated_author(request)
    
    if not requesting_author:
        return JsonResponse({"error": "Unauthorized"}, status=401)

    author = get_object_or_404(Author, id=author_serial)
    if requesting_author != author:
        return JsonResponse({"error": "Forbidden"}, status=403)

    data = request.data if isinstance(request.data, dict) else {}
    object_fqid = (data.get("object") or "").strip().rstrip("/")
    if not object_fqid:
        object_fqid = unquote((request.GET.get("object") or "").strip()).rstrip("/")
    if not object_fqid:
        return JsonResponse({"error": "object field is required"}, status=400)

    if request.method == "DELETE":
        match_aliases = _like_object_match_aliases(object_fqid, request)
        like = Like.objects.filter(
            author=requesting_author,
            object_fqid__in=match_aliases,
        ).first()
        if not like:
            return JsonResponse({"message": "Like removed"}, status=200)
        _fanout_unlike_after_local_remove(like, requesting_author, request)
        like.delete()
        return JsonResponse({"message": "Like removed"}, status=200)

    if request.method == "POST":
        match_aliases = _like_object_match_aliases(object_fqid, request)
        existing = Like.objects.filter(
            author=requesting_author,
            object_fqid__in=match_aliases,
        ).first()
        if existing:
            return JsonResponse(serialize_like(existing, request), status=200)

        # validate the object exists and requester can access it
        norm_obj = _normalize_fqid_url(object_fqid)
        comment = Comment.objects.filter(fqid=norm_obj).first()
        if not comment:
            c_uuid = _extract_uuid_from_fqid(norm_obj, {"commented", "comments"})
            if c_uuid:
                comment = Comment.objects.filter(uuid=c_uuid).first()
        entry = None

        if comment:
            entry = comment.entry
            if entry.visibility == "DELETED":
                return JsonResponse({"error": "Object not found"}, status=404)
            if entry.visibility == "FRIENDS":
                entry_author_fqid = get_author_fqid(entry.author, request)
                requester_fqid = get_author_fqid(requesting_author, request)
                if requesting_author != entry.author and not are_friends(entry_author_fqid, requester_fqid):
                    return JsonResponse({"error": "Forbidden"}, status=403)
            target_author = comment.author

        else:
            entry = _resolve_entry_from_fqid(object_fqid, request)
            if not entry:
                return JsonResponse({"error": "Object not found"}, status=404)
            if entry.visibility == "DELETED":
                return JsonResponse({"error": "Object not found"}, status=404)
            if entry.visibility == "FRIENDS":
                entry_author_fqid = get_author_fqid(entry.author, request)
                requester_fqid = get_author_fqid(requesting_author, request)
                if requesting_author != entry.author and not are_friends(entry_author_fqid, requester_fqid):
                    return JsonResponse({"error": "Forbidden"}, status=403)
            target_author = entry.author

        storage_fqid = _canonical_like_object_fqid(object_fqid, request)
        like = Like.objects.create(
            author=requesting_author,
            object_fqid=storage_fqid,
            published=timezone.now(),
        )

        like_payload = serialize_like(like, request)
        like_payload["type"] = "like"

        recipients = _collect_entry_activity_recipient_fqids(entry, request)
        liker_fqid = requesting_author.fqid or get_author_fqid(requesting_author, request)
        if liker_fqid:
            recipients.discard(liker_fqid)
        if recipients:
            _fanout_like_to_recipients(like_payload, recipients, request)

        return JsonResponse(serialize_like(like, request), status=201)



def handle_inbox_like(author, like_obj, request):
    """Handle incoming like in inbox. object can be entry FQID or comment FQID."""
    like_fqid = like_obj.get("id")
    object_fqid = like_obj.get("object")

    if not like_fqid or not object_fqid:
        logger.warning("handle_inbox_like: missing id or object field")
        return
    
    if Like.objects.filter(fqid=like_fqid).exists():
        return

    author_obj = like_obj.get("author", {})
    liker_fqid = author_obj.get("id") if isinstance(author_obj, dict) else None

    if not liker_fqid:
        logger.warning("handle_inbox_like: missing author id")
        return
    
    liker, _ = Author.objects.get_or_create(
        fqid=liker_fqid,
        defaults={
            "username": author_obj.get("displayName") or f"remote-{liker_fqid.split('/')[-1][:8]}",
            "display_name": author_obj.get("displayName"),
            "host": author_obj.get("host"),
            "profile_image": author_obj.get("profileImage"),
            "web": author_obj.get("web"),
            "github": author_obj.get("github"),
            "is_local": False,
            "is_approved": True,
        }
    )

    published_str = like_obj.get("published")
    try:
        if published_str and published_str.endswith('Z'):
            published_str = published_str.replace('Z', '+00:00')
        published_dt = datetime.fromisoformat(published_str) if published_str else timezone.now()
        if published_dt.tzinfo is None:
            published_dt = timezone.make_aware(published_dt)
    except (ValueError, AttributeError):
        published_dt = timezone.now()

    raw_object = _normalize_fqid_url(object_fqid)
    canonical_object = _canonical_like_object_fqid(raw_object, request)
    match_aliases = _like_object_match_aliases(raw_object, request)
    if Like.objects.filter(author=liker, object_fqid__in=match_aliases).exists():
        logger.debug(
            "handle_inbox_like: duplicate like from %s on object %s",
            liker_fqid,
            raw_object,
        )
        return

    Like.objects.create(
        fqid=like_fqid,
        author=liker,
        object_fqid=canonical_object,
        published=published_dt,
    )


def handle_inbox_unlike(_author, unlike_obj, request):
    """
    Remove a like from inbox. Prefer `id` (like FQID). If absent, or id matches no row,
    match by `object` plus `actor` / `author` (Zooper, AS2 object dicts).
    """
    like_fqid = _as2_link_id(unlike_obj.get("id"))
    if like_fqid:
        deleted, _ = Like.objects.filter(fqid=like_fqid).delete()
        if deleted:
            return

    object_fqid = _activitystreams_object_target_url(unlike_obj.get("object"))
    if not object_fqid:
        if like_fqid:
            logger.debug("handle_inbox_unlike: like id matched no row and object missing/invalid")
        else:
            logger.warning("handle_inbox_unlike: missing id and object")
        return

    liker_fqid = _inbox_activity_actor_fqid(unlike_obj, actor_first=True)
    if not liker_fqid:
        logger.warning("handle_inbox_unlike: missing actor/author for object-based unlike")
        return

    raw_object = _normalize_fqid_url(object_fqid)
    match_aliases = _like_object_match_aliases(object_fqid, request)
    if not match_aliases:
        Like.objects.filter(
            author_id=liker_fqid,
            object_fqid=raw_object,
        ).delete()
        return
    Like.objects.filter(author_id=liker_fqid, object_fqid__in=match_aliases).delete()


def like_activity_target_author(object_fqid, request):
    """Author whose inbox receives like/unlike for this object (same rule as create_like POST)."""
    norm = _normalize_fqid_url(object_fqid)
    comment = Comment.objects.filter(fqid=norm).first()
    if not comment:
        c_uuid = _extract_uuid_from_fqid(norm, {"commented", "comments"})
        if c_uuid:
            comment = Comment.objects.filter(uuid=c_uuid).first()
    if comment:
        return comment.author
    entry = _resolve_entry_from_fqid(norm, request)
    return entry.author if entry else None


def forward_unlike_inbox(target_author, liker_author, like_fqid, object_fqid, request):
    """Notify target author's inbox so remote nodes remove the like row."""
    if not target_author or not liker_author or not object_fqid:
        return
    if target_author.id == liker_author.id:
        return
    liker_fqid_str = liker_author.fqid or get_author_fqid(liker_author, request)
    if not liker_fqid_str:
        logger.warning("forward_unlike_inbox: liker has no fqid")
        return
    name = liker_author.display_name or liker_author.username or "Author"
    unlike_payload = {
        "type": "unlike",
        "object": object_fqid,
        "actor": liker_fqid_str,
        "author": serialize_author(liker_author, request),
        "summary": f"{name} removed their like",
    }
    if like_fqid:
        unlike_payload["id"] = like_fqid
    if target_author.is_local:
        handle_inbox_unlike(target_author, unlike_payload, request)
        return
    if not target_author.fqid:
        logger.warning("forward_unlike_inbox: target author has no fqid")
        return
    parsed = urlparse(target_author.fqid)
    node = get_node_for_host(f"{parsed.scheme}://{parsed.netloc}/api/")
    inbox_url = f"{target_author.fqid.rstrip('/')}/inbox"
    if node:
        post_to_remote_inbox(node, inbox_url, unlike_payload)


def _delete_like_and_fanout_unlike(existing, request):
    """Remove a like and fan out unlike to the same recipient set as like creation."""
    _fanout_unlike_after_local_remove(existing, existing.author, request)
    existing.delete()


@swagger_auto_schema(
    method='post',
    operation_description=(
        "Receive ActivityStreams items in an author's inbox. Used for node-to-node federation.\n\n"
        "**Authentication:** Remote nodes must use HTTP Basic Auth (node credentials). Local requests may use session.\n\n"
        "**Accepted types:** `comment`, `entry` / `post` (remote term), `follow`, `like` / `Like`, `unlike` (remove like: `id`=like FQID, or `object`+`actor` string / `author`), `delete` (remove comment; `object`=comment FQID, `actor`=author object).\n\n"
        "**Payload format:** Varies by type. See examples. Each type has a different required structure."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['type'],
        properties={
            'type': openapi.Schema(type=openapi.TYPE_STRING, description='comment, entry, post, follow, like, unlike, delete'),
        },
        example={
            "type": "comment",
            "id": "http://remote-node/api/authors/xyz/commented/uuid",
            "author": {"type": "author", "id": "http://remote-node/api/authors/xyz", "displayName": "Bob", "host": "http://remote-node/api/"},
            "comment": "Nice post!",
            "entry": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "contentType": "text/plain",
            "published": "2024-03-14T12:00:00.000Z"
        }
    ),
    responses={
        200: openapi.Response(
            'Item received and processed',
            examples={"application/json": {"message": "Comment received"}}
        ),
        400: openapi.Response('Unknown or invalid type', examples={"application/json": {"error": "Unknown type: invalid"}}),
        401: openapi.Response('Unauthorized (invalid node credentials)', examples={"application/json": {"error": "Unauthorized"}}),
        404: openapi.Response('Author not found', examples={"application/json": {"error": "Author not found"}})
    }
)
@csrf_exempt
@api_view(['POST'])
@authentication_classes([])  # must be below @api_view so DRF reads it; node Basic validated in get_authenticated_node
def inbox(request, author_serial):
    """
    POST /api/authors/{AUTHOR_SERIAL}/inbox
    Receive items in author's inbox (comments, entries, etc.)
    For remote node-to-node communication, requires Basic Auth.
    """
    requesting_node = get_authenticated_node(request)    
    if not requesting_node:
        return JsonResponse({"error": "Unauthorized"}, status=401)

    author = get_object_or_404(Author, id=author_serial)

    data = request.data
    if not isinstance(data, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    logger.warning(f"Recieved a post to inbox {request.get_full_path} with payload         {data}          \n\n\n")
    
    item_type = data.get("type")
    if not item_type:
        return JsonResponse({"error": "Missing type field"}, status=400)
    
    if isinstance(item_type, str) and item_type.lower() in ("entry", "post"):
        handle_inbox_entry(author, data, request)
        return JsonResponse({"message": "Entry received"}, status=200)

    elif item_type == "follow":
        handle_inbox_follow(author, data, request)
        return JsonResponse({"message": "Follow request received"}, status=200)

    elif item_type == "like" or item_type == "Like":
        handle_inbox_like(author, data, request)
        return JsonResponse({"message": "Like received"}, status=200)

    elif item_type == "comment":
        handle_inbox_comment(author, data, request)
        return JsonResponse({"message": "Comment received"}, status=200)

    elif item_type in ("unlike", "Unlike"):
        handle_inbox_unlike(author, data, request)
        return JsonResponse({"message": "Unlike received"}, status=200)

    elif item_type in ("delete", "Delete"):
        handle_inbox_delete(author, data, request)
        return JsonResponse({"message": "Delete processed"}, status=200)
    
    else:
        return JsonResponse({"error": f"Unknown type: {item_type}"}, status=400)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "List all likes on an entry. Returns paginated results with author info for each liker."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Likes per page", type=openapi.TYPE_INTEGER, default=50),
    ],
    responses={
        200: openapi.Response(
            'Paginated likes collection',
            examples={"application/json": {
                "type": "likes",
                "id": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890/likes",
                "page_number": 1,
                "size": 50,
                "count": 2,
                "src": [
                    {
                        "type": "like",
                        "id": "http://testserver/api/authors/333/liked/xyz-789",
                        "author": {"type": "author", "id": "http://testserver/api/authors/333", "host": "http://testserver/api/", "displayName": "Bob", "profileImage": "https://example.com/bob.png", "web": "http://testserver/authors/bob"},
                        "object": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                        "published": "2024-03-14T11:30:00.000Z"
                    }
                ]
            }}
        ),
        404: openapi.Response('Entry not found', examples={"application/json": {"error": "Entry not found"}})
    }
)
@api_view(['GET'])
def get_entry_likes(request, author_serial, entry_serial):
    """GET /api/authors/.../entries/.../likes - likes on the entry itself."""
    try:
        entry = get_object_or_404(Entry, author_id=author_serial, uuid=entry_serial)
        if entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)
        entry_fqid = entry.fqid or get_entry_fqid(entry, request)
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 50))
        collection_web = _entry_web_permalink(entry, request)
        return JsonResponse(
            _build_likes_response(
                entry_fqid,
                request,
                page=page,
                size=size,
                collection_web=collection_web,
                entry=entry,
            )
        )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@api_view(['GET'])
def get_entry_likes_by_fqid(request, entry_fqid):
    """GET /api/entries/{ENTRY_FQID}/likes — same aggregation as .../authors/.../entries/.../likes."""
    try:
        fqid = unquote(str(entry_fqid or "")).strip().rstrip("/")
        entry = _resolve_entry_from_fqid(fqid, request)
        if not entry or entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)
        entry_fqid_resolved = entry.fqid or get_entry_fqid(entry, request)
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 50))
        collection_web = _entry_web_permalink(entry, request)
        return JsonResponse(
            _build_likes_response(
                entry_fqid_resolved,
                request,
                page=page,
                size=size,
                collection_web=collection_web,
                entry=entry,
            )
        )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "Efficiently fetch like and comment counts for multiple entries in one request. Designed for stream UIs that need counts without loading full comments/likes.\n\n"
        "**Query:** `?uuids=uuid1,uuid2,uuid3` — comma-separated entry UUIDs (max 100).\n\n"
        "**Response:** Object keyed by UUID. Each value has `likes` and `comments` counts. Deleted or unknown UUIDs return 0."
    ),
    manual_parameters=[openapi.Parameter('uuids', openapi.IN_QUERY, type=openapi.TYPE_STRING, description="Comma-separated entry UUIDs (max 100)")],
    responses={
        200: openapi.Response(
            'Counts per entry UUID',
            examples={"application/json": {
                "a1b2c3d4-e5f6-7890-abcd-ef1234567890": {"likes": 3, "comments": 2},
                "b2c3d4e5-f6a7-8901-bcde-f12345678901": {"likes": 0, "comments": 0}
            }}
        )
    }
)
@api_view(['GET'])
def get_entries_counts(request):
    """GET /api/entries/counts?uuids=uuid1,uuid2,... - batch like and comment counts for stream cards."""
    try:
        uuids_param = request.GET.get('uuids', '')
        if not uuids_param:
            return JsonResponse({})
        uuids = [u.strip() for u in uuids_param.split(',') if u.strip()][:100]
        if not uuids:
            return JsonResponse({})
        entries = Entry.objects.filter(uuid__in=uuids).exclude(visibility='DELETED')
        result = {}
        for entry in entries:
            like_count = Like.objects.filter(_entry_like_q(entry, request)).count()
            comment_count = Comment.objects.filter(entry=entry).count()
            result[str(entry.uuid)] = {'likes': like_count, 'comments': comment_count}
        for u in uuids:
            if u not in result:
                result[u] = {'likes': 0, 'comments': 0}
        return JsonResponse(result)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "List all likes on a comment. Same format as entry likes. FRIENDS entries: requires access to the entry."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Likes per page", type=openapi.TYPE_INTEGER, default=50),
    ],
    responses={
        200: openapi.Response(
            'Paginated likes collection',
            examples={"application/json": {
                "type": "likes",
                "id": "http://testserver/api/authors/111/entries/uuid/comments/comment-id/likes",
                "page_number": 1,
                "size": 50,
                "count": 1,
                "src": [
                    {
                        "type": "like",
                        "id": "http://testserver/api/authors/444/liked/def-456",
                        "author": {"type": "author", "id": "http://testserver/api/authors/444", "host": "http://testserver/api/", "displayName": "Charlie", "profileImage": "https://example.com/charlie.png", "web": "http://testserver/authors/charlie"},
                        "object": "http://testserver/api/authors/111/entries/uuid/comments/comment-id",
                        "published": "2024-03-14T11:00:00.000Z"
                    }
                ]
            }}
        ),
        404: openapi.Response('Comment or entry not found', examples={"application/json": {"error": "Comment not found"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}})
    }
)
@api_view(['GET'])
def get_comment_likes(request, author_serial, entry_serial, comment_fqid_encoded):
    """GET /api/authors/.../entries/.../comments/{COMMENT_FQID}/likes"""
    try:
        try:
            entry = Entry.objects.get(author_id=author_serial, uuid=entry_serial)
        except Entry.DoesNotExist:
            return JsonResponse({"error": "Entry not found"}, status=404)
        if entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)
        try:
            comment_fqid = unquote(comment_fqid_encoded or "").strip().rstrip("/")
        except (UnicodeDecodeError, KeyError, TypeError):
            return JsonResponse({"error": "Invalid comment ID"}, status=400)
        comment = Comment.objects.filter(entry=entry, fqid=comment_fqid).first()
        if not comment:
            return JsonResponse({"error": "Comment not found"}, status=404)
        comments_qs = Comment.objects.filter(fqid=comment_fqid)
        if entry.visibility == "FRIENDS":
            if get_authenticated_node(request):
                return JsonResponse({"error": "Forbidden"}, status=403)
            requester = get_authenticated_author(request)
            if not can_access_friends_only_comments(requester, entry, comments_qs, request):
                return JsonResponse({"error": "Forbidden"}, status=403)
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 50))
        caliases = _comment_like_object_fqid_aliases(comment, request)
        collection_web = _entry_web_permalink(comment.entry, request)
        return JsonResponse(
            _build_likes_response(
                comment.fqid,
                request,
                page=page,
                size=size,
                object_fqids=caliases or [comment_fqid],
                collection_web=collection_web,
            )
        )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "List everything an author has liked — entries and comments. Returns a paginated collection of like objects, each with `object` pointing to the liked entry or comment FQID."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Items per page", type=openapi.TYPE_INTEGER, default=50),
    ],
    responses={
        200: openapi.Response(
            'Paginated liked items',
                examples={"application/json": {
                "type": "likes",
                "id": "http://testserver/api/authors/111/liked",
                "page_number": 1,
                "size": 50,
                "count": 5,
                "src": [
                    {
                        "type": "like",
                        "id": "http://testserver/api/authors/111/liked/abc-123",
                        "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                        "object": "http://testserver/api/authors/222/entries/uuid",
                        "published": "2024-03-14T12:00:00.000Z"
                    }
                ]
            }}
        ),
        404: openapi.Response('Author not found', examples={"application/json": {"error": "Author not found"}})
    }
)
@api_view(['GET'])
def get_author_liked(request, author_serial):
    """GET /api/authors/{AUTHOR_SERIAL}/liked - all things liked by that author."""
    try:
        author = get_object_or_404(Author, id=author_serial)
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 50))
        likes = Like.objects.filter(author=author).order_by('-published')
        paginator = Paginator(likes, size)
        try:
            page_obj = paginator.page(page)
        except (PageNotAnInteger, EmptyPage):
            page_obj = paginator.page(1)
        base_url = get_base_url(request)
        return JsonResponse({
            "type": "likes",
            "id": f"{base_url}/api/authors/{author_serial}/liked",
            "page_number": page_obj.number,
            "size": size,
            "count": paginator.count,
            "src": [serialize_like(l, request) for l in page_obj]
        })
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "Fetch a single like by its ID. Only the author who created the like (or the same author via FQID) can retrieve it."
    ),
    responses={
        200: openapi.Response(
            'Like object',
            examples={"application/json": {
                "type": "like",
                "id": "http://testserver/api/authors/111/liked/abc-123",
                "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                "object": "http://testserver/api/authors/222/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "published": "2024-03-14T12:00:00.000Z"
            }}
        ),
        404: openapi.Response('Like not found', examples={"application/json": {"error": "Like not found"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}})
    }
)
@api_view(['GET'])
def get_single_like(request, author_serial, like_serial_encoded):
    """GET /api/authors/{AUTHOR_SERIAL}/liked/{LIKE_SERIAL}"""
    try:
        author = get_object_or_404(Author, id=author_serial)
        like_serial = unquote(like_serial_encoded).strip().rstrip("/")
        like = Like.objects.filter(fqid=like_serial).first()
        if not like:
            like = Like.objects.filter(fqid__endswith=like_serial).first()
        if not like:
            return JsonResponse({"error": "Like not found"}, status=404)
        if like.author.id != author.id:
            return JsonResponse({"error": "Forbidden"}, status=403)
        return JsonResponse(serialize_like(like, request))
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@api_view(['GET'])
def get_single_like_by_uuid_suffix(request, author_serial, like_uuid):
    """
    GET /api/authors/{serial}/liked/{like_uuid}/ — resolves a like by trailing UUID after /liked/
    (compat with docs that use a short id; our like ids are still full FQIDs).
    """
    try:
        author = get_object_or_404(Author, id=author_serial)
        suffix = f"/liked/{like_uuid}"
        like = Like.objects.filter(author=author, fqid__endswith=suffix).first()
        if not like:
            return JsonResponse({"error": "Like not found"}, status=404)
        if like.author.id != author.id:
            return JsonResponse({"error": "Forbidden"}, status=403)
        return JsonResponse(serialize_like(like, request))
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@api_view(['GET'])
def get_like_by_global_fqid(request, like_fqid):
    """GET /api/liked/{LIKE_FQID} — like owner or authenticated node."""
    try:
        raw = unquote(str(like_fqid or "")).strip().rstrip("/")
        if not raw:
            return JsonResponse({"error": "Invalid like ID"}, status=400)
        like = Like.objects.filter(fqid=raw).first()
        if not like:
            like = Like.objects.filter(fqid__endswith=raw).first()
        if not like:
            return JsonResponse({"error": "Like not found"}, status=404)
        if get_authenticated_node(request):
            return JsonResponse(serialize_like(like, request))
        requesting_author = get_authenticated_author(request)
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if like.author.id != requesting_author.id:
            return JsonResponse({"error": "Forbidden"}, status=403)
        return JsonResponse(serialize_like(like, request))
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@csrf_exempt
@api_view(['POST'])
def toggle_entry_like_compat(request, author_serial, entry_serial):
    """
    POST /api/authors/{entry_author_serial}/entries/{entry_uuid}/like/
    Toggle like on an entry for the authenticated author (liker). Response: {liked, like_count}.
    Path author is the entry owner (not the liker), unlike POST .../authors/{liker}/like.
    """
    liker = get_authenticated_author(request)
    if not liker:
        return JsonResponse({"error": "Unauthorized"}, status=401)
    try:
        entry = Entry.objects.get(author_id=author_serial, uuid=entry_serial)
    except Entry.DoesNotExist:
        return JsonResponse({"error": "Entry not found"}, status=404)
    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)
    if entry.visibility == "FRIENDS":
        entry_author_fqid = entry.author.fqid or get_author_fqid(entry.author, request)
        requester_fqid = liker.fqid or get_author_fqid(liker, request)
        if entry.author.id != liker.id and not are_friends(entry_author_fqid, requester_fqid):
            return JsonResponse({"error": "Forbidden"}, status=403)

    entry_fqid = entry.fqid or get_entry_fqid(entry, request)
    storage_fqid = _normalize_fqid_url(entry_fqid)
    entry_like_q = _entry_like_q(entry, request)
    existing = Like.objects.filter(author=liker).filter(entry_like_q).first()
    total = Like.objects.filter(entry_like_q).count()

    if existing:
        _delete_like_and_fanout_unlike(existing, request)
        return JsonResponse({"liked": False, "like_count": max(0, total - 1)})

    like = Like.objects.create(
        author=liker,
        object_fqid=storage_fqid,
        published=timezone.now(),
    )
    like_payload = serialize_like(like, request)
    like_payload["type"] = "like"
    recipients = _collect_entry_activity_recipient_fqids(entry, request)
    liker_fqid = liker.fqid or get_author_fqid(liker, request)
    if liker_fqid:
        recipients.discard(liker_fqid)
    if recipients:
        _fanout_like_to_recipients(like_payload, recipients, request)
    return JsonResponse({"liked": True, "like_count": total + 1})


@csrf_exempt
@api_view(['POST'])
def toggle_comment_like_compat(request, comment_id):
    """
    POST /api/comments/{comment_id}/like/
    comment_id: URL-encoded comment FQID (this project has no integer comment ids).
    Toggle like for the authenticated liker. Response: {liked, like_count}.
    """
    liker = get_authenticated_author(request)
    if not liker:
        return JsonResponse({"error": "Unauthorized"}, status=401)
    try:
        cfqid = unquote(comment_id or "")
    except (UnicodeDecodeError, TypeError, AttributeError):
        return JsonResponse({"error": "Invalid comment ID"}, status=400)
    if not cfqid:
        return JsonResponse({"error": "Invalid comment ID"}, status=400)
    comment = Comment.objects.filter(fqid=cfqid.strip().rstrip("/")).first()
    if not comment:
        return JsonResponse({"error": "Comment not found"}, status=404)
    entry = comment.entry
    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Comment not found"}, status=404)
    if entry.visibility == "FRIENDS":
        if get_authenticated_node(request):
            return JsonResponse({"error": "Forbidden"}, status=403)
        requester_fqid = liker.fqid or get_author_fqid(liker, request)
        entry_author_fqid = entry.author.fqid or get_author_fqid(entry.author, request)
        if entry.author.id != liker.id and not are_friends(entry_author_fqid, requester_fqid):
            return JsonResponse({"error": "Forbidden"}, status=403)

    like_aliases = _comment_like_object_fqid_aliases(comment, request)
    storage_fqid = _normalize_fqid_url(comment.fqid)
    existing = Like.objects.filter(author=liker, object_fqid__in=like_aliases).first()
    total = Like.objects.filter(object_fqid__in=like_aliases).count()

    if existing:
        _delete_like_and_fanout_unlike(existing, request)
        return JsonResponse({"liked": False, "like_count": max(0, total - 1)})

    like = Like.objects.create(
        author=liker,
        object_fqid=storage_fqid,
        published=timezone.now(),
    )
    like_payload = serialize_like(like, request)
    like_payload["type"] = "like"
    recipients = _collect_entry_activity_recipient_fqids(entry, request)
    liker_fqid = liker.fqid or get_author_fqid(liker, request)
    if liker_fqid:
        recipients.discard(liker_fqid)
    if recipients:
        _fanout_like_to_recipients(like_payload, recipients, request)
    return JsonResponse({"liked": True, "like_count": total + 1})


def _get_author_commented_response(request, author_serial):
    """
    Helper that returns the GET /commented JSON response.
    Works with both Django HttpRequest and DRF Request (avoids double-wrapping).
    """
    try:
        author = get_object_or_404(Author, id=author_serial)
        comments = Comment.objects.filter(author=author).order_by('-published')
        is_self = (request.user.is_authenticated and hasattr(request.user, 'author') and
                   request.user.author and request.user.author.id == author.id)
        if not is_self:
            comments = comments.filter(entry__visibility__in=["PUBLIC", "UNLISTED"])
        else:
            comments = comments.filter(~Q(entry__visibility="DELETED"))
        query_params = getattr(request, 'query_params', request.GET)
        page = int(query_params.get('page', 1))
        size = int(query_params.get('size', 5))
        paginator = Paginator(comments, size)
        try:
            page_obj = paginator.page(page)
        except (PageNotAnInteger, EmptyPage):
            page_obj = paginator.page(1)
        base_url = get_base_url(request)
        return JsonResponse({
            "type": "comments",
            "id": f"{base_url}/api/authors/{author_serial}/commented",
            "page_number": page_obj.number,
            "size": size,
            "count": paginator.count,
            "src": [serialize_comment(c, request) for c in page_obj]
        })
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "List all comments made by an author across entries. For remote callers: only comments on PUBLIC or UNLISTED entries are included."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Comments per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={
        200: openapi.Response(
            'Paginated comments by author',
            examples={"application/json": {
                "type": "comments",
                "id": "http://testserver/api/authors/111/commented",
                "page_number": 1,
                "size": 5,
                "count": 3,
                "src": [
                    {
                        "type": "comment",
                        "id": "http://testserver/api/authors/111/commented/xyz-456",
                        "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                        "comment": "Great post!",
                        "contentType": "text/plain",
                        "published": "2024-03-14T11:00:00.000Z",
                        "entry": "http://testserver/api/authors/222/entries/uuid",
                        "web": "http://testserver/entry/uuid/"
                    }
                ]
            }}
        ),
        404: openapi.Response('Author not found', examples={"application/json": {"error": "Author not found"}})
    }
)
@api_view(['GET'])
def get_author_commented(request, author_serial):
    """GET /api/authors/{AUTHOR_SERIAL}/commented. For remote: only public/unlisted."""
    return _get_author_commented_response(request, author_serial)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "Get the activity stream of entries for the authenticated author.\n\n"
        "**If authenticated:** PUBLIC entries + UNLISTED from authors you follow + your own entries (except DELETED).\n\n"
        "**If not authenticated:** Only PUBLIC entries.\n\n"
        "**Order:** Newest first."
    ),
    responses={
        200: openapi.Response(
            'Stream of entries',
            examples={"application/json": {
                "type": "stream",
                "items": [
                    {
                        "type": "entry",
                        "id": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                        "title": "My First Post",
                        "description": "A short description",
                        "content": "Hello world!",
                        "contentType": "text/plain",
                        "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                        "published": "2024-03-14T12:00:00.000Z",
                        "visibility": "PUBLIC"
                    }
                ]
            }}
        )
    }
)
@api_view(['GET'])
def stream_api(request):
    """
    GET /api/stream
    Get stream of entries with visibility rules.
    Author can always see their own entries (except DELETED).
    """
    author = get_authenticated_author(request)
    
    if author:
        # Author can see:
        # - All PUBLIC entries
        # - All UNLISTED entries from authors they follow
        # - All their own entries (except DELETED)
        author_fqid = get_author_fqid(author, request)
        followed_fqids = Follow.objects.filter(follower_fqid=author_fqid).values_list("followee_fqid", flat = True) # get list of fqids that the author follows
        followed_author_ids = Author.objects.filter(fqid__in=followed_fqids).values_list("id", flat = True) # get list of author ids that the author follows

        entries = Entry.objects.filter(
            Q(visibility="PUBLIC") |
            Q(visibility="UNLISTED", author__id__in = followed_author_ids) |
            Q(author=author)  # Own entries
        ).exclude(visibility="DELETED").order_by('-published')
    else:
        # Not authenticated - only PUBLIC
        entries = Entry.objects.filter(visibility="PUBLIC").exclude(visibility="DELETED").order_by('-published')
    
    # Serialize entries
    entries_data = [serialize_entry(e, request) for e in entries]
    
    return JsonResponse({
        "type": "stream",
        "items": entries_data
    }, safe=False)

def are_friends(fqid_a, fqid_b):
    """Return True if fqid_a and fqid_b mutually follow each other (i.e. they are friends)."""
    a_follows_b = Follow.objects.filter(follower_fqid=fqid_a, followee_fqid=fqid_b).exists()
    b_follows_a = Follow.objects.filter(follower_fqid=fqid_b, followee_fqid=fqid_a).exists()
    return a_follows_b and b_follows_a

def is_following(fqid_a, fqid_b):
    return Follow.objects.filter(follower_fqid=fqid_a, followee_fqid=fqid_b).exists()

@swagger_auto_schema(
    method='get',
    operation_description=(
        "List all authors on this node. Public endpoint — no authentication required.\n\n"
        "**Use case:** Discover authors for profile browsers, follow UIs, or programmatic discovery."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description='Page number (default 1)', type=openapi.TYPE_INTEGER, required=False, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description='Authors per page (default 5)', type=openapi.TYPE_INTEGER, required=False, default=5),
    ],
    responses={
        200: openapi.Response(
            description="Paginated list of authors",
            examples={"application/json": {
                "type": "authors",
                "authors": [
                    {
                        "type": "author",
                        "id": "http://testserver/api/authors/111",
                        "host": "http://testserver/api/",
                        "displayName": "Greg Johnson",
                        "github": "https://github.com/gjohnson",
                        "profileImage": "https://i.imgur.com/k7XVwpB.jpeg",
                        "profileDescription": "Software developer",
                        "web": "http://testserver/authors/greg"
                    },
                    {
                        "type": "author",
                        "id": "http://testserver/api/authors/112",
                        "host": "http://testserver/api/",
                        "displayName": "Mary Johnson",
                        "github": "https://github.com/mjohnson",
                        "profileImage": "https://i.imgur.com/k7XVwpB.jpeg",
                        "profileDescription": "Writer and blogger",
                        "web": "http://testserver/authors/mary"
                    }
                ],
                "page_number": 1,
                "size": 5,
                "count": 2,
                "num_pages": 1
            }}
        )
    }
)
@api_view(['GET'])
def authors_list(request):
    """
    GET /api/authors/

    Returns a JSON list of all authors on this node, paginated.
    
    **Query Parameters:**
    - `page` (integer, optional): Page number to return. Default: 1
    - `size` (integer, optional): Number of authors per page. Default: 5

    **Responses:**
    - `200 OK`: Returns paginated authors list.
    """

    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    if not (requesting_node or requesting_author):
        return JsonResponse({"error": "Unauthorized"}, status = 401)
    
    authors = Author.objects.filter(is_local=True, is_approved=True).order_by('id') # get all the authors from the DB

    page = int(request.GET.get("page", 1))
    size = int(request.GET.get("size", 5))

    paginator = Paginator(authors, size)
    page_obj = paginator.get_page(page)

    items = [serialize_author(a, request) for a in page_obj]

    # serializes and returns a list of JSON objects
    return JsonResponse({
        "type": "authors",
        "authors": items,
        "page_number": page_obj.number,
        "size": size,
        "count": paginator.count,
        "num_pages": paginator.num_pages
    })

@swagger_auto_schema(
    method='get',
    operation_description=(
        "Retrieve an author by ID. Accepts local author serial (e.g. 111) or remote FQID (e.g. http://other-node/api/authors/uuid).\n\n"
        "**Authentication:** Required — session, HTTP Basic Auth, or node credentials. Used for federation and profile fetches."
    ),
    responses={
        200: openapi.Response(
            description="Author object",
            examples={
                "application/json": {
                    "type": "author",
                    "id": "http://nodeaaaa/api/authors/111",
                    "host": "http://nodeaaaa/api/",
                    "displayName": "Greg Johnson",
                    "github": "http://github.com/gjohnson",
                    "profileImage": "https://i.imgur.com/k7XVwpB.jpeg",
                    "profileDescription": "Example bio",
                    "web": "http://nodeaaaa/authors/greg"
                }
            }
        ),
        401: openapi.Response(
            description="Authentication required",
            examples={"application/json": {"error": "Authentication required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Author not found",
            examples={"application/json": {"error": "Author not found"}}
        )
    }
)
@swagger_auto_schema(
    method='put',
    operation_description=(
        "Update a specific author (local only).\n\n"
        "**Authentication required:** Must be logged in as the author being updated. (Django Auth or Http Basic Auth)\n\n"
        "**When to use:** Authenticated author wants to update their own profile.\n\n"
        "**Request body:** JSON object containing fields to update. All fields are optional.\n\n"
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        properties={
            'displayName': openapi.Schema(
                type=openapi.TYPE_STRING,
                example="Lara Croft",
                description="Display name of the author"
            ),
            'github': openapi.Schema(
                type=openapi.TYPE_STRING,
                example="https://github.com/laracroft",
                description="GitHub profile URL"
            ),
            'profileImage': openapi.Schema(
                type=openapi.TYPE_STRING,
                example="https://i.imgur.com/k7XVwpB.jpeg",
                description="URL to the author's profile image"
            ),
            'profileDescription': openapi.Schema(
                type=openapi.TYPE_STRING,
                example="Adventure seeker and archaeologist",
                description="Short bio of the author"
            ),
        },
        description="Fields to update for the author (all optional)"
    ),
    responses={
        200: openapi.Response(
            description="Updated author object",
            examples={
                "application/json": {
                    "type": "author",
                    "id": "http://nodeaaaa/api/authors/111",
                    "host": "http://nodeaaaa/api/",
                    "displayName": "Lara Croft",
                    "github": "https://github.com/laracroft",
                    "profileImage": "https://i.imgur.com/k7XVwpB.jpeg",
                    "profileDescription": "Adventure seeker and archaeologist",
                    "web": "http://nodeaaaa/authors/greg"
                }
            }
        ),
        401: openapi.Response(
            description="Authentication required",
            examples={"application/json": {"error": "Authentication required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Authentication required",
            examples={"application/json": {"error": "Author not found"}}
        )
    }
)
@api_view(['GET', 'PUT'])
def author_detail(request, author_identifier):
    """
    GET /api/authors/{AUTHOR_SERIAL}/ or /api/authors/{AUTHOR_FQID}/
    Returns the JSON object for a specific author.

    PUT /api/authors/{AUTHOR_SERIAL}
    Updates the author profile. Requires authentication as that author.
    """

    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    author = _resolve_author_from_identifier(author_identifier, request)
    if not author:
        return JsonResponse({"error": "Author not found"}, status=404)
    
    if request.method == "GET":
        if not (requesting_node or requesting_author):
            return JsonResponse({"error": "Unauthorized"}, status=401)
        return JsonResponse(serialize_author(author, request))
    
    elif request.method == "PUT":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        elif author != requesting_author:
            return JsonResponse({"error": "Forbidden"}, status=403)

        data = request.data
        if not isinstance(data, dict):
            return JsonResponse({"error": "Invalid request body"}, status=400)

        if "displayName" in data:
            author.display_name = data["displayName"]
        if "github" in data:
            author.github = data["github"]
        if "profileImage" in data:
            author.profile_image = data["profileImage"]
        if "profileDescription" in data:
            author.profile_description = data["profileDescription"]

        author.save()
        return JsonResponse(serialize_author(author, request))

@swagger_auto_schema(
    method='get',
    operation_description=(
        "Retrieve the list of authors that the specified author (AUTHOR_SERIAL) is following.\n\n"
        #"**Authentication required:** Must be authenticated as the author via Django session or HTTP Basic Auth.\n\n"
        "**Authentication required:** Must be authenticated as any local author or a remote node via Django session of HTTP Basic Auth\n\n"
        "**Use case:** View the list of authors a local author is followed by, including both local and remote authors.\n\n"
    ),
    responses={
        200: openapi.Response(
            description="List of following authors",
            examples={
                "application/json": {
                    "type": "following",
                    "following": [
                        {
                            "id": "97090680-8d71-44ee-b9ac-090f6286b45a",
                            "type": "author",
                            "displayName": "Alice Smith",
                            "github": "https://github.com/alicesmith",
                            "profileImage": "https://i.imgur.com/example.jpeg",
                            "profileDescription": "Writer and blogger",
                            "web": "http://localnode/authors/alice"
                        },
                        {
                            "id": "http://remotenode/api/authors/5f57808f-0bc9-4b3d-bdd1-bb07c976d12d",
                            "type": "author",
                            "error": "Could not fetch remote author"
                        }
                    ]
                }
            }
        ),
        401: openapi.Response(
            description="Authentication required",
            examples={"application/json": {"error": "Authentication required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Author not found",
            examples={"application/json": {"error": "Author not found"}}
        )
    },
    tags=["following"]
)
@api_view(['GET'])
def author_following(request, author_serial):
    """
    GET /api/authors/{AUTHOR_SERIAL}/following
    Returns the JSON objects for the authors a local author is following.
    """
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    author = get_object_or_404(Author, id=author_serial)

    # we allow remote nodes to get the list of followings even though specs says its only local author
    if not (requesting_author == author or requesting_node):
        return JsonResponse({"error" : "Unauthorized"}, status = 401)

    follower_fqid = get_author_fqid(author, request)
    followings = Follow.objects.filter(
        Q(follower_id=author.id) | Q(follower_fqid=follower_fqid)
    ).distinct()
    following_list = []

    for f in followings:
        try:
            followee = Author.objects.get(fqid=f.followee_fqid)
            following_list.append(serialize_author(followee, request))
        except Exception:
            logger.warning(f"Could not find author with FQID {f.followee_fqid}")

    return JsonResponse({"type": "following", "following": following_list})

@swagger_auto_schema(
    method='get',
    operation_description=(
        "Check if a local author is following another author.\n\n"

        "**Authentication required:** Must be authenticated as the local author "
        "(Django session or HTTP Basic Auth).\n\n"

        "**Use case:** To determine whether a follow relationship exists between the local author "
        "and the target author."
    ),
    responses={
        200: openapi.Response(
            description="Following status",
            examples={"application/json": {"following": True}}
        ),
        401: openapi.Response(
            description="Authentication required",
            examples={"application/json": {"error": "Authentication required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Author not found",
            examples={"application/json": {"error": "Author not found"}}
        )
    },
    tags=["following"]
)
@swagger_auto_schema(
    method='put',
    operation_description=(
        "Follow another author or send a follow request.\n\n"

        "**Authentication required:** Must be authenticated as the local author "
        "(Django session or HTTP Basic Auth).\n\n"

        "**Use case:** Authenticated author wants to follow another author.\n"
        "If the target author is local: creates a pending follow request.\n"
        "If the target author is remote: sends a follow request to the remote node "
        "and marks the author as followed locally.\n"
        "**(foreign_author_fqid should be percent encoded)**"
    ),
    responses={
        200: openapi.Response(
            description="Follow result",
            examples={
                "application/json": {
                    "following": True,
                    "message": "Sent follow request"
                }
            }
        ),
        401: openapi.Response(
            description="Authentication required",
            examples={"application/json": {"error": "Authentication required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Author not found",
            examples={"application/json": {"error": "Author not found"}}
        ),
        500: openapi.Response(
            description="Remote node failed to recieve follow request in inbox",
            examples={"application/json": {"following":False, "error": "Unable to send follow request"}}
        ),
    },
    tags=["following"]
)
@swagger_auto_schema(
    method='delete',
    operation_description=(
        "Unfollow an author and/or cancel a pending follow request.\n\n"

        "**Authentication required:** Must be authenticated as the local author "
        "(Django session or HTTP Basic Auth).\n\n"

        "**Use case:** Authenticated author wants to stop following another author "
        "and/or cancel a previously sent follow request.\n"
        "If a follow relationship exists: it is deleted.\n"
        "If a pending follow request exists: it is deleted.\n"
        "**foreign_author_fqid should be percent encoded**"
    ),
    responses={
        200: openapi.Response(
            description="Unfollow result",
            examples={
                "application/json": {
                    "following": False,
                    "message": "Unfollowed"
                }
            }
        ),
        401: openapi.Response(
            description="Authentication required",
            examples={"application/json": {"error": "Authentication required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Author not found",
            examples={"application/json": {"error": "Author not found"}}
        )
    },
    tags=["following"]
)
@api_view(['GET', 'PUT', 'DELETE'])
def author_following_user(request, author_serial, foreign_author_fqid):
    """
    GET /api/authors/{AUTHOR_SERIAL}/following/{FOREIGN_AUTHOR_FQID}
    Checks if the local author AUTHOR_SERIAL is following FOREIGN_AUTHOR_FQID

    PUT /api/authors/{AUTHOR_SERIAL}/following/{FOREIGN_AUTHOR_FQID}
    Local AUTHOR_SERIAL generates a follow request (if none exists) for FOREIGN_AUTHOR_FQID. 
    If foreign author is on a different node, author's node generates a follow request and POSTs it to the foreign author's inbox API endpoint

    DELETE /api/authors/{AUTHOR_SERIAL}/following/{FOREIGN_AUTHOR_FQID}
    AUTHOR_SERIAL unfollows FOREIGN_AUTHOR_FQID (must be authenticated)
    """
    requesting_author = get_authenticated_author(request)

    author = get_object_or_404(Author, id = author_serial)

    if not requesting_author:
        return JsonResponse({"error" : "Unauthorized"}, status = 401)
    elif requesting_author != author:
        return JsonResponse({"error" : "Forbidden"}, status = 403)

    follower_fqid = get_author_fqid(author, request)

    foreign_author_fqid = unquote(foreign_author_fqid).strip().rstrip("/")
    
    if request.method == "GET":
        exists = Follow.objects.filter(follower_fqid=follower_fqid, followee_fqid=foreign_author_fqid).exists()
        return JsonResponse({"following": exists})

    elif request.method == "PUT":

        already_follows = Follow.objects.filter(follower_fqid = follower_fqid, followee_fqid = foreign_author_fqid).exists()
        if already_follows:
            return JsonResponse({"following": True, "message": "Already following"})

        # If the requestee is on another node, we send the follow request and immediately create the follow object
        # This is because we will never recieve confirmation that the follow request was accepted/denied, on their end they can just choose whether or not to push to the requester's inbox
        # If the requestee is on our node, we create the follow request and show them as pending till its accepted, then create the follow object

        if is_local_url(foreign_author_fqid, request):              
            local_target_author = Author.objects.filter(fqid=foreign_author_fqid).first()
            if not local_target_author:
                logger.warning(f"Local author with fqid {foreign_author_fqid} could not be found in the database of authors")
                return JsonResponse({"error": f"Author not found"}, status=404)

            FollowRequest.objects.get_or_create(
                requester=author,
                target=local_target_author
            )
            
            return JsonResponse({"following": False, "message": "Sent follow request"})

        else:
            foreign_author_local_copy = Author.objects.filter(fqid=foreign_author_fqid).first()

            if not foreign_author_local_copy:
                remote_author_json = get_remote_author(foreign_author_fqid)
                if not remote_author_json or not isinstance(remote_author_json, dict):
                    return JsonResponse({"following": False, "message": f"Unable to fetch remote author {foreign_author_fqid}. Either they dont exist or their node is down"}, status=400)
                parsed_fqid = urlparse(foreign_author_fqid)
                host = remote_author_json.get("host") or f"{parsed_fqid.scheme}://{parsed_fqid.netloc}/api/"
                foreign_author_local_copy, _ = Author.objects.get_or_create(
                    fqid=foreign_author_fqid,
                    defaults={
                        "username": remote_author_json.get("displayName") or f"remote-{foreign_author_fqid.split('/')[-1][:8]}",
                        "display_name": remote_author_json.get("displayName"),
                        "host": host,
                        "profile_image": remote_author_json.get("profileImage"),
                        "web": remote_author_json.get("web"),
                        "github": remote_author_json.get("github"),
                        "is_local": False,
                        "is_approved": True,
                    }
                )
            payload = serialize_follow_request(
                serialize_author(author, request),
                serialize_author(foreign_author_local_copy, request)
            )
            parsed = urlparse(foreign_author_fqid)
            node = get_node_for_host(f"{parsed.scheme}://{parsed.netloc}/api/")
            inbox_url = f"{foreign_author_fqid.rstrip('/')}/inbox"
            resp = post_to_remote_inbox(node, inbox_url, payload)

            if not resp:
                return JsonResponse({"error": "Unable to send follow request"}, status=500)

            Follow.objects.get_or_create(
                follower_fqid=follower_fqid,
                followee_fqid=foreign_author_fqid,
                defaults={"follower_id": author.id}
            )
            return JsonResponse({"following": True, "message": "Sent follow request"})

    elif request.method == "DELETE":
        deleted_follow = False
        deleted_request = False

        follow = Follow.objects.filter(
            follower_fqid=follower_fqid,
            followee_fqid=foreign_author_fqid
        ).first()

        if follow:
            follow.delete()
            deleted_follow = True

        foreign_author_local_copy = Author.objects.filter(fqid=foreign_author_fqid).first()
        if foreign_author_local_copy:
            follow_request = FollowRequest.objects.filter(
                requester=author,
                target=foreign_author_local_copy,
            ).first()
            if follow_request:
                follow_request.delete()
                deleted_request = True

        if deleted_follow:
            return JsonResponse({"following": False, "message": "Unfollowed"}, status=200)

        # only does something for local to local authors
        if deleted_request:
            return JsonResponse({"following": False, "message": "Cancelled follow request"}, status=200)

        return JsonResponse({"following": False, "message": "Not following", "error": "No follow relationship exists"}, status=404)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "Retrieve the list of authors who follow a given local author.\n\n"

        #"**Authentication required:** Must be authenticated as the author whose followers "
        #"are being requested (Django session or HTTP Basic Auth).\n\n"
        
        "**Authentication required:** Must be authenticated as any local author or a remote node via Django session or HTTP Basic Auth"

        "**Use case:** View entire list of followers of a local author/n"
        "Includes both local and remote authors\n"
        "Remote authors are fetched from their home node\n\n"
    ),
    responses={
        200: openapi.Response(
            description="Followers list",
            examples={
                "application/json": {
                    "type": "followers",
                    "followers": [
                        {
                            "type": "author",
                            "id": "http://nodeaaaa/api/authors/111",
                            "host": "http://nodeaaaa/api/",
                            "displayName": "Greg Johnson",
                            "github": "http://github.com/gjohnson",
                            "profileImage": "https://i.imgur.com/k7XVwpB.jpeg",
                            "profileDescription": "Example bio",
                            "web": "http://nodeaaaa/authors/greg"
                        },
                        {
                            "id": "http://remotenode/api/authors/222",
                            "type": "author",
                            "error": "Could not fetch remote author"
                        }
                    ]
                }
            }
        ),
        401: openapi.Response(
            description="Authentication required",
            examples={"application/json": {"error": "Authentication required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Author not found",
            examples={"application/json": {"error": "Author not found"}}
        )
    },
    tags = ["followers"]
)
@api_view(['GET'])
def author_followers(request, author_serial):
    """
    GET /api/authors/<serial>/followers
    Returns a list of all authors who follow the given author.
    """
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)
    author = get_object_or_404(Author, id=author_serial)

    if not (requesting_author == author or requesting_node):
        return JsonResponse({"error": "Unauthorized"}, status=401)
    
    author_fqid = get_author_fqid(author, request)

    # Only the author themselves can request their list of followers
    #if (request.user != author.user):
        #return JsonResponse({"error": "Forbidden"}, status = 403)
    
    followee_fqid = get_author_fqid(author, request)

    follows = Follow.objects.filter(
        Q(followee_id=author.id) | Q(followee_fqid=followee_fqid)
    ).distinct()

    followers_list = []

    for f in follows:
        try:
            follower = Author.objects.get(fqid=f.follower_fqid)
            followers_list.append(serialize_author(follower, request))
        except Exception:
            logger.warning(f"Could not find author with FQID {f.follower_fqid}")

    return JsonResponse({"type": "followers", "followers": followers_list})

@swagger_auto_schema(
    method='get',
    operation_description=(
        "Check if a foreign author is following the specified local author.\n\n"

        "**Authentication required:** Must be authenticated as a local author or a remote node.\n\n"

        "**Use case:** Determine whether a specific foreign author is following the local author.\n"
    ),
    responses={
        200: openapi.Response(
            description="Foreign author is following",
            examples={
                "application/json": {
                    "type": "author",
                    "id": "http://nodebbbb/api/authors/222",
                    "host": "http://nodebbbb/api/",
                    "displayName": "Lara Croft",
                    "web": "http://nodebbbb/authors/222",
                    "github": "http://github.com/laracroft",
                    "profileImage": "http://nodebbbb/api/authors/222/entries/217/image"
                }
            }
        ),
        401: openapi.Response(
            description="Authorization required",
            examples={"application/json": {"error": "Authorization Required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Not a follower",
            examples={"application/json": {"follower":False, "error": "Not a follower"}}
        )
    },
    tags=["followers"]
)
@swagger_auto_schema(
    method='put',
    operation_description=(
        "Accept a follow request from a foreign author.\n\n"

        "**Authentication required:** Must be authenticated as the local author who owns this account.\n\n"

        "**Use case:** A local author wants to accept a pending follow request from a foreign author. "
        "After acceptance, the foreign author will appear in the local author's followers list.\n\n"
    ),
    responses={
        200: openapi.Response(
            description="Follower added",
            examples={"application/json": {"follower":True, "message": "Accepted follower request"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        401: openapi.Response(
            description="Authorization required",
            examples={"application/json": {"error": "Authorization Required"}}
        ),
        404: openapi.Response(
            description="Follow request not found",
            examples={
                "application/json": {"error": "Author not found"},
                "application/json": {"error": "No follow request found"}
                }
        )
    },
    tags=["followers"]
)
@swagger_auto_schema(
    method='delete',
    operation_description=(
        "Remove a follower or deny a pending follow request.\n\n"

        "**Authentication required:** Must be authenticated as the local author who owns the account.\n\n"

        "**Use case:** Remove an existing follower or cancel a pending follow request. \n"
        "This can be used to manage unwanted followers and decline follow requests. \n"
        "If a follow request exists, it is declined. If a follow relation exists, it is deleted. "
    ),
    responses={
        200: openapi.Response(
            description="Follower removed or request denied",
            examples={
                "application/json": {"follower":False, "message": "Follower removed"},
                "application/json": {"follower":False, "message": "Follow request denied"}
            }
        ),
        401: openapi.Response(
            description="Authorization required",
            examples={"application/json": {"error": "Authorization Required"}}
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={"application/json": {"error": "Forbidden"}}
        ),
        404: openapi.Response(
            description="Not a follower / no follow request",
            examples={"application/json": {"error": "Author is not following you"}}
        )
    },
    tags=["followers"]
)
@csrf_exempt
@api_view(['DELETE', 'GET', 'PUT'])
def author_followers_user(request, author_serial, foreign_author_fqid):
    """
    GET    /api/authors/<serial>/followers/<foreign_fqid> - check if foreign is following author (200 or 404)
    PUT    /api/authors/<serial>/followers/<foreign_fqid> - add foreign as a follower (used by remote nodes)
    DELETE /api/authors/<serial>/followers/<foreign_fqid> - author removes a follower
    """

    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    author = get_object_or_404(Author, id = author_serial)

    if not (requesting_author or requesting_node):
        return JsonResponse({"error": "Unauthorized"}, status = 401)

    author_fqid = get_author_fqid(author, request)
    foreign_author_fqid = unquote(foreign_author_fqid).strip().rstrip("/")


    if request.method == "GET":
        if not (requesting_author or requesting_node):
            return JsonResponse({"error": "Unauthorized"}, status = 401)
        
        follow = Follow.objects.filter(
            follower_fqid=foreign_author_fqid,
            followee_fqid=author_fqid
        ).first()

        if not follow:
            return JsonResponse({"error": "Not a follower"}, status=404)
        
        follower = Author.objects.filter(fqid=foreign_author_fqid).first()
        if follower:
            return JsonResponse(serialize_author(follower, request))
        else:
            return JsonResponse({"error": "Follower author object not found in local database"}, status=404)

    elif request.method == "PUT":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if requesting_author != author:
            return JsonResponse({"error": "Forbidden"}, status=403)

        foreign_author = Author.objects.filter(fqid=foreign_author_fqid).first()
        if not foreign_author:
            return JsonResponse({"error": "Foreign author not found"}, status=404)

        follow_request = FollowRequest.objects.filter(
            requester=foreign_author,
            target=author,
        ).first()

        if not follow_request:
            return JsonResponse({"error": "No follow request found"}, status=404)

        Follow.objects.get_or_create(
            follower_fqid=foreign_author_fqid,
            followee_fqid=author_fqid,
            defaults={
                "followee_id": author.id,
            }
        )

        follow_request.delete()
        return JsonResponse({"follower": True, "message": "Accepted follow request"})

    elif request.method == "DELETE":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if requesting_author != author:
            return JsonResponse({"error": "Forbidden"}, status=403)

        deleted_follow = False
        deleted_request = False

        follow = Follow.objects.filter(
            follower_fqid=foreign_author_fqid,
            followee_fqid=author_fqid
        ).first()
        if follow:
            follow.delete()
            deleted_follow = True

        foreign_author = Author.objects.filter(fqid=foreign_author_fqid).first()
        if foreign_author:
            follow_request = FollowRequest.objects.filter(
                requester=foreign_author,
                target=author,
            ).first()
            if follow_request:
                follow_request.delete()
                deleted_request = True

        if deleted_follow:
            return JsonResponse({"follower": False, "message": "Follower removed"})
        if deleted_request:
            return JsonResponse({"follower": False, "message": "Follow request denied"})

        return JsonResponse({"error": "No matching follow request or follower found"}, status=404)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "Retrieve a list of pending follow requests for the specified local author.\n\n"
        "**Authentication required:** Must be authenticated as the author whose follow requests are being retrieved.\n\n"
        "**Use case:** Allows an author to view all incoming follow requests, including requests from both local and remote authors.\n\n"
        "Each follow request contains the full author object of the requester (if available)."
    ),
    responses={
        200: openapi.Response(
            description="List of follow requests",
            examples={
                "application/json": {
                    "type": "follow_requests",
                    "follow_requests": [
                        {
                            "type": "follow",
                            "summary": "actor wants to follow object",
                            "actor": {
                                "type": "author",
                                "id": "http://nodeaaaa/api/authors/111",
                                "displayName": "Alice",
                                "github": "https://github.com/alice",
                                "profileImage": "https://i.imgur.com/example.jpeg",
                                "web": "http://nodeaaaa/authors/alice"
                            },
                            "object": {
                                "type": "author",
                                "id": "http://nodebbbb/api/authors/222",
                                "displayName": "Bob",
                                "github": "https://github.com/bob",
                                "profileImage": "https://i.imgur.com/example.jpeg",
                                "web": "http://nodebbbb/authors/bob"
                            }
                        },
                        {
                            "type": "follow",
                            "summary": "actor wants to follow object",
                            "actor": {
                                "type": "author",
                                "id": "http://nodeaaaa/api/authors/112",
                                "displayName": "Alice2",
                                "github": "https://github.com/alice2",
                                "profileImage": "https://i.imgur.com/example.jpeg",
                                "web": "http://nodeaaaa/authors/alice2"
                            },
                            "object": {
                                "type": "author",
                                "id": "http://nodebbbb/api/authors/222",
                                "displayName": "Bob",
                                "github": "https://github.com/bob",
                                "profileImage": "https://i.imgur.com/example.jpeg",
                                "web": "http://nodebbbb/authors/bob"
                            }
                        }
                    ]
                }
            }
        ),
        401: openapi.Response(
            description="Authentication required",
            examples={
                "application/json": {"error": "Authentication Required"}
            }
        ),
        403: openapi.Response(
            description="Forbidden",
            examples={
                "application/json": {"error": "Forbidden"}
            }
        ),
        404: openapi.Response(
            description="Author not found",
            examples={
                "application/json": {"error": "Author not found"}
            }
        )
    },
    tags=["follow_requests"]
)
@api_view(['GET'])
def author_follow_requests(request, author_serial):
    """
    api/authors/<uuid:author_serial>/follow_requests

    For the local authenticated author to check their own follow requests
    """
    requesting_author = get_authenticated_author(request)

    if not requesting_author:
        return JsonResponse({"error": "Unauthorized"}, status=401)
    
    author = get_object_or_404(Author, id=author_serial)

    if requesting_author != author:
        return JsonResponse({"error": "Forbidden"}, status=403)

    follow_requests = FollowRequest.objects.filter(target=author)

    follow_requests_list = []
    serialized_author = serialize_author(author, request)
    for fr in follow_requests:
        requester = Author.objects.filter(fqid=fr.requester.fqid).first()
        if requester:
            follow_requests_list.append(
                serialize_follow_request(serialize_author(requester, request), serialized_author)
            )
        else:
            logger.warning(f"Could not find requester author with FQID {fr.requester.fqid}")

    return JsonResponse({"type": "follow_requests", "follow_requests": follow_requests_list})

@swagger_auto_schema(
    method='get',
    operation_description=(
        "Retrieve a single entry by author serial and entry UUID.\n\n"
        "**Authentication:** Required — session, Basic Auth (author), or Basic Auth (remote node for federation).\n\n"
        "**Visibility:** PUBLIC/UNLISTED — any authenticated requester. FRIENDS — only entry author or friends. Remote nodes cannot access FRIENDS entries."
    ),
    responses={
        200: openapi.Response(
            'Entry object',
            examples={"application/json": {
                "type": "entry",
                "id": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "title": "My First Post",
                "description": "A short description",
                "content": "Hello world!",
                "contentType": "text/plain",
                "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                "published": "2024-03-14T12:00:00.000Z",
                "visibility": "PUBLIC"
            }}
        ),
        404: openapi.Response('Entry not found', examples={"application/json": {"error": "Entry not found"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}}),
        401: openapi.Response('Authentication required', examples={"application/json": {"error": "Authentication Required"}})
    }
)
@swagger_auto_schema(
    method='put',
    operation_description=(
        "Update an entry. Only the entry author may update. Remote nodes cannot PUT.\n\n"
        "**Fields:** title, description, content, contentType, visibility. All optional. For images: use contentType image/png or image/jpeg with base64 content in `content`."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        properties={
            'title': openapi.Schema(type=openapi.TYPE_STRING),
            'description': openapi.Schema(type=openapi.TYPE_STRING),
            'content': openapi.Schema(type=openapi.TYPE_STRING),
            'contentType': openapi.Schema(type=openapi.TYPE_STRING),
            'visibility': openapi.Schema(type=openapi.TYPE_STRING),
        },
        example={"title": "Updated Title", "content": "Updated content", "visibility": "PUBLIC"}
    ),
    responses={
        200: openapi.Response('Updated entry', examples={"application/json": {"type": "entry", "title": "Updated Title", "content": "Updated content", "visibility": "PUBLIC"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden: you can only modify your own entries"}}),
        400: openapi.Response('Bad request', examples={"application/json": {"error": "Invalid visibility value. Must be one of: ['PUBLIC', 'UNLISTED', 'FRIENDS', 'DELETED']"}})
    }
)
@swagger_auto_schema(
    method='delete',
    operation_description=(
        "Soft-delete an entry (sets visibility to DELETED). Only the entry author may delete. Tombstone is pushed to remote followers."
    ),
    responses={
        200: openapi.Response('Entry deleted', examples={"application/json": {"message": "Entry deleted"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden: you can only delete your own entries"}}),
        404: openapi.Response('Entry not found', examples={"application/json": {"error": "Entry not found"}})
    }
)
@csrf_exempt
@api_view(['GET', 'PUT', 'DELETE'])
def entry_detail(request, author_serial, entry_serial):
    """
    GET    /api/authors/{AUTHOR_SERIAL}/entries/{ENTRY_SERIAL} - retrieve a single entry
    PUT    /api/authors/{AUTHOR_SERIAL}/entries/{ENTRY_SERIAL} - update an entry (author only)
    DELETE /api/authors/{AUTHOR_SERIAL}/entries/{ENTRY_SERIAL} - soft-delete an entry (author only)

    issue #20: PUT and DELETE require the requester to be authenticated as the entry's author.
    Other authors cannot modify or delete entries they don't own.
    """
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    author = get_object_or_404(Author, id=author_serial)
    entry = get_object_or_404(Entry, uuid=entry_serial, author=author)

    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)

    if request.method == "GET":
        # TODO: send the likes and comments (and likes of the comments with the entry) (update the serialize entry function). will do after i fix those apis too
        # nodes can only see public and unlisted entries
        if requesting_node:
            if entry.visibility == "FRIENDS":
                return JsonResponse({"error": "Forbidden"}, status=403)
            return JsonResponse(serialize_entry(entry, request))
        
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        if requesting_author == author:
            return JsonResponse(serialize_entry(entry, request))
        
        if entry.visibility == "FRIENDS":
            viewer_fqid = get_author_fqid(requesting_author, request)
            author_fqid = get_author_fqid(author, request)
            if are_friends(viewer_fqid, author_fqid):
                return JsonResponse(serialize_entry(entry, request))
            return JsonResponse({"error": "Forbidden"}, status=403)

    if request.method == "PUT":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if requesting_author != author:
            return JsonResponse({"error": "Forbidden"}, status=403)
        
        data = request.data
        if not isinstance(data, dict):
            return JsonResponse({"error": "Invalid request body"}, status=400)

        if data.get("visibility") == "DELETED":
            return JsonResponse({"error": f"Use DELETE method to delete a post"}, status=400)

        if "visibility" in data:
            valid_visibilities = [v[0] for v in Entry.VISIBILITY_CHOICES]
            if data["visibility"] not in valid_visibilities:
                return JsonResponse({"error": f"Invalid visibility. Must be one of: {valid_visibilities}"}, status=400)

        if "contentType" in data:
            valid_content_types = [c[0] for c in Entry.CONTENT_TYPES]
            if data["contentType"] not in valid_content_types:
                return JsonResponse({"error": f"Invalid contentType. Must be one of: {valid_content_types}"}, status=400)
        
        effective_ct = data.get("contentType", entry.content_type)
        raw_content = data.get("content", entry.content) or ""

        normalized_content = raw_content
        if effective_ct in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG) and raw_content:
            normalized_content = _normalize_base64_content(raw_content)
            try:
                base64.b64decode(normalized_content, validate=True)
            except Exception:
                return JsonResponse({"error": "Invalid base64 content for image entry"}, status=400)

        if "title" in data:
            entry.title = data["title"]
        if "description" in data:
            entry.description = data["description"]
        if "content" in data:
            entry.content = (
                normalized_content
                if effective_ct in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG)
                else data["content"]
            )
        elif effective_ct in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG) and raw_content and entry.content != normalized_content:
            # Normalize existing stored content if its still a full data URI.
            entry.content = normalized_content
        if "contentType" in data:
            entry.content_type = data["contentType"]
        if "visibility" in data:
            entry.visibility = data["visibility"]

        entry.save()
        try_push_entry_to_remote_followers(entry, request)
        return JsonResponse(serialize_entry(entry, request))

    if request.method == "DELETE":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if requesting_author != author:
            return JsonResponse({"error": "Forbidden"}, status=403)

        entry.visibility = "DELETED"
        entry.save()
        try_push_entry_to_remote_followers(entry, request)
        return JsonResponse({"message": "Entry deleted"}, status=200)

@swagger_auto_schema(
    method='get',
    operation_description=(
        "Retrieve an entry by its FQID (full URL). Use when you have the entry URL from a stream, comment, or remote node.\n\n"
        "**Visibility:** PUBLIC/UNLISTED — no auth required. FRIENDS — must be authenticated as the entry author or a friend."
    ),
    responses={
        200: openapi.Response(
            'Entry object',
            examples={"application/json": {
                "type": "entry",
                "id": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "title": "Public Post",
                "description": "",
                "content": "Hello world!",
                "contentType": "text/plain",
                "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                "published": "2024-03-14T12:00:00.000Z",
                "visibility": "PUBLIC"
            }}
        ),
        404: openapi.Response('Entry not found', examples={"application/json": {"error": "Entry not found"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}})
    }
)
@api_view(['GET'])
def entry_by_fqid(request, entry_fqid):
    """
    GET /api/entries/{ENTRY_FQID} [local]
    Retrieve a single entry by its FQID.
    Friends-only entries require authentication as a friend of the author.
    """
    #TODO: Same as above function todo
    requesting_author = get_authenticated_author(request)

    fqid = unquote(str(entry_fqid or "")).strip().rstrip("/")
    entry = _resolve_entry_from_fqid(fqid, request)

    if not entry or entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)

    if entry.visibility == "PUBLIC" or entry.visibility == "UNLISTED":
        return JsonResponse(serialize_entry(entry, request))

    if entry.visibility == "FRIENDS":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if requesting_author == entry.author:
            return JsonResponse(serialize_entry(entry, request))
        
        entry_author_fqid = get_author_fqid(entry.author, request)
        requester_fqid = get_author_fqid(requesting_author, request)

        if are_friends(entry_author_fqid, requester_fqid):
            return JsonResponse(serialize_entry(entry, request))
        return JsonResponse({"error": "Forbidden"}, status=403)

    return JsonResponse({"error": "Forbidden"}, status=403)

@swagger_auto_schema(
    method='get',
    operation_description=(
        "List entries by an author with visibility rules.\n\n"
        "**As that author:** All entries except DELETED. **As a friend/follower:** PUBLIC + UNLISTED. **As others / unauthenticated:** Only PUBLIC.\n\n"
        "**Order:** Newest first. Paginated."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Entries per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={
        200: openapi.Response(
            'Paginated entries list',
            examples={"application/json": {
                "type": "entries",
                "page_number": 1,
                "size": 5,
                "count": 2,
                "num_pages": 1,
                "src": [
                    {
                        "type": "entry",
                        "id": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                        "title": "My First Post",
                        "description": "A short description",
                        "content": "Hello world!",
                        "contentType": "text/plain",
                        "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                        "published": "2024-03-14T12:00:00.000Z",
                        "visibility": "PUBLIC"
                    }
                ]
            }}
        ),
        404: openapi.Response('Author not found', examples={"application/json": {"error": "Author not found"}})
    }
)
@swagger_auto_schema(
    method='post',
    operation_description=(
        "Create a new entry. Must be authenticated as the author in the path.\n\n"
        "**contentType:** text/plain, text/markdown, image/png, image/jpeg. For images, put base64-encoded data in `content`.\n\n"
        "**visibility:** PUBLIC, UNLISTED, or FRIENDS."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        properties={
            'title': openapi.Schema(type=openapi.TYPE_STRING),
            'description': openapi.Schema(type=openapi.TYPE_STRING),
            'content': openapi.Schema(type=openapi.TYPE_STRING),
            'contentType': openapi.Schema(type=openapi.TYPE_STRING, default='text/plain'),
            'visibility': openapi.Schema(type=openapi.TYPE_STRING, default='PUBLIC'),
        },
        example={"title": "My First Post", "description": "A short description", "content": "Hello world!", "contentType": "text/plain", "visibility": "PUBLIC"}
    ),
    responses={
        201: openapi.Response(
            'Entry created',
            examples={"application/json": {
                "type": "entry",
                "id": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "title": "My First Post",
                "description": "A short description",
                "content": "Hello world!",
                "contentType": "text/plain",
                "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                "published": "2024-03-14T12:00:00.000Z",
                "visibility": "PUBLIC"
            }}
        ),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}}),
        400: openapi.Response('Bad request', examples={"application/json": {"error": "Invalid content type value. Must be one of: ['text/plain', 'text/markdown', 'image/png', 'image/jpeg']"}})
    }
)
@api_view(['GET', 'POST'])
def author_entries(request, author_serial):
    """
    GET /api/authors/{AUTHOR_SERIAL}/entries
    Get entries for an author with visibility rules.
    If authenticated as that author, return all except DELETED.
    If not authenticated, only PUBLIC entries.
    """
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)
    author = get_object_or_404(Author, id=author_serial)

    if request.method == "GET":
        entries = Entry.objects.filter(author=author).exclude(visibility="DELETED").order_by("-published")
        author_fqid = get_author_fqid(author, request)

        if requesting_node:
            entries = entries.filter(visibility="PUBLIC")
        elif requesting_author == author:
            pass
        elif requesting_author:
            requester_fqid = get_author_fqid(requesting_author, request)
            if are_friends(author_fqid, requester_fqid):
                pass
            elif is_following(requester_fqid, author_fqid):
                entries = entries.filter(visibility__in=["PUBLIC", "UNLISTED"])
            else:
                entries = entries.filter(visibility="PUBLIC")
        else:
            entries = entries.filter(visibility="PUBLIC")

        try:
            page_number = int(request.GET.get("page", 1))
        except Exception:
            page_number = 1

        try:
            page_size = int(request.GET.get("size", 10))
        except Exception:
            page_size = 10

        paginator = Paginator(entries, page_size)

        try:
            page_obj = paginator.page(page_number)
        except PageNotAnInteger:
            page_obj = paginator.page(1)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)

        #TODO: make sure likes and comments and likes of comments are also sent
        return JsonResponse({
            "type": "entries",
            "page_number": page_obj.number,
            "size": page_size,
            "count": paginator.count,
            "src": [serialize_entry(e, request) for e in page_obj.object_list],
        })
    
    elif request.method == "POST":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if requesting_author != author:
            return JsonResponse({"error": "Forbidden"}, status=403)
        
        data = request.data
        if not isinstance(data, dict):
            return JsonResponse({"error": "Invalid request body"}, status=400)
        
        content_type = data.get("contentType", Entry.TEXT_PLAIN)
        valid_content_types = [c[0] for c in Entry.CONTENT_TYPES]
        if content_type not in valid_content_types:
            return JsonResponse({"error": f"Invalid contentType. Must be one of: {valid_content_types}"}, status=400)

        visibility = data.get("visibility", "PUBLIC")
        valid_visibilities = [v[0] for v in Entry.VISIBILITY_CHOICES if v[0] != "DELETED"]
        if visibility not in valid_visibilities:
            return JsonResponse({"error": f"Invalid visibility. Must be one of: {valid_visibilities}"}, status=400)

        raw_content = data.get("content", "") or ""
        content_to_store = raw_content
        if content_type in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG) and raw_content:
            content_to_store = _normalize_base64_content(raw_content)
            try:
                base64.b64decode(content_to_store, validate=True)
            except Exception:
                return JsonResponse({"error": "Invalid base64 content for image entry"}, status=400)

        entry = Entry.objects.create(
            author=author,
            title=data.get("title", ""),
            description=data.get("description", ""),
            content=content_to_store,
            content_type=content_type,
            visibility=visibility,
        )
        try_push_entry_to_remote_followers(entry, request)
        return JsonResponse(serialize_entry(entry, request), status=201)

#TODO swagger
@api_view(['GET'])
def entry_as_image(request, author_serial, entry_serial):
    """
    GET /api/authors/{AUTHOR_SERIAL}/entries/{ENTRY_SERIAL}/image [local, remote]
    Returns the entry's content decoded as a binary image.
    Returns 404 if the entry is not an image entry.
    """
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    author = get_object_or_404(Author, id=author_serial)
    entry = get_object_or_404(Entry, uuid=entry_serial, author=author)

    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)

    if entry.visibility == "FRIENDS":
        if requesting_node:
            return JsonResponse({"error": "Forbidden"}, status=403)
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        if requesting_author != author:
            entry_author_fqid = get_author_fqid(author, request)
            requester_fqid = get_author_fqid(requesting_author, request)

            if not are_friends(entry_author_fqid, requester_fqid):
                return JsonResponse({"error": "Forbidden"}, status=403)

    if entry.content_type not in IMAGE_CONTENT_TYPES:
        return JsonResponse({"error": "Entry not found"}, status=404)

    if entry.content:
        try:
            image_bytes = base64.b64decode(_normalize_base64_content(entry.content))
        except Exception:
            return JsonResponse({"error": "Unable to decode entry"}, status=404)
        return HttpResponse(image_bytes, content_type=IMAGE_CONTENT_TYPES[entry.content_type])

    if entry.image_upload:
        try:
            with entry.image_upload.open("rb") as f:
                image_bytes = f.read()
            return HttpResponse(image_bytes, content_type=IMAGE_CONTENT_TYPES[entry.content_type])
        except Exception:
            pass

    return JsonResponse({"error": "Unable to decode entry"}, status=404)

#TODO swagger
@api_view(['GET'])
def entry_as_image_by_fqid(request, entry_fqid):
    """
    GET /api/entries/{ENTRY_FQID}/image [local, remote]
    Returns the entry's content decoded as a binary image.
    Returns 404 if the entry is not an image entry.
    """
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    fqid = unquote(str(entry_fqid or "")).strip().rstrip("/")
    entry = _resolve_entry_from_fqid(fqid, request)

    if not entry or entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)
    
    if entry.visibility == "FRIENDS":
        if requesting_node:
            return JsonResponse({"error": "Forbidden"}, status=403)
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if requesting_author != entry.author:
            entry_author_fqid = get_author_fqid(entry.author, request)
            requester_fqid = get_author_fqid(requesting_author, request)
            if not are_friends(entry_author_fqid, requester_fqid):
                return JsonResponse({"error": "Forbidden"}, status=403)
            
    if entry.content_type not in IMAGE_CONTENT_TYPES:
        return JsonResponse({"error": "Entry not found"}, status=404)
    
    if entry.content:
        try:
            image_bytes = base64.b64decode(_normalize_base64_content(entry.content))
        except Exception:
            return JsonResponse({"error": "Unable to decode entry"}, status=404)
        return HttpResponse(image_bytes, content_type=IMAGE_CONTENT_TYPES[entry.content_type])

    if entry.image_upload:
        try:
            with entry.image_upload.open("rb") as f:
                image_bytes = f.read()
            return HttpResponse(image_bytes, content_type=IMAGE_CONTENT_TYPES[entry.content_type])
        except Exception:
            pass

    return JsonResponse({"error": "Unable to decode entry"}, status=404)

@swagger_auto_schema(
    method='get',
    operation_description=(
        "List top-level comments on an entry (flat list, no threading). Paginated.\n\n"
        "**Visibility:** PUBLIC/UNLISTED — anyone. FRIENDS — only entry author, their friends, or comment authors.\n\n"
        "**Query params:** `page` (default 1), `size` (default 5)."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Comments per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={
        200: openapi.Response(
            'Paginated comments list',
            examples={"application/json": {
                "type": "comments",
                "id": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890/comments",
                "page_number": 1,
                "size": 5,
                "count": 2,
                "src": [
                    {
                        "type": "comment",
                        "id": "http://testserver/api/authors/111/commented/abc-123",
                        "author": {"type": "author", "id": "http://testserver/api/authors/222", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                        "comment": "Great post!",
                        "contentType": "text/plain",
                        "published": "2024-03-14T12:00:00.000Z",
                        "entry": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                        "web": "http://testserver/entry/a1b2c3d4-e5f6-7890-abcd-ef1234567890/"
                    }
                ]
            }}
        ),
        404: openapi.Response('Entry not found', examples={"application/json": {"error": "Entry not found"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}})
    }
)
@swagger_auto_schema(
    method='post',
    operation_description=(
        "Create a top-level comment on this entry (entry implied by URL). "
        "Body: `{\"comment\": \"...\"}` or with `type` and `contentType`. Nested replies are not supported. "
        "Same visibility, deduplication (5s), and inbox forwarding as POST /api/authors/{serial}/commented/."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['comment'],
        properties={
            'type': openapi.Schema(type=openapi.TYPE_STRING, description="If set, must be 'comment'"),
            'comment': openapi.Schema(type=openapi.TYPE_STRING),
            'contentType': openapi.Schema(type=openapi.TYPE_STRING, default='text/plain'),
        },
        example={"comment": "Great post!", "contentType": "text/plain"},
    ),
    responses={
        201: openapi.Response('Comment created'),
        200: openapi.Response('Duplicate comment within 5 seconds — existing returned'),
        400: openapi.Response('Bad request'),
        401: openapi.Response('Unauthorized'),
        403: openapi.Response('Forbidden'),
        404: openapi.Response('Entry not found'),
        500: openapi.Response('Entry has no FQID'),
    },
)
@csrf_exempt
@api_view(['GET', 'POST'])
def get_entry_comments(request, author_serial, entry_serial):
    """
    GET /api/authors/{AUTHOR_SERIAL}/entries/{ENTRY_SERIAL}/comments
    POST same path — create comment (entry implied by URL).
    For friends-only entries on GET: entry author, friends, or anyone who has commented on this entry.
    """
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    author = get_object_or_404(Author, id=author_serial)
    entry = get_object_or_404(Entry, uuid=entry_serial, author=author)

    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)

    if request.method == "POST":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if not entry.fqid:
            return JsonResponse({"error": "Entry has no FQID"}, status=500)
        if entry.visibility == "FRIENDS":
            entry_author_fqid = get_author_fqid(entry.author, request)
            requester_fqid = get_author_fqid(requesting_author, request)
            if requesting_author != entry.author and not are_friends(requester_fqid, entry_author_fqid):
                return JsonResponse({"error": "Forbidden"}, status=403)
        data = request.data
        if not isinstance(data, dict):
            return JsonResponse({"error": "Invalid request body"}, status=400)
        if data.get("parent") or data.get("inReplyTo"):
            return JsonResponse({"error": "Nested replies are not supported"}, status=400)
        if data.get("type") is not None and str(data.get("type")).lower() != "comment":
            return JsonResponse({"error": "Expected type 'comment'"}, status=400)
        comment_text = (data.get("comment") or "").strip()
        if not comment_text:
            return JsonResponse({"error": "Missing comment field"}, status=400)
        if len(comment_text) > 2000:
            return JsonResponse({"error": "Comment too long (max 2000 characters)"}, status=400)
        content_type = data.get("contentType", Comment.TEXT_PLAIN)
        valid_content_types = [c[0] for c in Comment.CONTENT_TYPES]
        if content_type not in valid_content_types:
            return JsonResponse({"error": f"Invalid contentType. Must be one of: {valid_content_types}"}, status=400)
        recent = Comment.objects.filter(
            author=requesting_author,
            comment=comment_text,
            entry=entry,
            published__gte=timezone.now() - timezone.timedelta(seconds=5),
        ).first()
        if recent:
            return JsonResponse(serialize_comment(recent, request), status=200)
        comment = Comment.objects.create(
            author=requesting_author,
            entry=entry,
            comment=comment_text,
            contentType=content_type,
        )
        forward_comment_to_inbox(comment, entry, request)
        return JsonResponse(serialize_comment(comment, request), status=201)

    if not (requesting_author or requesting_node):
        return JsonResponse({"error": "Unauthorized"}, status=401)

    if entry.visibility == "FRIENDS":
        if requesting_node:
            return JsonResponse({"error": "Forbidden"}, status=403)
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        all_for_entry = Comment.objects.filter(entry=entry)
        if not can_access_friends_only_comments(requesting_author, entry, all_for_entry, request):
            return JsonResponse({"error": "Forbidden"}, status=403)

    if not entry.fqid:
        return JsonResponse({"error": "Entry has no FQID"}, status=500)
    
    comments = Comment.objects.filter(entry=entry).order_by("-published")
    
    try:
        page_number = int(request.GET.get("page", 1))
    except (TypeError, ValueError):
        page_number = 1

    try:
        page_size = int(request.GET.get("size", 5))
    except (TypeError, ValueError):
        page_size = 5

    paginator = Paginator(comments, page_size)

    try:
        page_obj = paginator.page(page_number)
    except PageNotAnInteger:
        page_obj = paginator.page(1)
    except EmptyPage:
        page_obj = paginator.page(paginator.num_pages)

    ef = get_entry_fqid(entry, request)
    entry_web = _entry_web_permalink(entry, request)
    comments_id = f"{_normalize_fqid_url(ef)}/comments"

    return JsonResponse({
        "type": "comments",
        "web": entry_web,
        "id": comments_id,
        "page_number": page_obj.number,
        "size": page_size,
        "count": paginator.count,
        "src": [serialize_comment(c, request) for c in page_obj.object_list],
    })

@swagger_auto_schema(
    method='get',
    operation_description=(
        "List comments on an entry by its FQID. Use when you have the full entry URL (e.g. from a remote node or stream).\n\n"
        "**Visibility:** Same as GET by author/entry — FRIENDS entries require you to be the author, a friend, or a comment author.\n\n"
        "**FQID format:** URL-encoded, e.g. `http%3A%2F%2Fnode%2Fapi%2Fauthors%2F111%2Fentries%2Fuuid`"
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Comments per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={
        200: openapi.Response(
            'Paginated comments list',
            examples={"application/json": {
                "type": "comments",
                "id": "http://testserver/api/entries/{entry_fqid}/comments",
                "page_number": 1,
                "size": 5,
                "count": 2,
                "src": [
                    {
                        "type": "comment",
                        "id": "http://testserver/api/authors/222/commented/abc-123",
                        "author": {"type": "author", "id": "http://testserver/api/authors/222", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                        "comment": "Great post!",
                        "contentType": "text/plain",
                        "published": "2024-03-14T12:00:00.000Z",
                        "entry": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                        "web": "http://testserver/entry/a1b2c3d4-e5f6-7890-abcd-ef1234567890/"
                    }
                ]
            }}
        ),
        404: openapi.Response('Entry not found', examples={"application/json": {"error": "Entry not found"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}})
    }
)
@api_view(['GET'])
def get_entry_comments_by_fqid(request, entry_fqid):
    """
    GET /api/entries/{ENTRY_FQID}/comments
    For friends-only entries: only visible to entry author, friends, or comment authors.
    """

    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    if not (requesting_author or requesting_node):
        return JsonResponse({"error": "Unauthorized"}, status=401)

    fqid = unquote(str(entry_fqid or "")).strip().rstrip("/")
    entry = _resolve_entry_from_fqid(fqid, request)

    if not entry or entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)

    if entry.visibility == "FRIENDS":
        if requesting_node:
            return JsonResponse({"error": "Forbidden"}, status=403)
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        all_for_entry = Comment.objects.filter(entry=entry)
        if not can_access_friends_only_comments(requesting_author, entry, all_for_entry, request):
            return JsonResponse({"error": "Forbidden"}, status=403)

    if not entry.fqid:
        return JsonResponse({"error": "Entry has no FQID"}, status=500)

    try:
        page_number = int(request.GET.get("page", 1))
    except (TypeError, ValueError):
        page_number = 1

    try:
        page_size = int(request.GET.get("size", 5))
    except (TypeError, ValueError):
        page_size = 5

    comments = Comment.objects.filter(entry=entry).order_by("-published")
    paginator = Paginator(comments, page_size)

    try:
        page_obj = paginator.page(page_number)
    except PageNotAnInteger:
        page_obj = paginator.page(1)
    except EmptyPage:
        page_obj = paginator.page(paginator.num_pages)

    ef = get_entry_fqid(entry, request)
    entry_web = _entry_web_permalink(entry, request)
    comments_id = f"{_normalize_fqid_url(ef)}/comments"

    return JsonResponse({
        "type": "comments",
        "web": entry_web,
        "id": comments_id,
        "page_number": page_obj.number,
        "size": page_size,
        "count": paginator.count,
        "src": [serialize_comment(c, request) for c in page_obj.object_list],
    })
    
@swagger_auto_schema(
    method='get',
    operation_description=(
        "Fetch a single comment by its FQID. Respects entry visibility (FRIENDS: author, friends, or comment authors only)."
    ),
    responses={
        200: openapi.Response(
            'Comment object (includes likes collection when applicable)',
            examples={"application/json": {
                "type": "comment",
                "id": "http://testserver/api/authors/222/commented/abc-123",
                "author": {"type": "author", "id": "http://testserver/api/authors/222", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                "comment": "Nice post!",
                "contentType": "text/plain",
                "published": "2024-03-14T12:00:00.000Z",
                "entry": "http://testserver/api/authors/111/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "web": "http://testserver/entry/a1b2c3d4-e5f6-7890-abcd-ef1234567890/",
                "likes": {"type": "likes", "id": "http://.../likes", "page_number": 1, "size": 50, "count": 0, "src": []}
            }}
        ),
        404: openapi.Response('Comment or entry not found', examples={"application/json": {"error": "Comment not found"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}}),
        400: openapi.Response('Invalid comment ID', examples={"application/json": {"error": "Invalid comment ID"}})
    }
)
@swagger_auto_schema(
    method='delete',
    operation_description=(
        "Delete a comment. Only the comment author may delete. "
        "Notifies the entry author's inbox (local or remote) with a `type: delete` activity for federation."
    ),
    responses={
        200: openapi.Response('Deleted', examples={"application/json": {"message": "Comment deleted"}}),
        401: openapi.Response('Unauthorized'),
        403: openapi.Response('Forbidden'),
        404: openapi.Response('Not found'),
    },
)
@csrf_exempt
@api_view(['GET', 'DELETE'])
def get_single_comment(request, author_serial, entry_serial, comment_fqid_encoded):
    """GET or DELETE /api/authors/.../entries/.../comments/{COMMENT_FQID}."""

    author = get_object_or_404(Author, id=author_serial)
    entry = get_object_or_404(Entry, uuid=entry_serial, author=author)

    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)

    fqid = unquote(str(comment_fqid_encoded or "")).strip().rstrip("/")
    comment = Comment.objects.filter(fqid=fqid).first()

    if not comment:
        return JsonResponse({"error": "Comment not found"}, status=404)

    if not entry.fqid or comment.entry_id != entry.fqid:
        return JsonResponse({"error": "Comment not found"}, status=404)

    if request.method == "DELETE":
        requesting_author = get_authenticated_author(request)
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if comment.author.id != requesting_author.id:
            return JsonResponse({"error": "Forbidden"}, status=403)
        forward_comment_delete_to_inbox(comment, request)
        caliases = _comment_like_object_fqid_aliases(comment, request)
        if caliases:
            Like.objects.filter(object_fqid__in=caliases).delete()
        else:
            Like.objects.filter(object_fqid=comment.fqid).delete()
        comment.delete()
        return JsonResponse({"message": "Comment deleted"}, status=200)

    return _json_response_readable_comment(request, comment)


@api_view(['GET'])
def get_single_comment_by_commented_serial(request, author_serial, comment_serial):
    """GET /api/authors/{AUTHOR_SERIAL}/commented/{COMMENT_SERIAL}"""
    author = get_object_or_404(Author, id=author_serial)
    comment = _resolve_comment_for_author(author, comment_serial)
    if not comment:
        return JsonResponse({"error": "Comment not found"}, status=404)
    return _json_response_readable_comment(request, comment)


@api_view(['GET'])
def get_comment_by_global_fqid(request, comment_fqid):
    """GET /api/commented/{COMMENT_FQID}"""
    raw = unquote(str(comment_fqid or "")).strip().rstrip("/")
    if not raw:
        return JsonResponse({"error": "Invalid comment ID"}, status=400)
    comment = Comment.objects.filter(fqid=raw).first()
    if not comment:
        return JsonResponse({"error": "Comment not found"}, status=404)
    return _json_response_readable_comment(request, comment)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "List all comments made by an author across entries. For remote callers, only comments on PUBLIC or UNLISTED entries are included."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Comments per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={
        200: openapi.Response(
            'Paginated comments by author',
            examples={"application/json": {
                "type": "comments",
                "id": "http://testserver/api/authors/111/commented",
                "page_number": 1,
                "size": 5,
                "count": 3,
                "src": [
                    {
                        "type": "comment",
                        "id": "http://testserver/api/authors/111/commented/xyz-456",
                        "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                        "comment": "Great post!",
                        "contentType": "text/plain",
                        "published": "2024-03-14T11:00:00.000Z",
                        "entry": "http://testserver/api/authors/222/entries/uuid",
                        "web": "http://testserver/entry/uuid/",
                        "likes": {"type": "likes", "id": "http://testserver/api/authors/111/commented/xyz-456/likes", "page_number": 1, "size": 50, "count": 0, "src": []}
                    }
                ]
            }}
        ),
        404: openapi.Response('Author not found', examples={"application/json": {"error": "Author not found"}})
    }
)
@swagger_auto_schema(
    method='post',
    operation_description=(
        "Create a comment on an entry or reply to another comment.\n\n"
        "**Authentication:** Required. Use HTTP Basic Auth or session.\n\n"
        "**Visibility rules:** PUBLIC/UNLISTED entries — anyone can comment. FRIENDS entries — only friends of the post author.\n\n"
        "**Body:** `entry` (entry FQID) is required. Nested replies (`parent` / `inReplyTo`) are rejected.\n\n"
        "**contentType:** Must be `text/plain` or `text/markdown`. Max 2000 characters."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['type', 'comment'],
        properties={
            'type': openapi.Schema(type=openapi.TYPE_STRING, default='comment'),
            'entry': openapi.Schema(type=openapi.TYPE_STRING, description='Entry FQID'),
            'comment': openapi.Schema(type=openapi.TYPE_STRING),
            'contentType': openapi.Schema(type=openapi.TYPE_STRING, default='text/plain'),
        },
        example={
            "type": "comment",
            "entry": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "comment": "Great post! Really enjoyed reading this.",
            "contentType": "text/plain"
        }
    ),
    responses={
        201: openapi.Response(
            'Comment created and returned',
            examples={"application/json": {
                "type": "comment",
                "id": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/commented/abc123",
                "author": {"type": "author", "id": "http://testserver/api/authors/111", "host": "http://testserver/api/", "displayName": "Alice", "profileImage": "https://example.com/avatar.png", "web": "http://testserver/authors/alice"},
                "comment": "Great post! Really enjoyed reading this.",
                "contentType": "text/plain",
                "published": "2024-03-14T12:00:00.000Z",
                "entry": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/entries/a1b2c3d4-e5f6-7890-abcd-ef1234567890",
                "web": "http://testserver/entry/a1b2c3d4-e5f6-7890-abcd-ef1234567890/",
                "likes": {"type": "likes", "id": "http://testserver/api/authors/97090680-8d71-44ee-b9ac-090f6286b45a/commented/abc123/likes", "page_number": 1, "size": 50, "count": 0, "src": []}
            }}
        ),
        200: openapi.Response('Duplicate comment — returns existing comment (same author, text, entry within 5 seconds)'),
        400: openapi.Response('Bad request', examples={"application/json": {"error": "comment is required"}}),
        401: openapi.Response('Unauthorized', examples={"application/json": {"error": "Authentication required"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Forbidden"}}),
        404: openapi.Response('Not found', examples={"application/json": {"error": "Entry not found"}})
    }
)
@csrf_exempt
@api_view(['GET', 'POST'])
def create_comment(request, author_serial):
    """
    POST /api/authors/{AUTHOR_SERIAL}/commented - Create a comment.
    GET /api/authors/{AUTHOR_SERIAL}/commented - List comments by that author.
    """
    requesting_author = get_authenticated_author(request)
    requesting_node = get_authenticated_node(request)

    if not (requesting_author or requesting_node):
        return JsonResponse({"error": "Unauthorized"}, status=401)

    author = get_object_or_404(Author, id=author_serial)

    if request.method == "GET":
        comments = Comment.objects.filter(author=author).order_by("-published")

        if requesting_node:
            comments = comments.filter(entry__visibility__in=["PUBLIC", "UNLISTED"])

        try:
            page_number = int(request.GET.get("page", 1))
        except (TypeError, ValueError):
            page_number = 1

        try:
            page_size = int(request.GET.get("size", 5))
        except (TypeError, ValueError):
            page_size = 5

        paginator = Paginator(comments, page_size)

        try:
            page_obj = paginator.page(page_number)
        except PageNotAnInteger:
            page_obj = paginator.page(1)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)

        return JsonResponse({
            "type": "comments",
            "page_number": page_obj.number,
            "size": page_size,
            "count": paginator.count,
            "src": [serialize_comment(c, request) for c in page_obj.object_list],
        })
    
    elif request.method == "POST":
        if not requesting_author:
            return JsonResponse({"error": "Unauthorized"}, status=401)
        if requesting_author != author:
            return JsonResponse({"error": "Forbidden"}, status=403)

        data = request.data
        if not isinstance(data, dict):
            return JsonResponse({"error": "Invalid request body"}, status=400)
        
        if data.get("type") is not None and str(data.get("type")).lower() != "comment":
            return JsonResponse({"error": "Expected type 'comment'"}, status=400)

        if data.get("parent") or data.get("inReplyTo"):
            return JsonResponse({"error": "Nested replies are not supported"}, status=400)

        entry_fqid = unquote(str(data.get("entry") or "")).strip().rstrip("/")
        if not entry_fqid:
            return JsonResponse({"error": "Missing entry field"}, status=400)

        entry = _resolve_entry_from_fqid(entry_fqid, request)
        if not entry or entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)

        comment_text = (data.get("comment") or "").strip()
        if not comment_text:
            return JsonResponse({"error": "Missing comment field"}, status=400)
        if len(comment_text) > 2000:
            return JsonResponse({"error": "Comment too long (max 2000 characters)"}, status=400)

        content_type = data.get("contentType", Comment.TEXT_PLAIN)
        valid_content_types = [c[0] for c in Comment.CONTENT_TYPES]
        if content_type not in valid_content_types:
            return JsonResponse({"error": f"Invalid contentType. Must be one of: {valid_content_types}"}, status=400)

        if entry.visibility == "FRIENDS":
            author_fqid = get_author_fqid(author, request)
            entry_author_fqid = get_author_fqid(entry.author, request)
            if author != entry.author and not are_friends(author_fqid, entry_author_fqid):
                return JsonResponse({"error": "Forbidden"}, status=403)

        recent = Comment.objects.filter(
            author=author,
            comment=comment_text,
            entry=entry,
            published__gte=timezone.now() - timezone.timedelta(seconds=5)
        ).first()

        if recent:
            return JsonResponse(serialize_comment(recent, request), status=200)
        
        comment = Comment.objects.create(
            author=author,
            entry=entry,
            comment=comment_text,
            contentType=content_type,
        )

        if not comment.fqid:
            logger.warning(f"Comment {comment.uuid} has no FQID - author host may not be set")

        forward_comment_to_inbox(comment, entry, request)
        
        return JsonResponse(serialize_comment(comment, request), status=201)