import base64, threading, logging, uuid
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.contrib.auth import login, authenticate, logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponseForbidden, HttpResponse
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Count, Max, Q
from django.core.paginator import Paginator
from requests import request
from .models import Entry, Author, EntryImage, Follow, FollowRequest, Like, Comment, Node
from .forms import EntryForm, AuthorProfileForm, NodeForm
from app.federation import _normalize_host, try_push_entry_to_remote_followers, post_to_remote_inbox, get_node_for_host, get_remote_author
from app.api_views import serialize_author, serialize_follow_request, _extract_author_id_from_fqid

logger = logging.getLogger(__name__)

def is_follower(viewer, author):
    '''Helper function to check if the logged-in user is a follower of the given author.'''
    return Follow.objects.filter(
        follower_fqid=viewer.fqid, 
        followee_fqid=author.fqid).exists()

def authors_are_friends(author1, author2):
    '''Helper function to check if two authors are friends (mutually following each other).'''
    return (
        Follow.objects.filter(follower_fqid=author1.fqid, followee_fqid=author2.fqid).exists()
        and
        Follow.objects.filter(follower_fqid=author2.fqid, followee_fqid=author1.fqid).exists()
    )

def serialize_remote_author(request, author):
    """
    Serialize remote author to API format.
    """

    profile_image = author.profile_image
    if profile_image and profile_image.startswith("/"):
        profile_image = request.build_absolute_uri(profile_image)

    return {
        "type": "author",
        "id": author.fqid,
        "host": author.host,
        "displayName": author.display_name or author.username,
        "github": author.github,
        "profileImage": profile_image,
        "web": author.web,
    }
    
#story #9: make entries
@login_required
def create_entry(request):
    # get the Author associated with the logged-in user
    current_author = request.user.author

    if not current_author.fqid or not current_author.host or not current_author.web: # changes to check if ANY of the three URL fields are missing
        assign_author_urls(current_author, request)

    if request.method == 'POST':
        form = EntryForm(request.POST, request.FILES)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.author = current_author
            entry.save()
            images = request.FILES.getlist('images')
            if images:
                raw = images[0].read()
                encoded = base64.b64encode(raw).decode('utf-8')
                ext = (images[0].name or '').lower()
                ct = Entry.IMAGE_PNG if ext.endswith('.png') else Entry.IMAGE_JPEG
                entry.content = encoded
                entry.content_type = ct
                entry.save(update_fields=['content', 'content_type'])
                for idx, f in enumerate(images[1:], start=0):
                    f_raw = f.read()
                    f_ext = (f.name or '').lower()
                    f_ct = 'image/png;base64' if f_ext.endswith('.png') else 'image/jpeg;base64'
                    EntryImage.objects.create(
                        entry=entry,
                        image_data=base64.b64encode(f_raw).decode('utf-8'),
                        image_content_type=f_ct,
                        order=idx,
                    )
            try_push_entry_to_remote_followers(entry, request)
            return redirect('stream')
    else:
        form = EntryForm()
    
    return render(request, 'create_entry.html', {'form': form})

def user_is_author_owner(request_user, author):
    '''Helper function to check if the logged-in user is the owner of the given author profile.'''
    return request_user.is_authenticated and author.user == request_user

#story #28: view stream story #21: Stream shows all posts except deleted
# tentative for now, confirm with hazel/ta if its correct - auto sync new github activity when author loads stream
def stream_view(request):
    if request.user.is_authenticated and getattr(request.user, "author", None):
        author = request.user.author
        if author and author.github:
            def _sync_github():
                from app.models import Author as AuthorModel
                from app.github_activity import sync_author_github_activity
                try:
                    a = AuthorModel.objects.get(id=author.id)
                    sync_author_github_activity(a)
                except Exception:
                    pass
            t = threading.Thread(target=_sync_github, daemon=True)
            t.start()
    #filtering out deleted (#62)
    entries = Entry.objects.select_related(
        'author', 'author__user'
    ).prefetch_related(
        'entry_images', 'comments'
    ).exclude(
        visibility='DELETED'
    ).order_by('-published')

    # Visibility filtering
    if not request.user.is_authenticated:
        entries = entries.filter(visibility="PUBLIC")

    else:
        viewer = request.user.author

        # preload follow relationships
        following = set(
            Follow.objects.filter(follower_fqid=viewer.fqid)
            .values_list("followee_fqid", flat=True)
        )

        followers = set(
            Follow.objects.filter(followee_fqid=viewer.fqid)
            .values_list("follower_fqid", flat=True)
        )

        friends = following.intersection(followers)

        visible_entries = []

        for entry in entries:

            # author can always see their own entries
            if entry.author == viewer:
                visible_entries.append(entry)

            elif entry.visibility == "PUBLIC":
                visible_entries.append(entry)

            elif entry.visibility == "UNLISTED":
                if entry.author.fqid in following:
                    visible_entries.append(entry)

            elif entry.visibility == "FRIENDS":
                if entry.author.fqid in friends:
                    visible_entries.append(entry)

        entries = visible_entries

    entry_like_counts = _get_entry_like_counts(request, entries)
    for e in entries:
        e.like_count = entry_like_counts.get(str(e.uuid), 0)
    return render(request, 'stream.html', {'entries': entries})

