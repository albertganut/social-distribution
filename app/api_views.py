"""
API views for CMPUT 404 SocialDistribution specification.
Implements comment endpoints, inbox, and stream/entries with visibility rules.
"""
import json
import base64
import uuid
from datetime import datetime
from urllib.parse import urlparse
from django.http import JsonResponse, HttpResponse, HttpResponseNotFound, HttpResponseForbidden, HttpResponseBadRequest
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.contrib.auth.decorators import login_required
from django.utils import timezone
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.conf import settings
from django.shortcuts import get_object_or_404
import requests
from .models import Author, Entry, Comment, Follow, Node, FollowRequest
from urllib.parse import unquote
from rest_framework.decorators import api_view
from drf_yasg.utils import swagger_auto_schema
from drf_yasg import openapi

def authenticate_remote_node(request):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Basic "):
        return None

    encoded = auth_header.split(" ", 1)[1].strip()
    try:
        decoded = base64.b64decode(encoded).decode("utf-8")
    except Exception:
        return None

    # decoded is username:password
    if ":" not in decoded:
        return None
    username, password = decoded.split(":", 1)

    try:
        node = Node.objects.get(username=username)
    except Node.DoesNotExist:
        return None

    if node.verify_password(password):
        return node
    return None


def get_base_url(request):
    """Get the base URL for constructing FQIDs"""
    scheme = request.scheme
    host = request.get_host()
    return f"{scheme}://{host}"


def get_author_fqid(author, request):
    """Get FQID for an author"""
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
        return f"{base}authors/{entry.author.id}/posts/{entry.uuid}"
    # Last resort fallback
    base_url = get_base_url(request)
    return f"{base_url}/api/authors/{entry.author.id}/entries/{entry.uuid}"


def get_comment_fqid(comment, request):
    """Get FQID for a comment"""
    return comment.id  # Already stored as FQID

def serialize_author(author, request):
    """
    Serialize author to API format
    """
    # use stored fqid if available, else it goes back to dynamic for old data
    base_url = get_base_url(request)
    fqid = author.fqid or f"{base_url}/api/authors/{author.id}"
    web  = author.web or f"{base_url}/authors/{author.id}" # changed to fall back to HTML profile URL if web field is missing instead of falling back to the API URL
    host = author.host or f"{base_url}/api/"

    return {
        "type": "author",
        "id": fqid,
        "host": host,
        "displayName": author.display_name or author.username, # tries to use display name, but falls back to username if not set
        "github": author.github,
        "profileImage": author.profile_image,
        "web": web,
    }


def serialize_entry(entry, request):
    """Serialize entry to API format"""
    data = {
        "type": "entry",
        "id": get_entry_fqid(entry, request),
        "title": entry.title,
        "description": entry.description,
        "contentType": entry.content_type,
        "author": serialize_author(entry.author, request),
        "published": entry.published.isoformat(),
        "visibility": entry.visibility
    }
    
    # Convert image to base64 only when returning API data
    if entry.image_upload and entry.content_type in [Entry.IMAGE_PNG, Entry.IMAGE_JPEG]:
        try:
            with entry.image_upload.open("rb") as f:
                encoded = base64.b64encode(f.read()).decode("utf-8")
                data["content"] = encoded
        except Exception as e:
            # Fallback to stored content if image file read fails
            data["content"] = entry.content or ""
    else:
        # For text entries, use the content field directly
        data["content"] = entry.content
    
    return data


def serialize_comment(comment, request):
    """Serialize comment to API format"""
    # Get author object
    if comment.author_id:
        author_obj = serialize_author(Author.objects.get(id=comment.author_id), request)
    elif comment.author_object:
        author_obj = comment.author_object
    else:
        # Fallback - construct from FQID
        author_obj = {
            "type": "author",
            "id": comment.author_fqid
        }
    
    return {
        "type": "comment",
        "author": author_obj,
        "comment": comment.comment,
        "contentType": comment.contentType,
        "published": comment.published.isoformat(),
        "id": comment.id,
        "entry": comment.entry_fqid
    }


