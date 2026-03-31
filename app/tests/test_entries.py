import base64
import json
import uuid
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse

from app.models import Author, Entry, Follow, Like, Comment


class EntriesAPITestCase(TestCase):
    def setUp(self):
        self.client = Client()

        self.user_author = User.objects.create_user(username="author", password="pass")
        self.user_friend = User.objects.create_user(username="friend", password="pass")
        self.user_stranger = User.objects.create_user(username="stranger", password="pass")

        self.user_author.author.fqid = f"http://testserver/api/authors/{self.user_author.author.id}"
        self.user_friend.author.fqid = f"http://testserver/api/authors/{self.user_friend.author.id}"
        self.user_stranger.author.fqid = f"http://testserver/api/authors/{self.user_stranger.author.id}"
        self.user_author.author.is_approved = True
        self.user_friend.author.is_approved = True
        self.user_stranger.author.is_approved = True
        self.user_author.author.save()
        self.user_friend.author.save()
        self.user_stranger.author.save()


        Follow.objects.create(follower_fqid=self.user_author.author.fqid, followee_fqid=self.user_friend.author.fqid)
        Follow.objects.create(follower_fqid=self.user_friend.author.fqid , followee_fqid=self.user_author.author.fqid)

        self.public_entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.user_author.author,
            title="Public",
            visibility="PUBLIC",
            content="hello"
        )

        self.friends_entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.user_author.author,
            title="Friends",
            visibility="FRIENDS",
            content="secret"
        )

        self.unlisted_entry = Entry.objects.create(
            uuid=uuid.uuid4(),
            author=self.user_author.author,
            title="Unlisted",
            visibility="UNLISTED",
            content="hidden"
        )
    # have to be at least logged in
    def test_get_public_entry_unauthenticated(self):
        url = f"/api/authors/{self.user_author.author.id}/entries/{self.public_entry.uuid}/"
        response = self.client.get(url)
        # Unauthenticated clients are rejected before visibility checks (401) or forbidden (403)
        self.assertIn(response.status_code, (401, 403))

    def test_get_friends_entry_as_friend(self):
        self.client.login(username="friend", password="pass")
        url = f"/api/authors/{self.user_author.author.id}/entries/{self.friends_entry.uuid}/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_get_friends_entry_as_stranger_forbidden(self):
        self.client.login(username="stranger", password="pass")
        url = f"/api/authors/{self.user_author.author.id}/entries/{self.friends_entry.uuid}/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_put_entry_as_author(self):
        self.client.login(username="author", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/{self.public_entry.uuid}/"
        data = {
            "title": "Updated title"
        }

        response = self.client.put(
            url,
            data=json.dumps(data),
            content_type="application/json"
        )

        self.assertEqual(response.status_code, 200)

        self.public_entry.refresh_from_db()
        self.assertEqual(self.public_entry.title, "Updated title")

    def test_put_entry_as_non_author_forbidden(self):
        self.client.login(username="friend", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/{self.public_entry.uuid}/"
        response = self.client.put(
            url,
            data=json.dumps({"title": "Hacked"}),
            content_type="application/json"
        )

        self.assertEqual(response.status_code, 403)

    def test_put_entry_image_base64_stores_in_content(self):
        self.client.login(username="author", password="pass")
        url = f"/api/authors/{self.user_author.author.id}/entries/{self.public_entry.uuid}/"
        b64_str = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9p8f9x0AAAAASUVORK5CYII="
        payload = {
            "contentType": "image/png;base64",
            "content": b64_str,
        }
        response = self.client.put(url, data=json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.public_entry.refresh_from_db()
        self.assertEqual(self.public_entry.content_type, "image/png;base64")
        self.assertEqual(self.public_entry.content, b64_str)

    def test_put_entry_image_data_uri_strips_prefix(self):
        self.client.login(username="author", password="pass")
        url = f"/api/authors/{self.user_author.author.id}/entries/{self.public_entry.uuid}/"
        b64_str = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9p8f9x0AAAAASUVORK5CYII="
        data_uri = f"data:image/png;base64,{b64_str}"
        payload = {
            "contentType": "image/png;base64",
            "content": data_uri,
        }
        response = self.client.put(url, data=json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.public_entry.refresh_from_db()
        self.assertEqual(self.public_entry.content_type, "image/png;base64")
        self.assertEqual(self.public_entry.content, b64_str)

    def test_put_entry_image_invalid_base64_returns_400(self):
        self.client.login(username="author", password="pass")
        url = f"/api/authors/{self.user_author.author.id}/entries/{self.public_entry.uuid}/"
        payload = {
            "contentType": "image/png;base64",
            "content": "this-is-not-base64",
        }
        response = self.client.put(url, data=json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 400)

    def test_delete_entry_as_author(self):
        self.client.login(username="author", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/{self.public_entry.uuid}/"
        response = self.client.delete(url)

        self.assertEqual(response.status_code, 200)

        self.public_entry.refresh_from_db()
        self.assertEqual(self.public_entry.visibility, "DELETED")

    def test_delete_entry_as_non_author_forbidden(self):
        self.client.login(username="friend", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/{self.public_entry.uuid}/"
        response = self.client.delete(url)

        self.assertEqual(response.status_code, 403)

    def test_get_entries_unauthenticated_only_public(self):
        self.client.login(username="stranger", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)

        data = response.json()
        titles = [e["title"] for e in data["src"]]

        self.assertIn("Public", titles)
        self.assertNotIn("Friends", titles)
        self.assertNotIn("Unlisted", titles)

    def test_get_entries_as_friend_sees_all(self):
        self.client.login(username="friend", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/"
        response = self.client.get(url)

        data = response.json()
        titles = [e["title"] for e in data["src"]]

        self.assertIn("Public", titles)
        self.assertIn("Friends", titles)
        self.assertIn("Unlisted", titles)

    def test_get_entries_as_stranger_sees_public(self):
        self.client.login(username="stranger", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/"
        response = self.client.get(url)

        data = response.json()
        titles = [e["title"] for e in data["src"]]      

        self.assertIn("Public", titles)
        self.assertNotIn("Unlisted", titles)
        self.assertNotIn("Friends", titles)

    def test_author_profile_as_stranger_hides_non_public_entries(self):
        self.client.login(username="stranger", password="pass")

        url = reverse("author_profile", kwargs={"author_serial": self.user_author.author.id})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()

        self.assertIn("Public", content)
        self.assertNotIn("Unlisted", content)
        self.assertNotIn("Friends", content)

    def test_author_profile_includes_follower_and_following_counts(self):
        self.client.login(username="author", password="pass")

        url = reverse("author_profile", kwargs={"author_serial": self.user_author.author.id})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["followers_count"], 1)
        self.assertEqual(response.context["following_count"], 1)

        content = response.content.decode()
        self.assertIn("Followers", content)
        self.assertIn("Following", content)

    def test_unfollow_removes_friends_only_access_and_hides_profile_entry(self):
        self.client.login(username="friend", password="pass")

        profile_url = reverse("author_profile", kwargs={"author_serial": self.user_author.author.id})
        unfollow_url = reverse("follow_author", kwargs={"author_serial": self.user_author.author.id})
        entry_url = f"/api/authors/{self.user_author.author.id}/entries/{self.friends_entry.uuid}/"

        response_before = self.client.get(profile_url)
        self.assertEqual(response_before.status_code, 200)
        self.assertIn("Friends", response_before.content.decode())

        entry_before = self.client.get(entry_url)
        self.assertEqual(entry_before.status_code, 200)

        unfollow_response = self.client.post(unfollow_url)
        self.assertEqual(unfollow_response.status_code, 302)

        self.assertFalse(
            Follow.objects.filter(
                follower_fqid=self.user_friend.author.fqid,
                followee_fqid=self.user_author.author.fqid,
            ).exists()
        )

        response_after = self.client.get(profile_url)
        self.assertEqual(response_after.status_code, 200)
        content_after = response_after.content.decode()

        self.assertIn("Public", content_after)
        self.assertNotIn("Unlisted", content_after)
        self.assertNotIn("Friends", content_after)

        entry_after = self.client.get(entry_url)
        self.assertEqual(entry_after.status_code, 403)


    def test_post_create_entry_as_author(self):
        self.client.login(username="author", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/"
        data = {
            "title": "New Entry",
            "content": "hello",
            "contentType": "text/plain",
            "visibility": "PUBLIC"
        }

        response = self.client.post(
            url,
            data=json.dumps(data),
            content_type="application/json"
        )

        self.assertEqual(response.status_code, 201)

        self.assertTrue(
            Entry.objects.filter(title="New Entry", author=self.user_author.author).exists()
        )

    def test_post_create_entry_image_data_uri_strips_prefix(self):
        self.client.login(username="author", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/"
        b64_str = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9p8f9x0AAAAASUVORK5CYII="
        data_uri = f"data:image/png;base64,{b64_str}"
        payload = {
            "title": "New Image Entry",
            "contentType": "image/png;base64",
            "content": data_uri,
            "visibility": "PUBLIC",
        }

        response = self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        entry = Entry.objects.get(title="New Image Entry", author=self.user_author.author)
        self.assertEqual(entry.content_type, "image/png;base64")
        self.assertEqual(entry.content, b64_str)

    def test_post_create_entry_as_non_author_forbidden(self):
        self.client.login(username="friend", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/"
        response = self.client.post(
            url,
            data=json.dumps({"title": "Hack"}),
            content_type="application/json"
        )

        self.assertEqual(response.status_code, 403)


class InboxEntryResyncTestCase(TestCase):
    """
    Federation (Part 3–5): inbox accepts entry updates and DELETED tombstones
    so remotes don't keep stale copies after edit/delete.
    """

    def setUp(self):
        self.follower_author = Author.objects.create(
            username="follower_inbox",
            fqid="http://testserver/api/authors/11111111-1111-1111-1111-111111111111",
            host="http://testserver/api/",
        )
        self.remote_author_fqid = "http://remote.node/api/authors/22222222-2222-2222-2222-222222222222"
        self.remote_entry_uuid = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-000000000001")
        self.entry_fqid = f"{self.remote_author_fqid.rstrip('/')}/posts/{self.remote_entry_uuid}"
        self.author_payload = {
            "type": "author",
            "id": self.remote_author_fqid,
            "host": "http://remote.node/api/",
            "displayName": "Remote",
            "github": "",
            "profileImage": "",
            "web": "http://remote.node/authors/22222222-2222-2222-2222-222222222222",
        }

    def _base_entry_payload(self):
        return {
            "type": "entry",
            "id": self.entry_fqid,
            "title": "V1",
            "description": "",
            "contentType": "text/plain",
            "content": "one",
            "author": self.author_payload,
            "published": "2024-01-01T12:00:00Z",
            "visibility": "PUBLIC",
        }

    def test_inbox_updates_existing_remote_entry(self):
        from app.api_views import handle_inbox_entry

        handle_inbox_entry(self.follower_author, self._base_entry_payload())
        e = Entry.objects.get(fqid=self.entry_fqid)
        self.assertEqual(e.uuid, self.remote_entry_uuid)
        self.assertEqual(e.title, "V1")

        p2 = self._base_entry_payload()
        p2["title"] = "V2"
        p2["content"] = "two"
        handle_inbox_entry(self.follower_author, p2)
        e.refresh_from_db()
        self.assertEqual(e.title, "V2")
        self.assertEqual(e.content, "two")

    def test_inbox_deletes_existing_remote_entry(self):
        from app.api_views import handle_inbox_entry

        handle_inbox_entry(self.follower_author, self._base_entry_payload())
        e = Entry.objects.get(fqid=self.entry_fqid)
        self.assertNotEqual(e.visibility, "DELETED")

        tombstone = {
            "type": "entry",
            "id": self.entry_fqid,
            "author": self.author_payload,
            "visibility": "DELETED",
        }
        handle_inbox_entry(self.follower_author, tombstone)
        e.refresh_from_db()
        self.assertEqual(e.visibility, "DELETED")

    def test_follower_stream_like_counts_match_api_entry_likes(self):
        """On a follower node, likes stored under a foreign-shaped object URL still count in the stream."""
        from app.api_views import handle_inbox_entry
        from app.views import _get_entry_like_counts
        from django.test import RequestFactory

        handle_inbox_entry(self.follower_author, self._base_entry_payload())
        entry = Entry.objects.get(fqid=self.entry_fqid)
        alt_object = (
            f"http://yet-another.node/api/authors/{entry.author_id}/entries/{entry.uuid}"
        )
        Like.objects.create(author=self.follower_author, object_fqid=alt_object)

        rf = RequestFactory()
        request = rf.get("/stream", HTTP_HOST="testserver")
        counts = _get_entry_like_counts(request, [entry])
        self.assertEqual(counts[str(entry.uuid)], 1)

    def test_follower_resolve_entry_by_local_api_style_url(self):
        """Viewer node often references the same post as /api/authors/{id}/entries/{uuid} (local host)."""
        from app.api_views import _resolve_entry_from_fqid, handle_inbox_entry
        from django.test import RequestFactory

        handle_inbox_entry(self.follower_author, self._base_entry_payload())
        entry = Entry.objects.get(fqid=self.entry_fqid)
        rf = RequestFactory()
        request = rf.get("/", HTTP_HOST="testserver")
        local_style = (
            f"http://testserver/api/authors/{entry.author_id}/entries/{entry.uuid}"
        )
        resolved = _resolve_entry_from_fqid(local_style, request)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.pk, entry.pk)

    def test_inbox_entry_ingests_nested_comments_and_likes(self):
        from app.api_views import handle_inbox_entry
        from django.test import RequestFactory

        payload = self._base_entry_payload()
        payload["comments"] = {
            "type": "comments",
            "src": [
                {
                    "type": "comment",
                    "id": f"{self.remote_author_fqid}/commented/21",
                    "author": self.author_payload,
                    "comment": "nested",
                    "contentType": "text/plain",
                    "published": "2024-01-01T12:30:00Z",
                    "entry": self.entry_fqid,
                    "likes": {
                        "type": "likes",
                        "src": [
                            {
                                "type": "like",
                                "id": f"{self.remote_author_fqid}/liked/17",
                                "author": self.author_payload,
                                "published": "2024-01-01T12:35:00Z",
                                "object": f"{self.remote_author_fqid}/commented/21",
                            }
                        ],
                    },
                }
            ],
        }
        payload["likes"] = {
            "type": "likes",
            "src": [
                {
                    "type": "like",
                    "id": f"{self.remote_author_fqid}/liked/18",
                    "author": self.author_payload,
                    "published": "2024-01-01T12:40:00Z",
                    "object": self.entry_fqid,
                }
            ],
        }

        rf = RequestFactory()
        req = rf.post("/api/authors/x/inbox", HTTP_HOST="testserver")
        handle_inbox_entry(self.follower_author, payload, req)

        self.assertTrue(Entry.objects.filter(fqid=self.entry_fqid).exists())
        self.assertTrue(Comment.objects.filter(fqid=f"{self.remote_author_fqid}/commented/21").exists())
        self.assertTrue(Like.objects.filter(fqid=f"{self.remote_author_fqid}/liked/17").exists())
        self.assertTrue(Like.objects.filter(fqid=f"{self.remote_author_fqid}/liked/18").exists())