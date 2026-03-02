from django.test import TestCase
from rest_framework.test import APIClient
from django.contrib.auth.models import User
from app.models import Entry, Author, Comment
from urllib.parse import quote


class EntriesAPITest(TestCase):

    def setUp(self):
        self.client = APIClient()

        self.user = User.objects.create_user(username = "testuser", password = "password")
        self.author = self.user.author
        self.author.display_name = "Test User"
        self.author.fqid = f"http://testserver/api/authors/{self.author.id}"
        self.author.save()

        self.other_user = User.objects.create_user(username = "otheruser", password = "password")
        self.other_author = self.other_user.author

        self.public_entry = Entry.objects.create(
            author = self.author,
            title = "Public Post",
            content = "hello world",
            visibility = "PUBLIC"
        )
        self.friends_entry = Entry.objects.create(
            author = self.author,
            title = "Friends Post",
            content = "friends only",
            visibility = "FRIENDS"
        )
        self.deleted_entry = Entry.objects.create(
            author = self.author,
            title = "Deleted Post",
            content = "gone",
            visibility = "DELETED"
        )

    def test_get_author_entries_only_public(self):
        """
        test to verify that only public entries are returned when fetching an author's entries, and that deleted entries are excluded.
        """
        url = f"/api/authors/{self.author.id}/entries"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        data = response.json()
        titles = []
        for e in data["src"]:
            titles.append(e["title"])

        self.assertIn("Public Post", titles)
        self.assertNotIn("Deleted Post", titles)

    def test_get_author_entries_structure(self):
        """
        test to verify that the structure of the entry objects returned by the API includes all expected fields and that the type field 
        is correctly set to "entry".
        """
        url = f"/api/authors/{self.author.id}/entries"
        response = self.client.get(url)
        data = response.json()

        entry = data["src"][0]
        self.assertIn("type", entry)
        self.assertIn("title", entry)
        self.assertIn("content", entry)
        self.assertIn("visibility", entry)
        self.assertIn("author", entry)
        self.assertEqual(entry["type"], "entry")

    def test_get_author_entries_most_recent_first(self):
        """
        test to verify that the entries returned by the API are ordered with the most recent entries first, based on their published date.
        """
        url = f"/api/authors/{self.author.id}/entries"
        response = self.client.get(url)
        data = response.json()

        dates = []
        for e in data["src"]:
            dates.append(e["published"])

        self.assertEqual(dates, sorted(dates, reverse = True))

    def test_get_entries_for_nonexistent_author(self):
        """
        test to verify that requesting entries for an author that does not exist returns a 404 Not Found status code, indicating that the 
        resource could not be found.
        """
        url = "/api/authors/00000000-0000-0000-0000-000000000000/entries"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_get_entries_other_author_not_included(self):
        """
        test to verify that when fetching entries for a specific author, entries from other authors are not included in the response, ensuring 
        that the API correctly filters entries based on the author.
        """
        Entry.objects.create(
            author = self.other_author,
            title = "Other Author Post",
            content = "not yours",
            visibility = "PUBLIC"
        )
        url = f"/api/authors/{self.author.id}/entries"
        response = self.client.get(url)
        data = response.json()

        titles = []
        for e in data["src"]:
            titles.append(e["title"])

        self.assertNotIn("Other Author Post", titles)

    def test_deleted_entry_url_returns_403(self):
        """
        test to verify that attempting to access the URL of a deleted entry returns a 403 Forbidden status code, indicating that the resource is not
        accessible due to its deleted status.
        """
        """Verify accessing a deleted entry returns 403 Forbidden."""
        self.client.login(username="testuser", password="password")
        url = f"/entry/{self.deleted_entry.uuid}/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_entry_single_get_returns_entry(self):
        """
        test to verify that GET /api/authors/{author}/entries/{entry} returns a single entry object.
        """
        url = f"/api/authors/{self.author.id}/entries/{self.public_entry.uuid}/"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "entry")
        self.assertEqual(data["title"], "Public Post")

    def test_entry_single_put_owner_can_update(self):
        """
        test to verify that the entry owner can update their entry via PUT.
        """
        self.client.login(username="testuser", password="password")
        url = f"/api/authors/{self.author.id}/entries/{self.public_entry.uuid}/"
        payload = {
            "title": "Updated Title",
            "content": "updated content",
            "visibility": "PUBLIC"
        }

        response = self.client.put(url, payload, format="json")
        self.assertEqual(response.status_code, 200)

        self.public_entry.refresh_from_db()
        self.assertEqual(self.public_entry.title, "Updated Title")
        self.assertEqual(self.public_entry.content, "updated content")

    def test_entry_single_put_other_user_forbidden(self):
        """
        test to verify that a non-owner cannot update another author's entry.
        """
        self.client.login(username="otheruser", password="password")
        url = f"/api/authors/{self.author.id}/entries/{self.public_entry.uuid}/"
        payload = {"title": "Hacked"}

        response = self.client.put(url, payload, format="json")
        self.assertEqual(response.status_code, 403)

    def test_entry_single_delete_owner_soft_deletes(self):
        """
        test to verify that DELETE soft-deletes an entry and subsequent GET returns 404.
        """
        self.client.login(username="testuser", password="password")
        url = f"/api/authors/{self.author.id}/entries/{self.public_entry.uuid}/"

        delete_response = self.client.delete(url)
        self.assertEqual(delete_response.status_code, 200)

        self.public_entry.refresh_from_db()
        self.assertEqual(self.public_entry.visibility, "DELETED")

        get_response = self.client.get(url)
        self.assertEqual(get_response.status_code, 404)