def get_authenticated_author(request):
    """Get authenticated author from request (basic auth or session)"""
    # TODO: Implement proper authentication
    # For now, return first author as placeholder
    return Author.objects.first()


def is_local_url(url, request):
    """Check if URL is local to this node"""
    base_url = get_base_url(request)
    return url.startswith(base_url)


def forward_to_inbox(comment_obj, target_author_fqid, request):
    """Forward comment to remote author's inbox"""
    try:
        # Parse the target author FQID to get the node URL
        parsed = urlparse(target_author_fqid)
        node_base = f"{parsed.scheme}://{parsed.netloc}"
        inbox_url = f"{node_base}/api/authors/{parsed.path.split('/')[-1]}/inbox"
        
        # Forward using HTTP Basic Auth
        # TODO: Get credentials from settings or author model
        response = requests.post(
            inbox_url,
            json=comment_obj,
            headers={'Content-Type': 'application/json'},
            # auth=('username', 'password')  # TODO: Implement proper auth
            timeout=5
        )
        return response.status_code in [200, 201]
    except Exception as e:
        print(f"Error forwarding comment to inbox: {e}")
        return False


@swagger_auto_schema(
    method='post',
    operation_description="Create a comment on an entry",
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['type', 'entry', 'comment'],
        properties={
            'type': openapi.Schema(type=openapi.TYPE_STRING, default='comment'),
            'entry': openapi.Schema(type=openapi.TYPE_STRING, description='Entry FQID'),
            'comment': openapi.Schema(type=openapi.TYPE_STRING),
            'contentType': openapi.Schema(type=openapi.TYPE_STRING, default='text/plain'),
        }
    ),
    responses={201: openapi.Response('Comment created'), 400: 'Bad request', 401: 'Unauthorized'}
)
@csrf_exempt
@api_view(['POST'])
def create_comment(request, author_serial):
    """
    POST /api/authors/{AUTHOR_SERIAL}/commented
    Create a comment on an entry.
    """
    try:
        data = json.loads(request.body)
        
        # Validate required fields
        if data.get("type") != "comment":
            return JsonResponse({"error": "type must be 'comment'"}, status=400)
        
        entry_fqid = data.get("entry")
        comment_text = data.get("comment")
        content_type = data.get("contentType", "text/plain")
        
        if not entry_fqid or not comment_text:
            return JsonResponse({"error": "entry and comment are required"}, status=400)
        
        if content_type not in [Comment.TEXT_PLAIN, Comment.TEXT_MARKDOWN]:
            return JsonResponse({"error": "contentType must be 'text/plain' or 'text/markdown'"}, status=400)
        
        # Get authenticated author
        author = get_authenticated_author(request)
        if not author:
            return JsonResponse({"error": "Authentication required"}, status=401)
        
        # Find the entry
        entry = None
        if is_local_url(entry_fqid, request):
            # Local entry - extract UUID from FQID
            try:
                entry_uuid = entry_fqid.split('/')[-1]
                entry = Entry.objects.get(uuid=entry_uuid)
            except Entry.DoesNotExist:
                return JsonResponse({"error": "Entry not found"}, status=404)
        else:
            # Remote entry - check if we have it locally
            entry = Entry.objects.filter(fqid=entry_fqid).first()
        
        # Check visibility rules
        if entry:
            if entry.visibility == "DELETED":
                return JsonResponse({"error": "Entry not found"}, status=404)
            
            # Visibility rules for commenting:
            # - PUBLIC → anyone can comment
            # - UNLISTED → anyone with link can comment (if they have FQID, they can comment)
            # - FRIENDS → only friends can comment
            if entry.visibility == "FRIENDS":
                # Check if author is friend of entry author
                # TODO: Implement friend checking
                # For now, only allow if commenting on own entry or if friends
                if entry.author.id != author.id:
                    # TODO: Check if author is in entry.author's friends list
                    # For now, reject if not own entry
                    return JsonResponse({"error": "Forbidden"}, status=403)
        else:
            # Remote entry - we can't check visibility locally
            # Allow the comment and let the remote node validate
            pass
        
        # Generate comment FQID (must be unique)
        base_url = get_base_url(request)
        import uuid as uuid_lib
        comment_uuid = str(uuid_lib.uuid4())
        comment_fqid = f"{base_url}/api/authors/{author.id}/comments/{comment_uuid}"
        
        # Create comment
        comment = Comment.objects.create(
            id=comment_fqid,
            author_id=author.id,
            author_fqid=get_author_fqid(author, request),
            entry_fqid=entry_fqid,
            entry_local=entry if entry else None,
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
    if is_local_url(entry_fqid, request):
        try:
            entry_uuid = entry_fqid.split('/')[-1]
            entry = Entry.objects.get(uuid=entry_uuid)
        except Entry.DoesNotExist:
            return  # Entry not found
    else:
        entry = Entry.objects.filter(fqid=entry_fqid).first()
    
    if not entry or entry.visibility == "DELETED":
        return  # Entry doesn't exist or is deleted
    
    # Store comment
    author_obj = comment_obj.get("author", {})
    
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
    
    Comment.objects.create(
        id=comment_id,
        author_fqid=author_obj.get("id"),
        author_object=author_obj,
        entry_fqid=entry_fqid,
        entry_local=entry if entry else None,
        comment=comment_obj.get("comment"),
        contentType=comment_obj.get("contentType", "text/plain"),
        published=published_dt
    )

def handle_inbox_follow(author, follow_obj, request):
    """Handle incoming follow request in inbox"""

    follower_obj = follow_obj.get("actor", {}) # "actor" field contains the follower's author object
    follower_fqid = follower_obj.get("id")
    followee_fqid = author.fqid

    if not follower_fqid or not followee_fqid:
        return

    # check if already following
    already_following = Follow.objects.filter(
        follower_fqid = follower_fqid,
        followee_fqid = followee_fqid
    ).exists()

    if not already_following:
    
        local_follower = Author.objects.filter(fqid = follower_fqid).first()

        if local_follower:
            follower_id = local_follower.id
        else:
            follower_id = None
        Follow.objects.create(
            follower_id = follower_id,
            follower_fqid = follower_fqid,
            followee_id = author.id,
            followee_fqid = followee_fqid,
        )


@swagger_auto_schema(
    method='post',
    operation_description="Receive items in author's inbox (comments, entries, follow requests, etc.)",
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        required=['type'],
        properties={
            'type': openapi.Schema(type=openapi.TYPE_STRING, description='Type: comment, entry, or follow'),
        }
    ),
    responses={200: openapi.Response('Item received'), 400: 'Bad request', 404: 'Author not found'}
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
    is_remote_node = authenticate_remote_node(request)
    
    # If request is from a remote node (has Basic Auth), verify it
    # Local requests can also use session auth, so we allow both
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Basic "):
        # Remote node request - must authenticate
        if not is_remote_node:
            return JsonResponse({"error": "Unauthorized"}, status=401)
    
    try:
        data = json.loads(request.body)
        item_type = data.get("type")
        
        # Get author
        try:
            author = Author.objects.get(id=author_serial)
        except Author.DoesNotExist:
            return JsonResponse({"error": "Author not found"}, status=404)
        
        if item_type == "comment":
            handle_inbox_comment(author, data, request)
            return JsonResponse({"message": "Comment received"}, status=200)
        elif item_type == "entry":
            # TODO: Handle entry in inbox
            return JsonResponse({"message": "Entry received"}, status=200)
        elif item_type == "follow":
            handle_inbox_follow(author, data, request)
            return JsonResponse({"message": "Follow request received"}, status = 200)
        else:
            return JsonResponse({"error": f"Unknown type: {item_type}"}, status=400)
    
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description="Get comments for a specific entry with pagination",
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Comments per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={200: openapi.Response('Comments list'), 404: 'Entry not found', 403: 'Forbidden'}
)
@api_view(['GET'])
def get_entry_comments(request, author_serial, entry_serial):
    """
    GET /api/authors/{AUTHOR_SERIAL}/entries/{ENTRY_SERIAL}/comments
    Get comments for a specific entry with pagination.
    """
    try:
        # Get entry
        try:
            entry = Entry.objects.get(author_id=author_serial, uuid=entry_serial)
        except Entry.DoesNotExist:
            return JsonResponse({"error": "Entry not found"}, status=404)
        
        # Check visibility
        author = get_authenticated_author(request)
        if entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)
        
        if entry.visibility == "FRIENDS" and (not author or entry.author.id != author.id):
            # TODO: Check if author is friend
            return JsonResponse({"error": "Forbidden"}, status=403)
        
        # Get comments
        comments = Comment.objects.filter(entry_local=entry).order_by('-published')
        
        # Pagination
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 5))
        
        paginator = Paginator(comments, size)
        page_obj = paginator.get_page(page)
        
        # Serialize comments
        comments_data = [serialize_comment(c, request) for c in page_obj]
        
        # Build response
        base_url = get_base_url(request)
        response = {
            "type": "comments",
            "id": f"{base_url}/api/authors/{author_serial}/entries/{entry_serial}/comments",
            "page_number": page,
            "size": size,
            "count": paginator.count,
            "src": comments_data
        }
        
        return JsonResponse(response)
    
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description="Get comments for an entry by FQID with pagination",
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Comments per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={200: openapi.Response('Comments list'), 404: 'Entry not found', 403: 'Forbidden'}
)
@api_view(['GET'])
def get_entry_comments_by_fqid(request, entry_fqid_encoded):
    """
    GET /api/entries/{ENTRY_FQID}/comments
    Get comments for an entry by FQID with pagination.
    """
    try:
        # Decode FQID (URL might be encoded)
        from urllib.parse import unquote
        entry_fqid = unquote(entry_fqid_encoded)
        
        # Find entry
        entry = None
        if is_local_url(entry_fqid, request):
            try:
                entry_uuid = entry_fqid.split('/')[-1]
                entry = Entry.objects.get(uuid=entry_uuid)
            except Entry.DoesNotExist:
                return JsonResponse({"error": "Entry not found"}, status=404)
        else:
            entry = Entry.objects.filter(fqid=entry_fqid).first()
        
        if not entry or entry.visibility == "DELETED":
            return JsonResponse({"error": "Entry not found"}, status=404)
        
        # Check visibility
        author = get_authenticated_author(request)
        if entry.visibility == "FRIENDS" and (not author or entry.author.id != author.id):
            # TODO: Check if author is friend
            return JsonResponse({"error": "Forbidden"}, status=403)
        
        # Get comments
        comments = Comment.objects.filter(entry_fqid=entry_fqid).order_by('-published')
        
        # Pagination
        page = int(request.GET.get('page', 1))
        size = int(request.GET.get('size', 5))
        
        paginator = Paginator(comments, size)
        page_obj = paginator.get_page(page)
        
        # Serialize comments
        comments_data = [serialize_comment(c, request) for c in page_obj]
        
        # Build response
        base_url = get_base_url(request)
        response = {
            "type": "comments",
            "id": f"{base_url}/api/entries/{entry_fqid_encoded}/comments",
            "page_number": page,
            "size": size,
            "count": paginator.count,
            "src": comments_data
        }
        
        return JsonResponse(response)
    
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@swagger_auto_schema(
    method='get',
    operation_description="Get stream of entries with visibility rules. Author can always see their own entries (except DELETED).",
    responses={200: openapi.Response('Stream of entries')}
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
        followed_fqids = Follow.objects.filter(follower_fqid=author.fqid).values_list("followee_fqid", flat = True) # get list of fqids that the author follows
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
    operation_description="Returns a JSON list of all authors on this node with pagination",
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Authors per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={200: openapi.Response('List of authors')}
)
@api_view(['GET'])
def authors_list(request):
    """
    GET /api/authors/
    Returns a JSON list of all authors on this node with pagination
    Query parameters:
        - page: page number to return (default 1)
        - size: authors per page (default 5)
    """

    # TODO Add authentication for local + remote, update tests

    authors = Author.objects.all().order_by('id') # get all the authors from the DB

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
    operation_description="Returns the JSON object for a specific author",
    responses={200: openapi.Response('Author object'), 404: 'Author not found'}
)
@swagger_auto_schema(
    method='put',
    operation_description="Update author (must be authenticated as that author)",
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        properties={
            'displayName': openapi.Schema(type=openapi.TYPE_STRING),
            'github': openapi.Schema(type=openapi.TYPE_STRING),
            'profileImage': openapi.Schema(type=openapi.TYPE_STRING),
            'profileDescription': openapi.Schema(type=openapi.TYPE_STRING),
        }
    ),
    responses={200: openapi.Response('Updated author object'), 401: 'Unauthorized'}
)
@api_view(['GET', 'PUT'])
def author_detail(request, author_identifier):
    """
    GET /api/authors/{AUTHOR_SERIAL} - Returns the JSON object for a specific author, or 404 if not found
    PUT /api/authors/{AUTHOR_SERIAL} - Update author (must be authenticated as that author), returns the updated author
    GET /api/authors/{AUTHOR_FQID} - for remote access to json obj of author
    """
    # TODO Add authentication on GET for local + remote then update tests

    # Path converters may pass UUID objsct for local authors, or a string/FQID.
    # Only URL-decode if string/FQID. UUIDs just need to be cast to str.
    if isinstance(author_identifier, uuid.UUID):
        author_identifier = str(author_identifier)
    else:
        author_identifier = unquote(str(author_identifier))

    author = None

    try:
        author = Author.objects.get(id=author_identifier)
    except (Author.DoesNotExist, ValidationError, ValueError):
        try:
            author = Author.objects.get(fqid=author_identifier)
        except Author.DoesNotExist:
            return JsonResponse({"error": "Author not found"}, status=404)
    
    if request.method == "GET":
        return JsonResponse(serialize_author(author, request))
    
    elif request.method == "PUT":

        if not request.user.is_authenticated or request.user != author.user:
            return JsonResponse({"error": "Unauthorized"}, status=401)

        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)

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
    operation_description="Get a list of authors that the specified author is following",
    responses={200: openapi.Response('Following list'), 403: 'Forbidden', 404: 'Author not found'}
)
@api_view(['GET'])
def author_following(request, author_serial):
    # warning: no pagination

    author = get_object_or_404(Author, id = author_serial)

    if (request.user != author.user):
        return JsonResponse({"error": "Forbidden"}, status = 403)
        
    follower_fqid = get_author_fqid(author, request)
    followings = Follow.objects.filter(
        Q(follower_id=author.id) | Q(follower_fqid=follower_fqid)
    ).distinct()
    following_list = []

    for f in followings:
        if f.followee_id:
            # local
            followee = Author.objects.get(id=f.followee_id)
            following_list.append(serialize_author(followee, request))
        else:
            # remote
            following_list.append({
                "id": f.followee_fqid,
                "type": "author",
                # TODO add more fields
            })

    return JsonResponse({"type": "following", "following": following_list})

