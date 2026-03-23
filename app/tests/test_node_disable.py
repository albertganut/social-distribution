import base64
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import RequestFactory, TestCase

from app.api_views import get_authenticated_node
from app.federation import get_node_for_host, push_entry_to_remote_followers
from app.models import Author, Entry, Follow, Node


class NodeDisableBehaviorTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def _build_basic_auth(self, username, password):
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"

    def test_authenticate_remote_node_ignores_disabled_nodes(self):
        node = Node.objects.create(
            host="https://disabled-node.example/api/",
            username="disabled-node",
            is_active=False,
        )
        node.set_password("secret")

        request = self.factory.get("/api/authors/", HTTP_AUTHORIZATION=self._build_basic_auth("disabled-node", "secret"))

        self.assertIsNone(get_authenticated_node(request))

    def test_get_node_for_host_ignores_disabled_nodes(self):
        Node.objects.create(
            host="https://offline-node.example/api/",
            username="offline",
            is_active=False,
        )

        self.assertIsNone(get_node_for_host("https://offline-node.example/api/"))

    def test_admin_can_disable_and_enable_node(self):
        admin = User.objects.create_user(username="admin", password="adminpass")
        admin.is_staff = True
        admin.save(update_fields=["is_staff"])

        node = Node.objects.create(
            host="https://toggle-node.example/api/",
            username="toggle-node",
            is_active=True,
        )

        self.client.login(username="admin", password="adminpass")

        disable_resp = self.client.post(
            "/admin-dashboard/nodes/",
            {"action": "disable", "node_id": node.pk},
            follow=True,
        )
        node.refresh_from_db()
        self.assertEqual(disable_resp.status_code, 200)
        self.assertFalse(node.is_active)

        enable_resp = self.client.post(
            "/admin-dashboard/nodes/",
            {"action": "enable", "node_id": node.pk},
            follow=True,
        )
        node.refresh_from_db()
        self.assertEqual(enable_resp.status_code, 200)
        self.assertTrue(node.is_active)

    def test_push_to_remote_followers_skips_disabled_nodes(self):
        author = Author.objects.create(
            username="local-author",
            host="http://testserver/api/",
        )
        entry = Entry.objects.create(
            author=author,
            title="hello",
            content="world",
        )

        # Remote follower on a disabled node.
        Follow.objects.create(
            follower_fqid="https://disabled-node.example/api/authors/remote-follower",
            followee_fqid=author.fqid,
        )
        Node.objects.create(
            host="https://disabled-node.example/api/",
            username="disabled-node",
            is_active=False,
        )

        request = self.factory.get("/")

        with patch("app.federation.post_to_remote_inbox") as mocked_post_to_remote_inbox:
            push_entry_to_remote_followers(entry, request)

        mocked_post_to_remote_inbox.assert_not_called()

    def test_push_to_remote_followers_friends_only_sends_to_mutuals(self):
        author = Author.objects.create(
            username="local-author-friends",
            host="http://testserver/api/",
        )
        entry = Entry.objects.create(
            author=author,
            title="friends post",
            content="private",
            visibility="FRIENDS",
        )

        mutual_friend_fqid = "https://friends-node.example/api/authors/mutual-friend"
        follower_only_fqid = "https://friends-node.example/api/authors/follower-only"

        Follow.objects.create(follower_fqid=mutual_friend_fqid, followee_fqid=author.fqid)
        Follow.objects.create(follower_fqid=follower_only_fqid, followee_fqid=author.fqid)
        Follow.objects.create(follower_fqid=author.fqid, followee_fqid=mutual_friend_fqid)

        node = Node.objects.create(
            host="https://friends-node.example/api/",
            username="friends-node",
            is_active=True,
        )
        node.set_password("secret")

        request = self.factory.get("/")

        with patch("app.federation.post_to_remote_inbox") as mocked_post_to_remote_inbox:
            push_entry_to_remote_followers(entry, request)

        self.assertEqual(mocked_post_to_remote_inbox.call_count, 1)
        _, inbox_url, payload = mocked_post_to_remote_inbox.call_args[0]
        self.assertEqual(inbox_url, "https://friends-node.example/api/authors/mutual-friend/inbox")
        self.assertEqual(payload["visibility"], "FRIENDS")
