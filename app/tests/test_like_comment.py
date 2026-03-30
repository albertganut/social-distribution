"""
API tests for comments, likes, and entry counts endpoints.
"""
import uuid
from unittest.mock import Mock, patch
from urllib.parse import quote
from django.test import TestCase
from rest_framework.test import APIClient
from django.contrib.auth.models import User

from app.models import Author, Entry, Comment, Like, Follow

API_HOST = "http://testserver/api/"


def _with_host(author):
    author.host = API_HOST
    author.save()


class CommentsAPITestCase(TestCase):
    """Tests for comment API endpoints."""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="commenter", password="pass")
        self.author = self.user.author
        self.author.fqid = f"http://testserver/api/authors/{self.author.id}"
        self.author.is_approved = True
        _with_host(self.author)

        self.other_user = User.objects.create_user(username="other", password="pass")
        self.other_author = self.other_user.author
        self.other_author.fqid = f"http://testserver/api/authors/{self.other_author.id}"
        self.other_author.is_approved = True
        _with_host(self.other_author)

        self.entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.other_author,
            title="Test Entry",
            visibility="PUBLIC",
            content="Hello",
        )
        self.entry.refresh_from_db()
        self.entry_fqid = self.entry.fqid

    def test_create_comment_requires_auth(self):
        url = f"/api/authors/{self.author.id}/commented"
        response = self.client.post(
            url, {"type": "comment", "comment": "Hi", "entry": self.entry_fqid}, format="json"
        )
        self.assertEqual(response.status_code, 401)

    def test_create_comment_success(self):
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/commented"
        data = {
            "type": "comment",
            "comment": "Great post!",
            "entry": self.entry_fqid,
        }
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Comment.objects.filter(entry=self.entry).count(), 1)
        created = Comment.objects.get(entry=self.entry)
        self.assertEqual(created.comment, "Great post!")
        self.assertEqual(created.author, self.author)

    def test_create_comment_rejects_empty(self):
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/commented"
        response = self.client.post(
            url,
            {"type": "comment", "comment": "   ", "entry": self.entry_fqid},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Comment.objects.filter(entry=self.entry).count(), 0)

    def test_create_comment_rejects_too_long(self):
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/commented"
        response = self.client.post(
            url,
            {"type": "comment", "comment": "x" * 2001, "entry": self.entry_fqid},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_post_entry_comments_scoped_create(self):
        """POST /authors/{entry_author}/entries/{uuid}/comments with {comment: ...}."""
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.other_author.id}/entries/{self.entry.uuid}/comments"
        response = self.client.post(url, {"comment": "Via path"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Comment.objects.filter(entry=self.entry, comment="Via path").count(), 1)

    def test_get_entry_comments(self):
        Comment.objects.create(author=self.author, entry=self.entry, comment="First")
        url = f"/api/authors/{self.other_author.id}/entries/{self.entry.uuid}/comments"
        self.client.force_authenticate(user=self.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("src", data)
        self.assertEqual(len(data["src"]), 1)
        self.assertEqual(data["src"][0]["comment"], "First")


class LikesAPITestCase(TestCase):
    """Tests for like/unlike API endpoints."""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="liker", password="pass")
        self.author = self.user.author
        self.author.fqid = f"http://testserver/api/authors/{self.author.id}"
        self.author.is_approved = True
        _with_host(self.author)

        self.entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.author,
            title="My Entry",
            visibility="PUBLIC",
            content="Content",
        )
        self.entry.refresh_from_db()
        self.entry_fqid = self.entry.fqid

    def test_create_like_requires_auth(self):
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.post(url, {"object": self.entry_fqid}, format="json")
        self.assertEqual(response.status_code, 401)

    def test_create_like_success(self):
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.post(url, {"object": self.entry_fqid}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Like.objects.filter(object_fqid=self.entry_fqid).count(), 1)

    def test_create_like_idempotent(self):
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/like"
        r1 = self.client.post(url, {"object": self.entry_fqid}, format="json")
        r2 = self.client.post(url, {"object": self.entry_fqid}, format="json")
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(Like.objects.filter(object_fqid=self.entry_fqid).count(), 1)

    def test_delete_like_success(self):
        self.client.force_authenticate(user=self.user)
        Like.objects.create(author=self.author, object_fqid=self.entry_fqid)
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.delete(url, {"object": self.entry_fqid}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Like.objects.filter(object_fqid=self.entry_fqid).count(), 0)

    def test_delete_like_not_found_returns_200(self):
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.delete(url, {"object": self.entry_fqid}, format="json")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("message", data)

    def test_create_like_rejects_missing_object(self):
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_get_entry_likes(self):
        Like.objects.create(author=self.author, object_fqid=self.entry_fqid)
        url = f"/api/authors/{self.author.id}/entries/{self.entry.uuid}/likes"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(len(data["src"]), 1)
        self.assertEqual(data["type"], "likes")
        self.assertIn("web", data)
        self.assertIn(str(self.entry.uuid), data["web"])

    def test_toggle_entry_like_compat(self):
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/entries/{self.entry.uuid}/like/"
        r1 = self.client.post(url, {}, format="json")
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["liked"])
        self.assertEqual(r1.json()["like_count"], 1)
        r2 = self.client.post(url, {}, format="json")
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.json()["liked"])
        self.assertEqual(r2.json()["like_count"], 0)

    def test_toggle_comment_like_compat(self):
        self.client.force_authenticate(user=self.user)
        c = Comment.objects.create(author=self.author, entry=self.entry, comment="Hi")
        c.refresh_from_db()
        cid = c.fqid
        url = f"/api/comments/{quote(cid, safe='')}/like/"
        r1 = self.client.post(url, {}, format="json")
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["liked"])
        r2 = self.client.post(url, {}, format="json")
        self.assertFalse(r2.json()["liked"])

    def test_get_single_like_by_uuid_suffix(self):
        like_uuid = uuid.uuid4()
        like_id = f"http://testserver/api/authors/{self.author.id}/liked/{like_uuid}"
        Like.objects.create(author=self.author, object_fqid=self.entry_fqid, fqid=like_id)
        self.client.force_authenticate(user=self.user)
        url = f"/api/authors/{self.author.id}/liked/{like_uuid}/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], like_id)

    def test_create_like_remote_fqid_does_not_match_local_uuid_collision(self):
        self.client.force_authenticate(user=self.user)
        colliding_uuid = uuid.uuid4()
        Entry.objects.create(
            uuid=colliding_uuid,
            author=self.author,
            title="Local Colliding Entry",
            visibility="PUBLIC",
            content="local",
        )
        remote_object_fqid = f"http://remote.node/api/authors/{self.author.id}/entries/{colliding_uuid}"
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.post(url, {"object": remote_object_fqid}, format="json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Like.objects.filter(object_fqid=remote_object_fqid).count(), 0)

    def _remote_entry(self):
        remote_owner = Author.objects.create(
            username="remote_owner",
            fqid="http://remote.example/api/authors/ro",
            host="http://remote.example/api/",
            is_local=False,
            is_approved=True,
        )
        entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=remote_owner,
            title="Remote",
            visibility="PUBLIC",
            content="x",
        )
        entry.refresh_from_db()
        return entry

    @patch("app.api_views.post_to_remote_inbox", return_value=False)
    @patch("app.api_views.get_node_for_host")
    def test_create_like_persists_when_remote_inbox_post_fails(self, mocked_get_node, mocked_post):
        self.client.force_authenticate(user=self.user)
        mocked_get_node.return_value = Mock()
        entry = self._remote_entry()
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.post(url, {"object": entry.fqid}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            Like.objects.filter(object_fqid=entry.fqid, author=self.author).count(), 1
        )
        self.assertTrue(mocked_post.called)

    @patch("app.api_views.post_to_remote_inbox", return_value=True)
    @patch("app.api_views.get_node_for_host")
    def test_create_like_notifies_remote_entry_author_inbox_once(self, mocked_get_node, mocked_post):
        self.client.force_authenticate(user=self.user)
        mocked_get_node.return_value = Mock()
        entry = self._remote_entry()
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.post(url, {"object": entry.fqid}, format="json")
        self.assertEqual(response.status_code, 201)
        mocked_post.assert_called_once()

    @patch("app.api_views.post_to_remote_inbox", return_value=True)
    @patch("app.api_views.get_node_for_host")
    def test_create_like_on_local_own_entry_skips_remote_inbox(self, mocked_get_node, mocked_post):
        """Liker is entry author — no inbox delivery to self."""
        self.client.force_authenticate(user=self.user)
        mocked_get_node.return_value = Mock()
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.post(url, {"object": self.entry_fqid}, format="json")
        self.assertEqual(response.status_code, 201)
        mocked_post.assert_not_called()

    @patch("app.api_views.post_to_remote_inbox", return_value=True)
    @patch("app.api_views.get_node_for_host", return_value=None)
    def test_create_like_succeeds_when_remote_node_not_configured(self, mocked_get_node, mocked_post):
        self.client.force_authenticate(user=self.user)
        entry = self._remote_entry()
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.post(url, {"object": entry.fqid}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Like.objects.filter(object_fqid=entry.fqid, author=self.author).count(), 1)
        self.assertTrue(mocked_get_node.called)
        mocked_post.assert_not_called()

    @patch("app.api_views.post_to_remote_inbox", return_value=True)
    @patch("app.api_views.get_node_for_host")
    def test_delete_like_forwards_unlike_to_remote_entry_author(self, mocked_get_node, mocked_post):
        self.client.force_authenticate(user=self.user)
        mocked_get_node.return_value = Mock()
        entry = self._remote_entry()
        like_id = f"http://testserver/api/authors/{self.author.id}/liked/{uuid.uuid4()}"
        Like.objects.create(author=self.author, object_fqid=entry.fqid, fqid=like_id)
        url = f"/api/authors/{self.author.id}/like"
        response = self.client.delete(url, {"object": entry.fqid}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Like.objects.filter(object_fqid=entry.fqid).count(), 0)
        self.assertTrue(mocked_post.called)
        _node, _inbox_url, payload = mocked_post.call_args[0]
        self.assertEqual(payload.get("type"), "unlike")
        self.assertEqual(payload.get("id"), like_id)
        self.assertEqual(payload.get("object"), entry.fqid)


