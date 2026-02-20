import base64
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponseForbidden, HttpResponse
from .models import Entry, Author
from .forms import EntryForm

#story #9: make entries
def create_entry(request):
    #temp placeholder: get first author or create stub
    current_author = Author.objects.first() 
    if not current_author:
        current_author = Author.objects.create(display_name="test_user")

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

def author_web(request, author_serial):
    author = get_object_or_404(Author, id=author_serial)
    return render(request, "author_profile.html", {"author": author})