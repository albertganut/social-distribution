import base64
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient
from django.contrib.auth.models import User
from app.models import Author, Node, Follow, FollowRequest
from urllib.parse import quote
from unittest.mock import patch

from app.api_views import handle_inbox_follow, serialize_follow_request

class FollowingAPITest(TestCase):
    def setUp(self):
        self.client = APIClient()

        self.user1 = User.objects.create_user(username="user1", password="password1")
        self.user2 = User.objects.create_user(username="user2", password="password2")
        self.author1 = self.user1.author
        self.author2 = self.user2.author

        self.author1.display_name = "Author 1"
        self.author2.display_name = "Author 2"
        self.author1.fqid = f"http://testserver/api/authors/{self.author1.id}"
        self.author2.fqid = f"http://testserver/api/authors/{self.author2.id}"
        self.author1.is_approved = True
        self.author2.is_approved = True
        self.author1.save()
        self.author2.save()

        self.url = reverse("nodes_manage")

    def test_need_authentication(self):
        response = self.client.get(f"/api/authors/{self.author1.id}/following")
        self.assertIn(response.status_code, [401, 403])

        self.client.login(username="user1", password="password1")
        response = self.client.get(f"/api/authors/{self.author2.id}/following")
        self.assertIn(response.status_code, [401, 403])


    def test_get_following_empty(self):
        self.client.login(username="user1", password="password1")
        url = f"/api/authors/{self.author1.id}/following"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "following")
        self.assertEqual(len(data["following"]), 0)


    def test_put_following_creates_follow(self):
        """Local follow creates a pending FollowRequest until the followee accepts."""
        self.client.login(username="user1", password="password1")
        url = f"/api/authors/{self.author1.id}/following/{self.author2.fqid}"
        response = self.client.put(url)
        self.assertEqual(response.status_code, 200)

        fr = FollowRequest.objects.filter(
            requester=self.author1,
            target=self.author2,
        ).first()
        self.assertIsNotNone(fr)
        self.assertFalse(
            Follow.objects.filter(
                follower_fqid=self.author1.fqid,
                followee_fqid=self.author2.fqid,
            ).exists()
        )

    def test_serialize_follow_request_uses_json_objects(self):
        requester = {"type": "author", "id": self.author1.fqid}
        requestee = {"type": "author", "id": self.author2.fqid}

        payload = serialize_follow_request(requester, requestee)

        self.assertEqual(payload["actor"], requester)
        self.assertEqual(payload["object"], requestee)

    @patch("app.api_views.post_to_remote_inbox", return_value=True)
    def test_remote_follow_posts_to_remote_author_inbox(self, mock_post):
        self.client.login(username="user1", password="password1")
        node = Node.objects.create(host="http://remote.example/api/", username="remote-node")
        node.set_password_encrypted("remote-secret")

        foreign_fqid = "http://remote.example/api/authors/abc123"
        url = f"/api/authors/{self.author1.id}/following/{quote(foreign_fqid, safe='')}"

        response = self.client.put(url)

        self.assertEqual(response.status_code, 200)
        _, called_url, called_payload = mock_post.call_args[0]
        self.assertEqual(called_url, "http://remote.example/api/authors/abc123/inbox")
        self.assertEqual(called_payload["actor"]["id"], self.author1.fqid)
        self.assertEqual(called_payload["object"]["id"], foreign_fqid)

    def test_remote_follow_rejects_malformed_remote_fqid(self):
        self.client.login(username="user1", password="password1")
        malformed_fqid = "remote.example/authors/abc123"
        url = f"/api/authors/{self.author1.id}/following/{quote(malformed_fqid, safe='')}"
        response = self.client.put(url)
        self.assertEqual(response.status_code, 400)

    def test_remote_follow_rejects_fqid_without_authors_segment(self):
        self.client.login(username="user1", password="password1")
        invalid_fqid = "http://remote.example/api/users/abc123"
        url = f"/api/authors/{self.author1.id}/following/{quote(invalid_fqid, safe='')}"
        response = self.client.put(url)
        self.assertEqual(response.status_code, 400)

    def test_inbox_requires_auth_when_no_basic_header(self):
        inbox_url = f"/api/authors/{self.author1.id}/inbox"
        response = self.client.post(inbox_url, {"type": "follow"}, format="json")
        self.assertEqual(response.status_code, 401)

    def test_inbox_rejects_unknown_type_with_node_basic_auth(self):
        node = Node.objects.create(host="http://inbox-follow-spec.test/api/", username="inbox-node")
        node.set_password("inbox-secret")
        token = base64.b64encode(b"inbox-node:inbox-secret").decode()
        inbox_url = f"/api/authors/{self.author1.id}/inbox"
        response = self.client.post(
            inbox_url,
            {"type": "unknown-type"},
            format="json",
            HTTP_AUTHORIZATION=f"Basic {token}",
        )
        self.assertEqual(response.status_code, 400)

    def test_handle_inbox_follow_accepts_actor_string(self):
        remote_author = Author.objects.create(
            username="remote-target",
            host="http://remote.example/api/",
            fqid="http://remote.example/api/authors/target",
        )

        handle_inbox_follow(
            remote_author,
            {
                "type": "follow",
                "actor": "http://elsewhere.example/api/authors/follower-1",
                "object": {"id": remote_author.fqid},
            },
            None,
        )

        self.assertTrue(
            Follow.objects.filter(
                follower_fqid="http://elsewhere.example/api/authors/follower-1",
                followee_fqid=remote_author.fqid,
            ).exists()
        )

    def test_get_following_after_put(self):
        Follow.objects.create(
            follower_id=self.author1.id,
            follower_fqid=self.author1.fqid,
            followee_fqid=self.author2.fqid
        )
        self.client.login(username="user1", password="password1")
        url = f"/api/authors/{self.author1.id}/following"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data["following"]), 1)
        self.assertEqual(data["following"][0]["id"], self.author2.fqid)

    def test_get_single_following_true_false(self):
        self.client.login(username="user1", password="password1")
        url = f"/api/authors/{self.author1.id}/following/{self.author2.fqid}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["following"], False)

        Follow.objects.create(
            follower_id=self.author1.id,
            follower_fqid=self.author1.fqid,
            followee_fqid=self.author2.fqid
        )
        response = self.client.get(url)
        self.assertIs(response.json()["following"], True)

    def test_delete_following(self):
        Follow.objects.create(
            follower_id=self.author1.id,
            follower_fqid=self.author1.fqid,
            followee_fqid=self.author2.fqid
        )
        self.client.login(username="user1", password="password1")
        url = f"/api/authors/{self.author1.id}/following/{self.author2.fqid}"
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 200)

        self.assertFalse(Follow.objects.filter(
            follower_fqid=self.author1.fqid,
            followee_fqid=self.author2.fqid
        ).exists())

    def test_put_without_login(self):
        url = f"/api/authors/{self.author1.id}/following/{self.author2.fqid}"
        response = self.client.put(url)
        self.assertIn(response.status_code, [401, 403])

    def test_delete_without_login(self):
        url = f"/api/authors/{self.author1.id}/following/{self.author2.fqid}"
        response = self.client.delete(url)
        self.assertIn(response.status_code, [401, 403])

    def test_delete_node_unlinks_related_follows(self):
        """Deleting a node should remove only follows related to that node."""
        User.objects.create_user(username="staff", password="pass", is_staff=True)
        self.client.login(username="staff", password="pass")

        # Host must prefix follow FQIDs used below (views match startswith node.host)
        node = Node.objects.create(host="http://example.com", username="admin")
        node.set_password("pass123")

        # Follows related to the node (should be deleted)
        f1 = Follow.objects.create(
            follower_fqid="http://example.com/user1",
            followee_fqid="http://other.com/user2"
        )
        f2 = Follow.objects.create(
            follower_fqid="http://other.com/user3",
            followee_fqid="http://example.com/user4"
        )

        # Unrelated follow (should remain)
        f3 = Follow.objects.create(
            follower_fqid="http://another.com/user5",
            followee_fqid="http://yetanother.com/user6"
        )

        response = self.client.post(self.url, {
            "action": "delete",
            "node_id": node.id
        })

        # Node should be deleted
        self.assertFalse(Node.objects.filter(id=node.id).exists())

        # Related follows should be deleted
        self.assertFalse(Follow.objects.filter(id=f1.id).exists())
        self.assertFalse(Follow.objects.filter(id=f2.id).exists())

        # Unrelated follow should still exist
        self.assertTrue(Follow.objects.filter(id=f3.id).exists())

        self.assertRedirects(response, self.url)