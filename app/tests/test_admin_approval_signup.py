"""
Tests for admin-approval signup: new users are pending until an admin approves.
Covers signup view, pending-approval view, middleware (redirects, API 403, staff auto-approve).
"""
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse

from app.models import Author


class SignupApprovalTestCase(TestCase):
    """Signup creates unapproved author and redirects to pending-approval."""

    def setUp(self):
        self.client = Client()

    def test_signup_creates_user_and_unapproved_author(self):
        response = self.client.post(
            reverse("signup"),
            {
                "username": "newuser",
                "password1": "SecurePass123!",
                "password2": "SecurePass123!",
            },
            follow=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("pending_approval"))
        self.assertTrue(User.objects.filter(username="newuser").exists())
        user = User.objects.get(username="newuser")
        self.assertTrue(hasattr(user, "author"))
        self.assertFalse(user.author.is_approved)

    def test_signup_redirects_to_pending_approval(self):
        response = self.client.post(
            reverse("signup"),
            {
                "username": "pendinguser",
                "password1": "SecurePass123!",
                "password2": "SecurePass123!",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("pending", response.content.decode().lower())

    def test_signup_get_shows_form_when_unauthenticated(self):
        response = self.client.get(reverse("signup"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("form", response.context or {})

    def test_signup_authenticated_approved_redirects_to_stream(self):
        user = User.objects.create_user(username="approved", password="pass")
        user.author.is_approved = True
        user.author.save()
        self.client.login(username="approved", password="pass")
        response = self.client.get(reverse("signup"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("stream"))

    def test_signup_authenticated_unapproved_redirects_to_pending(self):
        user = User.objects.create_user(username="unapproved", password="pass")
        self.assertFalse(user.author.is_approved)
        self.client.login(username="unapproved", password="pass")
        response = self.client.get(reverse("signup"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("pending_approval"))


class PendingApprovalViewTestCase(TestCase):
    """Pending approval page: redirects by auth/approval state."""

    def setUp(self):
        self.client = Client()

    def test_pending_approval_unauthenticated_redirects_to_login(self):
        response = self.client.get(reverse("pending_approval"), follow=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("login"))

    def test_pending_approval_approved_redirects_to_stream(self):
        user = User.objects.create_user(username="approved2", password="pass")
        user.author.is_approved = True
        user.author.save()
        self.client.login(username="approved2", password="pass")
        response = self.client.get(reverse("pending_approval"), follow=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("stream"))

    def test_pending_approval_unapproved_shows_page(self):
        user = User.objects.create_user(username="pending2", password="pass")
        self.client.login(username="pending2", password="pass")
        response = self.client.get(reverse("pending_approval"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode().lower()
        self.assertTrue("pending" in content or "approval" in content)


class MiddlewareUnapprovedUserTestCase(TestCase):
    """Unapproved users are blocked from app/API except pending-approval and logout."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="blocked", password="pass")
        # signal creates author with is_approved=False
        self.client.login(username="blocked", password="pass")

    def test_unapproved_cannot_access_stream_redirects_to_pending(self):
        response = self.client.get(reverse("stream"), follow=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("pending_approval"))

    def test_unapproved_cannot_access_create_redirects_to_pending(self):
        response = self.client.get(reverse("create_entry"), follow=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("pending_approval"))

    def test_unapproved_can_access_pending_approval_page(self):
        response = self.client.get(reverse("pending_approval"))
        self.assertEqual(response.status_code, 200)

    def test_unapproved_can_access_logout(self):
        # LogoutView requires POST; GET returns 405
        response = self.client.post(reverse("logout"), follow=False)
        self.assertIn(response.status_code, (200, 302))

    def test_unapproved_api_returns_403_json(self):
        response = self.client.get("/api/authors/")
        self.assertEqual(response.status_code, 403)
        data = response.json()
        self.assertIn("error", data)
        self.assertIn("pending", data.get("error", "").lower() or data.get("detail", "").lower())


class MiddlewareApprovedUserTestCase(TestCase):
    """Approved users can access app and API."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="allowed", password="pass")
        self.user.author.is_approved = True
        self.user.author.save()
        self.client.login(username="allowed", password="pass")

    def test_approved_can_access_stream(self):
        response = self.client.get(reverse("stream"))
        self.assertEqual(response.status_code, 200)

    def test_approved_can_access_api(self):
        response = self.client.get("/api/authors/")
        self.assertEqual(response.status_code, 200)


class MiddlewareStaffAutoApproveTestCase(TestCase):
    """Staff and superuser are auto-approved (e.g. admin-created users)."""

    def setUp(self):
        self.client = Client()

    def test_staff_user_auto_approved_and_can_access_stream(self):
        user = User.objects.create_user(username="staffuser", password="pass")
        user.is_staff = True
        user.save()
        # Author exists from signal with is_approved=False
        self.client.login(username="staffuser", password="pass")
        response = self.client.get(reverse("stream"), follow=False)
        self.assertEqual(response.status_code, 200)
        user.author.refresh_from_db()
        self.assertTrue(user.author.is_approved)

    def test_superuser_auto_approved_and_can_access_stream(self):
        user = User.objects.create_superuser(
            username="superuser", password="pass", email="super@test.com"
        )
        self.client.login(username="superuser", password="pass")
        response = self.client.get(reverse("stream"), follow=False)
        self.assertEqual(response.status_code, 200)
        user.author.refresh_from_db()
        self.assertTrue(user.author.is_approved)


class AfterApprovalTestCase(TestCase):
    """Once admin approves, user can use the node."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="later", password="pass")
        self.client.login(username="later", password="pass")

    def test_after_approval_can_access_stream(self):
        self.user.author.is_approved = True
        self.user.author.save()
        response = self.client.get(reverse("stream"))
        self.assertEqual(response.status_code, 200)

    def test_after_approval_can_access_api(self):
        self.user.author.is_approved = True
        self.user.author.save()
        response = self.client.get("/api/authors/")
        self.assertEqual(response.status_code, 200)
