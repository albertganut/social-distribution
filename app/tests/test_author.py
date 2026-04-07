from django.test import TestCase
from rest_framework.test import APIClient
from django.contrib.auth.models import User
from urllib.parse import quote
from app.models import Author

class AuthorsAPITest(TestCase):

    def setUp(self):
        self.client = APIClient()

        for i in range(15):
            user = User.objects.create_user(
                username=f"user{i}",
                password="password"
            )
            
            """author = Author.objects.create(
                user=user,
                username=f"user{i}",
                display_name=f"Author {i}",
                github=f"http://github.com/user{i}",
                profile_image="https://example.com/img.png"
            )""" # since signals.py auto creates author now

            user.author.display_name = f"Author {i}"
            user.author.github = f"http://github.com/user{i}"
            user.author.profile_image = "https://example.com/img.png"
            user.author.is_approved = True
            user.author.save()

            if (i == 1):
                self.user = user
                self.author = user.author
                

    def test_get_authors_default(self):
        self.client.login(username="user1", password="password")
        response = self.client.get("/api/authors/")
        self.assertEqual(response.status_code, 200)

        data = response.json()

        self.assertEqual(data["type"], "authors")
        self.assertEqual(len(data["authors"]), 5)

    def test_get_authors_pagination(self):
        self.client.login(username="user1", password="password")
        response = self.client.get("/api/authors/?page=2&size=7")
        self.assertEqual(response.status_code, 200)

        data = response.json()

        self.assertEqual(data["type"], "authors")
        self.assertEqual(len(data["authors"]), 7)

        response = self.client.get("/api/authors/?page=3&size=7")
        self.assertEqual(response.status_code, 200)

        data = response.json()

        self.assertEqual(data["type"], "authors")
        self.assertEqual(len(data["authors"]), 1)

    def test_author_object_structure(self):
        self.client.login(username="user1", password="password")
        response = self.client.get("/api/authors/")
        data = response.json()

        author = data["authors"][0]

        self.assertIn("type", author)
        self.assertIn("id", author)
        self.assertIn("host", author)
        self.assertIn("displayName", author)
        self.assertIn("github", author)
        self.assertIn("profileImage", author)
        self.assertIn("web", author)

        self.assertEqual(author["type"], "author")
        self.assertEqual(author["profileImage"], "https://example.com/img.png")

    def test_get_authors_logged_in(self):
        user = User.objects.create_user(
            username="loggedin",
            password="password"
        )
        user.author.is_approved = True
        user.author.save()
        self.client.login(username="loggedin", password="password")

        response = self.client.get("/api/authors/")
        self.assertEqual(response.status_code, 200)

    def test_get_single_author(self):
        self.client.login(username="user1", password="password")
        url = f"/api/authors/{self.author.id}/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        
        data = response.json()
        self.assertEqual(data["type"], "author")
        self.assertEqual(data["id"], 'http://testserver/api/authors/' + str(self.author.id))
        self.assertEqual(data["displayName"], "Author 1")
        self.assertEqual(data["github"], "http://github.com/user1")
        self.assertEqual(data["profileImage"], "https://example.com/img.png")
        self.assertEqual(data["web"], 'http://testserver/authors/' + str(self.author.id))

    def test_get_single_author_by_fqid_identifier(self):
        self.client.login(username="user1", password="password")
        encoded = quote(f"http://testserver/api/authors/{self.author.id}", safe="")
        url = f"/api/authors/{encoded}/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["id"], f"http://testserver/api/authors/{self.author.id}")

    def test_put_single_author(self):
        self.client.login(username="user1", password="password")
        url = f"/api/authors/{self.author.id}/"
        content = {
            "displayName": "New Name",
            "github": "http://github.com/newname",
            "profileImage": "https://example.com/new.png"
        }

        response = self.client.put(url, content, format="json")
        self.assertEqual(response.status_code, 200)

        self.author.refresh_from_db()
        self.assertEqual(self.author.display_name, "New Name")
        self.assertEqual(self.author.github, "http://github.com/newname")
        self.assertEqual(self.author.profile_image, "https://example.com/new.png")

    def test_put_single_author_no_login(self):
                
        url = f"/api/authors/{self.author.id}/"
        content = {
            "displayName": "New Name",
            "github": "http://github.com/newuser",
            "profileImage": "https://example.com/new.png"
        }

        response = self.client.put(url, content, format="json")

        self.assertIn(response.status_code, [401, 403])