def _get_entry_like_counts(request, entries):
    """Build dict of entry uuid -> like count for display (same matching rules as GET .../likes)."""
    if not entries:
        return {}
    from app.api_views import _entry_like_q
    from app.models import Like

    result = {}
    for e in entries:
        result[str(e.uuid)] = Like.objects.filter(_entry_like_q(e, request)).count()
    return result


#story 35: authors can view PUBLIC entries
def public_stream_view(request):
    entries = Entry.objects.select_related('author', 'author__user').prefetch_related('entry_images', 'comments').filter(visibility='PUBLIC').order_by('-published')
    entry_like_counts = _get_entry_like_counts(request, entries)
    for e in entries:
        e.like_count = entry_like_counts.get(str(e.uuid), 0)
    return render(request, 'public_stream_view.html', {'entries': entries})

#story #29: link to entry
#story #26: Friends can see friends only, unlisted, and public entries,
#story #27: Followes can see unlisted and public entries, but not friends-only entries
#story #30: Only friends can see friends-only entries
def entry_detail(request, pk):
    entry = get_object_or_404(
        Entry.objects.select_related('author', 'author__user')
        .prefetch_related('entry_images'),
        pk=pk
    )

    # For remote-origin entries, pull latest canonical payload before rendering.
    # This keeps local read views in sync when the source node mutates nested
    # comments/likes without inbox fanout of a new entry object.
    try:
        entry_fqid = (entry.fqid or "").strip().rstrip("/")
        if entry_fqid:
            local_api_host = _normalize_host(f"{request.scheme}://{request.get_host()}/api/")
            entry_api_host = _normalize_host(entry_fqid)
            if entry_api_host and entry_api_host != local_api_host:
                node = get_node_for_host(entry_api_host)
                node_password = node.get_password_for_outbound() if node else None
                if node and node_password:
                    import requests
                    resp = requests.get(
                        entry_fqid,
                        headers={"Accept": "application/json"},
                        auth=(node.username, node_password),
                        timeout=12,
                    )
                    if resp.status_code in (200, 201):
                        payload = resp.json() if resp.content else {}
                        if isinstance(payload, dict) and str(payload.get("type", "")).lower() == "entry":
                            from app.api_views import handle_inbox_entry
                            recipient = request.user.author if request.user.is_authenticated and getattr(request.user, "author", None) else entry.author
                            handle_inbox_entry(recipient, payload, request)
                            entry = get_object_or_404(
                                Entry.objects.select_related('author', 'author__user').prefetch_related('entry_images'),
                                pk=pk
                            )
    except Exception:
        logger.exception("entry_detail: remote entry refresh failed for pk=%s", pk)

    # deleted entries are never visible
    if entry.visibility == 'DELETED':
        return HttpResponseForbidden("Entry deleted")

    from app.api_views import get_entry_fqid
    base = f"{request.scheme}://{request.get_host()}"
    entry_fqid = get_entry_fqid(entry, request)
    is_entry_owner = request.user.is_authenticated and getattr(request.user, 'author', None) and request.user.author.id == entry.author.id
    ctx = {
        'entry': entry,
        'api_base': base,
        'entry_fqid': entry_fqid,
        'author_id': str(entry.author.id),
        'entry_uuid': str(entry.uuid),
        'current_author_id': str(request.user.author.id) if request.user.is_authenticated and getattr(request.user, 'author', None) else None,
        'can_delete_comments': is_entry_owner,
        'request_host': request.get_host(),
        'request_scheme': getattr(request, 'scheme', 'https' if request.is_secure() else 'http'),
    }

    if entry.visibility == 'PUBLIC' or entry.visibility == "UNLISTED":
        return render(request, 'entry_detail.html', ctx)

    if not request.user.is_authenticated:
        return HttpResponseForbidden("Not allowed")

    viewer = request.user.author
    owner = entry.author

    if viewer == owner:
        return render(request, 'entry_detail.html', ctx)

    # preload follow relationships
    following = set(
        Follow.objects.filter(follower_fqid=viewer.fqid)
        .values_list("followee_fqid", flat=True)
    )

    followers = set(
        Follow.objects.filter(followee_fqid=viewer.fqid)
        .values_list("follower_fqid", flat=True)
    )

    friends = following.intersection(followers)

