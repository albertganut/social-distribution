from django.urls import path, re_path
from . import views
from . import api_views

urlpatterns = [
    # For signing up new users
    path("signup/", views.signup_view, name="signup"),
    path("pending-approval/", views.pending_approval_view, name="pending_approval"),
    path("admin-dashboard/", views.admin_dashboard_view, name="admin_dashboard"),
    path("admin-dashboard/nodes/", views.nodes_manage_view, name="nodes_manage"),
    path("admin-dashboard/authors/", views.admin_authors_view, name="admin_authors"),
    path("admin-dashboard/nodes/<int:node_id>/edit/", views.node_edit_view, name="node_edit"),

    #story #28: home stream
    path('', views.stream_view, name='stream'),
    
    #story #9: create a post
    path('create/', views.create_entry, name='create_entry'),

    #story 35: public stream
    path('public/', views.public_stream_view, name='public_stream_view'),
    
    #story #29: view single post
    path('entry/<uuid:pk>/', views.entry_detail, name='entry_detail'),

    #story #7: author can edit their profile
    path('authors/<uuid:pk>/edit_profile/', views.edit_profile_view, name='edit_profile_view'),

    #Story #17: authors can delete their posts (soft delete by setting visibility to DELETED)
    path('entry/<uuid:pk>/delete/', views.delete_entry_view, name='delete_entry'),

    # issue #20: authors can edit their own entries
    path('entry/<uuid:pk>/edit/', views.edit_entry_view, name='edit_entry'),

    # API endpoints for comments and inbox

    # POST /api/authors/{AUTHOR_SERIAL}/inbox
    path('api/authors/<uuid:author_serial>/inbox/', api_views.inbox, name='inbox'),
    path('api/authors/<uuid:author_serial>/inbox', api_views.inbox),
    
    # GET /api/authors/.../entries/.../likes (entry likes)
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/likes/', api_views.get_entry_likes, name='entry_likes'),
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/likes', api_views.get_entry_likes),

    # POST toggle like on entry (compat: path author = entry owner; liker = session/basic user)
    path(
        'api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/like/',
        api_views.toggle_entry_like_compat,
        name='toggle_entry_like_compat',
    ),
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/like', api_views.toggle_entry_like_compat),

    # POST toggle like on comment — comment_id is URL-encoded comment FQID (no integer ids in this backend)
    path('api/comments/<path:comment_id>/like/', api_views.toggle_comment_like_compat, name='toggle_comment_like_compat'),
    path('api/comments/<path:comment_id>/like', api_views.toggle_comment_like_compat),

    # GET /api/authors/.../entries/.../comments/{COMMENT_FQID}/likes (must be before single comment)
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/comments/<path:comment_fqid_encoded>/likes/', api_views.get_comment_likes, name='comment_likes'),
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/comments/<path:comment_fqid_encoded>/likes', api_views.get_comment_likes),
        
    # GET /api/authors/{AUTHOR_SERIAL}/liked, GET .../liked/{LIKE_SERIAL}
    path('api/authors/<uuid:author_serial>/liked/', api_views.get_author_liked, name='author_liked'),
    path('api/authors/<uuid:author_serial>/liked', api_views.get_author_liked),

    # GET .../liked/{like_uuid}/ — trailing UUID only (before path matcher)
    path('api/authors/<uuid:author_serial>/liked/<uuid:like_uuid>/', api_views.get_single_like_by_uuid_suffix, name='single_like_by_uuid'),
    path('api/authors/<uuid:author_serial>/liked/<uuid:like_uuid>', api_views.get_single_like_by_uuid_suffix),

    # GET .../liked/{LIKE_SERIAL} (must be after .../liked/ to avoid conflict)
    path('api/authors/<uuid:author_serial>/liked/<path:like_serial_encoded>/', api_views.get_single_like, name='single_like'),
    path('api/authors/<uuid:author_serial>/liked/<path:like_serial_encoded>', api_views.get_single_like),

    # POST /api/authors/{AUTHOR_SERIAL}/like - create a like (object = entry or comment FQID)
    path('api/authors/<uuid:author_serial>/like/', api_views.create_like, name='create_like'),
    path('api/authors/<uuid:author_serial>/like', api_views.create_like),

    # GET /api/stream
    path('api/stream/', api_views.stream_api, name='stream_api'),
    path('api/stream', api_views.stream_api),
    # GET /api/entries/counts?uuids=... - batch like/comment counts for stream cards
    path('api/entries/counts/', api_views.get_entries_counts, name='entries_counts'),
    path('api/entries/counts', api_views.get_entries_counts),

    # GET /api/commented/{COMMENT_FQID}, /api/liked/{LIKE_FQID} (spec)
    path('api/commented/<path:comment_fqid>/', api_views.get_comment_by_global_fqid, name='comment_by_global_fqid'),
    path('api/commented/<path:comment_fqid>', api_views.get_comment_by_global_fqid),
    path('api/liked/<path:like_fqid>/', api_views.get_like_by_global_fqid, name='like_by_global_fqid'),
    path('api/liked/<path:like_fqid>', api_views.get_like_by_global_fqid),

    # GET /authors/<uuid:author_serial>/ - HTML profile page for a single author
    path("authors/<uuid:author_serial>/", views.author_profile, name = "author_profile"),

    path("authors/<uuid:author_serial>/follow/", views.follow_author_view, name="follow_author"),
    path("authors/<uuid:author_serial>/followers/", views.author_followers_view, name="author_followers_view"),
    path("authors/<uuid:author_serial>/following/", views.author_following_view, name="author_following_view"),

    # issue #38: approve or deny a pending follow request
    path("authors/<uuid:author_serial>/follow_requests/<uuid:request_id>/approve/", views.approve_follow_request_view, name="approve_follow_request"),
    path("authors/<uuid:author_serial>/follow_requests/<uuid:request_id>/deny/", views.deny_follow_request_view, name="deny_follow_request"),

    # Admin signup approvals (approve/deny new local users)
    path(
        "authors/<uuid:author_serial>/signup_requests/<uuid:pending_author_id>/approve/",
        views.approve_signup_request_view,
        name="approve_signup_request",
    ),
    path(
        "authors/<uuid:author_serial>/signup_requests/<uuid:pending_author_id>/deny/",
        views.deny_signup_request_view,
        name="deny_signup_request",
    ),

###
### API VIEWS (in order on canvas) https://uofa-cmput404.github.io/general/project.html#api-endpoints
###

    ### AUTHORS API
    # GET collection of authors (local/remote)
    path("api/authors/", api_views.authors_list, name="authors_list"),
    path("api/authors", api_views.authors_list),

    ### SINGLE AUTHORS API
    # GET/PUT a single author by UUID (local - GET PUT, remote - GET)
    path("api/authors/<uuid:author_identifier>/", api_views.author_detail, name="author_detail"),
    path("api/authors/<uuid:author_identifier>", api_views.author_detail),

    ### FOLLOWING API
    # GET a list of authors who author_serial is following (local)
    path("api/authors/<uuid:author_serial>/following/", api_views.author_following, name="author_following"),
    path("api/authors/<uuid:author_serial>/following", api_views.author_following),

    # DELETE/GET/PUT check, create, or delete a follow on a specific user (local)
    path("api/authors/<uuid:author_serial>/following/<path:foreign_author_fqid>/", api_views.author_following_user, name="author_following_user"),
    path("api/authors/<uuid:author_serial>/following/<path:foreign_author_fqid>", api_views.author_following_user),

    ### FOLLOWERS API
    # GET a list of authors who are following author_serial (local)
    path("api/authors/<uuid:author_serial>/followers/", api_views.author_followers, name="author_followers"),
    path("api/authors/<uuid:author_serial>/followers", api_views.author_followers),

    # GET/PUT/DELETE a specific follower relationship (local - GET PUT DELETE, remote - GET)
    path("api/authors/<uuid:author_serial>/followers/<path:foreign_author_fqid>/", api_views.author_followers_user, name="author_followers_user"),
    path("api/authors/<uuid:author_serial>/followers/<path:foreign_author_fqid>", api_views.author_followers_user),

    ### FOLLOW REQUEST API
    # GET the list of authors that want to follow author_serial (local)
    path("api/authors/<uuid:author_serial>/follow_requests/", api_views.author_follow_requests, name="author_follow_requests"),
    path("api/authors/<uuid:author_serial>/follow_requests", api_views.author_follow_requests),

    ### ENTRIES API
    # GET/PUT/DELETE a single entry by serial (spec: authors cannot modify others' entries) (local - GET DELETE PUT, remote - GET)
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/', api_views.entry_detail, name="entry_detail"),
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>', api_views.entry_detail),

    # GET/POST creation url if post, get recent entries from author if get (local - GET POST, remote - GET)
    path('api/authors/<uuid:author_serial>/entries/', api_views.author_entries, name="author_entries"),
    path('api/authors/<uuid:author_serial>/entries', api_views.author_entries),

    ### IMAGE ENTRIES
    # GET local/remote for a public entry converted to binary
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/image/', api_views.entry_as_image, name="entry_as_image"),
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/image', api_views.entry_as_image),

    # By full entry FQID: /likes, /image, /comments before bare GET entry
    path('api/entries/<path:entry_fqid>/likes/', api_views.get_entry_likes_by_fqid, name='entry_likes_by_fqid'),
    path('api/entries/<path:entry_fqid>/likes', api_views.get_entry_likes_by_fqid),
    path('api/entries/<path:entry_fqid>/image/', api_views.entry_as_image_by_fqid, name="entry_as_image_by_fqid"),
    path('api/entries/<path:entry_fqid>/image', api_views.entry_as_image_by_fqid),
    path('api/entries/<path:entry_fqid>/comments/', api_views.get_entry_comments_by_fqid, name='entry_comments_by_fqid'),
    path('api/entries/<path:entry_fqid>/comments', api_views.get_entry_comments_by_fqid),
    path("api/entries/<path:entry_fqid>/", api_views.entry_by_fqid, name="entry_by_fqid"),
    path("api/entries/<path:entry_fqid>", api_views.entry_by_fqid),

    ### COMMENTS API
    # GET /api/authors/.../entries/.../comments/{COMMENT_FQID}
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/comments/<path:comment_fqid_encoded>/', api_views.get_single_comment, name='single_comment'),
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/comments/<path:comment_fqid_encoded>', api_views.get_single_comment),
    
    # GET /api/authors/{AUTHOR_SERIAL}/entries/{ENTRY_SERIAL}/comments
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/comments/', api_views.get_entry_comments, name='entry_comments'),
    path('api/authors/<uuid:author_serial>/entries/<uuid:entry_serial>/comments', api_views.get_entry_comments),

    ### COMMENTED API
    # GET /api/authors/{AUTHOR_SERIAL}/commented/{COMMENT_SERIAL} (before list/create commented)
    path('api/authors/<uuid:author_serial>/commented/<path:comment_serial>/', api_views.get_single_comment_by_commented_serial, name='single_comment_commented'),
    path('api/authors/<uuid:author_serial>/commented/<path:comment_serial>', api_views.get_single_comment_by_commented_serial),
    # POST /api/authors/{AUTHOR_SERIAL}/commented, GET list
    path('api/authors/<uuid:author_serial>/commented/', api_views.create_comment, name='create_comment'),
    path('api/authors/<uuid:author_serial>/commented', api_views.create_comment),

    # SINGLE AUTHOR API by FQID (must stay after nested /api/authors/... routes) (keep at the bottom of this file)
    re_path(r'^api/authors/(?P<author_identifier>.+?)/?$', api_views.author_detail, name='author_detail_fqid'),
]