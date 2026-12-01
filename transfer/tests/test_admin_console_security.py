from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from transfer.models import AdminAuditEvent, UserIPBan, UserSecurityEvent


class AdminConsoleSecurityTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()
        self.target = self.user_model.objects.create_user(username="security-target", password="test-password")
        self.staff = self.user_model.objects.create_user(username="security-staff", password="test-password", is_staff=True)
        user_type = ContentType.objects.get_for_model(self.user_model)
        self.staff.user_permissions.add(Permission.objects.get(content_type=user_type, codename="view_user"))
        self.superuser = self.user_model.objects.create_superuser(username="security-root", email="root@example.test", password="test-password")

