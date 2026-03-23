from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient
from django.contrib.auth.models import User
from app.models import Node, Follow, FollowRequest2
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
        """Local follow creates a pending FollowRequest2 until the followee accepts."""
        self.client.login(username="user1", password="password1")
        url = f"/api/authors/{self.author1.id}/following/{self.author2.fqid}"
        response = self.client.put(url)
        self.assertEqual(response.status_code, 200)

        fr = FollowRequest2.objects.filter(
            requester_fqid=self.author1.fqid,
            requestee_fqid=self.author2.fqid,
        ).first()
        self.assertIsNotNone(fr)
        self.assertFalse(
            Follow.objects.filter(
                follower_fqid=self.author1.fqid,
                followee_fqid=self.author2.fqid,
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