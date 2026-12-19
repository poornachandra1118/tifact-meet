"""
URL configuration for tifact_meet project.
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.urls import include, path

from admin_meet.views import portal_home, submit_subscription

urlpatterns = [
    path('', portal_home, name='portal_home'),
    path('subscribe/', submit_subscription, name='submit_subscription'),
    path('admin/', admin.site.urls),
    path('superadmin/', include('admin_meet.superadmin_urls')),
    path('admin-panel/', include('admin_meet.urls')),
    path('branch/', include('branch.urls')),
    path('student/', include('student.urls')),
    path('trainer/', include('trainer.urls')),
]

if settings.DEBUG:
    urlpatterns += staticfiles_urlpatterns()
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
