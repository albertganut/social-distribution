import json
import uuid
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse

from app.models import Author, Entry, Follow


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
        self.assertEqual(response.status_code, 403)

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

    def test_post_create_entry_as_non_author_forbidden(self):
        self.client.login(username="friend", password="pass")

        url = f"/api/authors/{self.user_author.author.id}/entries/"
        response = self.client.post(
            url,
            data=json.dumps({"title": "Hack"}),
            content_type="application/json"
        )

        self.assertEqual(response.status_code, 403)