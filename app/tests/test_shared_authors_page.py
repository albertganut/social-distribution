from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth.models import User

from app.models import Author, Follow


class SharedAuthorsPageAccessTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.url = reverse("admin_authors")

    def _approve_user(self, user: User):
        # Ensure middleware allows access (non-staff users start pending by default)
        user.author.is_approved = True
        user.author.display_name = user.author.display_name or user.username
        user.author.save()

    def test_unauthenticated_redirects_to_login(self):
        response = self.client.get(self.url, follow=False)
        self.assertEqual(response.status_code, 302)
        # Depending on Django settings, login_required may append ?next=...
        self.assertIn(reverse("login"), response.url)

    def test_unapproved_user_redirects_to_pending_approval(self):
        user = User.objects.create_user(username="pending", password="pass")
        self.client.login(username="pending", password="pass")
        response = self.client.get(self.url, follow=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("pending_approval"))

    def test_approved_non_admin_can_access(self):
        user = User.objects.create_user(username="alice", password="pass")
        # Create/set a display name for template assertions.
        user.author.display_name = "Alice Author"
        user.author.save(update_fields=["display_name"])
        self._approve_user(user)

        self.client.login(username="alice", password="pass")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Alice Author", response.content.decode())
        self.assertIn("Shared Authors", response.content.decode())

    def test_non_admin_can_follow_from_shared_authors_page(self):
        user = User.objects.create_user(username="alice_follow", password="pass")
        target_user = User.objects.create_user(username="bob_follow", password="pass")
        self._approve_user(user)
        self._approve_user(target_user)

        self.client.login(username="alice_follow", password="pass")
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Follow", page.content.decode())

        follow_url = reverse("follow_author", kwargs={"author_serial": target_user.author.id})
        response = self.client.post(follow_url, follow=True)
        self.assertEqual(response.status_code, 200)
        user.author.refresh_from_db()
        target_user.author.refresh_from_db()
        self.assertTrue(
            Follow.objects.filter(
                follower_fqid=user.author.fqid,
                followee_fqid=target_user.author.fqid,
            ).exists()
        )

    def test_follow_remote_author_with_missing_host_does_not_500(self):
        user = User.objects.create_user(username="alice_missing_host", password="pass")
        self._approve_user(user)
        self.client.login(username="alice_missing_host", password="pass")

        remote_author = Author.objects.create(
            username="remote_no_host",
            display_name="Remote No Host",
            fqid="http://remote-node.example/api/authors/remote-no-host",
            host=None,
            is_local=False,
        )

        follow_url = reverse("follow_author", kwargs={"author_serial": remote_author.id})
        response = self.client.post(follow_url, follow=False)
        self.assertEqual(response.status_code, 302)

    def test_approved_staff_can_access(self):
        user = User.objects.create_user(username="staffalice", password="pass", is_staff=True)
        # Staff should be auto-approved by middleware, but set explicitly to avoid coupling.
        user.author.is_approved = True
        user.author.display_name = "Staff Alice Author"
        user.author.save()

        self.client.login(username="staffalice", password="pass")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Staff Alice Author", response.content.decode())