# Unlisted Entry
# - Anyone can access it by URL.

#    if entry.visibility == 'UNLISTED':
#        if owner.fqid in following or owner.fqid in friends:
#            return render(request, 'entry_detail.html', ctx)
#        return HttpResponseForbidden("Unlisted entry")


    if entry.visibility == 'FRIENDS':
        if owner.fqid in friends:
            return render(request, 'entry_detail.html', ctx)
        return HttpResponseForbidden("Friends only entry")

    return HttpResponseForbidden("Not allowed")

def assign_author_urls(author, request):
    """
    Assigns the FQID, host, and web fields for an Author based on the current request.
    Used when creating a new Author to ensure their URLs are properly set up for the API
    """

    base = f"{request.scheme}://{request.get_host()}" # gets the base URL like "http://localhost:8000"

    author.fqid = f"{base}/api/authors/{author.id}"
    author.host = f"{base}/api/"
    author.web = f"{base}/authors/{author.id}"

    author.save() # save to DB 

def author_profile(request, author_serial):
    """
    Displays an author's public profile page with their public entries.
    Passes is_following, is_self, has_pending_request, and pending_requests to the template.
    """

    author = get_object_or_404(Author, id=author_serial)
    entries = Entry.objects.select_related('author', 'author__user').prefetch_related('entry_images').filter(author=author, visibility__in=["PUBLIC", "UNLISTED", "FRIENDS"]).order_by("-published")

    if not author.fqid or not author.host or not author.web:
        assign_author_urls(author, request)

    followers_count = Follow.objects.filter(followee_fqid=author.fqid).count()
    following_count = Follow.objects.filter(follower_fqid=author.fqid).count()

    is_following = False
    is_self = False
    has_pending_request = False  # has the logged-in user already sent a follow request?
    pending_requests = []         # follow requests waiting for this author to approve/deny
    pending_signup_requests = []  # admin-only: local authors awaiting approval

    if request.user.is_authenticated:
        try:
            current_author = request.user.author
            if not current_author.fqid or not current_author.host or not current_author.web:
                assign_author_urls(current_author, request)

            is_self = (current_author.id == author.id)
            is_following = Follow.objects.filter(
                follower_fqid=current_author.fqid,
                followee_fqid=author.fqid
            ).exists()
            has_pending_request = FollowRequest.objects.filter(
                requester=current_author,
                target=author
            ).exists()

            # if viewing your own profile, show who wants to follow you
            if is_self:
                pending_requests = FollowRequest.objects.filter(target=author)
                # If node admin, show pending signup approvals
                if request.user.is_staff or request.user.is_superuser:
                    pending_signup_requests = Author.objects.select_related("user").filter(
                        is_approved=False,
                        user__isnull=False,
                        user__is_staff=False,
                        user__is_superuser=False,
                    ).exclude(id=current_author.id)
                    pending_signup_requests = pending_signup_requests.order_by("username")
        except Author.DoesNotExist:
            pass

    if not request.user.is_authenticated:
        entries = entries.filter(visibility="PUBLIC")
    elif not is_self:
        current_author = request.user.author
        if authors_are_friends(current_author, author):
            pass
        elif is_following:
            entries = entries.filter(visibility__in=["PUBLIC", "UNLISTED"])
        else:
            entries = entries.filter(visibility="PUBLIC")

    return render(request, "author_profile.html", {
        "author": author,
        "entries": entries,
        "is_following": is_following,
        "is_self": is_self,
        "has_pending_request": has_pending_request,
        "followers_count": followers_count,
        "following_count": following_count,
        "pending_requests": pending_requests,
        "pending_signup_requests": pending_signup_requests,
    })


@login_required
@require_POST
def approve_signup_request_view(request, author_serial, pending_author_id):
    """
    Node admin approves a pending local signup (Author.is_approved=False).
    Only staff/superuser can approve, and only from their own profile page.
    """
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponseForbidden("Only a node admin can approve signups.")
    if str(getattr(request.user, "author", None).id) != str(author_serial):
        return HttpResponseForbidden("You can only approve signups from your own profile.")

    pending_author = get_object_or_404(Author, id=pending_author_id)
    if (
        pending_author.is_approved
        or not pending_author.user
        or pending_author.user.is_staff
        or pending_author.user.is_superuser
    ):
        return HttpResponseForbidden("Not a pending regular local user.")

    with transaction.atomic():
        # Re-check under lock-ish conditions (best-effort in SQLite)
        pending_author.refresh_from_db()
        if pending_author.is_approved:
            return HttpResponseForbidden("User is already approved.")
        pending_author.is_approved = True
        pending_author.save(update_fields=["is_approved"])
    return redirect("author_profile", author_serial=author_serial)


