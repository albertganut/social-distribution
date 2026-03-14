from django import forms
from .models import Entry, Author, Follow, FollowRequest

class EntryForm(forms.ModelForm):
    class Meta:
        model = Entry
        fields = ['title', 'description', 'content', 'image_upload', 'visibility', 'content_type']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['content'].required = False
        self.fields['image_upload'].required = False
        self.fields['title'].required = False

class AuthorProfileForm(forms.ModelForm):
    class Meta:
        model = Author
        fields = ['display_name', 'profile_image', 'web', 'github']



class FollowRequestAdminForm(forms.ModelForm):
    requester_author = forms.ModelChoiceField(
        queryset=Author.objects.all(), 
        label="Requester"
    )
    target_author = forms.ModelChoiceField(
        queryset=Author.objects.all(), 
        label="Target"
    )

    class Meta:
        model = FollowRequest
        fields = ['requester_author', 'target_author']

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.requester = self.cleaned_data['requester_author']
        instance.target = self.cleaned_data['target_author']
        if commit:
            instance.save()
        return instance