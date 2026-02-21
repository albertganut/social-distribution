from django import forms
from .models import Entry, Author

class EntryForm(forms.ModelForm):
    class Meta:
        model = Entry
        fields = ['title', 'description', 'content', 'image_upload', 'visibility', 'content_type']
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        #make fields optional so user can choose text OR image
        self.fields['content'].required = False 
        self.fields['image_upload'].required = False
        self.fields['title'].required = False

class AuthorProfileForm(forms.ModelForm):
    class Meta:
        model = Author
        fields = ['display_name', 'profile_image', 'web', 'github']