@login_required
@require_POST
def deny_signup_request_view(request, author_serial, pending_author_id):
    """
    Node admin denies a pending local signup.
    Denial removes the local account (deletes User, cascades Author).
    """
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponseForbidden("Only a node admin can deny signups.")
    if str(getattr(request.user, "author", None).id) != str(author_serial):
        return HttpResponseForbidden("You can only deny signups from your own profile.")

    pending_author = get_object_or_404(Author, id=pending_author_id)
    if (
        pending_author.is_approved
        or not pending_author.user
        or pending_author.user.is_staff
        or pending_author.user.is_superuser
    ):
        return HttpResponseForbidden("Not a pending regular local user.")

    with transaction.atomic():
        # Refresh + verify still pending
        pending_author.refresh_from_db()
        if pending_author.is_approved:
            return HttpResponseForbidden("Cannot deny an already-approved user.")

        # Delete the Django user if present; Author will cascade-delete via OneToOne.
        # If somehow there's no User, delete the Author record directly.
        user = pending_author.user
        if user:
            user.delete()
        else:
            pending_author.delete()
    return redirect("author_profile", author_serial=author_serial)


@login_required
def admin_dashboard_view(request):
    """
    Admin-only dashboard (BankDash-style) with global metrics and per-user metrics.
    Access restricted to staff/superuser. Non-admins receive 403 Forbidden.
    """
    if not (request.user.is_staff or request.user.is_superuser):
        return redirect("stream")

    # Global metrics
    all_authors = Author.objects.filter(user__isnull=False).exclude(
        Q(user__is_staff=True) | Q(user__is_superuser=True)
    )
    total_users = all_authors.count()
    pending_approvals = all_authors.filter(is_approved=False).count()
    approved_users = all_authors.filter(is_approved=True).count()

    total_posts = Entry.objects.exclude(visibility="DELETED").count()
    total_comments = Comment.objects.count()
    total_follows = Follow.objects.count()
    total_likes = Like.objects.count()
    total_follow_requests = FollowRequest.objects.count()

    # Recent signups (last 7 days)
    from django.utils import timezone
    from datetime import timedelta
    week_ago = timezone.now() - timedelta(days=7)
    recent_signups = all_authors.filter(user__date_joined__gte=week_ago).count()

    # Per-user metrics for non-admin users
    user_metrics = []
    for author in all_authors.select_related("user").order_by("-user__date_joined")[:100]:
        u = author.user
        if not u or u.is_staff or u.is_superuser:
            continue

        posts_count = Entry.objects.filter(author=author).exclude(visibility="DELETED").count()
        comments_by_count = Comment.objects.filter(author_id=author.id).count()
        comments_on_count = Comment.objects.filter(entry__author=author).count()
        followers_count = Follow.objects.filter(followee_fqid=author.fqid).count() if author.fqid else 0
        following_count = Follow.objects.filter(follower_fqid=author.fqid).count() if author.fqid else 0
        likes_given = Like.objects.filter(author_id=author.id).count()
        last_post = Entry.objects.filter(author=author).exclude(visibility="DELETED").aggregate(m=Max("published"))["m"]

        user_metrics.append({
            "author": author,
            "user": u,
            "posts_count": posts_count,
            "comments_by_count": comments_by_count,
            "comments_on_count": comments_on_count,
            "followers_count": followers_count,
            "following_count": following_count,
            "likes_given": likes_given,
            "last_post_date": last_post,
            "signup_date": u.date_joined,
            "is_approved": author.is_approved,
        })

    return render(request, "admin_dashboard.html", {
        "total_users": total_users,
        "pending_approvals": pending_approvals,
        "approved_users": approved_users,
        "total_posts": total_posts,
        "total_comments": total_comments,
        "total_follows": total_follows,
        "total_likes": total_likes,
        "total_follow_requests": total_follow_requests,
        "recent_signups": recent_signups,
        "user_metrics": user_metrics,
    })


