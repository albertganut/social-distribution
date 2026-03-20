from django.shortcuts import redirect
from django.urls import reverse
from django.http import JsonResponse
from .models import Author

"""
Middleware: require login for non-exempt paths; require admin-approved author
for full access. Unapproved users can only access pending-approval and logout.
API requests from unapproved users receive 403 JSON.
"""
# Paths any user can access (unauthenticated or authenticated)
EXEMPT_URL_PREFIXES = [
    "/login/",
    "/logout/",
    "/signup/",
    "/pending-approval/",
    "/admin/",
    "/admin-dashboard/",
    "/api/",
    "/media/",
    "/static/",
    "/public/",
]
# Paths unapproved users may access (in addition to login/signup/logout via exempt)
PENDING_APPROVAL_ALLOWED = ["/pending-approval/", "/logout/"]


def _path_starts_with(path, prefixes):
    return any(path.startswith(p) for p in prefixes)


class LoginRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info

        # Legacy image route
        if path.startswith("/entry/") and path.endswith("/image/"):
            return self.get_response(request)

        # Unauthenticated: allow exempt paths only
        if not request.user.is_authenticated:
            if _path_starts_with(path, EXEMPT_URL_PREFIXES):
                return self.get_response(request)
            return redirect(reverse("login"))

        # Authenticated: ensure user has an Author
        if not hasattr(request.user, "author"):
            is_approved = getattr(request.user, "is_staff", False) or getattr(
                request.user, "is_superuser", False
            )
            Author.objects.create(
                user=request.user,
                username=request.user.username,
                is_approved=is_approved,
            )
            return redirect(reverse("edit_profile_view", args=[request.user.author.id]))

        # Staff/superuser are always treated as approved (e.g. admin-created users)
        if (getattr(request.user, "is_staff", False) or getattr(request.user, "is_superuser", False)) and not request.user.author.is_approved:
            request.user.author.is_approved = True
            request.user.author.save(update_fields=["is_approved"])

        # Unapproved: only allow pending-approval and logout; block API with 403
        if not request.user.author.is_approved:
            if _path_starts_with(path, PENDING_APPROVAL_ALLOWED):
                return self.get_response(request)
            if path.startswith("/api/"):
                return JsonResponse(
                    {
                        "error": "Account pending approval",
                        "detail": "Your account must be approved by a node administrator before using the API.",
                    },
                    status=403,
                )
            return redirect(reverse("pending_approval"))

        return self.get_response(request)
