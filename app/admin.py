from django.contrib import admin
from .forms import FollowRequestAdminForm
from .models import Author, Entry, EntryImage, Comment, Follow, FollowRequest, Node, Like


class EntryImageInline(admin.TabularInline):
    model = EntryImage
    extra = 0


@admin.register(Entry)
class EntryAdmin(admin.ModelAdmin):
    inlines = [EntryImageInline]


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):
    list_display = ("username", "display_name", "is_approved", "host", "user", "id")
    list_filter = ("is_approved",)
    list_editable = ("is_approved",)
    search_fields = ("username", "display_name", "user__email")

    @admin.action(description="Approve selected authors")
    def approve_authors(self, request, queryset):
        updated = queryset.update(is_approved=True)
        self.message_user(request, f"{updated} author(s) approved.")

    actions = [approve_authors]



@admin.register(Like)
class LikeAdmin(admin.ModelAdmin):
    list_display = ("author", "object_fqid", "published")
    search_fields = ("author__username", "object_fqid")


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = ("author", "entry", "published")
    search_fields = ("author__username", "comment")


class FollowRequestAdmin(admin.ModelAdmin):
    form = FollowRequestAdminForm
    list_display = ('requester', 'target', 'created_at')


admin.site.register(Follow)
admin.site.register(FollowRequest, FollowRequestAdmin)
admin.site.register(Node)
