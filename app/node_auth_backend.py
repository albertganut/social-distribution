from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from app.models import Node
import base64

class NodeBasicAuthentication(BaseAuthentication):
    def authenticate(self, request):
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Basic "):
            return None

        try:
            encoded = auth_header.split(" ", 1)[1].strip()
            decoded = base64.b64decode(encoded).decode("utf-8")
            username, password = decoded.split(":", 1)
        except Exception:
            # If the header is mangled, let the next auth class handle it
            return None

        node = Node.objects.filter(username=username, is_active=True).first()
        if node and node.verify_password(password):
            # Success! A remote node has logged in
            return (node, None)
        # Not a node, let DRF try the next authentication class (e.g., Django user)
        return None
