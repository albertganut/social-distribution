from django.shortcuts import redirect
from django.urls import reverse
from .models import Author
'''
This middle ware is used to force users to the login screen when they open the app, 
and to redirect them to the stream page after they log in. It also redirects users to the 
login page if they try to access any page that requires authentication without being logged in.
'''
EXEMPT_URLS = ['/login/', 
            '/logout/', 
            '/admin/',
            '/signup/',
            '/api/',
            '/media/',
            '/static/',
            '/public/']  # URLs accessible without authentication

class LoginRequiredMiddleware:
    '''
    Middleware that requires a user to be authenticated to view any page other than the login page.
    '''
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info

        # allow access to exempt URLs without authentication
        if any(path.startswith(url) for url in EXEMPT_URLS):
            return self.get_response(request)

        # Allow access to image files (legacy route - will be removed)
        if path.startswith("/entry/") and path.endswith("/image/"):
            return self.get_response(request)

        # if the user is not authenticated, redirect to login page
        if not request.user.is_authenticated:
            return redirect(reverse('login'))
        
        # If user has no author profile, redirect to edit profile page to create one
        if not hasattr(request.user, 'author'):
            Author.objects.create(user=request.user, username=request.user.username)
            return redirect(reverse('edit_profile_view', args=[request.user.author.id]))
        return self.get_response(request)