"""
API views for CMPUT 404 SocialDistribution specification.
Implements comment endpoints, inbox, and stream/entries with visibility rules.
"""
import json, base64, uuid, requests, logging
from rest_framework.permissions import AllowAny
from datetime import datetime
from urllib.parse import urlparse
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.contrib.auth import authenticate
from django.utils import timezone
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from .models import Author, Entry, Comment, Like, Follow, Node, FollowRequest, FollowRequest2
from urllib.parse import unquote
from rest_framework.decorators import api_view, permission_classes
from drf_yasg.utils import swagger_auto_schema
from drf_yasg import openapi
from app.federation import (
    post_to_remote_inbox,
    get_node_for_host,
    get_remote_author,
    try_push_entry_to_remote_followers,
)

logger = logging.getLogger(__name__)

def get_authenticated_author(request):
    """
    Get authenticated author from request (basic auth or session)
    Return: Author or None
    """

    # Session
    if request.user.is_authenticated and hasattr(request.user, 'author') and request.user.author and request.user.author.is_approved:
        return request.user.author

    # Basic auth
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Basic "):
        return None
    
    try:
        encoded = auth_header.split(" ", 1)[1].strip()
        decoded = base64.b64decode(encoded).decode("utf-8")
        username, password = decoded.split(":", 1)
    except Exception:
        return None

    user = authenticate(username=username, password=password)
    if user and hasattr(user, 'author') and user.author and hasattr(user.author, "is_approved") and user.author.is_approved:
        request.user = user
        return user.author

    return None

def get_authenticated_node(request):
    """
    Get authenticated node from request (basic auth)
    Return: Node or None
    """
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Basic "):
        return None

    try:
        encoded = auth_header.split(" ", 1)[1].strip()
        decoded = base64.b64decode(encoded).decode("utf-8")
        username, password = decoded.split(":", 1)
    except Exception:
        return None

    # check for active node with matching username and valid password 
    # login is denied if there's no node with that username, node is disabled, or password is incorrect
    node = Node.objects.filter(username=username, is_active=True).first()
    if not node:
        return None

    if node and node.verify_password(password):
        return node
    
    return None


def get_base_url(request):
    """Get the base URL for constructing FQIDs"""
    scheme = request.scheme
    host = request.get_host()
    return f"{scheme}://{host}"


def get_author_fqid(author, request):
    """Get FQID for an author"""
    if author.fqid:
        return author.fqid
    base_url = get_base_url(request)
    return f"{base_url}/api/authors/{author.id}"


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


def get_comment_fqid(comment, request):
    """Get FQID for a comment"""
    return comment.id  # Already stored as FQID


def _extract_uuid_from_fqid(fqid, collection_names):
    """Extract a UUID segment that follows one of the given collection names in a URL path."""
    if not fqid:
        return None
    try:
        path_parts = urlparse(str(fqid)).path.rstrip("/").split("/")
    except Exception:
        return None
    for idx, part in enumerate(path_parts):
        if part in collection_names and idx + 1 < len(path_parts):
            candidate = path_parts[idx + 1]
            try:
                return str(uuid.UUID(candidate))
            except (ValueError, TypeError, AttributeError):
                continue
    return None


def _resolve_entry_from_fqid(entry_fqid, request):
    """
    - Resolve an entry by FQID - FQID-first lookup.
    - Now enforces FQID-based resolution.
    - For entries in our database: query by stored FQID
    - For local URLs without FQID in DB: only query if we have BOTH author_id + entry_uuid
    - Never fallback to UUID-only (prevents UUID collision attacks)
    - Remote entries not in DB: return None (caller should fetch from remote node if needed)
    """
    if not entry_fqid:
        return None

    canonical = str(entry_fqid).strip()
    if not canonical:
        return None
    canonical = canonical.rstrip("/")

    # PRIMARY LOOKUP: Query by FQID (the proper architectural approach)
    by_fqid = Entry.objects.filter(fqid=canonical).first()
    if by_fqid:
        return by_fqid

    # Only continue if this is a local URL (remote entries must already be in DB)
    if not is_local_url(canonical, request):
        # Remote entry not in database - return None
        # (Callers should handle this by fetching from remote node or returning 404)
        return None

    # FALLBACK (Local URLs only): Extract author_uuid AND entry_uuid for safer lookup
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
    except (Author.DoesNotExist, ValidationError, ValueError):
        pass

    # PRIMARY LOOKUP: Query by FQID
    by_fqid = Author.objects.filter(fqid=identifier).first()
    if by_fqid:
        return by_fqid

    # FALLBACK: For local URLs, extract UUID from path
    if is_local_url(identifier, request):
        local_author_uuid = _extract_uuid_from_fqid(identifier, {"authors"})
        if local_author_uuid:
            return Author.objects.filter(id=local_author_uuid).first()

    # If we get here, author not found - return None
    # (Callers should handle by fetching from remote or returning 404)
    return None


def serialize_follow_request(requester, requestee):
    # requester and requestee are the author json objects already
    return {
        "type": "follow",
        "summary": "actor wants to follow object",
        "actor": requester,
        "object": requestee
    }

def serialize_author(author, request, for_remote=False):
    """
    Serialize author to API format.
    for_remote: when True, convert relative URLs (e.g. /media/...) to absolute so remote nodes can fetch them.
    """
    base_url = get_base_url(request)
    fqid = author.fqid or f"{base_url}/api/authors/{author.id}"
    web = author.web or f"{base_url}/authors/{author.id}"
    host = author.host or f"{base_url}/api/"

    profile_image = author.profile_image
    if for_remote and profile_image and profile_image.startswith("/"):
        profile_image = request.build_absolute_uri(profile_image)

    return {
        "type": "author",
        "id": fqid,
        "host": host,
        "displayName": author.display_name or author.username,
        "github": author.github,
        "profileImage": profile_image,
        "web": web,
    }


def serialize_entry(entry, request, for_remote=False):
    """
    Serialize entry to API format.
    for_remote: when True, ensures images are embedded for federation (remote nodes cannot fetch relative URLs).
    """
    # Determine effective content type: if we have image_upload, treat as image when pushing to remote
    content_type = entry.content_type
    has_primary_image = bool(entry.image_upload)

    data = {
        "type": "entry",
        "id": get_entry_fqid(entry, request),
        "title": entry.title,
        "description": entry.description,
        "contentType": content_type,
        "author": serialize_author(entry.author, request, for_remote=for_remote),
        "published": entry.published.isoformat(),
        "visibility": entry.visibility
    }

    # Primary image: embed as base64 when we have image_upload (regardless of content_type for remote)
    if has_primary_image:
        try:
            with entry.image_upload.open("rb") as f:
                raw = f.read()
            encoded = base64.b64encode(raw).decode("utf-8")
            data["content"] = encoded
            if for_remote or content_type in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG):
                data["contentType"] = Entry.IMAGE_PNG if (entry.image_upload.name or "").lower().endswith(".png") else Entry.IMAGE_JPEG
        except Exception:
            data["content"] = entry.content or ""
    else:
        data["content"] = entry.content or ""

    # Additional images (EntryImage) for remote: include as base64 array
    if for_remote:
        extra_images = []
        for ei in entry.entry_images.order_by("order"):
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

    return data


def _build_likes_response(object_fqid, request, page=1, size=50, collection_web=None):
    """Build likes object for an entry or comment. Optional collection_web for alternate-API compat (HTML permalink)."""
    base_url = get_base_url(request)
    likes = Like.objects.filter(object=object_fqid).order_by('-published')
    paginator = Paginator(likes, size)
    try:
        page_obj = paginator.page(page)
    except (PageNotAnInteger, EmptyPage):
        page_obj = paginator.page(1)
    
    # Generate the likes collection ID based on the object being liked
    # If it's an entry: {host}/api/authors/{author}/entries/{entry}/likes
    # If it's a comment: {host}/api/authors/{author}/entries/{entry}/comments/{comment}/likes
    likes_id = f"{object_fqid}/likes" if object_fqid else f"{base_url}/likes"
    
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
    if like.author_id:
        try:
            author_obj = serialize_author(Author.objects.get(id=like.author_id), request)
        except Author.DoesNotExist:
            author_obj = {"type": "author", "id": like.author_fqid or str(like.author_id)}
    elif like.author_object:
        author_obj = like.author_object
    else:
        author_obj = {"type": "author", "id": like.author_fqid or ""}
    return {
        "type": "like",
        "author": author_obj,
        "published": like.published.isoformat(),
        "id": like.id,
        "object": like.object
    }


def serialize_comment(comment, request, include_likes=True):
    """Serialize comment to API format with optional nested likes."""
    if comment.author_id:
        author_obj = serialize_author(Author.objects.get(id=comment.author_id), request)
    elif comment.author_object:
        author_obj = comment.author_object
    else:
        author_obj = {"type": "author", "id": comment.author_fqid or ""}
    base_url = get_base_url(request)
    web = f"{base_url}/entry/{comment.entry_local.uuid}/" if comment.entry_local else (base_url + "/")
    result = {
        "type": "comment",
        "author": author_obj,
        "comment": comment.comment,
        "contentType": comment.contentType,
        "published": comment.published.isoformat(),
        "id": comment.id,
        "entry": comment.entry_fqid,
        "web": web
    }
    if comment.parent_id:
        result["parent"] = comment.parent_id
    if include_likes:
        result["likes"] = _build_likes_response(comment.id, request, page=1, size=50)
    return result