class LikesVisibilityAPITestCase(TestCase):
    """Tests that entry likes follow entry visibility access rules."""

    def setUp(self):
        self.client = APIClient()

        self.owner_user = User.objects.create_user(username="owner", password="pass")
        self.owner = self.owner_user.author
        self.owner.fqid = f"http://testserver/api/authors/{self.owner.id}"
        self.owner.is_approved = True
        _with_host(self.owner)

        self.stranger_user = User.objects.create_user(username="stranger_like", password="pass")
        self.stranger = self.stranger_user.author
        self.stranger.fqid = f"http://testserver/api/authors/{self.stranger.id}"
        self.stranger.is_approved = True
        _with_host(self.stranger)

        self.friend_user = User.objects.create_user(username="friend_like", password="pass")
        self.friend = self.friend_user.author
        self.friend.fqid = f"http://testserver/api/authors/{self.friend.id}"
        self.friend.is_approved = True
        _with_host(self.friend)

        self.public_entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.owner,
            title="Public Entry",
            visibility="PUBLIC",
            content="public",
        )
        self.friends_entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.owner,
            title="Friends Entry",
            visibility="FRIENDS",
            content="friends",
        )
        self.public_entry.refresh_from_db()
        self.friends_entry.refresh_from_db()
        self.public_entry_fqid = self.public_entry.fqid
        self.friends_entry_fqid = self.friends_entry.fqid

    def test_like_public_entry_as_stranger_allowed(self):
        self.client.force_authenticate(user=self.stranger_user)
        url = f"/api/authors/{self.stranger.id}/like"
        response = self.client.post(url, {"object": self.public_entry_fqid}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Like.objects.filter(object_fqid=self.public_entry_fqid).count(), 1)

    def test_like_friends_entry_as_stranger_forbidden(self):
        self.client.force_authenticate(user=self.stranger_user)
        url = f"/api/authors/{self.stranger.id}/like"
        response = self.client.post(url, {"object": self.friends_entry_fqid}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Like.objects.filter(object_fqid=self.friends_entry_fqid).count(), 0)

    def test_like_friends_entry_as_friend_allowed(self):
        Follow.objects.create(follower_fqid=self.owner.fqid, followee_fqid=self.friend.fqid)
        Follow.objects.create(follower_fqid=self.friend.fqid, followee_fqid=self.owner.fqid)

        self.client.force_authenticate(user=self.friend_user)
        url = f"/api/authors/{self.friend.id}/like"
        response = self.client.post(url, {"object": self.friends_entry_fqid}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Like.objects.filter(object_fqid=self.friends_entry_fqid).count(), 1)