@swagger_auto_schema(
    method='get',
    operation_description="Check if author is following another author",
    responses={200: openapi.Response('Following status'), 403: 'Forbidden'}
)
@swagger_auto_schema(
    method='put',
    operation_description="Follow another author",
    responses={200: openapi.Response('Follow request sent'), 403: 'Forbidden'}
)
@swagger_auto_schema(
    method='delete',
    operation_description="Unfollow another author",
    responses={200: openapi.Response('Unfollowed'), 403: 'Forbidden'}
)
@api_view(['DELETE', 'GET', 'PUT'])
def author_following_user(request, author_serial, foreign_author_fqid):
    """
        only local
    """
    foreign_author_fqid = unquote(foreign_author_fqid)

    author = get_object_or_404(Author, id = author_serial)

    if (request.user != author.user):
        return JsonResponse({"error": "Forbidden"}, status = 403)
    
    follower_fqid = get_author_fqid(author, request)

    if request.method == "GET":
        try:
            Follow.objects.get(follower_fqid = follower_fqid, followee_fqid = foreign_author_fqid)
        except Follow.DoesNotExist:
            return JsonResponse({"following": "false"})

        return JsonResponse({"following": "true"})
    
    elif request.method == "PUT":
        follow, created = Follow.objects.get_or_create(
            follower_fqid=follower_fqid,
            followee_fqid=foreign_author_fqid,
            defaults={"follower_id": author.id},
        )
        if not follow.follower_id:
            follow.follower_id = author.id
            follow.save(update_fields=["follower_id"])
        if created:
            # TODO post to their inbox if different node
            pass

            return JsonResponse({"following":"true", "message":"Sent follow request"})

        return JsonResponse({"following":"true", "message": "Already following"})


    elif request.method == "DELETE":
        try:
            follow = Follow.objects.get(
                follower_fqid=follower_fqid,
                followee_fqid=foreign_author_fqid
            )
            follow.delete()
            return JsonResponse({"following": "false", "message": "Unfollowed"}, status=200)
        
        except Follow.DoesNotExist:
            return JsonResponse({"following": "false", "message": "Not following"}, status=200)