@login_required
def nodes_manage_view(request):
    """
    Node admin: manage remote node connections (URL, username, password).
    Staff/superuser only.
    """
    if not (request.user.is_staff or request.user.is_superuser):
        return redirect("stream")

    nodes = Node.objects.all().order_by("host")
    form = NodeForm()

    verify_message = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add":
            form = NodeForm(request.POST)
            if form.is_valid():
                try:
                    node = form.save()
                    ok, msg = form.verify_connection(
                        node.host, node.username,
                        form.cleaned_data.get("password", ""),
                    )
                    if ok:
                        add_author_success, add_authors_msg = form.add_authors(node.host, node.username, form.cleaned_data.get("password", ""))
                        if add_author_success:
                            messages.success(request, f"Node added successfully and remote authors added locally {msg} {add_authors_msg}")
                        else:
                            messages.success(request, f"Node added successfully but remote authors not added locally {msg} {add_authors_msg}")
                    else:
                        messages.warning(
                            request,
                            f"Node saved but verification failed: {msg}. "
                            "Check Remote Nodes and test the connection."
                        )
                    return redirect("nodes_manage")
                except ValidationError as e:
                    form.add_error(None, str(e))
                except Exception as e:
                    form.add_error(None, f"Could not save node: {str(e)[:200]}")
        elif action == "delete":
            node_id = request.POST.get("node_id")
            try:
                node = Node.objects.get(pk=node_id)
                host_base = node.host.rstrip("/")
                follow_qs = Follow.objects.filter(
                    Q(follower_fqid__startswith=host_base) |    # To also remove follows where the remote node is the follower
                    Q(followee_fqid__startswith=host_base)
                )

                # delete local copies of authors?

                removed = follow_qs.count()
                follow_qs.delete()
                node.delete()

                messages.success(request, f"Removed node {node.host} and {removed} follow relations.")
                return redirect("nodes_manage")
                
            except Node.DoesNotExist:
                messages.warning(request, "Node was already removed.")
                return redirect("nodes_manage")
        elif action in ("disable", "enable"):
            node_id = request.POST.get("node_id")
            # try to find the node and update its is_active status
            # if not found, show warning
            try:
                node = Node.objects.get(pk=node_id)
                node.is_active = (action == "enable")
                node.save(update_fields=["is_active"])
                if node.is_active:
                    state = "enabled"
                else:
                    state = "disabled"
                messages.success(request, f"Node {node.host} {state}.")
                return redirect("nodes_manage")
            except Node.DoesNotExist:
                messages.warning(request, "Node not found.")
                return redirect("nodes_manage")

    node_suggestions = list(
        Author.objects.exclude(host__isnull=True)
        .exclude(host="")
        .values_list("host", flat=True)
        .distinct()
    )
    node_suggestions.extend(nodes.values_list("host", flat=True))
    node_suggestions = sorted(set(h.rstrip("/") + "/" for h in node_suggestions if h))

    return render(
        request,
        "nodes_manage.html",
        {"nodes": nodes, "form": form, "node_suggestions": node_suggestions},
    )


@login_required
def node_edit_view(request, node_id):
    """Edit a remote node. Staff only."""
    if not (request.user.is_staff or request.user.is_superuser):
        return redirect("stream")

    node = get_object_or_404(Node, pk=node_id)

    if request.method == "POST":
        form = NodeForm(request.POST, instance=node)
        if form.is_valid():
            try:
                node = form.save()
                pwd = form.cleaned_data.get("password")
                if pwd:
                    ok, msg = form.verify_connection(node.host, node.username, pwd)
                    if ok:
                        messages.success(request, f"Node updated. {msg}")
                    else:
                        messages.warning(request, f"Saved but verification failed: {msg}")
                else:
                    messages.success(request, "Node updated.")
                return redirect("nodes_manage")
            except ValidationError as e:
                form.add_error(None, str(e))
            except Exception as e:
                form.add_error(None, f"Could not save: {str(e)[:200]}")
    else:
        form = NodeForm(instance=node)

    return render(request, "node_edit.html", {"form": form, "node": node})


