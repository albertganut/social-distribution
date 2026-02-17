from django.urls import path
from . import views

urlpatterns = [
    #story #28: home stream
    path('', views.stream_view, name='stream'),
    
    #story #9: create a post
    path('create/', views.create_entry, name='create_entry'),
    
    #story #29: view single post
    path('entry/<uuid:pk>/', views.entry_detail, name='entry_detail'),
    
    #story #49:image hosting endpoint
    path('entry/<uuid:pk>/image/', views.entry_image, name='entry_image'),
]