class EntryCountsAPITestCase(TestCase):
    """Tests for batch entry counts API."""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="user", password="pass")
        self.author = self.user.author
        self.author.fqid = f"http://testserver/api/authors/{self.author.id}"
        self.author.is_approved = True
        _with_host(self.author)

        self.entry1 = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.author,
            title="Entry 1",
            visibility="PUBLIC",
            content="One",
        )
        self.entry2 = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.author,
            title="Entry 2",
            visibility="PUBLIC",
            content="Two",
        )
        self.entry1.refresh_from_db()
        self.entry2.refresh_from_db()
        self.entry_fqid1 = self.entry1.fqid
        self.entry_fqid2 = self.entry2.fqid

    def test_get_entries_counts_empty_uuids(self):
        response = self.client.get("/api/entries/counts")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {})

    def test_get_entries_counts_single_entry(self):
        Like.objects.create(author=self.author, object_fqid=self.entry_fqid1)
        Comment.objects.create(author=self.author, entry=self.entry1, comment="A comment")
        url = f"/api/entries/counts?uuids={self.entry1.uuid}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn(str(self.entry1.uuid), data)
        self.assertEqual(data[str(self.entry1.uuid)]["likes"], 1)
        self.assertEqual(data[str(self.entry1.uuid)]["comments"], 1)

    def test_get_entries_counts_multiple_entries(self):
        url = f"/api/entries/counts?uuids={self.entry1.uuid},{self.entry2.uuid}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn(str(self.entry1.uuid), data)
        self.assertIn(str(self.entry2.uuid), data)
        self.assertEqual(data[str(self.entry1.uuid)]["likes"], 0)
        self.assertEqual(data[str(self.entry1.uuid)]["comments"], 0)
        self.assertEqual(data[str(self.entry2.uuid)]["likes"], 0)
        self.assertEqual(data[str(self.entry2.uuid)]["comments"], 0)

    def test_get_entries_counts_invalid_uuid_returns_zeros(self):
        fake_uuid = str(uuid.uuid4())
        url = f"/api/entries/counts?uuids={fake_uuid}"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn(fake_uuid, data)
        self.assertEqual(data[fake_uuid]["likes"], 0)
        self.assertEqual(data[fake_uuid]["comments"], 0)