@login_required
def admin_authors_view(request):
    """
        Handles displaying the Find Friends UI, searching existing authors,
        and fetching/following new remote authors via POST.
    """
    current_author = getattr(request.user, "author", None)

    # --- 1. HANDLE REMOTE AUTHOR ADDITION (POST) ---
    if request.method == 'POST' and 'add_remote' in request.POST:
        remote_fqid = request.POST.get('remote_fqid', '').strip()
        
        # Fetch the author from the remote node
        author_data = get_remote_author(remote_fqid)
        
        if author_data and author_data.get('type') == 'author':
            remote_id = str(author_data.get('id', remote_fqid))
            
            # Map remote fields safely to local fields
            web_url = author_data.get('page') or author_data.get('url') or author_data.get('web') or ''
            bio = author_data.get('description') or author_data.get('profileDescription') or ''

            author_obj, created = Author.objects.update_or_create(
                fqid=remote_id,
                defaults={
                    'username': author_data.get('displayName', f"remote-{str(remote_fqid)[:8]}").replace(' ', ''),
                    'display_name': author_data.get('displayName', ''),
                    'host': author_data.get('host', ''),
                    'github': author_data.get('github', ''),
                    'profile_image': author_data.get('profileImage', ''),
                    'web': web_url,
                    'profile_description': bio,
                    'is_local': False,
                    'is_approved': True
                }
            )

            messages.success(request, f"Successfully found remote author: {author_obj.display_name}")

            # Trigger the follow action automatically using existing serializers
            if current_author:
                if not current_author.fqid:
                    assign_author_urls(current_author, request)
                
                # Build payload using the same serializers the API uses
                payload = serialize_follow_request(
                    serialize_author(current_author, request),
                    serialize_author(author_obj, request)
                )

                node_base = _normalize_host(author_obj.host)
                node = Node.objects.filter(host=node_base).first()
                
                if node:
                    inbox_url = f"{author_obj.fqid.rstrip('/')}/inbox"
                    success = post_to_remote_inbox(node, inbox_url, payload)
                    if success:
                        # Remote follows don't get accepts/denies, so we create the Follow directly
                        Follow.objects.get_or_create(
                            follower_fqid=current_author.fqid,
                            followee_fqid=author_obj.fqid,
                            defaults={"follower_id": current_author.id}
                        )
                        messages.success(request, "Follow request sent and recorded!")
                    else:
                        messages.error(request, "Found author, but failed to send follow request to their inbox.")
                else:
                    messages.error(request, "Node not found in database by host")
        else:
            messages.error(request, "Could not fetch author from that URL. Verify the FQID and Node connection.")
            
        return redirect('admin_authors')


    # --- 2. HANDLE SEARCH & DISPLAY (GET) ---
    query = (request.GET.get("q") or "").strip()
    page_number = request.GET.get("page", "1")

    authors_qs = Author.objects.filter(is_approved=True).order_by("display_name", "username")
    
    if query:
        authors_qs = authors_qs.filter(
            Q(display_name__icontains=query) | 
            Q(username__icontains=query) | 
            Q(fqid__icontains=query) | 
            Q(host__icontains=query)
        )

    paginator = Paginator(authors_qs, 25)
    authors_page = paginator.get_page(page_number)
    
    following_fqids = set()
    pending_target_ids = set()
    
    if current_author:
        if not current_author.fqid or not current_author.host or not current_author.web:
            assign_author_urls(current_author, request)
        following_fqids = set(
            Follow.objects.filter(follower_fqid=current_author.fqid)
            .exclude(followee_fqid__isnull=True)
            .values_list("followee_fqid", flat=True)
        )
        pending_target_ids = set(
            FollowRequest.objects.filter(requester=current_author).values_list("target_id", flat=True)
        )

    for listed_author in authors_page.object_list:
        listed_author.can_follow = bool(current_author and listed_author.id != current_author.id and listed_author.fqid)
        listed_author.is_following = bool(listed_author.fqid and listed_author.fqid in following_fqids)
        listed_author.has_pending_request = bool(listed_author.id in pending_target_ids)

    return render(
        request,
        "stored_authors.html",
        {
            "authors_page": authors_page,
            "q": query,
            "current_author": current_author,
        },
    )


def author_followers_view(request, author_serial):
    author = get_object_or_404(Author, id=author_serial)
    if not author.fqid:
        assign_author_urls(author, request)

    follow_rows = Follow.objects.filter(followee_fqid=author.fqid).select_related()
    followers = []
    for f in follow_rows:
        # Check local DB by fqid
        local = Author.objects.filter(fqid=f.follower_fqid).first()
        if local:
            followers.append(local)

    return render(request, "follow_list.html", {
        "subject": author,
        "list_type": "Followers",
        "authors": followers,
    })


def author_following_view(request, author_serial):
    author = get_object_or_404(Author, id=author_serial)
    if not author.fqid:
        assign_author_urls(author, request)

    follow_rows = Follow.objects.filter(follower_fqid=author.fqid).select_related()
    following = []
    for f in follow_rows:
        local = Author.objects.filter(fqid=f.followee_fqid).first()
        if local:
            following.append(local)

    return render(request, "follow_list.html", {
        "subject": author,
        "list_type": "Following",
        "authors": following,
    })


