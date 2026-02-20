import base64
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponseForbidden, HttpResponse
from .models import Entry, Author
from .forms import EntryForm

#story #9: make entries
def create_entry(request):

    current_author = Author.objects.first() 
    if not current_author:
        current_author = Author.objects.create(username="test_user")
        assign_author_urls(current_author, request) # assign the FQID, host, and web URLs for the new author based on the current request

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

#story #28: view stream (public entries only)
def stream_view(request):
    #filtering out deleted (#62) and keep only public (#28)
    entries = Entry.objects.exclude(visibility='DELETED').filter(visibility='PUBLIC').order_by('-published')
    return render(request, 'stream.html', {'entries': entries})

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
    author.host = f"{base}/api"
    author.web = f"{base}/authors/{author.id}"

    author.save() # save to DB 

def author_profile(request, UUID):
    """
    Displays an Author's profile page with their public entries. 
    The author is identified by their UUID.
    """
    
    author = get_object_or_404(Author, uuid = UUID)
    entries = Entry.objects.filter(author = author, visibility="PUBLIC").order_by("-published") # gets only the Author's public entries, ordered by descending publish date
    
    return render(request, "author_profile.html", {
        "author": author,
        "entries": entries
    })