def get_requesting_author(request):
    """Get the author making the request (for access control). Uses session auth."""
    if request.user.is_authenticated and hasattr(request.user, 'author') and request.user.author:
        return request.user.author
    return None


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
    if requester.id in set(comments_qs.values_list('author_id', flat=True)):
        return True
    if req_fqid in set(c for c in comments_qs.values_list('author_fqid', flat=True) if c):
        return True
    return False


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
            if local_recipient:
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
    if not object_fqid or not isinstance(object_fqid, str) or "/entries/" not in object_fqid:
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


def _target_author_fqids_for_existing_like(existing, request):
    """Authors whose inboxes should receive an unlike (same set as like fanout targets)."""
    object_fqid = existing.object or ""
    comment = existing.object_comment_ref
    entry = existing.object_entry_ref
    target_author_fqids = set()
    if comment is None:
        comment = Comment.objects.filter(id=object_fqid).first()
    if comment:
        target_author = Author.objects.filter(id=comment.author_id).first() if comment.author_id else None
        if not target_author and comment.author_fqid:
            aid = _extract_uuid_from_fqid(comment.author_fqid, {"authors"})
            if aid:
                target_author = Author.objects.filter(id=aid).first()
        if target_author:
            target_author_fqids.add(get_author_fqid(target_author, request))
        elif comment.author_fqid:
            target_author_fqids.add(comment.author_fqid)
        if comment.entry_local and comment.entry_local.author:
            target_author_fqids.add(get_author_fqid(comment.entry_local.author, request))
    elif entry:
        target_author_fqids.add(get_author_fqid(entry.author, request))
    else:
        entry = _resolve_entry_from_fqid(object_fqid, request)
        if entry:
            target_author_fqids.add(get_author_fqid(entry.author, request))
        else:
            derived = _author_fqid_from_entry_object_fqid(object_fqid)
            if derived:
                target_author_fqids.add(derived)
    return target_author_fqids


def _fanout_unlike_to_recipients(unlike_obj, recipient_author_fqids, request):
    """Best-effort delivery of unlike to local/remote recipient inboxes (mirrors like fanout)."""
    if not recipient_author_fqids:
        return
    for recipient_fqid in recipient_author_fqids:
        if not recipient_fqid:
            continue
        try:
            local_recipient = Author.objects.filter(fqid=recipient_fqid).first()
            if local_recipient:
                handle_inbox_unlike(local_recipient, unlike_obj, request)
                continue
            parsed = urlparse(str(recipient_fqid))
            if not parsed.scheme or not parsed.netloc:
                logger.warning("Skipping unlike fanout for malformed recipient FQID: %s", recipient_fqid)
                continue
            remote_author_id = _extract_author_id_from_fqid(recipient_fqid)
            if not remote_author_id:
                logger.warning("Skipping unlike fanout; cannot parse author id from %s", recipient_fqid)
                continue
            node = get_node_for_host(f"{parsed.scheme}://{parsed.netloc}/api/")
            if not node:
                logger.warning("Skipping unlike fanout; no node configured for %s", recipient_fqid)
                continue
            inbox_url = f"{parsed.scheme}://{parsed.netloc}/api/authors/{remote_author_id}/inbox"
            post_to_remote_inbox(node, inbox_url, unlike_obj)
        except Exception:
            logger.exception("Unexpected unlike fanout error for recipient %s", recipient_fqid)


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