def signup_view(request):
    """Create account; new users are pending admin approval and redirected to pending page."""
    if request.user.is_authenticated:
        author = getattr(request.user, "author", None)
        if author and author.is_approved:
            return redirect("stream")
        if author and not author.is_approved:
            return redirect("pending_approval")
    if request.method == "POST":
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            # Author created by post_save signal with is_approved=False
            login(request, user)
            return redirect("pending_approval")
    else:
        form = UserCreationForm()
    return render(request, "signup.html", {"form": form})


def pending_approval_view(request):
    """Shown to authenticated users whose account is pending admin approval."""
    if not request.user.is_authenticated:
        return redirect("login")
    author = getattr(request.user, "author", None)
    # If the user is a Django admin (staff/superuser), do not show the pending page.
    # Mark their Author approved (if necessary), log them out, and send them to login.
    # This matches the expected behavior when creating new admins and avoids confusion.
    if author and (request.user.is_staff or request.user.is_superuser):
        if not author.is_approved:
            author.is_approved = True
            author.save(update_fields=["is_approved"])
        logout(request)
        return redirect("login")

    if author and author.is_approved:
        return redirect("stream")

    return render(request, "pending_approval.html")

# story #7: authors can edit their profile
@login_required
def edit_profile_view(request, pk):

    author = get_object_or_404(Author, id=pk)

    #Security check to ensure users cannot edit others profiles
    if author.user != request.user:
        return HttpResponseForbidden("You cannot edit someone else's profile.")

    if request.method == "POST":
        form = AuthorProfileForm(request.POST, instance=author)
        if form.is_valid():
            form.save()
            return redirect("author_profile", author_serial=author.id)  # redirect to profile page
    else:
        form = AuthorProfileForm(instance=author)

    entries = Entry.objects.select_related('author', 'author__user').filter(author=author, visibility__in=['PUBLIC', 'UNLISTED', 'FRIENDS']).order_by('-published')

    return render(request, "edit_profile_view.html", {"form": form, "author": author, "entries": entries})


#US #17 Authors can delete their posts (soft delete by setting visibility to DELETED)
@login_required
@require_POST
def delete_entry_view(request, pk):
    entry = get_object_or_404(Entry, pk=pk)

    if entry.author.user != request.user:
        return HttpResponseForbidden("You cannot delete someone else's post.")

    entry.visibility = "DELETED"
    entry.save()
    try_push_entry_to_remote_followers(entry, request)
    return redirect("author_profile", author_serial=entry.author.id)

# Story #36 + #38: Authors can send follow requests to local authors
@login_required
@require_POST
def follow_author_view(request, author_serial):
    """
    Handles follow/unfollow for authors from UI buttons.
    - If already following: unfollows immediately.
    - If a pending follow request exists: cancels it.
    - Otherwise: creates a local FollowRequest OR sends to a remote inbox.
    """
    current_author = request.user.author
    target_author = get_object_or_404(Author, id=author_serial)

    # Smart redirect to keep user on the same page they clicked the button from
    redirect_url = request.META.get('HTTP_REFERER', 'author_profile')
    
    def safe_redirect():
        if redirect_url == 'author_profile':
            return redirect('author_profile', author_serial=author_serial)
        return redirect(redirect_url)

    if current_author == target_author:
        return HttpResponseForbidden("You cannot follow yourself.")

    if not current_author.fqid or not current_author.host:
        assign_author_urls(current_author, request)
    if not target_author.fqid:
        assign_author_urls(target_author, request)

    # 1. Check for existing follow (Unfollow)
    existing_follow = Follow.objects.filter(
        follower_fqid=current_author.fqid,
        followee_fqid=target_author.fqid
    ).first()
    
    if existing_follow:
        existing_follow.delete()
        messages.success(request, f"You have unfollowed {target_author.display_name or target_author.username}.")
        return safe_redirect()

    # 2. Check for pending request (Cancel)
    existing_request = FollowRequest.objects.filter(
        requester=current_author,
        target=target_author
    ).first()
    
    if existing_request:
        existing_request.delete()
        messages.success(request, f"Cancelled follow request to {target_author.display_name or target_author.username}.")
        return safe_redirect()

    # 3. Handle new follow request
    target_host = _normalize_host(target_author.host or "") if target_author.host else ""
    current_host = _normalize_host(current_author.host or "") if current_author.host else ""

    # Local Follow
    if target_author.is_local or (target_host and target_host == current_host):
        FollowRequest.objects.get_or_create(requester=current_author, target=target_author)
        messages.success(request, f"Follow request sent to {target_author.display_name or target_author.username}!")
    
    # Remote Follow
    else:
        node = get_node_for_host(target_author.host or target_author.fqid or "")
        if not node:
            messages.error(request, "Failed to find remote node configuration for this author.")
            return safe_redirect()

        inbox_url = f"{target_author.fqid.rstrip('/')}/inbox"

        # Build payload using the same serializers the API uses
        payload = serialize_follow_request(
            serialize_author(current_author, request), 
            serialize_author(target_author, request)
        )

        if post_to_remote_inbox(node, inbox_url, payload):
            # Remote follows don't get accepts/denies, so create the Follow directly
            Follow.objects.get_or_create(
                follower_fqid=current_author.fqid,
                followee_fqid=target_author.fqid,
                defaults={"follower_id": current_author.id, "followee_id": target_author.id}
            )
            messages.success(request, f"Successfully followed remote author: {target_author.display_name or target_author.username}!")
        else:
            messages.error(request, "Failed to send follow request to their remote inbox.")

    return safe_redirect()