class CommentAndInboxAPITest(TestCase):

    def setUp(self):
        self.client = APIClient()

        self.user = User.objects.create_user(username="commenter", password="password")
        self.author = self.user.author

        self.target_user = User.objects.create_user(username="entryowner", password="password")
        self.target_author = self.target_user.author

        self.entry = Entry.objects.create(
            author=self.target_author,
            title="Entry For Comments",
            content="body",
            visibility="PUBLIC"
        )

        self.entry_fqid = f"http://testserver/api/authors/{self.target_author.id}/entries/{self.entry.uuid}"

    def test_create_comment_endpoint_returns_201(self):
        """
        test to verify POST /api/authors/{author}/commented creates a comment and returns 201.
        """
        payload = {
            "type": "comment",
            "entry": self.entry_fqid,
            "comment": "nice post",
            "contentType": "text/plain"
        }
        url = f"/api/authors/{self.author.id}/commented"

        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(data["type"], "comment")
        self.assertEqual(data["comment"], "nice post")
        self.assertTrue(Comment.objects.filter(id=data["id"]).exists())

    def test_get_entry_comments_returns_comments_collection(self):
        """
        test to verify GET /api/authors/{author}/entries/{entry}/comments returns comments list payload.
        """
        Comment.objects.create(
            id="http://testserver/api/comments/1",
            author_id=self.author.id,
            author_fqid=f"http://testserver/api/authors/{self.author.id}",
            entry_fqid=self.entry_fqid,
            entry_local=self.entry,
            comment="first comment",
            contentType="text/plain"
        )

        url = f"/api/authors/{self.target_author.id}/entries/{self.entry.uuid}/comments"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "comments")
        self.assertGreaterEqual(data["count"], 1)
        self.assertEqual(data["src"][0]["comment"], "first comment")

    def test_get_entry_comments_by_fqid_returns_comments_collection(self):
        """
        test to verify GET /api/entries/{entry_fqid}/comments returns comments by encoded FQID.
        """
        self.entry.fqid = self.entry_fqid
        self.entry.save()

        Comment.objects.create(
            id="http://testserver/api/comments/2",
            author_id=self.author.id,
            author_fqid=f"http://testserver/api/authors/{self.author.id}",
            entry_fqid=self.entry_fqid,
            entry_local=self.entry,
            comment="fqid comment",
            contentType="text/plain"
        )

        encoded_fqid = quote(self.entry_fqid, safe="")
        url = f"/api/entries/{encoded_fqid}/comments"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "comments")
        self.assertGreaterEqual(data["count"], 1)

    def test_inbox_post_comment_returns_200(self):
        """
        test to verify POST /api/authors/{author}/inbox accepts a comment object.
        """
        payload = {
            "type": "comment",
            "id": "http://remote.example/comments/123",
            "author": {
                "type": "author",
                "id": "http://remote.example/api/authors/remote-user"
            },
            "comment": "inbox comment",
            "contentType": "text/plain",
            "published": "2026-03-02T00:00:00Z",
            "entry": self.entry_fqid
        }
        url = f"/api/authors/{self.target_author.id}/inbox"

        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["message"], "Comment received")
        self.assertTrue(Comment.objects.filter(id="http://remote.example/comments/123").exists())