import uuid
import base64
from django.db import models
from django.utils import timezone
from django.contrib.auth.hashers import make_password, check_password

class Author(models.Model):

    user = models.OneToOneField('auth.User', on_delete=models.CASCADE, null=True, blank=True) # link to Django's built-in User model for authentication
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = models.CharField(max_length=100)

    fqid = models.URLField(max_length = 500, unique = True, null = True, blank = True)
    host = models.URLField(max_length = 500, blank = True, null = True) # stores the API base URL of the Author's node 
    web = models.URLField(max_length = 500, blank = True, null = True) # starts blank and gets filled in if the Author adds anything
    github = models.URLField(max_length = 500, blank = True, null=  True) # starts blank and gets filled in if the Author adds anything
    # tentative for now, confirm with hazel/ta if its correct - only activity after this time is turned into entries (no backfill)
    github_activity_synced_at = models.DateTimeField(null=True, blank=True)
    display_name = models.CharField(max_length = 100, null = True, blank = True) # starts blank and gets filled in if the Author adds anything
    profile_image = models.URLField(max_length = 500, blank = True, null = True) # stores the Author's HTML profile URL 
    profile_description = models.CharField(max_length = 300, blank = True, null = True) # starts blank and gets filled in if the Author edits their profile
    # Node admin approval: new signups are pending until an admin approves (prevents spambots/unwanted users)
    is_approved = models.BooleanField(default=False, help_text="If False, user cannot use the node until an admin approves.")
    is_local = models.BooleanField(default=True)
    def save(self, *args, **kwargs):
        if not self.fqid and self.host:
            base_host = self.host.rstrip("/") + "/" # ensure host ends with a single slash
            self.fqid = f"{base_host}authors/{self.id}" 
        super().save(*args, **kwargs)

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
        ('DELETED', 'Deleted'),
    ]

    #ids
    uuid = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    fqid = models.URLField(max_length=500, unique=True, blank=True, null=True, help_text="Fully qualified ID for remote entries")
    author = models.ForeignKey(Author, on_delete=models.CASCADE, related_name='entries')
    
    #story #9 & #13: fields for sharing entries and commonmark
    title = models.CharField(max_length=200, blank=True)
    description = models.CharField(max_length=300, blank=True)
    content_type = models.CharField(max_length=50, choices=CONTENT_TYPES, default=TEXT_PLAIN)
    content = models.TextField(blank=True, help_text="stores markdown or base64")
    
    #story #15 & #49: handling image uploads
    image_upload = models.ImageField(upload_to='entry_images/', blank=True, null=True)

    # Multiple images per post (additional images beyond image_upload)
    # story #29 & #62: metadata and soft delete
    published = models.DateTimeField(default=timezone.now)
    visibility = models.CharField(max_length=20, choices=VISIBILITY_CHOICES, default='PUBLIC')
    is_deleted = models.BooleanField(default=False)  # Deprecated: use visibility='DELETED' instead

    def save(self, *args, **kwargs):
        # Auto-generate fqid if not set and author has host (needed for federation)
        if not self.fqid and self.author and self.author.host:
            base = self.author.host.rstrip("/") + "/"
            self.fqid = f"{base}authors/{self.author.id}/entries/{self.uuid}"
        
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} by {self.author.username}"


class EntryImage(models.Model):
    """Additional images for a post (supplements image_upload)."""
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name='entry_images')
    image = models.ImageField(upload_to='entry_images/')
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f"Image for {self.entry.title}"


