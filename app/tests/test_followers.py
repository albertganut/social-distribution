from django.test import TestCase
from rest_framework.test import APIClient
from django.contrib.auth.models import User
from app.models import Author, Follow, FollowRequest2
from urllib.parse import quote

class FollowersAPITest(TestCase):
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

        self.author2_fqid_encoded = quote(self.author2.fqid, safe="")

    def test_get_followers_requires_auth(self):
        url = f"/api/authors/{self.author1.id}/followers"
        response = self.client.get(url)
        self.assertIn(response.status_code, [401, 403])

    def test_get_followers_empty(self):
        self.client.login(username="user1", password="password1")

        url = f"/api/authors/{self.author1.id}/followers"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "followers")
        self.assertEqual(len(data["followers"]), 0)

    def test_get_followers_after_accept(self):
        Follow.objects.create(
            follower_fqid=self.author2.fqid,
            followee_fqid=self.author1.fqid
        )

        self.client.login(username="user1", password="password1")

        url = f"/api/authors/{self.author1.id}/followers"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()

        self.assertEqual(len(data["followers"]), 1)
        self.assertEqual(data["followers"][0]["id"], self.author2.fqid)


    def test_get_single_follower_404_when_not_following(self):
        self.client.login(username="user1", password="password1")

        url = f"/api/authors/{self.author1.id}/followers/{self.author2_fqid_encoded}"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 404)

    def test_get_single_follower_success(self):
        Follow.objects.create(
            follower_fqid=self.author2.fqid,
            followee_fqid=self.author1.fqid
        )

        self.client.login(username="user1", password="password1")

        url = f"/api/authors/{self.author1.id}/followers/{self.author2_fqid_encoded}"
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["id"], self.author2.fqid)

    def test_put_accept_follower(self):
        self.client.login(username="user1", password="password1")

        FollowRequest2.objects.create(
            requester_fqid=self.author2.fqid,
            requestee_fqid=self.author1.fqid,
            requester_id=self.author2.id,
            requestee_id=self.author1.id,
        )

        url = f"/api/authors/{self.author1.id}/followers/{self.author2_fqid_encoded}"
        response = self.client.put(url)

        self.assertEqual(response.status_code, 200)

        follow = Follow.objects.filter(
            follower_fqid=self.author2.fqid,
            followee_fqid=self.author1.fqid
        ).first()

        self.assertIsNotNone(follow)

    def test_put_requires_auth(self):
        url = f"/api/authors/{self.author1.id}/followers/{self.author2_fqid_encoded}"
        response = self.client.put(url)
        self.assertIn(response.status_code, [401, 403])


    def test_delete_follower(self):
        Follow.objects.create(
            follower_fqid=self.author2.fqid,
            followee_fqid=self.author1.fqid
        )

        self.client.login(username="user1", password="password1")

        url = f"/api/authors/{self.author1.id}/followers/{self.author2_fqid_encoded}"
        response = self.client.delete(url)

        self.assertEqual(response.status_code, 200)

        follow = Follow.objects.filter(
            follower_fqid=self.author2.fqid,
            followee_fqid=self.author1.fqid
        ).first()

        self.assertIsNone(follow)

    def test_delete_returns_404_if_not_follower(self):
        self.client.login(username="user1", password="password1")

        url = f"/api/authors/{self.author1.id}/followers/{self.author2_fqid_encoded}"
        response = self.client.delete(url)

        self.assertEqual(response.status_code, 404)