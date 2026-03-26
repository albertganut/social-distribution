from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth.models import User

from app.models import Author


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