class Comment(models.Model):
    """
    Comment model following CMPUT 404 SocialDistribution specification.
    Fields match exact specification:
    - type = "comment"
    - author = full author object (including id as FQID)
    - comment = string
    - contentType = "text/plain" or "text/markdown"
    - published = ISO 8601 timestamp
    - id = FQID of the comment
    - entry = FQID of the entry being commented on
    """
    TEXT_PLAIN = 'text/plain'
    TEXT_MARKDOWN = 'text/markdown'
    
    CONTENT_TYPES = [
        (TEXT_PLAIN, 'Plain Text'),
        (TEXT_MARKDOWN, 'Markdown'),
    ]
    
    # FQID - fully qualified ID (URL) for the comment
    id = models.URLField(primary_key=True, max_length=500, help_text="Fully qualified ID (FQID) of the comment")
    
    # Author - full author object stored as JSON or reference
    # For local authors, we'll store a reference; for remote, we'll store the full object
    author_id = models.UUIDField(null=True, blank=True, help_text="Local author UUID if comment is from local author")
    author_fqid = models.URLField(max_length=500, null=True, blank=True, help_text="FQID of author if remote")
    author_object = models.JSONField(null=True, blank=True, help_text="Full author object for remote authors")
    
    # Entry FQID - stores the FQID of the entry being commented on
    entry_fqid = models.URLField(max_length=500, db_index=True, help_text="FQID of the entry being commented on")
    entry_fqid_ref = models.ForeignKey(
        Entry,
        to_field='fqid',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='comments_by_fqid',
        help_text="DB-level relation to Entry via entry_fqid",
    )
    entry_local = models.ForeignKey(Entry, on_delete=models.CASCADE, null=True, blank=True, related_name='comments', help_text="Local entry reference if entry exists locally")
    # Parent comment for nested replies (null = top-level comment on entry)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.CASCADE, related_name='replies')
    comment = models.TextField(help_text="The comment text")
    contentType = models.CharField(max_length=20, choices=CONTENT_TYPES, default=TEXT_PLAIN)
    published = models.DateTimeField(default=timezone.now, db_index=True)
    
    class Meta:
        ordering = ['-published']
    
    def save(self, *args, **kwargs):
        # Auto-generate FQID if not set and we have entry_local
        if not self.id and self.entry_local and self.entry_local.author and self.entry_local.author.host:
            base = self.entry_local.author.host.rstrip("/") + "/"
            # Generate UUID for comment
            import uuid as uuid_lib
            comment_uuid = uuid_lib.uuid4()
            # Use /commented/ endpoint pattern for comment FQID (spec compliance)
            self.id = f"{base}authors/{self.entry_local.author.id}/commented/{comment_uuid}"
        super().save(*args, **kwargs)
    
    def __str__(self):
        return f"Comment on {self.entry_fqid} by {self.author_fqid or self.author_id}"


class Like(models.Model):
    """Like model for entries and comments. object = FQID of entry or comment."""
    id = models.URLField(primary_key=True, max_length=500, help_text="FQID of the like")
    author_id = models.UUIDField(null=True, blank=True)
    author_fqid = models.URLField(max_length=500, null=True, blank=True)
    author_object = models.JSONField(null=True, blank=True)
    object = models.URLField(max_length=500, db_index=True, help_text="FQID of what was liked (entry or comment)")
    object_entry_ref = models.ForeignKey(
        Entry,
        to_field='fqid',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='likes_by_fqid',
        help_text="DB-level relation to liked Entry via object FQID",
    )
    object_comment_ref = models.ForeignKey(
        Comment,
        to_field='id',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='likes_by_fqid',
        help_text="DB-level relation to liked Comment via object FQID",
    )
    published = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-published']

    def __str__(self):
        return f"Like on {self.object} by {self.author_fqid or self.author_id}"


# issue #36: authors can follow authors
class Follow(models.Model):
    """
    Model to represent a "follow" relationship between two authors.
    Stores both UUIDs and FQIDs to handle local and remote authors.
    Unique constraint ensures an author cannot follow the same author more than once.
    """
    id = models.UUIDField(primary_key = True, default = uuid.uuid4, editable = False)
    follower_id = models.UUIDField(null = True, blank = True)
    follower_fqid = models.URLField(max_length = 500) # cannot be blank or null because we need at least one identifier for the follower
    followee_id = models.UUIDField(null = True, blank = True)
    followee_fqid = models.URLField(max_length = 500) # also cannot be blank or null because we need at least one identifier for the followee
    created_at = models.DateTimeField(default = timezone.now)

    class Meta:
        # prevents an author from following the same author m
        # more than once
        unique_together = ("follower_fqid", "followee_fqid")

    def __str__(self):
        return f"{self.follower_fqid or self.follower_id} follows {self.followee_fqid or self.followee_id}"


