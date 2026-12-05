from django.contrib import admin
from django.urls import path, re_path
from core import views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('health', views.health),
    path('api/auth/signup', views.auth_signup),
    path('api/auth/verify-otp', views.auth_verify_otp),
    path('api/auth/resend-otp', views.auth_resend_otp),
    path('api/auth/login', views.auth_login),
    path('api/auth/logout', views.auth_logout),
    path('api/auth/session', views.auth_session),
    path('api/listings', views.listings_collection),
    path('api/listings/mine', views.listings_mine),
    path('api/listings/<int:listing_id>/contact', views.listing_contact),
    path('api/admin/listings', views.admin_listings),
    path('api/admin/listings/<int:listing_id>/review', views.admin_review_listing),
    path('api/chat', views.api_chat),
    re_path(r'^api/.*$', views.api_not_found),
    # Serve web app and static files from /web
    re_path(r'^(?P<path>.*)$', views.serve_web, name='serve_web'),
]