# issue #38: approve a follow request
@login_required
@require_POST
def approve_follow_request_view(request, author_serial, request_id):
    """
    Approves a pending follow request.
    Creates the actual Follow object and then deletes the FollowRequest.
    Only the target author (the one being followed) can approve.
    """
    follow_request = get_object_or_404(FollowRequest, id=request_id)

    # only the target can approve their own follow requests
    if follow_request.target.user != request.user:
        return HttpResponseForbidden("You cannot approve someone else's follow requests.")

    requester = follow_request.requester
    target = follow_request.target

    # ensure both have FQIDs before creating the Follow
    if not requester.fqid:
        assign_author_urls(requester, request)

    if not target.fqid:
        assign_author_urls(target, request)

    # create the actual follow relationship
    Follow.objects.get_or_create(
        follower_fqid=requester.fqid,
        followee_fqid=target.fqid,
        defaults={"follower_id": requester.id, "followee_id": target.id}
    )

    # delete the now-approved request
    follow_request.delete()

    return redirect("author_profile", author_serial=author_serial)


# issue #38: deny a follow request
@login_required
@require_POST
def deny_follow_request_view(request, author_serial, request_id):
    """
    Denies a pending follow request by simply deleting it.
    Only the target author (the one being followed) can deny.
    """
    follow_request = get_object_or_404(FollowRequest, id=request_id)

    # only the target can deny their own follow requests
    if follow_request.target.user != request.user:
        return HttpResponseForbidden("You cannot deny someone else's follow requests.")

    follow_request.delete()
    return redirect("author_profile", author_serial=author_serial)


# issue #20: authors can edit their own entries, but not others'
@login_required
def edit_entry_view(request, pk):
    """
    Allows the author of an entry to edit it.
    Any other authenticated user who tries to edit it gets a 403.
    GET  → shows the edit form pre-filled with existing entry data.
    POST → saves the changes and redirects to the entry detail page.
    """
    entry = get_object_or_404(Entry.objects.select_related('author', 'author__user'), pk=pk)

    # ownership check: only the entry's author can edit it
    if entry.author.user != request.user:
        return HttpResponseForbidden("You cannot edit someone else's entry.")

    if request.method == "POST":
        form = EntryForm(request.POST, request.FILES, instance=entry)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.save()
            new_images = request.FILES.getlist('new_images')
            if new_images:
                if not entry.has_displayable_image:
                    raw = new_images[0].read()
                    ext = (new_images[0].name or '').lower()
                    ct = Entry.IMAGE_PNG if ext.endswith('.png') else Entry.IMAGE_JPEG
                    entry.content = base64.b64encode(raw).decode('utf-8')
                    entry.content_type = ct
                    entry.save(update_fields=['content', 'content_type'])
                    images_to_append = new_images[1:]
                else:
                    images_to_append = new_images

                for idx, f in enumerate(images_to_append):
                    f_raw = f.read()
                    f_ext = (f.name or '').lower()
                    f_ct = 'image/png;base64' if f_ext.endswith('.png') else 'image/jpeg;base64'
                    EntryImage.objects.create(
                        entry=entry,
                        image_data=base64.b64encode(f_raw).decode('utf-8'),
                        image_content_type=f_ct,
                        order=entry.entry_images.count() + idx,
                    )
            try_push_entry_to_remote_followers(entry, request)
            return redirect("entry_detail", pk=entry.uuid)
    else:
        form = EntryForm(instance=entry)

    is_image = bool(entry.has_displayable_image or entry.entry_images.exists())
    return render(request, "edit_entry.html", {
        "form": form,
        "entry": entry,
        "is_image": is_image,
    })
