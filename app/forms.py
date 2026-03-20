from django import forms
from django.core.exceptions import ValidationError
from .models import Entry, Author, Follow, FollowRequest, Node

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


class NodeForm(forms.ModelForm):
    """Form for adding/editing remote node connections. Password is required on create."""
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
        required=False,
        help_text="Leave blank to keep existing password when editing."
    )

    class Meta:
        model = Node
        fields = ['host', 'username']
        widgets = {
            'host': forms.URLInput(attrs={'placeholder': 'https://other-node.com/api/'}),
            'username': forms.TextInput(attrs={'placeholder': 'Node username'}),
        }
        help_texts = {
            'host': 'Remote node API base URL (e.g. https://other-node.com/api/)',
            'username': 'Username for Basic Auth when this node connects to you or you connect to it.',
        }

    def clean_host(self):
        host = self.cleaned_data.get('host', '').strip().rstrip('/')
        if not host:
            return host
        if not (host.startswith('http://') or host.startswith('https://')):
            host = 'https://' + host
        if not host.endswith('/'):
            host += '/'
        if '/api/' not in host and not host.endswith('/api'):
            host = host.rstrip('/') + '/api/'
        return host

    def save(self, commit=True):
        instance = super().save(commit=False)
        password = self.cleaned_data.get('password')
        if instance.pk:
            if password:
                instance.set_password_encrypted(password)
            else:
                instance.save(update_fields=['host', 'username'])
        else:
            if not password:
                raise ValidationError("Password is required when adding a new node.")
            instance.save()
            instance.set_password_encrypted(password)
        return instance