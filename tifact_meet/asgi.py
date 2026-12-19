"""
ASGI config for tifact_meet project.

Exposes HTTP (Django) and WebSocket (Django Channels + pure Django Sessions)
through ProtocolTypeRouter.
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'tifact_meet.settings')

django_asgi_app = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator
from channels.sessions import SessionMiddlewareStack

import admin_meet.routing

application = ProtocolTypeRouter({
    'http': django_asgi_app,
    'websocket': AllowedHostsOriginValidator(
        SessionMiddlewareStack(
            URLRouter(admin_meet.routing.websocket_urlpatterns)
        )
    ),
})