def are_friends(fqid_a, fqid_b):
    """Return True if fqid_a and fqid_b mutually follow each other (i.e. they are friends)."""
    a_follows_b = Follow.objects.filter(follower_fqid=fqid_a, followee_fqid=fqid_b).exists()
    b_follows_a = Follow.objects.filter(follower_fqid=fqid_b, followee_fqid=fqid_a).exists()
    return a_follows_b and b_follows_a

def is_following(fqid_a, fqid_b):
    return Follow.objects.filter(follower_fqid=fqid_a, followee_fqid=fqid_b).exists()

@swagger_auto_schema(
    method='get',
    operation_description="Returns a list of all authors who follow the given author",
    responses={200: openapi.Response('Followers list'), 403: 'Forbidden', 404: 'Author not found'}
)
@api_view(['GET'])
def author_followers(request, author_serial):
    """
    GET /api/authors/<serial>/followers
    Returns a list of all authors who follow the given author.
    """
    author = get_object_or_404(Author, id=author_serial)

    if (request.user != author.user):
        return JsonResponse({"error": "Forbidden"}, status = 403)
    
    follows = Follow.objects.filter(followee_fqid=author.fqid)
    followers_list = []

    for f in follows:
        local_follower = Author.objects.filter(fqid=f.follower_fqid).first()
        if local_follower:
            followers_list.append(serialize_author(local_follower, request))
        else:
            # remote author — return minimal object
            followers_list.append({"type": "author", "id": f.follower_fqid})

    return JsonResponse({"type": "followers", "followers": followers_list})


