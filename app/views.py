import base64
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponseForbidden, HttpResponse
from django.views.decorators.http import require_POST
from .models import Entry, Author
from .forms import EntryForm, AuthorProfileForm

#story #9: make entries
def create_entry(request):

    current_author = Author.objects.first() 
    if not current_author:
        current_author = Author.objects.create(username="test_user")
    if not current_author.host: # if the Author doesn't have URLs assigned yet, assign them based on the current request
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
    Displays an Author's profile page with their public entries. 
    The author is identified by their UUID.
    """
    author = get_object_or_404(Author, id = author_serial)
    entries = Entry.objects.filter(author = author, visibility="PUBLIC").order_by("-published")
    
    return render(request, "author_profile.html", {
        "author": author,
        "entries": entries
    })

# story #7: authors can edit their profile
# TODO: @login_required ----------Implement when we do authentication and Logins
def edit_profile_view(request, pk):
    author = get_object_or_404(Author, id=pk)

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
# TODO: Update with authentication like Editing the profile
@require_POST
def delete_entry_view(request, pk):
    entry = get_object_or_404(Entry, pk=pk)
    entry.visibility = "DELETED"
    entry.save()

    return redirect("author_profile", author_serial=entry.author.id)