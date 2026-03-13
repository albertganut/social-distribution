# tentative for now, confirm with hazel/ta if its correct
"""
Sync GitHub public activity into public entries for authors who have a github URL set.

Usage:
    python manage.py sync_github_activity              # sync all authors with github set
    python manage.py sync_github_activity --author-id=UUID   # sync one author
"""
from django.core.management.base import BaseCommand
from app.models import Author
from app.github_activity import sync_author_github_activity


class Command(BaseCommand):
    help = "Fetch github public activity and create public entries for authors with github url"

    def add_arguments(self, parser):
        parser.add_argument(
            "--author-id",
            type=str,
            default=None,
            help="Sync only this author UUID; omit to sync all authors with github set",
        )

    def handle(self, *args, **options):
        author_id = options.get("author_id")
        if author_id:
            try:
                authors = [Author.objects.get(id=author_id)]
            except (Author.DoesNotExist, ValueError):
                self.stderr.write(self.style.ERROR(f"Author {author_id} not found."))
                return
        else:
            authors = list(Author.objects.exclude(github__isnull=True).exclude(github=""))

        for author in authors:
            count, err = sync_author_github_activity(author)
            if err:
                self.stderr.write(self.style.WARNING(f"{author.username}: {err}"))
            else:
                self.stdout.write(self.style.SUCCESS(f"{author.username}: created {count} entries from github activity"))
