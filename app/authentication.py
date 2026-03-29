import base64
from app.models import Node
from django.contrib.auth import authenticate

def get_authenticated_author(request):
    """
    Get authenticated author from request (basic auth or session)
    Return: Author or None
    If user is signing in with basic auth (for api usage mostly), request.user is set to the User instance
    """

    # Session
    if request.user.is_authenticated and hasattr(request.user, 'author') and request.user.author and request.user.author.is_approved:
        return request.user.author

    # Basic auth
    username, password = _get_basic_auth_credentials(request)
    if not username or not password:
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
    username, password = _get_basic_auth_credentials(request)

    if not username or not password:
        return None

    node = Node.objects.filter(username=username, is_active=True).first()
    if not node:
        return None

    if node.verify_password(password):
        return node
    
    return None

def _get_basic_auth_credentials(request):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Basic "):
        return None, None
    try:
        encoded = auth_header.split(" ", 1)[1].strip()
        decoded = base64.b64decode(encoded).decode("utf-8")
        username, password = decoded.split(":", 1)
        return username, password
    except Exception:
        return None, None