@swagger_auto_schema(
    method='get',
    operation_description="Check if foreign author is following the specified author",
    responses={200: openapi.Response('Follower info'), 404: 'Not a follower', 403: 'Forbidden'}
)
@swagger_auto_schema(
    method='put',
    operation_description="Add foreign as a follower (used by local authors to accept follow requests)",
    responses={200: openapi.Response('Follower added'), 403: 'Forbidden'}
)
@swagger_auto_schema(
    method='delete',
    operation_description="Author removes a follower (deny follow request)",
    responses={200: openapi.Response('Follower removed'), 404: 'Not a follower', 403: 'Forbidden'}
)
@csrf_exempt
@api_view(['DELETE', 'GET', 'PUT'])
def author_followers_user(request, author_serial, foreign_author_fqid):
    """
    GET    /api/authors/<serial>/followers/<foreign_fqid> - check if foreign is following author (200 or 404)
    PUT    /api/authors/<serial>/followers/<foreign_fqid> - add foreign as a follower (used by remote nodes)
    DELETE /api/authors/<serial>/followers/<foreign_fqid> - author removes a follower
    """
    author = get_object_or_404(Author, id=author_serial)

    is_local_author = request.user == author.user
    is_remote_node = authenticate_remote_node(request)

    if (is_remote_node and request.method != "GET"):
        return JsonResponse({"error": "Method not allowed"}, status = 405)

    if (not is_remote_node and not is_local_author):
        return JsonResponse({"error": "Forbidden"}, status = 403)
    
    foreign_author_fqid = unquote(foreign_author_fqid)

    follow = Follow.objects.filter(
        follower_fqid=foreign_author_fqid,
        followee_fqid=author.fqid
    ).first()

    if request.method == "GET":
        if follow:
            foreign_author = Author.objects.get(fqid=foreign_author_fqid)
            if foreign_author:
                return JsonResponse(serialize_author(foreign_author, request))
            return JsonResponse({"type": "author", "id": foreign_author_fqid})
        return JsonResponse({"error": "Not a follower"}, status=404)

    elif request.method == "PUT" and is_local_author:
        # used by only local authors to accept follow requests
        if not follow:
            # TODO check for follow request object before doing below
            foreign_local = Author.objects.filter(fqid=foreign_author_fqid).first()
            Follow.objects.create(
                follower_id=foreign_local.id if foreign_local else None,
                follower_fqid=foreign_author_fqid,
                followee_id=author.id,
                followee_fqid=author.fqid,
            )
        return JsonResponse({"message": "Follower added"}, status=200)

    elif request.method == "DELETE" and is_local_author:
        # local author removes a follower from their followers list
        # TODO (REQUIRED) also check for a follow request object and delete it if so
        """
        REQUIRED: Used by AUTHOR_SERIAL to deny follow request.
        OPTIONAL: Used to revoke follow request once it's already been accepted. (There's no user story for revoking follow requests after they're accepted.)
        Must return 404 if there is no matching follow request or follower.
        """
        if follow:
            follow.delete()
            return JsonResponse({"message": "Follower removed"}, status=200)
        return JsonResponse({"error": "Not a follower"}, status=404)


