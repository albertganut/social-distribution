import base64
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.contrib.auth import login, authenticate
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponseForbidden, HttpResponse
from django.views.decorators.http import require_POST
from .models import Entry, Author, Follow
from .forms import EntryForm, AuthorProfileForm

#story #9: make entries
def create_entry(request):

    current_author = Author.objects.first() 

    if not current_author:
        current_author = Author.objects.create(username="test_user")

    if not current_author.fqid or not current_author.host or not current_author.web: # changes to check if ANY of the three URL fields are missing
        assign_author_urls(current_author, request)

    if request.method == 'POST':
        form = EntryForm(request.POST, request.FILES)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.author = current_author
            entry.save()
            return redirect('stream')
    else:
        form = EntryForm()
    
    return render(request, 'create_entry.html', {'form': form})

def user_is_author_owner(request_user, author):
    '''Helper function to check if the logged-in user is the owner of the given author profile.'''
    return request_user.is_authenticated and author.user == request_user

#story #28: view stream story #21: Stream shows all posts except deleted 
def stream_view(request):
    #filtering out deleted (#62) 
    entries = Entry.objects.exclude(visibility='DELETED').order_by('-published')
    return render(request, 'stream.html', {'entries': entries})

#story 35: authors can view PUBLIC entries
def public_stream_view(request):
    entries = Entry.objects.filter(visibility='PUBLIC').order_by('-published')
    return render(request, 'public_stream_view.html', {'entries': entries})

#story #29: link to entry
def entry_detail(request, pk):
    entry = get_object_or_404(Entry, pk=pk)
    
    #story #62: don't show deleted entries
    if entry.visibility == 'DELETED':
         return HttpResponseForbidden("entry deleted")
         
    return render(request, 'entry_detail.html', {'entry': entry})

#story #49: images can be hosted on node
#this decodes the base64 string back to an image for the browser
def entry_image(request, pk):
    entry = get_object_or_404(Entry, pk=pk)
    
    if entry.visibility == 'DELETED':
        return HttpResponseForbidden()
        
    #check if it is actually an image
    if entry.content_type in [Entry.IMAGE_PNG, Entry.IMAGE_JPEG]:
        try:
            #decode base64 string to bytes
            image_data = base64.b64decode(entry.content)
            #determine mime type
            mime = 'image/png' if entry.content_type == Entry.IMAGE_PNG else 'image/jpeg'
            return HttpResponse(image_data, content_type=mime)
        except:
            pass
            
    return HttpResponse("not an image", status=404)

def assign_author_urls(author, request):
    """
    Assigns the FQID, host, and web fields for an Author based on the current request.
    Used when creating a new Author to ensure their URLs are properly set up for the API
    """

    base = f"{request.scheme}://{request.get_host()}" # gets the base URL like "http://localhost:8000"

    author.fqid = f"{base}/api/authors/{author.id}"
    author.host = f"{base}/api/"
    author.web = f"{base}/authors/{author.id}"

    author.save() # save to DB 

def author_profile(request, author_serial):
    """
    Displays an author's public profile page with their public entries.
    Passes is_following and is_self flags to the template to control
    visibility of the follow/unfollow button and edit/delete controls.
    """

    author = get_object_or_404(Author, id = author_serial)
    entries = Entry.objects.filter(author = author, visibility="PUBLIC").order_by("-published")
    current_author = Author.objects.first()  # TODO: replace once authentication is implemented to get the actual logged-in author

    # ensure both authors have FQIDs before querying
    if current_author and (not current_author.fqid or not current_author.host or not current_author.web):
        assign_author_urls(current_author, request)
    if not author.fqid or not author.host or not author.web:
        assign_author_urls(author, request)

    is_following = False
    is_self = False

    if current_author:
        is_following = Follow.objects.filter(follower_fqid = current_author.fqid, followee_fqid = author.fqid).exists()
        is_self = current_author.id == author.id

    return render(request, "author_profile.html", {
        "author": author,
        "entries": entries,
        "is_following": is_following,
        "is_self": is_self
    })

def signup_view(request):
    if request.method == 'POST':
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)

            author = Author.objects.get(user=user, username=user.username)
            return redirect("edit_profile_view", pk=author.id)
    else:
        form = UserCreationForm()
    return render(request, 'signup.html', {'form': form})

# story #7: authors can edit their profile
@login_required
def edit_profile_view(request, pk):


    author = get_object_or_404(Author, id=pk)

    #Security check to ensure users cannot edit others profiles
    if author.user != request.user:
        return HttpResponseForbidden("You cannot edit someone else's profile.")

    if request.method == "POST":
        form = AuthorProfileForm(request.POST, instance=author)
        if form.is_valid():
            form.save()
            return redirect("author_profile", author_serial=author.id)  # redirect to profile page
    else:
        form = AuthorProfileForm(instance=author)

    entries = Entry.objects.filter(author=author, visibility='PUBLIC')

    return render(request, "edit_profile_view.html", {"form": form, "author": author, "entries": entries})



#US #17 Authors can delete their posts (soft delete by setting visibility to DELETED)
@login_required
@require_POST
def delete_entry_view(request, pk):
    entry = get_object_or_404(Entry, pk=pk)
    current_author = Author.objects.first()  # TODO: replace with auth

    if entry.author.user != request.user:
        return HttpResponseForbidden("You cannot delete someone else's post.")

    entry.visibility = "DELETED"
    entry.save()
    return redirect("author_profile", author_serial=entry.author.id)

# Story #36: Authors can follow local authors
@require_POST
def follow_author_view(request, author_serial):
    """
    Toggles the follow relationship between the current author and the target author.
    If the current author is already following the target, they will be unfollowed.
    If not, a new Follow object is created. Authors cannot follow themselves.
    """

    current_author = Author.objects.first()  # replace once authentication is implemented to get the actual logged-in author
    target_author = get_object_or_404(Author, id = author_serial)

    if current_author == target_author:
        return HttpResponseForbidden("You cannot follow yourself.")

    # ensure both authors have FQIDs before querying
    if not current_author.fqid or not current_author.host or not current_author.web:
        assign_author_urls(current_author, request)
    if not target_author.fqid or not target_author.host or not target_author.web:
        assign_author_urls(target_author, request)

    current_fqid = current_author.fqid
    target_fqid = target_author.fqid

    # check if the author is already following the target author
    existing = Follow.objects.filter(
        follower_fqid = current_fqid,
        followee_fqid = target_fqid
    ).first()

    # if already following, unfollow (delete the Follow object)
    if existing:
        existing.delete()
    # if not, create a new Follow object
    else:
        Follow.objects.create(
            follower_id = current_author.id,
            follower_fqid = current_fqid,
            followee_id = target_author.id,
            followee_fqid = target_fqid,
        )

    return redirect("author_profile", author_serial = author_serial)
