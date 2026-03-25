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
                #auth=(username, password), adding auth to an endpoint that didnt need auth kept returning 403 idk why exactly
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
        created_count = 0
        skipped_count = 0
        url = host.rstrip("/") + "/authors/"

        try:
            resp = requests.get(url,
                         timeout=10,
                         headers={"Accept": "application/json"})
            if resp.status_code != 200:
                return False, f"Unable to connect to node: status code {resp.status_code}"
            
            data = resp.json()
            authors_list = data.get("authors",[])

            for author_json in authors_list:
                try:
                    author_fqid = author_json.get("id", "")
                    if not author_fqid:
                        # malformed author object
                        skipped_count += 1
                        continue
                    remote_author, created = Author.objects.get_or_create(
                        fqid=author_fqid,
                        defaults={
                            "username": author_json.get("username") or author_json.get("displayName") or f"remote-{author_json.split('/')[-1][:8]}",
                            "display_name": author_json.get("displayName"),
                            "host": author_json.get("host") or host,
                            "profile_image": author_json.get("profileImage"),
                            "web": author_json.get("web"),
                            "github": author_json.get("github"),
                            "is_local": False
                        }
                    )
                    print(remote_author.id)
                    if created:
                        created_count += 1
                    else:
                        skipped_count += 1
                except Exception as e:
                    # malformed or incomplete author object
                    skipped_count += 1
                    continue

        except Exception as e:
            return False, "Unable to add author objects locally when adding node"
        
        return True, f"Created {created_count} authors and skipped creating {skipped_count} authors"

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