@swagger_auto_schema(
    method='get',
    operation_description="Get list of pending follow requests for the author",
    responses={200: openapi.Response('Follow requests list'), 403: 'Forbidden', 404: 'Author not found'}
)
@api_view(['GET'])
def author_follow_requests(request, author_serial):
    """
    just return the filtered FollowRequest(s)
    """
    pass

@swagger_auto_schema(
    method='get',
    operation_description="Retrieve a single entry",
    responses={200: openapi.Response('Entry object'), 404: 'Entry not found', 403: 'Forbidden'}
)
@swagger_auto_schema(
    method='put',
    operation_description="Update an entry (author only)",
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        properties={
            'title': openapi.Schema(type=openapi.TYPE_STRING),
            'description': openapi.Schema(type=openapi.TYPE_STRING),
            'content': openapi.Schema(type=openapi.TYPE_STRING),
            'contentType': openapi.Schema(type=openapi.TYPE_STRING),
            'visibility': openapi.Schema(type=openapi.TYPE_STRING),
        }
    ),
    responses={200: openapi.Response('Updated entry'), 403: 'Forbidden', 400: 'Bad request'}
)
@swagger_auto_schema(
    method='delete',
    operation_description="Soft-delete an entry (author only)",
    responses={200: openapi.Response('Entry deleted'), 403: 'Forbidden', 404: 'Entry not found'}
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
    is_local_author = request.user.is_authenticated and request.user == author.user
    is_local_user = request.user.is_authenticated
    is_remote_node = authenticate_remote_node(request)

    if (is_remote_node and request.method != "GET"):
        return JsonResponse({"error": "Method not allowed"}, status=405)

    if (not is_local_user and not is_remote_node):
        return JsonResponse({"error": "Forbidden"}, status=403)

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
            
        if is_local_author:
            # can always see our own posts
            return JsonResponse(serialize_entry(entry, request))
        
        if is_local_user:
            if entry.visibility == "FRIENDS":
                if are_friends(request.user.author.fqid, author.fqid):
                    return JsonResponse(serialize_entry(entry, request))
                else:
                    return JsonResponse({"error": "Forbidden"}, status=403)

            else:
                return JsonResponse(serialize_entry(entry, request))

        return JsonResponse({"error": "Forbidden"}, status=403)

    if not is_local_author:
        return JsonResponse({"error": "Forbidden: you can only modify your own entries"}, status=403)

    if request.method == "PUT":
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({"error": "Invalid JSON"}, status=400)

        # update allowed fields; ignore read-only fields like id, author, published
        entry.title = data.get("title", entry.title)
        entry.description = data.get("description", entry.description)
        entry.content = data.get("content", entry.content)
        entry.content_type = data.get("contentType", entry.content_type)
        entry.visibility = data.get("visibility", entry.visibility)
        entry.save()
        return JsonResponse(serialize_entry(entry, request))

    if request.method == "DELETE":
        entry.visibility = "DELETED"
        entry.save()
        return JsonResponse({"message": "Entry deleted"}, status=200)
    

@swagger_auto_schema(
    method='get',
    operation_description="Get the public entry by FQID (friends only must be authenticated)",
    responses={200: openapi.Response('Entry object'), 404: 'Entry not found', 403: 'Forbidden'}
)
@api_view(['GET'])
def entry_by_fqid(request, entry_fqid):
    entry = get_object_or_404(Entry, entry_fqid)

    if entry.visibility == "DELETED":
        return JsonResponse({"error": "Entry not found"}, status=404)
    # TODO finish

@swagger_auto_schema(
    method='get',
    operation_description="Get entries for an author with visibility rules. If authenticated as that author, return all except DELETED. If not authenticated, only PUBLIC entries.",
    manual_parameters=[
        openapi.Parameter('page', openapi.IN_QUERY, description="Page number", type=openapi.TYPE_INTEGER, default=1),
        openapi.Parameter('size', openapi.IN_QUERY, description="Entries per page", type=openapi.TYPE_INTEGER, default=5),
    ],
    responses={200: openapi.Response('Entries list'), 404: 'Author not found'}
)
@swagger_auto_schema(
    method='post',
    operation_description="Create a new entry (author only)",
    request_body=openapi.Schema(
        type=openapi.TYPE_OBJECT,
        properties={
            'title': openapi.Schema(type=openapi.TYPE_STRING),
            'description': openapi.Schema(type=openapi.TYPE_STRING),
            'content': openapi.Schema(type=openapi.TYPE_STRING),
            'contentType': openapi.Schema(type=openapi.TYPE_STRING, default='text/plain'),
            'visibility': openapi.Schema(type=openapi.TYPE_STRING, default='PUBLIC'),
        }
    ),
    responses={201: openapi.Response('Entry created'), 403: 'Forbidden', 400: 'Bad request'}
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
    is_remote_node = authenticate_remote_node(request)

    if request.method == "GET":
        entries = Entry.objects.filter(author=author).exclude(visibility="DELETED").order_by("-published")

        if is_local_author:
            pass
        elif is_local_user and are_friends(author.fqid, request.user.author.fqid):
            pass
        elif request.user.is_authenticated and is_following(request.user.author.fqid, author.fqid):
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
        
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({"error": "Invalid JSON"}, status=400)
        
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
        return JsonResponse(serialize_entry(entry, request), status=201)