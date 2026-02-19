from django.contrib import admin

from .models import Author, Entry, Comment

admin.site.register(Author)
admin.site.register(Entry)
admin.site.register(Comment)