class CommentDeleteAPITestCase(TestCase):
    """Comment delete: only the comment author may delete (federated delete goes to entry author inbox)."""

    def setUp(self):
        self.client = APIClient()
        self.owner = User.objects.create_user(username="owner", password="pass")
        self.owner_author = self.owner.author
        self.owner_author.fqid = f"http://testserver/api/authors/{self.owner_author.id}"
        self.owner_author.is_approved = True
        _with_host(self.owner_author)

        self.commenter = User.objects.create_user(username="commenter", password="pass")
        self.commenter_author = self.commenter.author
        self.commenter_author.fqid = f"http://testserver/api/authors/{self.commenter_author.id}"
        self.commenter_author.is_approved = True
        _with_host(self.commenter_author)

        self.entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.owner_author,
            title="Post",
            visibility="PUBLIC",
            content="Text",
        )
        self.entry.refresh_from_db()
        self.comment = Comment.objects.create(
            author=self.commenter_author, entry=self.entry, comment="A comment"
        )
        self.comment.refresh_from_db()

    def test_delete_comment_as_comment_author_success(self):
        self.client.force_authenticate(user=self.commenter)
        encoded = quote(self.comment.fqid, safe="")
        url = f"/api/authors/{self.owner_author.id}/entries/{self.entry.uuid}/comments/{encoded}"
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Comment.objects.filter(pk=self.comment.pk).exists())

    def test_delete_comment_as_entry_author_forbidden_when_not_author(self):
        self.client.force_authenticate(user=self.owner)
        encoded = quote(self.comment.fqid, safe="")
        url = f"/api/authors/{self.owner_author.id}/entries/{self.entry.uuid}/comments/{encoded}"
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Comment.objects.filter(pk=self.comment.pk).exists())
