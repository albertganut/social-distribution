import uuid
import base64
from django.db import models
from django.utils import timezone

#placeholder
class Author(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = models.CharField(max_length=100)
    #stub for display
    def __str__(self): return self.username

class Entry(models.Model):
    #constants for content types
    TEXT_MARKDOWN = 'text/markdown'
    TEXT_PLAIN = 'text/plain'
    APP_BASE64 = 'application/base64'
    IMAGE_PNG = 'image/png;base64'
    IMAGE_JPEG = 'image/jpeg;base64'

    CONTENT_TYPES = [
        (TEXT_MARKDOWN, 'Markdown'),
        (TEXT_PLAIN, 'Plain Text'),
        (APP_BASE64, 'Application Base64'),
        (IMAGE_PNG, 'PNG Image'),
        (IMAGE_JPEG, 'JPEG Image'),
    ]

    VISIBILITY_CHOICES = [
        ('PUBLIC', 'Public'),
        ('FRIENDS', 'Friends-Only'),
        ('UNLISTED', 'Unlisted'),
    ]

    #ids
    uuid = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    author = models.ForeignKey(Author, on_delete=models.CASCADE, related_name='entries')
    
    #story #9 & #13: fields for sharing entries and commonmark
    title = models.CharField(max_length=200, blank=True)
    description = models.CharField(max_length=300, blank=True)
    content_type = models.CharField(max_length=50, choices=CONTENT_TYPES, default=TEXT_PLAIN)
    content = models.TextField(blank=True, help_text="stores markdown or base64")
    
    #story #15 & #49: handling image uploads
    image_upload = models.ImageField(upload_to='entry_images/', blank=True, null=True)

    #story #29 & #62: metadata and soft delete
    published = models.DateTimeField(default=timezone.now)
    visibility = models.CharField(max_length=20, choices=VISIBILITY_CHOICES, default='PUBLIC')
    is_deleted = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        #story #15: auto-converting uploaded image to base64 string
        if self.image_upload and not self.content:
            try:
                self.image_upload.open()
                image_data = self.image_upload.read()
                
                encoded_string = base64.b64encode(image_data).decode('utf-8')
                self.content = encoded_string
                
                #setting correct content type based on extension
                if self.image_upload.name.lower().endswith('.png'):
                    self.content_type = self.IMAGE_PNG
                elif self.image_upload.name.lower().endswith(('.jpg', '.jpeg')):
                    self.content_type = self.IMAGE_JPEG
            except Exception as e:
                print(f"error encoding image: {e}")
        
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} by {self.author.username}"