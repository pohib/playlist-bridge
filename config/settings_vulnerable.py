"""Intentionally insecure settings for the isolated local thesis lab.

NEVER use this module in production or expose its server to a public network.
"""
from .settings import *  # noqa: F403

DEBUG = True
SECRET_KEY = "playlist-bridge-broken-lab-insecure-secret-key"
ALLOWED_HOSTS = ["*"]
ROOT_URLCONF = "config.vulnerable_urls"

# Deliberately exposed placeholder credentials; these are not real provider keys.
DEMO_INTERNAL_API_TOKEN = "pb-demo-static-token-do-not-reuse"
SPOTIFY_CLIENT_SECRET = "demo-spotify-client-secret-insecure"
SOUNDCLOUD_CLIENT_SECRET = "demo-soundcloud-client-secret-insecure"

# Deliberately disable CSRF validation for the vulnerable training scenario.
MIDDLEWARE = [
    middleware
    for middleware in MIDDLEWARE
    if middleware != "django.middleware.csrf.CsrfViewMiddleware"
]
