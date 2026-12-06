import uuid
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from transfer.models import (
    AdminAuditEvent,
    LibraryPlaylist,
    LibraryProfile,
    LibraryTransfer,
    TransferJob,
    UserSecurityEvent,
)


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminConsoleEventCenterTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.superuser = user_model.objects.create_superuser(
            username="events-root", email="events@example.test", password="test-password"
        )
        self.staff = user_model.objects.create_user(
            username="events-staff", password="test-password", is_staff=True
        )

    def test_event_center_is_superuser_only(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("admin_console_events")).status_code, 403)
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(reverse("admin_console_events")).status_code, 200)

    def test_event_center_combines_admin_security_and_failed_transfer_events(self):
        AdminAuditEvent.objects.create(actor=self.superuser, action="role.created")
        AdminAuditEvent.objects.create(
            actor=self.superuser,
            action="privilege.change_rejected",
            target_type="auth.User",
            target_id="123",
        )
        UserSecurityEvent.objects.create(
            username_snapshot="suspicious-user",
            event_type=UserSecurityEvent.EventType.LOGIN_THROTTLED,
            ip_address="203.0.113.10",
        )
        TransferJob.objects.create(
            session_fingerprint="a" * 64,
            source_url="https://vk.com/music/playlist/1",
            status=TransferJob.Status.FAILED,
            error="internal failure text",
        )
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_events"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Роль создана")
        self.assertContains(response, "Отклонена попытка изменения привилегий")
        self.assertContains(response, "Попытка входа ограничена")
        self.assertContains(response, "Перенос завершился ошибкой")
        self.assertNotContains(response, "internal failure text")
        self.assertNotContains(response, "203.0.113.10")

    def test_event_center_detects_stale_running_jobs(self):
        job = TransferJob.objects.create(
            session_fingerprint="b" * 64,
            source_url="https://vk.com/music/playlist/2",
            status=TransferJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(minutes=8),
            heartbeat_at=timezone.now() - timedelta(minutes=8),
        )
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_events"), {"category": "transfer"})
        self.assertContains(response, "Возможно, задача зависла")
        self.assertContains(response, str(job.pk))

    def test_event_center_filters_by_category_severity_and_query(self):
        UserSecurityEvent.objects.create(
            username_snapshot="blocked-account",
            event_type=UserSecurityEvent.EventType.LOGIN_THROTTLED,
        )
        UserSecurityEvent.objects.create(
            username_snapshot="normal-account",
            event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED,
        )
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_events"), {
            "category": "security", "severity": "warning", "q": "blocked-account",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "blocked-account")
        self.assertNotContains(response, "normal-account")

    def test_event_center_paginates_without_dropping_records(self):
        AdminAuditEvent.objects.bulk_create([
            AdminAuditEvent(actor=self.superuser, action=f"test.event.{index}")
            for index in range(55)
        ])
        self.client.force_login(self.superuser)
        first = self.client.get(reverse("admin_console_events"), {"category": "admin", "page": "1"})
        second = self.client.get(reverse("admin_console_events"), {"category": "admin", "page": "2"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.context["page"].paginator.count, 55)
        self.assertEqual(len(first.context["page"].object_list), 50)
        self.assertEqual(len(second.context["page"].object_list), 5)

    def test_event_center_uses_stable_tie_breakers_for_pagination(self):
        timestamp = timezone.now()
        with patch("django.utils.timezone.now", return_value=timestamp):
            AdminAuditEvent.objects.bulk_create([
                AdminAuditEvent(
                    pk=uuid.UUID(int=index),
                    actor=self.superuser,
                    action="test.pagination.tie_breaker",
                )
                for index in range(1, 56)
            ])

        self.client.force_login(self.superuser)
        first = self.client.get(
            reverse("admin_console_events"), {"category": "admin", "page": "1"}
        )
        second = self.client.get(
            reverse("admin_console_events"), {"category": "admin", "page": "2"}
        )

        self.assertEqual(first.context["page"].paginator.count, 55)
        self.assertEqual(
            [event["event_id"] for event in second.context["page"].object_list],
            [str(uuid.UUID(int=index)) for index in range(5, 0, -1)],
        )

    def test_event_center_warns_when_a_source_exceeds_its_feed_limit(self):
        AdminAuditEvent.objects.bulk_create([
            AdminAuditEvent(actor=self.superuser, action=f"test.event.{index}")
            for index in range(301)
        ])
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin_console_events"), {"category": "admin"})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["feed_truncated"])
        self.assertContains(response, "Показана не вся история событий")

    def test_event_center_warning_ignores_truncation_outside_selected_category(self):
        AdminAuditEvent.objects.bulk_create([
            AdminAuditEvent(actor=self.superuser, action=f"test.event.{index}")
            for index in range(301)
        ])
        self.client.force_login(self.superuser)

        response = self.client.get(
            reverse("admin_console_events"),
            {"category": "transfer"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["feed_truncated"])
        self.assertNotContains(response, "Показана не вся история событий")

    def test_event_center_does_not_warn_when_sources_fit_their_limits(self):
        AdminAuditEvent.objects.bulk_create([
            AdminAuditEvent(actor=self.superuser, action=f"test.event.{index}")
            for index in range(55)
        ])
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin_console_events"), {"category": "admin"})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["feed_truncated"])
        self.assertNotContains(response, "часть более старых событий не попала")

    def test_staff_cannot_acknowledge_security_event(self):
        event = UserSecurityEvent.objects.create(
            username_snapshot="blocked-account",
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
        )
        self.client.force_login(self.staff)
        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "security", "event_id": str(event.pk),
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(AdminAuditEvent.objects.filter(action="events.acknowledged").exists())

    def test_superuser_can_acknowledge_security_event_and_filter_it(self):
        event = UserSecurityEvent.objects.create(
            username_snapshot="blocked-account",
            event_type=UserSecurityEvent.EventType.LOGIN_THROTTLED,
        )
        self.client.force_login(self.superuser)
        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "security", "event_id": str(event.pk),
        })
        self.assertRedirects(response, reverse("admin_console_events"))
        audit = AdminAuditEvent.objects.get(action="events.acknowledged")
        self.assertEqual(audit.actor, self.superuser)
        self.assertEqual(audit.target_type, "security")
        self.assertEqual(audit.target_id, str(event.pk))
        self.assertContains(
            self.client.get(reverse("admin_console_events"), {"state": "acknowledged"}),
            "Проверено",
        )
        self.assertNotContains(
            self.client.get(reverse("admin_console_events"), {"state": "open"}),
            "blocked-account",
        )

    def test_acknowledgement_is_idempotent(self):
        event = UserSecurityEvent.objects.create(
            username_snapshot="blocked-account",
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
        )
        self.client.force_login(self.superuser)
        payload = {"event_type": "security", "event_id": str(event.pk)}
        self.client.post(reverse("admin_console_acknowledge_event"), payload)
        self.client.post(reverse("admin_console_acknowledge_event"), payload)
        self.assertEqual(AdminAuditEvent.objects.filter(action="events.acknowledged").count(), 1)

    def test_only_failed_or_stale_transfer_jobs_can_be_acknowledged(self):
        failed = TransferJob.objects.create(
            session_fingerprint="c" * 64,
            source_url="https://vk.com/music/playlist/3",
            status=TransferJob.Status.FAILED,
        )
        healthy = TransferJob.objects.create(
            session_fingerprint="d" * 64,
            source_url="https://vk.com/music/playlist/4",
            status=TransferJob.Status.SUCCEEDED,
        )
        stale = TransferJob.objects.create(
            session_fingerprint="e" * 64,
            source_url="https://vk.com/music/playlist/5",
            status=TransferJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(minutes=10),
            heartbeat_at=timezone.now() - timedelta(minutes=10),
        )
        self.client.force_login(self.superuser)
        endpoint = reverse("admin_console_acknowledge_event")
        self.client.post(endpoint, {"event_type": "transfer", "event_id": str(failed.pk)})
        self.client.post(endpoint, {"event_type": "transfer", "event_id": str(stale.pk)})
        self.client.post(endpoint, {"event_type": "transfer", "event_id": str(healthy.pk)})
        acknowledgements = AdminAuditEvent.objects.filter(action="events.acknowledged", target_type="transfer")
        self.assertEqual(acknowledgements.count(), 2)
        self.assertSetEqual(
            set(acknowledgements.values_list("target_id", flat=True)),
            {str(failed.pk), str(stale.pk)},
        )

    def _create_library_transfer(self, *, status, heartbeat_at=None):
        profile = LibraryProfile.objects.create(
            session_fingerprint=f"library-event-{status}-{LibraryProfile.objects.count()}",
        )
        playlist = LibraryPlaylist.objects.create(
            profile=profile,
            title=f"Library event {status}",
            provider=LibraryPlaylist.Provider.VK,
        )
        return LibraryTransfer.objects.create(
            profile=profile,
            source_playlist=playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=status,
            heartbeat_at=heartbeat_at,
            total=1,
        )

    def test_event_center_includes_failed_and_stale_library_transfers(self):
        failed = self._create_library_transfer(status=LibraryTransfer.Status.FAILED)
        stale = self._create_library_transfer(
            status=LibraryTransfer.Status.RUNNING,
            heartbeat_at=timezone.now() - timedelta(minutes=8),
        )
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin_console_events"), {"category": "transfer"})

        self.assertEqual(response.status_code, 200)
        events = response.context["page"].object_list
        by_id = {
            event["event_id"]: event
            for event in events
            if event.get("event_type") == "library_transfer"
        }
        self.assertEqual(by_id[str(failed.pk)]["title"], "Перенос медиатеки завершился ошибкой")
        self.assertEqual(by_id[str(stale.pk)]["title"], "Возможно, перенос медиатеки завис")
        self.assertEqual(
            by_id[str(failed.pk)]["target_url"],
            reverse("admin_console_library_transfer_detail", args=[failed.pk]),
        )

    def test_running_library_transfer_event_uses_heartbeat_as_activity_time(self):
        heartbeat = timezone.now() - timedelta(minutes=8)
        transfer = self._create_library_transfer(
            status=LibraryTransfer.Status.RUNNING,
            heartbeat_at=heartbeat,
        )
        transfer.dispatch_attempted_at = timezone.now()
        transfer.save(update_fields=["dispatch_attempted_at"])
        self.client.force_login(self.superuser)

        response = self.client.get(
            reverse("admin_console_events"),
            {"category": "transfer"},
        )

        self.assertEqual(response.status_code, 200)
        event = next(
            event for event in response.context["page"].object_list
            if event.get("event_type") == "library_transfer"
            and event.get("event_id") == str(transfer.pk)
        )
        self.assertEqual(event["occurred_at"], heartbeat)

    def test_library_transfer_event_acknowledgement_is_limited_to_failed_or_stale(self):
        failed = self._create_library_transfer(status=LibraryTransfer.Status.FAILED)
        healthy = self._create_library_transfer(
            status=LibraryTransfer.Status.RUNNING,
            heartbeat_at=timezone.now(),
        )
        self.client.force_login(self.superuser)
        endpoint = reverse("admin_console_acknowledge_event")

        self.client.post(endpoint, {
            "event_type": "library_transfer",
            "event_id": str(failed.pk),
        })
        self.client.post(endpoint, {
            "event_type": "library_transfer",
            "event_id": str(healthy.pk),
        })

        acknowledgement = AdminAuditEvent.objects.get(
            action="events.acknowledged",
            target_type="library_transfer",
            target_id=str(failed.pk),
        )
        self.assertEqual(acknowledgement.actor, self.superuser)
        self.assertEqual(
            AdminAuditEvent.objects.filter(
                action="events.acknowledged",
                target_type="library_transfer",
            ).count(),
            1,
        )

    def test_acknowledged_library_transfer_is_removed_from_open_filter(self):
        failed = self._create_library_transfer(status=LibraryTransfer.Status.FAILED)
        self.client.force_login(self.superuser)
        self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "library_transfer",
            "event_id": str(failed.pk),
        })

        open_response = self.client.get(
            reverse("admin_console_events"),
            {"category": "transfer", "state": "open"},
        )
        acknowledged_response = self.client.get(
            reverse("admin_console_events"),
            {"category": "transfer", "state": "acknowledged"},
        )

        self.assertNotContains(open_response, "Library event failed")
        self.assertContains(acknowledged_response, "Library event failed")
        self.assertContains(acknowledged_response, "Проверено")

    def test_successful_login_is_not_acknowledgeable(self):
        event = UserSecurityEvent.objects.create(
            username_snapshot="normal-account",
            event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED,
        )
        self.client.force_login(self.superuser)
        self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "security", "event_id": str(event.pk),
        })
        self.assertFalse(AdminAuditEvent.objects.filter(action="events.acknowledged").exists())

    def test_malformed_date_filters_do_not_break_event_center(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_events"), {
            "date_from": "2026-99-99", "date_to": "not-a-date",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 0)

    def test_event_center_rejects_reversed_date_range(self):
        AdminAuditEvent.objects.create(actor=self.superuser, action="test.event")
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_events"), {
            "date_from": "2026-11-29", "date_to": "2026-11-01",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 0)
        self.assertEqual(response.context["date_from"], "2026-11-29")
        self.assertEqual(response.context["date_to"], "2026-11-01")

    def test_event_center_clears_invalid_date_filters(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse("admin_console_events"), {
            "date_from": "2026-99-99", "date_to": "not-a-date",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["date_from"], "")
        self.assertEqual(response.context["date_to"], "")

    def test_acknowledgement_endpoint_is_staff_only_even_for_nonstaff_superuser(self):
        nonstaff_superuser = get_user_model().objects.create_user(
            username="events-root-without-staff",
            password="test-password",
            is_superuser=True,
            is_staff=False,
        )
        event = UserSecurityEvent.objects.create(
            username_snapshot="protected-account",
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
        )
        self.client.force_login(nonstaff_superuser)

        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "security",
            "event_id": str(event.pk),
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_id=str(event.pk),
        ).exists())

    def test_acknowledgement_endpoint_is_post_only(self):
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin_console_acknowledge_event"))

        self.assertEqual(response.status_code, 405)
        self.assertFalse(AdminAuditEvent.objects.filter(action="events.acknowledged").exists())

    def test_acknowledgement_requires_csrf_token(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.superuser)

        response = client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "security",
            "event_id": "00000000-0000-0000-0000-000000000001",
        })

        self.assertEqual(response.status_code, 403)
        self.assertFalse(AdminAuditEvent.objects.filter(action="events.acknowledged").exists())

    def test_malformed_and_unknown_acknowledgement_requests_do_not_create_audit_events(self):
        self.client.force_login(self.superuser)
        endpoint = reverse("admin_console_acknowledge_event")

        malformed = self.client.post(endpoint, {
            "event_type": "security",
            "event_id": "not-a-uuid",
        })
        unsupported = self.client.post(endpoint, {
            "event_type": "unknown",
            "event_id": "00000000-0000-0000-0000-000000000001",
        })

        self.assertRedirects(malformed, reverse("admin_console_events"))
        self.assertRedirects(unsupported, reverse("admin_console_events"))
        self.assertFalse(AdminAuditEvent.objects.filter(action="events.acknowledged").exists())

    def test_stale_transfer_cannot_be_acknowledged_after_heartbeat_recovers(self):
        job = TransferJob.objects.create(
            session_fingerprint="f" * 64,
            source_url="https://vk.com/music/playlist/6",
            status=TransferJob.Status.RUNNING,
            started_at=timezone.now() - timedelta(minutes=10),
            heartbeat_at=timezone.now() - timedelta(minutes=10),
        )
        self.client.force_login(self.superuser)
        job.heartbeat_at = timezone.now()
        job.save(update_fields=["heartbeat_at"])

        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "transfer",
            "event_id": str(job.pk),
        })

        self.assertRedirects(response, reverse("admin_console_events"))
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_type="transfer",
            target_id=str(job.pk),
        ).exists())


    def test_event_center_detects_stale_queued_library_transfers(self):
        queued = self._create_library_transfer(status=LibraryTransfer.Status.QUEUED)
        queued.created_at = timezone.now() - timedelta(minutes=10)
        queued.save(update_fields=["created_at"])
        self.client.force_login(self.superuser)

        response = self.client.get(
            reverse("admin_console_events"),
            {"category": "transfer", "state": "open"},
        )

        self.assertEqual(response.status_code, 200)
        events = response.context["page"].object_list
        queued_event = next(
            event for event in events
            if event.get("event_type") == "library_transfer"
            and event.get("event_id") == str(queued.pk)
        )
        self.assertEqual(queued_event["title"], "Возможно, перенос медиатеки завис")
        self.assertTrue(queued_event["acknowledgeable"])

    def test_stale_queued_library_transfer_can_be_acknowledged(self):
        queued = self._create_library_transfer(status=LibraryTransfer.Status.QUEUED)
        queued.created_at = timezone.now() - timedelta(minutes=10)
        queued.save(update_fields=["created_at"])
        self.client.force_login(self.superuser)

        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "library_transfer",
            "event_id": str(queued.pk),
        })

        self.assertRedirects(response, reverse("admin_console_events"))
        self.assertTrue(AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_type="library_transfer",
            target_id=str(queued.pk),
        ).exists())

    def test_stale_queued_library_transfer_cannot_be_acknowledged_after_dispatch_recovers(self):
        queued = self._create_library_transfer(status=LibraryTransfer.Status.QUEUED)
        queued.created_at = timezone.now() - timedelta(minutes=10)
        queued.save(update_fields=["created_at"])
        self.client.force_login(self.superuser)
        queued.heartbeat_at = timezone.now()
        queued.save(update_fields=["heartbeat_at"])

        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "library_transfer",
            "event_id": str(queued.pk),
        })

        self.assertRedirects(response, reverse("admin_console_events"))
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_type="library_transfer",
            target_id=str(queued.pk),
        ).exists())


    def test_recent_dispatch_attempt_prevents_queued_transfer_from_being_marked_stale(self):
        queued = self._create_library_transfer(status=LibraryTransfer.Status.QUEUED)
        queued.created_at = timezone.now() - timedelta(minutes=10)
        queued.dispatch_attempted_at = timezone.now()
        queued.save(update_fields=["created_at", "dispatch_attempted_at"])
        self.client.force_login(self.superuser)

        response = self.client.get(
            reverse("admin_console_events"),
            {"category": "transfer", "state": "open"},
        )

        self.assertEqual(response.status_code, 200)
        events = response.context["page"].object_list
        self.assertFalse(any(
            event.get("event_type") == "library_transfer"
            and event.get("event_id") == str(queued.pk)
            for event in events
        ))

    def test_recent_dispatch_attempt_blocks_stale_queued_transfer_acknowledgement(self):
        queued = self._create_library_transfer(status=LibraryTransfer.Status.QUEUED)
        queued.created_at = timezone.now() - timedelta(minutes=10)
        queued.dispatch_attempted_at = timezone.now()
        queued.save(update_fields=["created_at", "dispatch_attempted_at"])
        self.client.force_login(self.superuser)

        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "library_transfer",
            "event_id": str(queued.pk),
        })

        self.assertRedirects(response, reverse("admin_console_events"))
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_type="library_transfer",
            target_id=str(queued.pk),
        ).exists())

    def test_stale_library_transfer_cannot_be_acknowledged_after_heartbeat_recovers(self):
        transfer = self._create_library_transfer(
            status=LibraryTransfer.Status.RUNNING,
            heartbeat_at=timezone.now() - timedelta(minutes=10),
        )
        self.client.force_login(self.superuser)
        transfer.heartbeat_at = timezone.now()
        transfer.save(update_fields=["heartbeat_at"])

        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "library_transfer",
            "event_id": str(transfer.pk),
        })

        self.assertRedirects(response, reverse("admin_console_events"))
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_type="library_transfer",
            target_id=str(transfer.pk),
        ).exists())

    def test_new_stale_library_transfer_episode_reopens_after_previous_acknowledgement(self):
        initial_heartbeat = timezone.now() - timedelta(minutes=12)
        transfer = self._create_library_transfer(
            status=LibraryTransfer.Status.RUNNING,
            heartbeat_at=initial_heartbeat,
        )
        self.client.force_login(self.superuser)
        acknowledged_at = timezone.now()

        with patch("transfer.admin_console_views.timezone.now", return_value=acknowledged_at):
            response = self.client.post(reverse("admin_console_acknowledge_event"), {
                "event_type": "library_transfer",
                "event_id": str(transfer.pk),
            })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            AdminAuditEvent.objects.filter(
                action="events.acknowledged",
                target_type="library_transfer",
                target_id=str(transfer.pk),
            ).count(),
            1,
        )

        renewed_heartbeat = acknowledged_at + timedelta(minutes=1)
        transfer.heartbeat_at = renewed_heartbeat
        transfer.save(update_fields=["heartbeat_at"])
        later_check = acknowledged_at + timedelta(minutes=7)

        with patch("transfer.admin_console_views.timezone.now", return_value=later_check):
            response = self.client.get(
                reverse("admin_console_events"),
                {"category": "transfer", "state": "open"},
            )

        self.assertEqual(response.status_code, 200)
        event = next(
            event for event in response.context["page"].object_list
            if event.get("event_type") == "library_transfer"
            and event.get("event_id") == str(transfer.pk)
        )
        self.assertEqual(event["occurred_at"], renewed_heartbeat)
        self.assertFalse(event["is_acknowledged"])

    def test_acknowledgement_preserves_event_center_filters(self):
        event = UserSecurityEvent.objects.create(
            username_snapshot="filtered-account",
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
        )
        self.client.force_login(self.superuser)
        filters = {
            "q": "filtered-account",
            "category": "security",
            "severity": "warning",
            "state": "open",
            "date_from": "2026-12-01",
            "date_to": "2026-12-31",
        }

        page = self.client.get(reverse("admin_console_events"), filters)
        self.assertEqual(page.status_code, 200)
        for name, value in filters.items():
            self.assertContains(page, f'name="return_{name}" value="{value}"')

        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "security",
            "event_id": str(event.pk),
            **{f"return_{name}": value for name, value in filters.items()},
        })

        expected_url = f"{reverse('admin_console_events')}?{urlencode(filters)}"
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], expected_url)
        self.assertTrue(AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_type="security",
            target_id=str(event.pk),
        ).exists())

    def test_acknowledgement_redirect_ignores_untrusted_return_url(self):
        event = UserSecurityEvent.objects.create(
            username_snapshot="safe-redirect-account",
            event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
        )
        self.client.force_login(self.superuser)

        response = self.client.post(reverse("admin_console_acknowledge_event"), {
            "event_type": "security",
            "event_id": str(event.pk),
            "return_url": "https://attacker.example/",
            "return_category": "invalid",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("admin_console_events"))
