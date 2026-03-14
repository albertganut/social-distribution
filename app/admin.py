from django.contrib import admin
from .forms import FollowRequestAdminForm
from .models import Author, Entry, EntryImage, Comment, Follow, FollowRequest


class EntryImageInline(admin.TabularInline):
    model = EntryImage
    extra = 0


@admin.register(Entry)
class EntryAdmin(admin.ModelAdmin):
    inlines = [EntryImageInline]


admin.site.register(Author)
admin.site.register(Follow)
admin.site.register(Comment)


# Register FollowRequest
class FollowRequestAdmin(admin.ModelAdmin):
    form = FollowRequestAdminForm
    list_display = ('requester', 'target', 'created_at')


admin.site.register(FollowRequest, FollowRequestAdmin)