from django.contrib import admin

from .models import Author, Entry, Comment, Follow

admin.site.register(Author)
admin.site.register(Entry)
admin.site.register(Follow)
admin.site.register(Comment)