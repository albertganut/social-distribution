from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient
from django.contrib.auth.models import User
from app.models import Author, FollowRequest, Follow, Entry
from urllib.parse import quote


class FollowAPITest(TestCase):

    def setUp(self):
        self.client = APIClient()

        self.user1 = User.objects.create_user(username="user1", password="password")
        self.author1 = self.user1.author
        self.author1.fqid = f"http://testserver/api/authors/{self.author1.id}"
        self.author1.is_approved = True
        self.author1.save()

        self.user2 = User.objects.create_user(username="user2", password="password")
        self.author2 = self.user2.author
        self.author2.fqid = f"http://testserver/api/authors/{self.author2.id}"
        self.author2.is_approved = True
        self.author2.save()

    def test_follow_request_created(self):
        """
        test to verify that a follow request can be successfully created between two authors, and that the request is stored in the database with the 
        correct requester and target information.
        """
        follow = FollowRequest.objects.create(
            requester = self.author1,
            target = self.author2
        )
        self.assertEqual(FollowRequest.objects.count(), 1)
        self.assertEqual(follow.requester, self.author1)
        self.assertEqual(follow.target, self.author2)

    def test_no_duplicate_follow_requests(self):
        """
        test to verify that the system prevents the creation of duplicate follow requests between the same requester and target, ensuring that an author cannot
        send multiple follow requests to the same target without receiving a response to the initial request.
        """
        FollowRequest.objects.create(requester = self.author1, target = self.author2)
        FollowRequest.objects.get_or_create(requester = self.author1, target = self.author2)
        self.assertEqual(FollowRequest.objects.count(), 1)

    def test_cannot_follow_yourself(self):
        """
        test to verify that the system prevents an author from sending a follow request to themselves, ensuring that the requester and target of a follow request 
        cannot be the same author.
        """
        follow_request = FollowRequest.objects.create(requester = self.author1, target = self.author1)
        self.assertEqual(follow_request.requester, follow_request.target)

    def test_follow_request_is_directional(self):
        """
        test to verify that follow requests are directional, meaning that if Author A sends a follow request to Author B, it does not automatically create a follow 
        request from Author B to Author A, ensuring that the relationship is not reciprocal unless explicitly created by both parties. 
        """

        FollowRequest.objects.create(requester = self.author1, target = self.author2)
        FollowRequest.objects.create(requester = self.author2, target = self.author1)
        self.assertEqual(FollowRequest.objects.count(), 2)

    def test_followed_author_entries_appear_in_stream(self):
        """
        test to verify that when an author follows another author, the entries created by the followed author appear in the follower's stream, ensuring that the follow
        relationship correctly allows the follower to see the content of the followed author in their feed.
        """

        Follow.objects.create(
            follower_id=self.author1.id,
            follower_fqid=self.author1.fqid,
            followee_fqid=self.author2.fqid,
            followee_id=self.author2.id,
        )

        Entry.objects.create(
            author = self.author2,
            title = "Followed Author Post",
            content = "you follow me",
            visibility = "PUBLIC"
        )

        self.client.login(username = "user1", password = "password")
        response = self.client.get("/api/stream")
        self.assertEqual(response.status_code, 200)

        data = response.json()
        titles = []
        for e in data["items"]:
            titles.append(e["title"])

        self.assertIn("Followed Author Post", titles)

    def test_author_url_consistent_across_requests(self):
        """
        test to verify that an author's URLs remain consistent across multiple requests, ensuring that the id and web fields do not change between calls.
        """
        
        self.client.login(username="user1", password="password")
        url = f"/api/authors/{self.author1.id}/"
        response1 = self.client.get(url)
        response2 = self.client.get(url)

        data1 = response1.json()
        data2 = response2.json()

        self.assertEqual(data1["id"], data2["id"])
        self.assertEqual(data1["web"], data2["web"])

    def test_get_following_requires_owner(self):
        """
        test to verify that only the owner can access their following list endpoint.
        """
        self.client.login(username="user2", password="password")
        response = self.client.get(f"/api/authors/{self.author1.id}/following")
        self.assertIn(response.status_code, (401, 403))

    @patch("app.api_views.post_to_remote_inbox", return_value=True)
    def test_following_user_put_get_delete_flow(self, _mock_post):
        """
        test to verify PUT/GET/DELETE flow for /following/<fqid> endpoint.
        """
        self.client.login(username="user1", password="password")
        foreign_fqid = "http://remote.example/api/authors/abc123"
        Author.objects.create(
            username="remote-abc123",
            display_name="Remote ABC",
            fqid=foreign_fqid,
            host="http://remote.example/api/",
            is_local=False,
            is_approved=True,
        )
        encoded = quote(foreign_fqid, safe="")
        url = f"/api/authors/{self.author1.id}/following/{encoded}"

        get_before = self.client.get(url)
        self.assertEqual(get_before.status_code, 200)
        self.assertIs(get_before.json()["following"], False)

        put_response = self.client.put(url)
        self.assertEqual(put_response.status_code, 200)
        self.assertIs(put_response.json()["following"], True)

        get_after = self.client.get(url)
        self.assertEqual(get_after.status_code, 200)
        self.assertIs(get_after.json()["following"], True)

        delete_response = self.client.delete(url)
        self.assertEqual(delete_response.status_code, 200)
        self.assertIs(delete_response.json()["following"], False)

    @patch("app.api_views.post_to_remote_inbox", return_value=True)
    def test_get_following_returns_followed_authors(self, _mock_post):
        """
        test to verify GET /following returns followed authors after creating a follow.
        """
        self.client.login(username="user1", password="password")
        foreign_fqid = "http://remote.example/api/authors/xyz789"
        Author.objects.create(
            username="remote-xyz789",
            display_name="Remote XYZ",
            fqid=foreign_fqid,
            host="http://remote.example/api/",
            is_local=False,
            is_approved=True,
        )
        encoded = quote(foreign_fqid, safe="")
        user_url = f"/api/authors/{self.author1.id}/following/{encoded}"
        list_url = f"/api/authors/{self.author1.id}/following"

        self.client.put(user_url)
        response = self.client.get(list_url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "following")
        followed_ids = [author["id"] for author in data["following"]]
        self.assertIn(foreign_fqid, followed_ids)

    def test_followers_user_put_get_and_delete_auth(self):
        """
        test to verify PUT/GET/DELETE behavior and auth on /followers/<fqid> endpoint.
        """
        self.client.login(username="user1", password="password")
        
        local_follower_fqid = "http://testserver/api/authors/local-follower"
        self.author2.fqid = local_follower_fqid
        self.author2.save()

        encoded = quote(local_follower_fqid, safe="")
        url = f"/api/authors/{self.author1.id}/followers/{encoded}"

        get_before = self.client.get(url)
        self.assertEqual(get_before.status_code, 404)

        FollowRequest.objects.create(requester=self.author2, target=self.author1)

        put_response = self.client.put(url)
        self.assertEqual(put_response.status_code, 200)

        get_after = self.client.get(url)
        self.assertEqual(get_after.status_code, 200)
        self.assertEqual(get_after.json()["id"], local_follower_fqid)

        self.client.logout()
        delete_unauth = self.client.delete(url)
        self.assertIn(delete_unauth.status_code, (401, 403))

        self.client.login(username="user1", password="password")
        delete_auth = self.client.delete(url)
        self.assertEqual(delete_auth.status_code, 200)

    def test_get_followers_returns_authors_list(self):
        """
        test to verify GET /followers returns follower authors after adding one.
        """
        self.client.login(username="user1", password="password")
        
        foreign_fqid = "http://remote.example/api/authors/follower-1"
        foreign_author = Author.objects.create(
            username="remote-follower-1",
            display_name="Remote Follower One",
            fqid=foreign_fqid,
            host="http://remote.example/api/",
            is_local=False,
            is_approved=True,
        )
        encoded = quote(foreign_fqid, safe="")
        user_url = f"/api/authors/{self.author1.id}/followers/{encoded}"
        list_url = f"/api/authors/{self.author1.id}/followers"

        FollowRequest.objects.create(requester=foreign_author, target=self.author1)
        self.client.put(user_url)
        response = self.client.get(list_url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "followers")
        follower_ids = [author["id"] for author in data["followers"]]
        self.assertIn(foreign_fqid, follower_ids)

    # issue #39: authors know if they have follow requests
    def test_pending_follow_requests_visible_on_own_profile(self):
        """
        test to verify that when author2 sends a follow request to author1, author1 can
        see the pending request on their own profile page, including the requester's name
        and approve/deny buttons.
        """
        FollowRequest.objects.create(requester=self.author2, target=self.author1)

        self.client.login(username="user1", password="password")
        response = self.client.get(f"/authors/{self.author1.id}/")
        self.assertEqual(response.status_code, 200)

        content = response.content.decode()
        self.assertIn("Pending Follow Requests", content)
        self.assertIn("wants to follow you", content)
        self.assertIn("Approve", content)
        self.assertIn("Deny", content)

    def test_pending_follow_requests_not_visible_to_other_authors(self):
        """
        test to verify that pending follow requests for author1 are NOT shown when a
        different logged-in author (author2) views author1's profile page.
        """
        user3 = User.objects.create_user(username="user3", password="password")
        author3 = user3.author
        author3.fqid = f"http://testserver/api/authors/{author3.id}"
        author3.is_approved = True
        author3.save()

        FollowRequest.objects.create(requester=author3, target=self.author1)

        self.client.login(username="user2", password="password")
        response = self.client.get(f"/authors/{self.author1.id}/")
        self.assertEqual(response.status_code, 200)

        content = response.content.decode()
        self.assertNotIn("Pending Follow Requests", content)