from django.test import TestCase
from rest_framework.test import APIClient
from django.contrib.auth.models import User
from app.models import Follow
from urllib.parse import quote

class FollowingAPITest(TestCase):
    def setUp(self):
        self.client = APIClient()

        self.user1 = User.objects.create_user(username="user1", password="password1")
        self.user2 = User.objects.create_user(username="user2", password="password2")
        self.author1 = self.user1.author
        self.author2 = self.user2.author

        self.author1.display_name = "Author 1"
        self.author2.display_name = "Author 2"

        self.author1.save()
        self.author2.save()
        

    def test_need_authentication(self):
        response = self.client.get(f"/api/authors/{self.author1.id}/following")
        self.assertIn(response.status_code, [401, 403])

        self.client.login(username="user1", password="password1")
        response = self.client.get(f"/api/authors/{self.author2.id}/following")
        self.assertIn(response.status_code, [401, 403])


    def test_get_following_empty(self):
        self.client.login(username="user1", password="password")
        url = f"/api/authors/{self.author1.id}/following/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "following")
        self.assertEqual(len(data["items"]), 0)


    def test_put_following_creates_follow(self):
        self.client.login(username="user1", password="password")
        url = f"/api/authors/{self.author1.id}/following/{self.author2_fqid}"
        response = self.client.put(url)
        self.assertEqual(response.status_code, 200)

        follow = Follow.objects.filter(
            follower_fqid=self.author1.fqid,
            followee_fqid=self.author2.fqid
        ).first()
        self.assertIsNotNone(follow)