def forward_to_inbox(comment_obj, target_author_fqid, request):
    """Forward comment to remote author's inbox using Node credentials."""
    try:
        parsed = urlparse(target_author_fqid)
        if not parsed.scheme or not parsed.netloc:
            return False
        base = f"{parsed.scheme}://{parsed.netloc}"
        node_base = f"{base}/api/"
        node = get_node_for_host(node_base)
        if not node:
            return False
        author_id = _extract_author_id_from_fqid(target_author_fqid)
        if not author_id:
            return False
        inbox_url = f"{base}/api/authors/{author_id}/inbox"
        return post_to_remote_inbox(node, inbox_url, comment_obj)
    except Exception as e:
        logger.warning("Error forwarding comment to inbox: %s", e)
        return False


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
        "**Top-level comment:** Provide `entry` (entry FQID). **Reply:** Provide `parent` (parent comment FQID). `inReplyTo` is also accepted as an alias for `parent`.\n\n"
        "**contentType:** Must be `text/plain` or `text/markdown`. Max 2000 characters."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['type', 'comment'],
        properties={
            'type': openapi.Schema(type=openapi.TYPE_STRING, default='comment'),
            'entry': openapi.Schema(type=openapi.TYPE_STRING, description='Entry FQID (for top-level)'),
            'parent': openapi.Schema(type=openapi.TYPE_STRING, description='Parent comment FQID (for replies)'),
            'inReplyTo': openapi.Schema(type=openapi.TYPE_STRING, description='Alias for parent comment FQID (for replies)'),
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
    if request.method == 'GET':
        return _get_author_commented_response(request, author_serial)
    try:
        # Use request.data for DRF Request (avoids "cannot access body after reading" error)
        data = request.data if hasattr(request, 'data') else json.loads(request.body)
        if not isinstance(data, dict):
            data = dict(data) if data else {}
        
        # Validate required fields
        if data.get("type") != "comment":
            return JsonResponse({"error": "type must be 'comment'"}, status=400)
        
        entry_fqid = (data.get("entry") or "").strip() or None
        parent_fqid = (data.get("parent") or data.get("inReplyTo") or "").strip() or None
        comment_text = data.get("comment")
        content_type = data.get("contentType", "text/plain")

        if comment_text is None or (isinstance(comment_text, str) and not comment_text.strip()):
            return JsonResponse({"error": "comment is required"}, status=400)
        comment_text = str(comment_text).strip()
        if len(comment_text) > 2000:
            return JsonResponse({"error": "comment is too long (max 2000 characters)"}, status=400)
        if not entry_fqid and not parent_fqid:
            return JsonResponse({"error": "entry or parent is required"}, status=400)
        
        if content_type not in [Comment.TEXT_PLAIN, Comment.TEXT_MARKDOWN]:
            return JsonResponse({"error": "contentType must be 'text/plain' or 'text/markdown'"}, status=400)
        
        # Get authenticated author
        author = get_authenticated_author(request)
        if not author:
            return JsonResponse({"error": "Authentication required"}, status=401)
        
        parent_comment = None
        if parent_fqid:
            if not isinstance(parent_fqid, str) or len(parent_fqid) > 500:
                return JsonResponse({"error": "Invalid parent comment ID"}, status=400)
            parent_comment = Comment.objects.filter(id=parent_fqid).first()
            if not parent_comment:
                return JsonResponse({"error": "Parent comment not found"}, status=404)
            entry_fqid = parent_comment.entry_fqid
            entry = parent_comment.entry_local
        
        # Find the entry (when not replying to a comment)
        if not parent_comment:
            entry = None
        if not entry and entry_fqid:
            entry = _resolve_entry_from_fqid(entry_fqid, request)
            if is_local_url(entry_fqid, request) and not entry:
                return JsonResponse({"error": "Entry not found"}, status=404)
        
        # Check visibility rules
        if entry:
            if entry.visibility == "DELETED":
                return JsonResponse({"error": "Entry not found"}, status=404)
            
            # Visibility rules for commenting:
            # - PUBLIC → anyone can comment
            # - UNLISTED → anyone with link can comment (if they have FQID, they can comment)
            # - FRIENDS → only friends can comment
            if entry.visibility == "FRIENDS":
                if entry.author.id != author.id and not are_friends(
                    entry.author.fqid or get_author_fqid(entry.author, request),
                    author.fqid or get_author_fqid(author, request)
                ):
                    return JsonResponse({"error": "Forbidden"}, status=403)
        else:
            # Remote entry - we can't check visibility locally
            # Allow the comment and let the remote node validate
            pass
        
        # Prevent duplicate comments (e.g. from double-submit)
        recent = Comment.objects.filter(
            author_id=author.id,
            comment=comment_text,
            entry_fqid=entry_fqid,
            parent_id=(parent_comment.id if parent_comment else None),
            published__gte=timezone.now() - timezone.timedelta(seconds=5)
        ).first()
        if recent:
            return JsonResponse(serialize_comment(recent, request), status=200)

        # Generate comment FQID in the proper format: host/api/authors/{author}/commented/{uuid}
        # This follows the spec pattern where comments are created via /api/authors/{author}/commented endpoint
        import uuid as uuid_lib
        comment_uuid = str(uuid_lib.uuid4())
        
        if entry and entry.author:
            # Local entry - use entry author's host
            if entry.author.host:
                base = entry.author.host.rstrip("/") + "/"
            else:
                base = get_base_url(request) + "/"
            comment_fqid = f"{base}authors/{entry.author.id}/commented/{comment_uuid}"
        else:
            # Remote entry - use this node's base URL
            # (We still generate a FQID, but this node isn't authoritative for this comment)
            base_url = get_base_url(request)
            comment_fqid = f"{base_url}/api/authors/{author.id}/commented/{comment_uuid}"
        
        # Create comment
        comment = Comment.objects.create(
            id=comment_fqid,
            author_id=author.id,
            author_fqid=get_author_fqid(author, request),
            entry_fqid=entry_fqid,
            entry_fqid_ref=entry if entry and entry.fqid else None,
            entry_local=entry if entry else None,
            parent=parent_comment,
            comment=comment_text,
            contentType=content_type,
            published=timezone.now()
        )
        
        # Serialize comment for forwarding
        comment_obj = serialize_comment(comment, request)
        
        # Forward to entry author's inbox if entry is local
        if entry:
            entry_author_fqid = get_author_fqid(entry.author, request)
            if entry.author.id != author.id:  # Don't forward to self
                if is_local_url(entry_author_fqid, request):
                    # Local author - add to inbox directly
                    handle_inbox_comment(entry.author, comment_obj, request)
                else:
                    # Remote author - forward via HTTP
                    forward_to_inbox(comment_obj, entry_author_fqid, request)
        else:
            # Remote entry - forward to remote node
            # Extract author FQID from entry FQID or make request
            # For now, we'll need the entry author info
            pass
        
        return JsonResponse(comment_obj, status=201)
    
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


def handle_inbox_comment(author, comment_obj, request):
    """Handle incoming comment in inbox"""
    comment_id = comment_obj.get("id")
    entry_fqid = comment_obj.get("entry")
    
    # Check if comment already exists (prevent duplicates)
    if Comment.objects.filter(id=comment_id).exists():
        return  # Already processed
    
    # Validate entry exists
    entry = None
    entry = _resolve_entry_from_fqid(entry_fqid, request)
    
    if not entry or entry.visibility == "DELETED":
        return

    author_obj = comment_obj.get("author", {})
    # Friends-only: only accept comments from friends of entry author
    if entry.visibility == "FRIENDS":
        comment_author_fqid = author_obj.get("id") if isinstance(author_obj, dict) else None
        if not comment_author_fqid:
            return
        entry_author_fqid = entry.author.fqid or get_author_fqid(entry.author, request)
        if not are_friends(entry_author_fqid, comment_author_fqid):
            return
    
    # Parse published timestamp
    published_str = comment_obj.get("published")
    try:
        if published_str.endswith('Z'):
            published_str = published_str.replace('Z', '+00:00')
        published_dt = datetime.fromisoformat(published_str)
        if published_dt.tzinfo is None:
            published_dt = timezone.make_aware(published_dt)
    except (ValueError, AttributeError):
        published_dt = timezone.now()
    
    parent = None
    parent_fqid = comment_obj.get("parent") or comment_obj.get("inReplyTo")
    if parent_fqid:
        parent = Comment.objects.filter(id=parent_fqid).first()
    
    Comment.objects.create(
        id=comment_id,
        author_fqid=author_obj.get("id"),
        author_object=author_obj,
        entry_fqid=entry_fqid,
        entry_fqid_ref=entry if entry and entry.fqid else None,
        entry_local=entry if entry else None,
        parent=parent,
        comment=comment_obj.get("comment"),
        contentType=comment_obj.get("contentType", "text/plain"),
        published=published_dt
    )

def _inbox_entry_authors_match(entry, author_fqid):
    """Ensure inbox payload author matches stored entry (prevent spoofed updates/deletes)."""
    ef = (entry.author.fqid or "").rstrip("/")
    af = (author_fqid or "").rstrip("/")
    return bool(ef) and bool(af) and ef == af


def _published_dt_from_inbox(entry_obj):
    published_str = entry_obj.get("published", "")
    try:
        if published_str and published_str.endswith("Z"):
            published_str = published_str.replace("Z", "+00:00")
        published_dt = datetime.fromisoformat(published_str) if published_str else timezone.now()
        if published_dt.tzinfo is None:
            published_dt = timezone.make_aware(published_dt)
        return published_dt
    except (ValueError, AttributeError):
        return timezone.now()


def _update_existing_entry_from_inbox(entry, entry_obj, entry_fqid):
    """Apply remote entry payload to an existing local copy (edit / re-sync)."""
    from django.core.files.base import ContentFile
    from .models import EntryImage

    content = entry_obj.get("content", "")
    content_type = entry_obj.get("contentType", "text/plain")
    visibility = entry_obj.get("visibility", "PUBLIC")
    published_dt = _published_dt_from_inbox(entry_obj)

    entry.title = entry_obj.get("title", "")
    entry.description = entry_obj.get("description", "")
    entry.content_type = content_type
    entry.visibility = visibility
    entry.published = published_dt
    if content_type in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG) and content:
        entry.content = ""
        try:
            raw = base64.b64decode(content)
            ext = "png" if "png" in content_type else "jpg"
            fname = f"inbox_{entry_fqid.split('/')[-1]}.{ext}"
            image_file = ContentFile(raw, name=fname)
            entry.image_upload.save(fname, image_file, save=False)
        except Exception:
            pass
    else:
        entry.content = content or ""
        # No longer an image-primary post: clear primary image if switching type
        if entry.image_upload:
            entry.image_upload.delete(save=False)
            entry.image_upload = None

    entry.save()

    extra_images = entry_obj.get("images", [])
    if not isinstance(extra_images, list):
        extra_images = []
    entry.entry_images.all().delete()
    for idx, img_obj in enumerate(extra_images):
        if not isinstance(img_obj, dict):
            continue
        img_content = img_obj.get("content", "")
        img_ct = img_obj.get("contentType", "")
        if not img_content or "base64" not in img_ct:
            continue
        try:
            raw = base64.b64decode(img_content)
            ext = "png" if "png" in img_ct else "jpg"
            cf = ContentFile(raw, name=f"inbox_{entry_fqid.split('/')[-1]}_ex{idx}.{ext}")
            EntryImage.objects.create(entry=entry, image=cf, order=idx)
        except Exception:
            pass


def handle_inbox_entry(recipient_author, entry_obj):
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
        return

    author_obj = entry_obj.get("author")
    if not isinstance(author_obj, dict):
        return
    author_fqid = author_obj.get("id")
    if not author_fqid:
        return

    visibility = entry_obj.get("visibility", "PUBLIC")

    if visibility == "DELETED":
        existing = Entry.objects.filter(fqid=entry_fqid).first()
        if not existing or not _inbox_entry_authors_match(existing, author_fqid):
            return
        existing.visibility = "DELETED"
        existing.save(update_fields=["visibility"])
        return

    existing = Entry.objects.filter(fqid=entry_fqid).first()
    if existing:
        if not _inbox_entry_authors_match(existing, author_fqid):
            return
        _update_existing_entry_from_inbox(existing, entry_obj, entry_fqid)
        return

    def _host_from_fqid(fqid):
        if "/authors/" in fqid:
            return fqid.rsplit("/authors/", 1)[0] + "/"
        return author_obj.get("host") or ""

    remote_author, _ = Author.objects.get_or_create(
        fqid=author_fqid,
        defaults={
            "username": author_obj.get("username") or author_obj.get("displayName") or f"remote-{author_fqid.split('/')[-1][:8]}",
            "display_name": author_obj.get("displayName"),
            "host": author_obj.get("host") or _host_from_fqid(author_fqid),
            "profile_image": author_obj.get("profileImage"),
            "web": author_obj.get("web"),
            "github": author_obj.get("github"),
            "is_local": False
        },
    )

    content = entry_obj.get("content", "")
    content_type = entry_obj.get("contentType", "text/plain")
    visibility = entry_obj.get("visibility", "PUBLIC")
    published_dt = _published_dt_from_inbox(entry_obj)

    image_file = None
    if content_type in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG) and content:
        try:
            raw = base64.b64decode(content)
            ext = "png" if "png" in content_type else "jpg"
            from django.core.files.base import ContentFile
            image_file = ContentFile(raw, name=f"inbox_{entry_fqid.split('/')[-1]}.{ext}")
        except Exception:
            pass

    extra_images = entry_obj.get("images", [])
    if not isinstance(extra_images, list):
        extra_images = []

    entry = Entry(
        uuid=uuid.uuid4(),
        fqid=entry_fqid,
        author=remote_author,
        title=entry_obj.get("title", ""),
        description=entry_obj.get("description", ""),
        content=content if content_type not in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG) else "",
        content_type=content_type,
        visibility=visibility,
        published=published_dt,
    )
    if image_file:
        entry.image_upload = image_file
    entry.save()

    # Store additional images (EntryImage)
    from .models import EntryImage
    for idx, img_obj in enumerate(extra_images):
        if not isinstance(img_obj, dict):
            continue
        img_content = img_obj.get("content", "")
        img_ct = img_obj.get("contentType", "")
        if not img_content or "base64" not in img_ct:
            continue
        try:
            raw = base64.b64decode(img_content)
            ext = "png" if "png" in img_ct else "jpg"
            from django.core.files.base import ContentFile
            cf = ContentFile(raw, name=f"inbox_{entry_fqid.split('/')[-1]}_ex{idx}.{ext}")
            EntryImage.objects.create(entry=entry, image=cf, order=idx)
        except Exception:
            pass