# issue #38: approve or deny follow requests
class FollowRequest(models.Model):
    """
    Stores a pending follow request from one local author to another.
    - When the target author approves it: a Follow object is created and this request is deleted.
    - When the target author denies it: this request is simply deleted.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    requester = models.ForeignKey(Author, on_delete=models.CASCADE, related_name='sent_follow_requests')
    target = models.ForeignKey(Author, on_delete=models.CASCADE, related_name='received_follow_requests')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        # an author can only have one pending request to the same target
        unique_together = ('requester', 'target')

    def __str__(self):
        return f"{self.requester.username} wants to follow {self.target.username}"
    

class FollowRequest2(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    requester_id = models.UUIDField(null = True, blank = True)
    requester_fqid = models.URLField(max_length = 500) # cannot be blank or null because we need at least one identifier for the requester
    requestee_id = models.UUIDField(null = True, blank = True)
    requestee_fqid = models.URLField(max_length = 500) # also cannot be blank or null because we need at least one identifier for the requestee
    created_at = models.DateTimeField(default = timezone.now)

    class Meta:
        unique_together = ('requester_fqid', 'requestee_fqid')
    
    def __str__(self):
        return f"{self.requester_id or self.requester_fqid} wants to follow {self.requestee_id or self.requestee_fqid}"

class Node(models.Model):
    """
    Remote node connection for federation.
    - host: API base URL (e.g. https://other-node.com/api/)
    - username: credential identifier (unique per node for inbound auth)
    - password_hash: hashed password for inbound verification (legacy)
    - password_encrypted: Fernet-encrypted password for outbound requests (reversible)
    """
    host = models.URLField(unique=True, help_text="Remote node API base URL (e.g. https://other-node.com/api/)")
    username = models.CharField(max_length=100)
    password_hash = models.CharField(max_length=255, blank=True, null=True)
    password_encrypted = models.TextField(blank=True, null=True, help_text="Encrypted password for outbound auth")
    is_active = models.BooleanField(default=True, help_text="If False, node-to-node communication is disabled.")
    created_at = models.DateTimeField(auto_now_add=True)

    def set_password(self, raw_password):
        self.password_hash = make_password(raw_password)
        self.save(update_fields=['password_hash'])
    
    def set_password_encrypted(self, raw_password):
        """Store password encrypted for reversible retrieval (outbound auth)."""
        from .node_auth import encrypt_password, decrypt_password
        self.password_encrypted = encrypt_password(raw_password)
        self.password_hash = make_password(raw_password)
        self.save(update_fields=['password_hash', 'password_encrypted'])
    
    def get_password_for_outbound(self):
        """Retrieve plain password for outbound Basic Auth. Returns None if not stored."""
        if self.password_encrypted:
            from .node_auth import decrypt_password
            return decrypt_password(self.password_encrypted)
        return None
    
    def verify_password(self, raw_password):
        if self.password_hash:
            return check_password(raw_password, self.password_hash)
        if self.password_encrypted:
            pwd = self.get_password_for_outbound()
            return pwd is not None and pwd == raw_password
        return False
    
    def __str__(self):
        return f"{self.host} ({self.username})"


# tentative for now, confirm with hazel/ta if its correct
class GitHubSyncedEvent(models.Model):
    author = models.ForeignKey(Author, on_delete=models.CASCADE, related_name='github_synced_events')
    event_id = models.CharField(max_length=64, help_text="GitHub event id")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('author', 'event_id')

    def __str__(self):
        return f"github:{self.event_id} for {self.author.username}"