from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver
from .models import Author
# Create authors object for new users when they register, and link it to the User object for authentication
@receiver(post_save, sender=User)
def create_author_for_user(sender, instance, created, **kwargs):
    if created:
        is_approved = bool(getattr(instance, "is_staff", False) or getattr(instance, "is_superuser", False))
        Author.objects.create(
            user=instance,
            username=instance.username,
            is_approved=is_approved,
            is_local=True
        )