def handle_inbox_follow(author, follow_obj, request):
    """Handle incoming follow request in inbox"""

    follower_obj = follow_obj.get("actor", {}) # "actor" field contains the follower's author object
    if isinstance(follower_obj, dict):
        follower_fqid = follower_obj.get("id")
    elif isinstance(follower_obj, str):
        follower_fqid = follower_obj.strip()
    else:
        follower_fqid = None
    followee_fqid = get_author_fqid(author, request)

    if not follower_fqid or not followee_fqid:
        # malformed request
        return

    # check if already following
    already_following = Follow.objects.filter(
        follower_fqid = follower_fqid,
        followee_fqid = followee_fqid
    ).exists()

    if not already_following:

        # Create stub Author for remote follower if they don't exist yet
        if isinstance(follower_obj, dict):
            parsed = urlparse(follower_fqid)
            host = follower_obj.get("host") or f"{parsed.scheme}://{parsed.netloc}/api/"
            remote_author, created = Author.objects.get_or_create(
                fqid=follower_fqid,
                defaults={
                    "username": follower_obj.get("displayName") or f"remote-{follower_fqid.split('/')[-1][:8]}",
                    "display_name": follower_obj.get("displayName"),
                    "host": host,
                    "profile_image": follower_obj.get("profileImage"),
                    "web": follower_obj.get("web"),
                    "github": follower_obj.get("github"),
                    "is_local": False
                }
            )
            FollowRequest.objects.get_or_create(
                requester = remote_author,
                target = author
            )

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
    DELETE /api/authors/{AUTHOR_SERIAL}/like - Remove your like. Body: {"object": "<entry or comment FQID>"}.
    """
    try:
        author = get_authenticated_author(request)
        if not author or str(author.id) != str(author_serial):
            return JsonResponse({"error": "Unauthorized"}, status=401)
        data = request.data if hasattr(request, 'data') else (json.loads(request.body) if request.body else {})
        if not isinstance(data, dict):
            data = dict(data) if data else {}
        object_fqid = (data.get("object") or "").strip() if isinstance(data.get("object"), str) else data.get("object")
        object_fqid = str(object_fqid).strip() if object_fqid else None
        if not object_fqid or len(object_fqid) > 500:
            return JsonResponse({"error": "object is required (valid entry or comment FQID)"}, status=400)
        author_fqid = get_author_fqid(author, request)
        existing = Like.objects.filter(object=object_fqid).filter(
            Q(author_id=author.id) | Q(author_fqid=author_fqid)
        ).first()
        if request.method == "DELETE":
            if existing:
                _delete_like_and_fanout_unlike(existing, request)
                return JsonResponse({"message": "Like removed"}, status=200)
            return JsonResponse({"message": "Like not found"}, status=200)
        if existing:
            return JsonResponse(serialize_like(existing, request), status=200)
        base_url = get_base_url(request)
        like_uuid = str(uuid.uuid4())
        like_id = f"{base_url}/api/authors/{author.id}/liked/{like_uuid}"
        author_obj = serialize_author(author, request)
        like_obj = {
            "type": "like",
            "author": author_obj,
            "published": timezone.now().isoformat(),
            "id": like_id,
            "object": object_fqid
        }
        comment = Comment.objects.filter(id=object_fqid).first()
        entry = None
        target_author_fqids = set()
        if comment:
            target_author = Author.objects.filter(id=comment.author_id).first() if comment.author_id else None
            if not target_author and comment.author_fqid:
                aid = _extract_uuid_from_fqid(comment.author_fqid, {"authors"})
                if aid:
                    target_author = Author.objects.filter(id=aid).first()
            if target_author:
                target_author_fqids.add(get_author_fqid(target_author, request))
            elif comment.author_fqid:
                target_author_fqids.add(comment.author_fqid)
            else:
                return JsonResponse({"error": "Comment author not found"}, status=404)

            if comment.entry_local and comment.entry_local.author:
                target_author_fqids.add(get_author_fqid(comment.entry_local.author, request))
        else:
            entry = _resolve_entry_from_fqid(object_fqid, request)
            if entry:
                # only allow likes on entries the requester can access
                if entry.visibility == "DELETED":
                    return JsonResponse({"error": "Object not found"}, status=404)
                if entry.visibility == "FRIENDS":
                    entry_author_fqid = entry.author.fqid or get_author_fqid(entry.author, request)
                    requester_fqid = author.fqid or get_author_fqid(author, request)
                    if entry.author.id != author.id and not are_friends(entry_author_fqid, requester_fqid):
                        return JsonResponse({"error": "Forbidden"}, status=403)
                target_author_fqids.add(get_author_fqid(entry.author, request))
            else:
                return JsonResponse({"error": "Object not found"}, status=404)

        # Persist locally first for fail-safe behavior even if federation delivery fails.
        created_like = Like.objects.create(
            id=like_id,
            author_id=author.id,
            author_fqid=author_fqid,
            author_object=author_obj,
            object=object_fqid,
            object_entry_ref=entry,
            object_comment_ref=comment,
            published=timezone.now(),
        )

        recipients = _collect_like_recipient_fqids(target_author_fqids)
        _fanout_like_to_recipients(like_obj, recipients, request)
        return JsonResponse(serialize_like(created_like, request), status=201)
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


def handle_inbox_like(author, like_obj, request):
    """Handle incoming like in inbox. object can be entry FQID or comment FQID."""
    like_id = like_obj.get("id")
    object_fqid = like_obj.get("object")
    if not like_id or not object_fqid:
        return
    if Like.objects.filter(id=like_id).exists():
        return
    author_obj = like_obj.get("author", {})
    author_fqid = author_obj.get("id") if isinstance(author_obj, dict) else None
    published_str = like_obj.get("published")
    try:
        if published_str and published_str.endswith('Z'):
            published_str = published_str.replace('Z', '+00:00')
        published_dt = datetime.fromisoformat(published_str) if published_str else timezone.now()
        if published_dt.tzinfo is None:
            published_dt = timezone.make_aware(published_dt)
    except (ValueError, AttributeError):
        published_dt = timezone.now()
    local_author_id = Author.objects.filter(fqid=author_fqid).values_list('id', flat=True).first() if author_fqid else None
    local_entry = Entry.objects.filter(fqid=object_fqid).first() if object_fqid else None
    local_comment = Comment.objects.filter(id=object_fqid).first() if object_fqid else None
    Like.objects.create(
        id=like_id,
        author_id=local_author_id,
        author_fqid=author_fqid,
        author_object=author_obj if isinstance(author_obj, dict) else None,
        object=object_fqid,
        object_entry_ref=local_entry,
        object_comment_ref=local_comment,
        published=published_dt
    )


def handle_inbox_unlike(_author, unlike_obj, _request):
    """Remove a like previously received via inbox (cross-node unlike)."""
    like_id = unlike_obj.get("id")
    if not like_id:
        return
    Like.objects.filter(id=like_id).delete()


def _delete_like_and_fanout_unlike(existing, request):
    """Remove a like and fan out unlike to the same recipients as like creation."""
    target_author_fqids = _target_author_fqids_for_existing_like(existing, request)
    recipients = _collect_like_recipient_fqids(target_author_fqids)
    if isinstance(existing.author_object, dict) and existing.author_object:
        author_obj_unlike = existing.author_object
    elif existing.author_id:
        la = Author.objects.filter(id=existing.author_id).first()
        author_obj_unlike = serialize_author(la, request) if la else {"type": "author", "id": existing.author_fqid or ""}
    else:
        author_obj_unlike = {"type": "author", "id": existing.author_fqid or ""}
    unlike_obj = {
        "type": "unlike",
        "id": existing.id,
        "object": existing.object,
        "author": author_obj_unlike,
    }
    existing.delete()
    _fanout_unlike_to_recipients(unlike_obj, recipients, request)


@swagger_auto_schema(
    method='post',
    operation_description=(
        "Receive ActivityStreams items in an author's inbox. Used for node-to-node federation.\n\n"
        "**Authentication:** Remote nodes must use HTTP Basic Auth (node credentials). Local requests may use session.\n\n"
        "**Accepted types:** `comment` (comment on entry), `entry` (post shared to followers), `follow` (follow request), `like` (like on entry or comment), `unlike` (remove a like by `id`).\n\n"
        "**Payload format:** Varies by type. See examples. Each type has a different required structure."
    ),
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['type'],
        properties={
            'type': openapi.Schema(type=openapi.TYPE_STRING, description='Activity type: comment, entry, follow, like, or unlike'),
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
def inbox(request, author_serial):
    """
    POST /api/authors/{AUTHOR_SERIAL}/inbox
    Receive items in author's inbox (comments, entries, etc.)
    For remote node-to-node communication, requires Basic Auth.
    """
    # Check for remote node authentication (for node-to-node communication)
    is_remote_node = get_authenticated_node(request)
    
    # If request is from a remote node (has Basic Auth), verify it.
    # Otherwise require local authenticated author ownership for this inbox.
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Basic "):
        if not is_remote_node:
            return JsonResponse({"error": "Unauthorized"}, status=401)
    else:
        local_author = get_authenticated_author(request)
        if not local_author or str(local_author.id) != str(author_serial):
            return JsonResponse({"error": "Unauthorized"}, status=401)
    
    try:
        data = request.data if hasattr(request, 'data') else json.loads(request.body)
        if not isinstance(data, dict):
            data = dict(data) if data else {}
        item_type = data.get("type")
        
        # Get author
        try:
            author = Author.objects.get(id=author_serial)
        except Author.DoesNotExist:
            return JsonResponse({"error": "Author not found"}, status=404)
        
        if item_type == "comment":
            handle_inbox_comment(author, data, request)
            return JsonResponse({"message": "Comment received"}, status=200)
        elif item_type == "like":
            handle_inbox_like(author, data, request)
            return JsonResponse({"message": "Like received"}, status=200)
        elif item_type == "unlike":
            handle_inbox_unlike(author, data, request)
            return JsonResponse({"message": "Unlike received"}, status=200)
        elif item_type == "entry":
            handle_inbox_entry(author, data)
            return JsonResponse({"message": "Entry received"}, status=200)
        elif item_type == "follow":
            handle_inbox_follow(author, data, request)
            return JsonResponse({"message": "Follow request received"}, status=200)
        else:
            return JsonResponse({"error": f"Unknown type: {item_type}"}, status=400)
    
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "List comments on an entry by author serial and entry UUID. Supports pagination and nested (threaded) format.\n\n"
        "**Visibility:** PUBLIC/UNLISTED — anyone. FRIENDS — only entry author, their friends, or comment authors.\n\n"
        "**Query params:** `page` (default 1), `size` (default 5), `nested=true` for threaded output without pagination.\n\n"
        "**Nested response shape:** when `nested=true`, response includes `type`, `id`, `count`, `src` and omits `page_number` and `size`."
    ),
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Comments per page", type=openapi.TYPE_INTEGER, default=5),
        openapi.Parameter('nested', openapi.IN_QUERY, description="If 1/true/yes, return threaded comments (no pagination)", type=openapi.TYPE_STRING, required=False),
    ],
    responses={
        200: openapi.Response(
            'Paginated or nested comments list',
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
@api_view(['GET'])
def get_entry_comments(request, author_serial, entry_serial):
    """
    GET /api/authors/{AUTHOR_SERIAL}/entries/{ENTRY_SERIAL}/comments
    For friends-only entries: only visible to entry author, friends, or comment authors.
    """
    try:
        try:
            entry = Entry.objects.get(author_id=author_serial, uuid=entry_serial)
        except Entry.DoesNotExist:
            return JsonResponse({"error": "Entry not found"}, status=404)
        if entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)
        comments_qs = Comment.objects.filter(entry_local=entry).order_by('-published')
        if entry.visibility == "FRIENDS":
            if get_authenticated_node(request):
                return JsonResponse({"error": "Forbidden"}, status=403)
            requester = get_requesting_author(request)
            if not can_access_friends_only_comments(requester, entry, comments_qs, request):
                return JsonResponse({"error": "Forbidden"}, status=403)
        nested = request.GET.get('nested', '').lower() in ('1', 'true', 'yes')
        if nested:
            comments_list = list(comments_qs[:500])
            comments_data = [serialize_comment(c, request) for c in comments_list]
            base_url = get_base_url(request)
            return JsonResponse({
                "type": "comments",
                "id": f"{base_url}/api/authors/{author_serial}/entries/{entry_serial}/comments",
                "count": len(comments_data),
                "src": comments_data
            })
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 5))
        paginator = Paginator(comments_qs, size)
        page_obj = paginator.get_page(page)
        comments_data = [serialize_comment(c, request) for c in page_obj]
        base_url = get_base_url(request)
        return JsonResponse({
            "type": "comments",
            "id": f"{base_url}/api/authors/{author_serial}/entries/{entry_serial}/comments",
            "page_number": page,
            "size": size,
            "count": paginator.count,
            "src": comments_data
        })
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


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
def get_entry_comments_by_fqid(request, entry_fqid_encoded):
    """
    GET /api/entries/{ENTRY_FQID}/comments
    For friends-only entries: only visible to entry author, friends, or comment authors.
    """
    try:
        entry_fqid = unquote(entry_fqid_encoded)
        entry = _resolve_entry_from_fqid(entry_fqid, request)
        if not entry or entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)
        comments_qs = Comment.objects.filter(entry_fqid=entry_fqid).order_by('-published')
        if entry.visibility == "FRIENDS":
            if get_authenticated_node(request):
                return JsonResponse({"error": "Forbidden"}, status=403)
            requester = get_requesting_author(request)
            if not can_access_friends_only_comments(requester, entry, comments_qs, request):
                return JsonResponse({"error": "Forbidden"}, status=403)
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 5))
        paginator = Paginator(comments_qs, size)
        page_obj = paginator.get_page(page)
        comments_data = [serialize_comment(c, request) for c in page_obj]
        base_url = get_base_url(request)
        return JsonResponse({
            "type": "comments",
            "id": f"{base_url}/api/entries/{entry_fqid_encoded}/comments",
            "page_number": page,
            "size": size,
            "count": paginator.count,
            "src": comments_data
        })
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description=(
        "Fetch a single comment by its FQID. Respects entry visibility (FRIENDS: author, friends, or comment authors only)."
    ),
    responses={
        200: openapi.Response(
            'Comment object (includes nested likes when applicable)',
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
        "Delete a comment. Only the author of the entry (the post) may delete comments on it."
    ),
    responses={
        200: openapi.Response('Comment deleted', examples={"application/json": {"message": "Comment deleted"}}),
        401: openapi.Response('Authentication required', examples={"application/json": {"error": "Authentication required"}}),
        403: openapi.Response('Forbidden', examples={"application/json": {"error": "Only the post author can delete comments"}}),
        404: openapi.Response('Comment not found', examples={"application/json": {"error": "Comment not found"}})
    }
)
@api_view(['GET', 'DELETE'])
def get_single_comment(request, author_serial, entry_serial, comment_fqid_encoded):
    """GET /api/authors/.../entries/.../comments/{COMMENT_FQID}. DELETE: only entry author can delete."""
    try:
        try:
            comment_fqid = unquote(comment_fqid_encoded or '')
        except (UnicodeDecodeError, KeyError, TypeError):
            return JsonResponse({"error": "Invalid comment ID"}, status=400)
        try:
            entry = Entry.objects.get(author_id=author_serial, uuid=entry_serial)
        except Entry.DoesNotExist:
            return JsonResponse({"error": "Entry not found"}, status=404)
        if entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)
        comments_qs = Comment.objects.filter(entry_local=entry, id=comment_fqid)
        comment = comments_qs.first()
        if not comment:
            return JsonResponse({"error": "Comment not found"}, status=404)
        if entry.visibility == "FRIENDS":
            if get_authenticated_node(request):
                return JsonResponse({"error": "Forbidden"}, status=403)
            requester = get_requesting_author(request)
            if not can_access_friends_only_comments(requester, entry, comments_qs, request):
                return JsonResponse({"error": "Forbidden"}, status=403)
        if request.method == "DELETE":
            requester = get_authenticated_author(request)
            if not requester:
                return JsonResponse({"error": "Authentication required"}, status=401)
            if requester.id != entry.author.id:
                return JsonResponse({"error": "Only the post author can delete comments"}, status=403)
            comment.delete()
            return JsonResponse({"message": "Comment deleted"}, status=200)
        return JsonResponse(serialize_comment(comment, request))
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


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
        base_url = get_base_url(request)
        collection_web = f"{base_url}/entry/{entry.uuid}/"
        return JsonResponse(
            _build_likes_response(
                entry_fqid, request, page=page, size=size, collection_web=collection_web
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
            entry_fqid = get_entry_fqid(entry, request)
            like_count = Like.objects.filter(object=entry_fqid).count()
            comment_count = Comment.objects.filter(entry_local=entry).count()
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
            comment_fqid = unquote(comment_fqid_encoded or '')
        except (UnicodeDecodeError, KeyError, TypeError):
            return JsonResponse({"error": "Invalid comment ID"}, status=400)
        comment = Comment.objects.filter(entry_local=entry, id=comment_fqid).first()
        if not comment:
            return JsonResponse({"error": "Comment not found"}, status=404)
        comments_qs = Comment.objects.filter(id=comment_fqid)
        if entry.visibility == "FRIENDS":
            if get_authenticated_node(request):
                return JsonResponse({"error": "Forbidden"}, status=403)
            requester = get_requesting_author(request)
            if not can_access_friends_only_comments(requester, entry, comments_qs, request):
                return JsonResponse({"error": "Forbidden"}, status=403)
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 50))
        return JsonResponse(_build_likes_response(comment_fqid, request, page=page, size=size))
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
        author_fqid = author.fqid or get_author_fqid(author, request)
        likes = Like.objects.filter(
            Q(author_id=author.id) | Q(author_fqid=author_fqid)
        ).order_by('-published')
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
        like_serial = unquote(like_serial_encoded)
        like = Like.objects.filter(id=like_serial).first()
        if not like:
            like = Like.objects.filter(id__endswith=like_serial).first()
        if not like:
            return JsonResponse({"error": "Like not found"}, status=404)
        author_fqid = author.fqid or get_author_fqid(author, request)
        if like.author_id != author.id and like.author_fqid != author_fqid:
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
        like = Like.objects.filter(author_id=author.id, id__endswith=suffix).first()
        if not like:
            return JsonResponse({"error": "Like not found"}, status=404)
        author_fqid = author.fqid or get_author_fqid(author, request)
        if like.author_id != author.id and like.author_fqid != author_fqid:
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
    liker_fqid = get_author_fqid(liker, request)
    existing = Like.objects.filter(object=entry_fqid).filter(
        Q(author_id=liker.id) | Q(author_fqid=liker_fqid)
    ).first()
    total = Like.objects.filter(object=entry_fqid).count()

    if existing:
        _delete_like_and_fanout_unlike(existing, request)
        return JsonResponse({"liked": False, "like_count": max(0, total - 1)})

    base_url = get_base_url(request)
    like_uuid = str(uuid.uuid4())
    like_id = f"{base_url}/api/authors/{liker.id}/liked/{like_uuid}"
    author_obj = serialize_author(liker, request)
    like_obj = {
        "type": "like",
        "author": author_obj,
        "published": timezone.now().isoformat(),
        "id": like_id,
        "object": entry_fqid,
    }
    target_author_fqids = {get_author_fqid(entry.author, request)}
    recipients = _collect_like_recipient_fqids(target_author_fqids)
    Like.objects.create(
        id=like_id,
        author_id=liker.id,
        author_fqid=liker_fqid,
        author_object=author_obj,
        object=entry_fqid,
        object_entry_ref=entry,
        object_comment_ref=None,
        published=timezone.now(),
    )
    _fanout_like_to_recipients(like_obj, recipients, request)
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
    comment = Comment.objects.filter(id=cfqid).first()
    if not comment:
        return JsonResponse({"error": "Comment not found"}, status=404)
    if comment.entry_local:
        entry = comment.entry_local
        if entry.visibility == "DELETED":
            return JsonResponse({"error": "Comment not found"}, status=404)
        if entry.visibility == "FRIENDS":
            if get_authenticated_node(request):
                return JsonResponse({"error": "Forbidden"}, status=403)
            requester_fqid = liker.fqid or get_author_fqid(liker, request)
            entry_author_fqid = entry.author.fqid or get_author_fqid(entry.author, request)
            if entry.author.id != liker.id and not are_friends(entry_author_fqid, requester_fqid):
                return JsonResponse({"error": "Forbidden"}, status=403)

    object_fqid = comment.id
    liker_fqid = get_author_fqid(liker, request)
    existing = Like.objects.filter(object=object_fqid).filter(
        Q(author_id=liker.id) | Q(author_fqid=liker_fqid)
    ).first()
    total = Like.objects.filter(object=object_fqid).count()

    if existing:
        _delete_like_and_fanout_unlike(existing, request)
        return JsonResponse({"liked": False, "like_count": max(0, total - 1)})

    target_author_fqids = set()
    target_author = Author.objects.filter(id=comment.author_id).first() if comment.author_id else None
    if not target_author and comment.author_fqid:
        aid = _extract_uuid_from_fqid(comment.author_fqid, {"authors"})
        if aid:
            target_author = Author.objects.filter(id=aid).first()
    if target_author:
        target_author_fqids.add(get_author_fqid(target_author, request))
    elif comment.author_fqid:
        target_author_fqids.add(comment.author_fqid)
    else:
        return JsonResponse({"error": "Comment author not found"}, status=404)
    if comment.entry_local and comment.entry_local.author:
        target_author_fqids.add(get_author_fqid(comment.entry_local.author, request))

    base_url = get_base_url(request)
    like_uuid = str(uuid.uuid4())
    like_id = f"{base_url}/api/authors/{liker.id}/liked/{like_uuid}"
    author_obj = serialize_author(liker, request)
    like_obj = {
        "type": "like",
        "author": author_obj,
        "published": timezone.now().isoformat(),
        "id": like_id,
        "object": object_fqid,
    }
    recipients = _collect_like_recipient_fqids(target_author_fqids)
    Like.objects.create(
        id=like_id,
        author_id=liker.id,
        author_fqid=liker_fqid,
        author_object=author_obj,
        object=object_fqid,
        object_entry_ref=comment.entry_local,
        object_comment_ref=comment,
        published=timezone.now(),
    )
    _fanout_like_to_recipients(like_obj, recipients, request)
    return JsonResponse({"liked": True, "like_count": total + 1})


def _get_author_commented_response(request, author_serial):
    """
    Helper that returns the GET /commented JSON response.
    Works with both Django HttpRequest and DRF Request (avoids double-wrapping).
    """
    try:
        author = get_object_or_404(Author, id=author_serial)
        author_fqid = author.fqid or get_author_fqid(author, request)
        comments = Comment.objects.filter(
            Q(author_id=author.id) | Q(author_fqid=author_fqid)
        ).order_by('-published')
        is_self = (request.user.is_authenticated and hasattr(request.user, 'author') and
                   request.user.author and request.user.author.id == author.id)
        if not is_self:
            comments = comments.filter(
                entry_local__visibility__in=["PUBLIC", "UNLISTED"]
            )
        else:
            comments = comments.filter(
                Q(entry_local__isnull=True) | ~Q(entry_local__visibility="DELETED")
            )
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

    **Authentication:**
    - GET is public (no auth). Nodes may still use Basic Auth if desired.

    **Responses:**
    - `200 OK`: Returns paginated authors list.
    """
    authors = Author.objects.filter(is_local=True).order_by('id') # get all the authors from the DB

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
@permission_classes([AllowAny])
@api_view(['GET', 'PUT'])
def author_detail(request, author_identifier):
    """
    GET /api/authors/{AUTHOR_SERIAL} or /api/authors/{AUTHOR_FQID}
    Returns the JSON object for a specific author.

    PUT /api/authors/{AUTHOR_SERIAL}
    Updates the author profile. Requires authentication as that author.
    """
    author = _resolve_author_from_identifier(author_identifier, request)
    if not author:
        return JsonResponse({"error": "Author not found"}, status=404)
    
    if request.method == "GET":
        return JsonResponse(serialize_author(author, request))
    
    elif request.method == "PUT":

        if not get_authenticated_author(request):
            return JsonResponse({"error": "Authentication Required"}, status=401)
        elif request.user != author.user:
            return JsonResponse({"error": "Forbidden"}, status=403)

        data = request.data if hasattr(request, 'data') else json.loads(request.body or '{}')
        if not isinstance(data, dict):
            data = dict(data) if data else {}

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
    if not (get_authenticated_author(request) or get_authenticated_node(request)):
        return JsonResponse({"error" : "Authentication required"}, status = 401)

    author = get_object_or_404(Author, id = author_serial)

    # Only that author (or an authenticated remote node) may list followings
    if not get_authenticated_node(request):
        viewer = get_authenticated_author(request)
        if not viewer or viewer.id != author.id:
            return JsonResponse({"error": "Forbidden"}, status=403)

    follower_fqid = get_author_fqid(author, request)
    followings = Follow.objects.filter(
        Q(follower_id=author.id) | Q(follower_fqid=follower_fqid)
    ).distinct()
    following_list = []

    for f in followings:
        if is_local_url(f.followee_fqid, request):
            try:
                followee = Author.objects.get(id=f.followee_id)
                following_list.append(serialize_author(followee, request))
            except Author.DoesNotExist:
                following_list.append({
                    "id": f.followee_fqid,
                    "type": "author",
                    "error": "Local author not found"
                })

        else:
            if not f.followee_fqid:
                following_list.append({
                    "id": None,
                    "type": "author",
                    "error": "Missing followee FQID"
                })
                continue

            author_json = get_remote_author(f.followee_fqid)

            if author_json:
                following_list.append(author_json)
            else:
                following_list.append({
                    "id": f.followee_fqid,
                    "type": "author",
                    "error": "Could not fetch remote author"
                })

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

    if not (get_authenticated_author(request)):
        return JsonResponse({"error" : "Authentication required"}, status = 401)

    foreign_author_fqid = unquote(foreign_author_fqid)

    author = get_object_or_404(Author, id = author_serial)

    if (request.user != author.user):
        return JsonResponse({"error": "Forbidden"}, status = 403)
    
    follower_fqid = get_author_fqid(author, request)

    if request.method == "GET":
        try:
            Follow.objects.get(follower_fqid = follower_fqid, followee_fqid = foreign_author_fqid)
        except Follow.DoesNotExist:
            return JsonResponse({"following": False})

        return JsonResponse({"following": True})
    
    elif request.method == "PUT":

        already_follows = Follow.objects.filter(follower_fqid = follower_fqid, followee_fqid = foreign_author_fqid).exists()
        if already_follows:
            return JsonResponse({"following": True, "message": "Already following"})

        # If the requestee is on another node, we send the follow request and immediately create the follow object
        # This is because we will never recieve confirmation that the follow request was accepted/denied, on their end they can just choose whether or not to push to the requester's inbox
        # If the requestee is on our node, we create the follow request and show them as pending till its accepted, then create the follow object

        if is_local_url(foreign_author_fqid, request):
            follow_request, created = FollowRequest2.objects.get_or_create(
                requester_fqid=follower_fqid,
                requestee_fqid=foreign_author_fqid,
                defaults={"requester_id": author.id}
            )

            if not follow_request.requester_id:
                follow_request.requester_id = author.id
                follow_request.save(update_fields=["requester_id"])

            if not follow_request.requestee_id:
                requestee_uuid = _extract_uuid_from_fqid(foreign_author_fqid, {"authors"})
                if requestee_uuid:
                    follow_request.requestee_id = requestee_uuid
                    follow_request.save(update_fields=["requestee_id"])
            
            return JsonResponse({"following": False, "message":"Sent follow request"})

        else:

            payload = {
                "type": "follow",
                "summary": f"{author.display_name} wants to follow you ({foreign_author_fqid})",
                "actor": serialize_author(author, request),
                "object": {
                    "type": "author",
                    "id": foreign_author_fqid
                    # probably not worth GETting the rest of the foreign author's profile, fqid should be all they need
                }
            }
            parsed = urlparse(foreign_author_fqid)
            if not parsed.scheme or not parsed.netloc:
                return JsonResponse({"following": False, "message": "Invalid remote author FQID"}, status=400)
            node_base = f"{parsed.scheme}://{parsed.netloc}/api/"

            node = get_node_for_host(node_base)
            remote_author_id = _extract_author_id_from_fqid(foreign_author_fqid)
            if not remote_author_id:
                return JsonResponse({"following": False, "message": "Invalid remote author FQID"}, status=400)

            url = f"{parsed.scheme}://{parsed.netloc}/api/authors/{remote_author_id}/inbox"
            resp = post_to_remote_inbox(node, url, payload)

            if resp:
                follow, created = Follow.objects.get_or_create(
                    follower_fqid=follower_fqid,
                    followee_fqid=foreign_author_fqid,
                    defaults={"follower_id": author.id}
                )
                # Create stub for the remote followee so they're findable on our node
                remote_author_json = get_remote_author(foreign_author_fqid)
                if remote_author_json and isinstance(remote_author_json, dict):
                    parsed_fqid = urlparse(foreign_author_fqid)
                    host = remote_author_json.get("host") or f"{parsed_fqid.scheme}://{parsed_fqid.netloc}/api/"
                    Author.objects.get_or_create(
                        fqid=foreign_author_fqid,
                        defaults={
                            "username": remote_author_json.get("displayName") or f"remote-{foreign_author_fqid.split('/')[-1][:8]}",
                            "display_name": remote_author_json.get("displayName"),
                            "host": host,
                            "profile_image": remote_author_json.get("profileImage"),
                            "web": remote_author_json.get("web"),
                            "github": remote_author_json.get("github"),
                            "is_local": False
                        }
                    )

                # Backfill: fetch their existing posts into our local DB
                try:
                    entries_url = f"{parsed.scheme}://{parsed.netloc}/api/authors/{remote_author_id}/entries"
                    backfill_resp = requests.get(
                        entries_url,
                        auth=(node.username, node.get_password_for_outbound()),
                        headers={"Accept": "application/json"},
                        timeout=10
                    )
                    if backfill_resp.status_code == 200:
                        for entry_obj in backfill_resp.json().get("src", []):
                            handle_inbox_entry(author, entry_obj)
                except Exception as e:
                    logger.warning("Backfill failed for %s: %s", remote_author_id, e)

                return JsonResponse({"following": True, "message": "Sent follow request"})

            else:
                return JsonResponse({"following": False, "message":"Unable to send follow request"}, status=500)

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

        follow_request = FollowRequest2.objects.filter(
            requester_fqid=follower_fqid,
            requestee_fqid=foreign_author_fqid,
        ).first()

        if follow_request:
            follow_request.delete()
            deleted_request = True

        if deleted_follow:
            return JsonResponse({"following": False, "message": "Unfollowed"}, status=200)

        # only does something for local to local authors
        if deleted_request:
            return JsonResponse({"following": False, "message": "Cancelled follow request"}, status=200)

        return JsonResponse({"following": False, "message": "Not following"}, status=200)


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

    if not (get_authenticated_author(request)):
        return JsonResponse({"error" : "Authentication required"}, status = 401)
    
    author = get_object_or_404(Author, id=author_serial)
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
        if is_local_url(f.follower_fqid, request):
            try:
                follower = Author.objects.get(id=f.follower_id)
                followers_list.append(serialize_author(follower, request))
            except Author.DoesNotExist:
                followers_list.append({
                    "id": f.follower_fqid,
                    "type": "author",
                    "error": "Local author not found"
                })
        else:
            if not f.follower_fqid:
                followers_list.append({
                    "id": None,
                    "type": "author",
                    "error": "Missing follower FQID"
                })
                continue

            author_json = get_remote_author(f.follower_fqid)

            if author_json:
                followers_list.append(author_json)
            else:
                followers_list.append({
                    "id": f.follower_fqid,
                    "type": "author",
                    "error": "Could not fetch remote author"
                })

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

    is_local_author = get_authenticated_author(request)
    is_remote_node = get_authenticated_node(request)

    if not is_local_author and not is_remote_node:
        return JsonResponse({"error": "Authorization Required"}, status = 401)

    author = get_object_or_404(Author, id=author_serial)
    author_fqid = get_author_fqid(author, request)

    foreign_author_fqid = unquote(foreign_author_fqid)

    follow = Follow.objects.filter(
        follower_fqid=foreign_author_fqid,
        followee_fqid=author_fqid
    ).first()

    follow_request = FollowRequest2.objects.filter(
        requester_fqid=foreign_author_fqid,
        requestee_fqid=author_fqid,
    ).first()

    if request.method == "GET":
        if follow:
            foreign_author_json = get_remote_author(foreign_author_fqid)
            if foreign_author_json:
                return JsonResponse(foreign_author_json)
            else:
                return JsonResponse({
                    "type": "author",
                    "id": foreign_author_fqid,
                    "error": "Unable to fetch remote author from remote node"
                })
        return JsonResponse({"follower":False, "error": "Not a follower"}, status=404)

    elif request.method == "PUT":
        if not is_remote_node and request.user != author.user:
            return JsonResponse({"error": "Forbidden"}, status = 403)

        if not follow_request:
            return JsonResponse({"follower":False, "error": "No follow request found"}, status=404)

        new_follow, created = Follow.objects.get_or_create(
            follower_fqid = foreign_author_fqid,
            followee_fqid = author_fqid,
            defaults={"followee_id": author.id}
        )

        follow_request.delete()
        return JsonResponse({"follower": True, "message": "Accepted follower request"}, status=200)

    elif request.method == "DELETE":
        if not is_remote_node and request.user != author.user:
            return JsonResponse({"error": "Forbidden"}, status = 403)

        deleted_follow, deleted_follow_request = False, False
        if follow:
            follow.delete()
            deleted_follow = True
        if follow_request:
            follow_request.delete()
            deleted_follow_request = True
        
        if deleted_follow:
            return JsonResponse({"follower": False, "message": "Follower removed"}, status=200)
        
        elif deleted_follow_request:
            return JsonResponse({"follower": False, "message": "Follow request denied"}, status=200)

        return JsonResponse({"follower": False, "error": "No matching follow request found"}, status=404)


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

    if not get_authenticated_author(request):
        return JsonResponse({"error": "Authentication Required"}, status=401)
    
    author = get_object_or_404(Author, id=author_serial)
    author_fqid = get_author_fqid(author, request)

    if request.user != author.user:
        return JsonResponse({"error": "Forbidden"}, status=403)
    
    follow_requests = FollowRequest2.objects.filter(requestee_fqid=author_fqid)

    follow_requests_list = []
    serialized_author = serialize_author(author, request)

    for fr in follow_requests:
        if is_local_url(fr.requester_fqid, request):
            try:
                requester = Author.objects.get(id=fr.requester_id)
                follow_requests_list.append(serialize_follow_request(serialize_author(requester, request), serialized_author))
            except Author.DoesNotExist:
                follow_requests_list.append(
                    serialize_follow_request({
                        "id": fr.requester_fqid,
                        "type": "author",
                        "error": "Local author not found"
                    }, serialized_author))
        else:
            if not fr.requester_fqid:

                follow_requests_list.append(
                    serialize_follow_request({
                        "id": None,
                        "type": "author",
                        "error": "Missing requester FQID"
                    }, serialized_author))
                
                continue
        
            remote_author_json = get_remote_author(fr.requester_fqid)

            if remote_author_json:
                follow_requests_list.append(serialize_follow_request(remote_author_json, serialized_author))
            else:
                follow_requests_list.append(
                    serialize_follow_request({
                        "id": fr.requester_fqid,
                        "type": "author",
                        "error": "Could not fetch remote author"
                    }, serialized_author))
                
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
    author = get_object_or_404(Author, id=author_serial)
    entry = get_object_or_404(Entry, uuid=entry_serial, author=author)


    is_local_user = get_authenticated_author(request)
    is_local_author = request.user == author.user
    is_remote_node = get_authenticated_node(request)

    if (not is_local_user and not is_remote_node):
        return JsonResponse({"error": "Authentication Required"}, status=401)
    
    if (is_remote_node and request.method != "GET"):
        return JsonResponse({"error": "Method not allowed"}, status=405)

    # deleted entries are invisible via the API
    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)

    if request.method == "GET":
        if is_remote_node:
            if entry.visibility == "FRIENDS":
                #never allow a remote node to access a friends only post - we push these out, they dont need to pull, cuz we cant authenticate whether users are friends
                return JsonResponse({"error": "Forbidden"}, status=403)
            else:
                # unlisted or public
                return JsonResponse(serialize_entry(entry, request))

        elif is_local_author:
            # can always see our own posts
            return JsonResponse(serialize_entry(entry, request))
        
        elif is_local_user:
            if entry.visibility == "FRIENDS":
                viewer_fqid = get_author_fqid(request.user.author, request)
                author_fqid = get_author_fqid(author, request)
                if are_friends(viewer_fqid, author_fqid):
                    return JsonResponse(serialize_entry(entry, request))
                else:
                    return JsonResponse({"error": "Forbidden"}, status=403)

            else:
                return JsonResponse(serialize_entry(entry, request))

        return JsonResponse({"error": "Forbidden"}, status=403)

    if request.method == "PUT":
        if not is_local_author:
            return JsonResponse({"error": "Forbidden: you can only modify your own entries"}, status=403)
        
        data = request.data if hasattr(request, 'data') else json.loads(request.body or '{}')
        if not isinstance(data, dict):
            data = dict(data) if data else {}

        VALID_VISIBILITY = dict(Entry.VISIBILITY_CHOICES)
        VALID_CONTENT_TYPES = dict(Entry.CONTENT_TYPES)

        if "visibility" in data:
            if data["visibility"] not in VALID_VISIBILITY:
                return JsonResponse({"error": f"Invalid visibility value. Must be one of: {list(VALID_VISIBILITY.keys())}"}, status=400)

        if "contentType" in data:
            if data["contentType"] not in VALID_CONTENT_TYPES:
                return JsonResponse({"error": f"Invalid content type value. Must be one of: {list(VALID_CONTENT_TYPES.keys())}"}, status=400)

        if data.get("visibility") == "DELETED":
            return JsonResponse({"error": f"Use DELETE method to delete a post"}, status=400)
        
        # update allowed fields; ignore read-only fields like id, author, published
        if "title" in data:
            entry.title = data["title"]

        if "description" in data:
            entry.description = data["description"]

        incoming_content_type = data.get("contentType")
        incoming_content = data.get("content") if "content" in data else None
        is_image_update = incoming_content_type in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG, Entry.APP_BASE64)

        # Keep PUT behavior consistent with POST:
        # image contentType expects base64 payload in `content`, decoded to image_upload.
        if is_image_update:
            if not incoming_content:
                return JsonResponse({"error": "Image updates require base64 data in `content`."}, status=400)
            try:
                raw = base64.b64decode(incoming_content)
                from PIL import Image
                from io import BytesIO
                from django.core.files.base import ContentFile
                
                image = Image.open(BytesIO(raw))
                fmt = image.format.lower()

                if not fmt:
                    return JsonResponse({"error": "Invalid image data"}, status=400)
                if fmt == "jpeg":
                    ext = "jpg"
                else:
                    ext = fmt

                entry.image_upload.save(f"api_{entry.uuid}.{ext}", ContentFile(raw), save=False)
                entry.content = ""
                entry.content_type = incoming_content_type

            except Exception:
                return JsonResponse({"error": "Invalid base64 image payload."}, status=400)
        else:
            if "content" in data:
                entry.content = data["content"]
            if "contentType" in data:
                entry.content_type = data["contentType"]

        if "visibility" in data:
            entry.visibility = data["visibility"]

        entry.save()
        try_push_entry_to_remote_followers(entry, request)
        return JsonResponse(serialize_entry(entry, request))

    if request.method == "DELETE":
        if not is_local_author:
            return JsonResponse({"error": "Forbidden: you can only delete your own entries"}, status=403)
        
        entry.visibility = "DELETED"
        entry.save()
        # Re-send tombstone so remote followers drop the entry from their streams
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
    fqid = unquote(str(entry_fqid or "")).strip()
    entry = _resolve_entry_from_fqid(fqid, request)
    if not entry:
        return JsonResponse({"error": "Entry not found"}, status=404)

    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)

    if entry.visibility == "PUBLIC" or entry.visibility == "UNLISTED":
        return JsonResponse(serialize_entry(entry, request))

    if entry.visibility == "FRIENDS":
        requester = get_authenticated_author(request)
        if not requester:
            return JsonResponse({"error": "Forbidden"}, status=403)
        entry_author_fqid = get_author_fqid(entry.author, request)
        requester_fqid = get_author_fqid(requester, request)
        if entry.author.id == requester.id or are_friends(entry_author_fqid, requester_fqid):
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
    author = get_object_or_404(Author, id=author_serial)

    is_local_author = request.user.is_authenticated and request.user == author.user
    is_local_user = request.user.is_authenticated
    is_remote_node = get_authenticated_node(request)

    if request.method == "GET":
        entries = Entry.objects.filter(author=author).exclude(visibility="DELETED").order_by("-published")
        author_fqid = get_author_fqid(author, request)

        if is_local_author:
            pass
        elif is_local_user and hasattr(request.user, 'author') and request.user.author and are_friends(author_fqid, get_author_fqid(request.user.author, request)):
            pass
        elif request.user.is_authenticated and hasattr(request.user, 'author') and request.user.author and is_following(get_author_fqid(request.user.author, request), author_fqid):
            entries = entries.filter(visibility__in=["PUBLIC", "UNLISTED"])
        else:
            entries = entries.filter(visibility="PUBLIC")

        page_number = request.GET.get("page", 1)
        page_size = request.GET.get("size", 5)

        try:
            page_size = int(page_size)
        except (TypeError, ValueError):
            page_size = 10

        paginator = Paginator(entries, page_size)

        try:
            page_obj = paginator.page(page_number)
        except PageNotAnInteger:
            page_obj = paginator.page(1)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)

        data = {
            "type": "entries",
            "page_number": page_obj.number,
            "size": page_size,
            "count": paginator.count,
            "num_pages": paginator.num_pages,
            "src": [serialize_entry(e, request) for e in page_obj.object_list],
        }

        return JsonResponse(data, status=200)
    
    elif request.method == "POST":
        if not is_local_author:
            return JsonResponse({"error": "Forbidden: only the author can create entries"}, status=403)
        
        data = request.data if hasattr(request, 'data') else json.loads(request.body or '{}')
        if not isinstance(data, dict):
            data = dict(data) if data else {}
        
        # TODO make sure all fields are in the object below, and 
        # "Be aware that Entries can be images that need base64 decoding.
        # entries can also hyperlink to images that are public"

        entry = Entry.objects.create(
            uuid=str(uuid.uuid4()),
            author=author,
            title=data.get("title", ""),
            description=data.get("description", ""),
            content=data.get("content", ""),
            content_type=data.get("contentType", "text/plain"),
            visibility=data.get("visibility", "PUBLIC"),
        )
        # Handle image from base64 in content
        if entry.content_type in (Entry.IMAGE_PNG, Entry.IMAGE_JPEG) and entry.content:
            try:
                raw = base64.b64decode(entry.content)
                from django.core.files.base import ContentFile
                ext = "png" if "png" in entry.content_type else "jpg"
                entry.image_upload.save(f"api_{entry.uuid}.{ext}", ContentFile(raw), save=True)
            except Exception:
                pass
        try_push_entry_to_remote_followers(entry, request)
        return JsonResponse(serialize_entry(entry, request), status=201)