import requests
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
            raise ValidationError("Host URL is required.")
        if not (host.startswith('http://') or host.startswith('https://')):
            host = 'https://' + host
        if not host.endswith('/'):
            host += '/'
        if '/api/' not in host and not host.endswith('/api'):
            host = host.rstrip('/') + '/api/'
        return host

    def clean_username(self):
        username = (self.cleaned_data.get('username') or '').strip()
        if not username:
            raise ValidationError("Username is required.")
        qs = Node.objects.filter(username=username)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("A node with this username already exists. Use a unique username per node.")
        return username

    def verify_connection(self, host, username, password):
        """
        Verify the node is reachable and credentials work.
        Returns (success: bool, message: str).
        """
        if not password:
            return False, "Password required to verify."
        try:
            url = host.rstrip("/") + "/authors/"
            resp = requests.get(
                url,
                auth=(username, password), 
                timeout=8,
                headers={"Accept": "application/json"},
            )
            if resp.status_code == 200:
                return True, "Connection verified successfully."
            if resp.status_code == 401:
                return False, "Invalid username or password."
            if resp.status_code == 403:
                return True, "Connection ok (endpoint restricted)."
            if resp.status_code == 404:
                return True, "Connected (authors endpoint may differ)."
            if resp.status_code >= 500:
                return False, f"Remote server error ({resp.status_code}). Node may be temporarily unavailable."
            return False, f"Unexpected response {resp.status_code}. Check URL and credentials."
        except requests.Timeout:
            return False, "Connection timed out. Check the URL and that the node is running."
        except requests.ConnectionError:
            return False, "Could not connect. Check the URL and that the node is reachable."
        except Exception as e:
            return False, str(e)[:120]

    def add_authors(self, host, username, password):
        url = host.rstrip("/") + "/authors/"

        # find the node object for this host to update is_mutual based on response
        node = Node.objects.filter(host=host).first()

        try:
            response = requests.get(
                url,
                timeout=10,
                headers={"Accept": "application/json"}
            )
            # if we get a 403, it means the node is waiting for the other node to add them back
            if response.status_code == 403:
                if node:
                    node.is_mutual = False
                    node.save(update_fields = ["is_mutual"])
                return False, "Waiting for other node to accept you (403 Forbidden). Mutual handshake not complete."
            # if we get an error code other than 200 or 403, it means we couldnt connect properly to the node or there was an error on their end
            if response.status_code != 200:
                if node:
                    node.is_mutual = False
                    node.save(update_fields = ["is_mutual"])
                return False, f"Unable to connect to node: status code {response.status_code}"

            # if we get here then the connection on both sides is successful and we can mark the node as mutual
            if node:
                node.is_mutual = True
                node.save(update_fields = ["is_mutual"])

        except Exception:
            if node:
                node.is_mutual = False
                node.save(update_fields = ["is_mutual"])
            return False, "Unable to complete handshake with node"

        return True, "Node handshake complete. Mutual connection established."

    def save(self, commit=True):
        instance = super().save(commit=False)
        password = self.cleaned_data.get('password')
        if instance.pk:
            # save host and username first
            instance.save(update_fields=['host', 'username'])
            if password:
                instance.set_password_encrypted(password)
        else:
            if not password:
                raise ValidationError("Password is required when adding a new node.")
            instance.save()
            instance.set_password_encrypted(password)
        return instance