from django.contrib import admin

from .models import Author, Entry, EntryImage, Comment, Follow


class EntryImageInline(admin.TabularInline):
    model = EntryImage
    extra = 0


@admin.register(Entry)
class EntryAdmin(admin.ModelAdmin):
    inlines = [EntryImageInline]


admin.site.register(Author)
admin.site.register(Follow)
admin.site.register(Comment)