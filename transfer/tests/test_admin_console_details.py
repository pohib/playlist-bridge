from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from transfer.models import (
    AdminAuditEvent,
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferItem,
    LibraryTransferOperation,
    LibraryTransferOperationEvent,
    ProviderIntegrationEvent,
    TransferJob,
    UserAccountBan,
    UserSecurityEvent,
)


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AdminConsoleDetailTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(username="library-owner", password="test-password")
        self.staff = user_model.objects.create_user(username="library-auditor", password="test-password", is_staff=True)
        self.superuser = user_model.objects.create_superuser(
            username="library-root", email="root@example.test", password="test-password"
        )
        self.profile = LibraryProfile.objects.create(user=self.owner, session_fingerprint="private-session-fingerprint")
        self.playlist = LibraryPlaylist.objects.create(profile=self.profile, title="Private playlist", provider=LibraryPlaylist.Provider.VK)
        LibraryTrack.objects.create(playlist=self.playlist, title="Track title", artist="Track artist", external_id="private-external-id")
        self.job = TransferJob.objects.create(
            session_fingerprint=self.profile.session_fingerprint,
            source_url="https://vk.com/music/playlist/123",
            target_playlist="Target playlist",
            checkpoint={"access_token": "must-not-be-rendered"},
            result={"refresh_token": "must-not-be-rendered"},
        )

    def grant(self, codename, model):
        content_type = ContentType.objects.get_for_model(model)
        self.staff.user_permissions.add(Permission.objects.get(content_type=content_type, codename=codename))

    def test_library_detail_requires_library_permission(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin_console_library_detail", args=[self.profile.pk]))
        self.assertEqual(response.status_code, 403)

    def test_library_detail_shows_collection_without_private_fingerprints(self):
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("admin_console_library_detail", args=[self.profile.pk]),
            {"playlist": str(self.playlist.pk)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Private playlist")
        self.assertContains(response, "Track title")
        self.assertNotContains(response, "private-session-fingerprint")
        self.assertNotContains(response, "private-external-id")

    def test_library_detail_paginates_playlists_tracks_and_transfer_history(self):
        playlists = [self.playlist]
        for index in range(10):
            playlists.append(LibraryPlaylist.objects.create(
                profile=self.profile,
                title=f"Admin playlist {index:02d}",
                provider=LibraryPlaylist.Provider.VK,
            ))
        for index in range(50):
            LibraryTrack.objects.create(
                playlist=self.playlist,
                title=f"Paged track {index:02d}",
                artist="Test artist",
                position=index,
            )
        for index in range(21):
            LibraryTransfer.objects.create(
                profile=self.profile,
                source_playlist=playlists[index % len(playlists)],
                target_provider=LibraryPlaylist.Provider.SPOTIFY,
                provider_playlist_id="",
                status=LibraryTransfer.Status.COMPLETED,
            )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)
        url = reverse("admin_console_library_detail", args=[self.profile.pk])

        first = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(first.context["playlist_page"].object_list), 10)
        self.assertEqual(first.context["playlist_page"].paginator.count, 11)
        self.assertEqual(len(first.context["transfer_page"].object_list), 20)
        self.assertEqual(first.context["transfer_page"].paginator.count, 21)
        self.assertContains(first, "transfer_page=2")
        self.assertContains(first, "Страница 1 из 2 · 11 плейлистов")
        self.assertContains(first, "playlist_page=2")

        second = self.client.get(url, {"playlist_page": "2"})
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(second.context["playlist_page"].object_list), 1)

        tracks_first = self.client.get(url, {"playlist": str(self.playlist.pk)})
        self.assertEqual(len(tracks_first.context["track_page"].object_list), 50)
        self.assertEqual(tracks_first.context["track_page"].paginator.count, 51)
        self.assertContains(tracks_first, "track_page=2")
        tracks_second = self.client.get(
            url, {"playlist": str(self.playlist.pk), "track_page": "2"}
        )
        self.assertEqual(len(tracks_second.context["track_page"].object_list), 1)
        self.assertContains(tracks_second, "Paged track 49")

        transfers_second = self.client.get(url, {"transfer_page": "2"})
        self.assertEqual(len(transfers_second.context["transfer_page"].object_list), 1)
        self.assertTrue(transfers_second.context["transfer_page"].has_previous())

    def test_user_security_history_renders_blocked_requests_and_audit_link(self):
        from uuid import uuid4

        request_id = uuid4()
        UserSecurityEvent.objects.create(
            user=self.owner,
            username_snapshot=self.owner.username,
            event_type=UserSecurityEvent.EventType.ACCESS_BLOCKED,
            ip_address="203.0.113.91",
            user_agent="Blocked browser",
            http_method="POST",
            route_name="library_playlist_import",
            response_status=403,
            request_id=request_id,
        )
        self.client.force_login(self.superuser)

        response = self.client.get(
            reverse("admin_console_user_detail", args=[self.owner.pk]),
            {"activity_status": "403"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["security_events"]), 1)
        event = response.context["security_events"][0]
        self.assertEqual(event.event_type, UserSecurityEvent.EventType.ACCESS_BLOCKED)
        self.assertEqual(event.audit_url, f"{reverse('admin_console_audit')}?q={request_id}")
        self.assertContains(response, "Заблокированная попытка доступа")
        self.assertContains(response, "POST · library_playlist_import")
        self.assertContains(response, "HTTP 403")
        self.assertContains(response, f'href="{event.audit_url}"')

    def test_user_security_activity_pagination_preserves_method_filter(self):
        for index in range(21):
            UserSecurityEvent.objects.create(
                user=self.owner,
                username_snapshot=self.owner.username,
                event_type=UserSecurityEvent.EventType.ACCESS_BLOCKED,
                http_method="POST",
                response_status=403,
                route_name="library_import_vk",
            )
        self.client.force_login(self.superuser)

        response = self.client.get(
            reverse("admin_console_user_detail", args=[self.owner.pk]),
            {"activity_method": "POST", "activity_page": "2"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["security_events"]), 1)
        self.assertContains(response, "activity_method=POST")
        self.assertEqual(
            response.context["security_filters"]["activity_method"],
            "POST",
        )

    def test_user_security_activity_pagination_is_stable_for_equal_timestamps(self):
        timestamp = timezone.now() - timedelta(minutes=1)
        events = [
            UserSecurityEvent.objects.create(
                user=self.owner,
                username_snapshot=self.owner.username,
                event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
                created_at=timestamp,
            )
            for _ in range(21)
        ]
        UserSecurityEvent.objects.filter(pk__in=[event.pk for event in events]).update(
            created_at=timestamp
        )
        expected_oldest = min(event.pk for event in events)

        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse("admin_console_user_detail", args=[self.owner.pk]),
            {"activity_page": "2"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["security_events"]), 1)
        self.assertEqual(response.context["security_events"][0].pk, expected_oldest)
        self.assertEqual(response.context["security_page"].paginator.count, 21)

    def test_user_detail_paginates_account_bans_and_audit_history(self):
        timestamp = timezone.now() - timedelta(minutes=2)
        with patch("django.utils.timezone.now", return_value=timestamp):
            bans = [
                UserAccountBan.objects.create(
                    user=self.owner,
                    reason=f"Ban reason {index:02d}",
                    created_by=self.superuser,
                )
                for index in range(21)
            ]
            audit_events = [
                AdminAuditEvent.objects.create(
                    actor=self.superuser,
                    action="user.activated",
                    target_type=get_user_model()._meta.label,
                    target_id=str(self.owner.pk),
                )
                for _ in range(21)
            ]
        self.grant("view_user", get_user_model())
        self.grant("change_user", get_user_model())
        self.client.force_login(self.staff)
        url = reverse("admin_console_user_detail", args=[self.owner.pk])

        first = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.context["account_ban_page"].paginator.count, 21)
        self.assertEqual(len(first.context["account_ban_page"].object_list), 20)
        self.assertEqual(first.context["audit_page"].paginator.count, 21)
        self.assertEqual(len(first.context["audit_page"].object_list), 20)
        self.assertContains(first, "ban_page=2")
        self.assertContains(first, "audit_page=2")

        second = self.client.get(url, {"ban_page": "2", "audit_page": "2"})
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(second.context["account_ban_page"].object_list), 1)
        self.assertEqual(len(second.context["audit_page"].object_list), 1)
        self.assertEqual(
            second.context["account_ban_page"].object_list[0].pk,
            min(ban.pk for ban in bans),
        )
        self.assertEqual(
            second.context["audit_page"].object_list[0].pk,
            min(event.pk for event in audit_events),
        )

    def test_global_audit_and_security_pages_use_stable_tie_breakers(self):
        timestamp = timezone.now() - timedelta(minutes=3)
        with patch("django.utils.timezone.now", return_value=timestamp):
            audit_events = [
                AdminAuditEvent.objects.create(
                    actor=self.superuser,
                    action="admin.pagination.tie_breaker",
                    target_type=get_user_model()._meta.label,
                    target_id=str(self.owner.pk),
                )
                for _ in range(51)
            ]
            security_events = [
                UserSecurityEvent.objects.create(
                    user=self.owner,
                    username_snapshot=self.owner.username,
                    event_type=UserSecurityEvent.EventType.LOGIN_FAILED,
                )
                for _ in range(51)
            ]
        self.client.force_login(self.superuser)

        audit_response = self.client.get(
            reverse("admin_console_audit"),
            {"page": "2", "action": "admin.pagination.tie_breaker"},
        )
        self.assertEqual(audit_response.status_code, 200)
        self.assertEqual(audit_response.context["page"].paginator.count, 51)
        self.assertEqual(
            audit_response.context["page"].object_list[0].pk,
            min(event.pk for event in audit_events),
        )

        security_response = self.client.get(
            reverse("admin_console_security"),
            {
                "page": "2",
                "event_type": UserSecurityEvent.EventType.LOGIN_FAILED,
            },
        )
        self.assertEqual(security_response.status_code, 200)
        self.assertEqual(security_response.context["page"].paginator.count, 51)
        self.assertEqual(
            security_response.context["page"].object_list[0].pk,
            min(event.pk for event in security_events),
        )

    def test_library_detail_cannot_select_playlist_from_another_profile(self):
        other_profile = LibraryProfile.objects.create(
            session_fingerprint="other-profile-fingerprint"
        )
        foreign_playlist = LibraryPlaylist.objects.create(
            profile=other_profile,
            title="Foreign playlist",
            provider=LibraryPlaylist.Provider.VK,
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("admin_console_library_detail", args=[self.profile.pk]),
            {"playlist": str(foreign_playlist.pk)},
        )
        self.assertEqual(response.status_code, 404)


    def test_jobs_overview_reports_queue_backlog_and_stale_workers(self):
        # Remove the generic queued job created by setUp so this test owns its fixtures.
        self.job.delete()
        now = timezone.now()
        TransferJob.objects.create(
            session_fingerprint="queued-job-fingerprint",
            source_url="https://vk.com/music/playlist/queued",
            status=TransferJob.Status.QUEUED,
        )
        TransferJob.objects.create(
            session_fingerprint="running-job-fingerprint",
            source_url="https://vk.com/music/playlist/running",
            status=TransferJob.Status.RUNNING,
            started_at=now - timedelta(minutes=20),
            heartbeat_at=now - timedelta(minutes=10),
        )
        TransferJob.objects.create(
            session_fingerprint="failed-job-fingerprint",
            source_url="https://vk.com/music/playlist/failed",
            status=TransferJob.Status.FAILED,
            finished_at=now - timedelta(hours=2),
        )
        TransferJob.objects.create(
            session_fingerprint="successful-job-fingerprint",
            source_url="https://vk.com/music/playlist/success",
            status=TransferJob.Status.SUCCEEDED,
        )
        LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="completed-playlist",
            status=LibraryTransfer.Status.COMPLETED,
        )
        LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            provider_playlist_id="",
            status=LibraryTransfer.Status.FAILED,
        )
        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(reverse("admin_console_jobs"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["job_summary"], {
            "queued": 1,
            "running": 1,
            "succeeded": 1,
            "failed": 1,
            "stale_running": 1,
            "awaiting_dispatch": 1,
            "failed_24h": 1,
        })
        self.assertEqual(response.context["library_transfer_summary"]["completed"], 1)
        self.assertEqual(response.context["library_transfer_summary"]["failed"], 1)
        self.assertContains(response, "ЗАДАЧИ ПЕРЕНОСА ПО ССЫЛКЕ")
        self.assertContains(response, "не входят в очередь задач импорта по ссылке")
        self.assertContains(response, 'class="admin-stat-grid admin-job-summary"')
        self.assertContains(response, "Без heartbeat 5+ мин")
        self.assertContains(response, "Ожидают отправки")


    def test_library_queue_highlights_and_filters_uncertain_provider_operations(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"stage": "provider_mutation_pending"},
        )
        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(reverse("admin_console_jobs"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["uncertain_operation_count"], 1)
        self.assertEqual(response.context["transfers_with_uncertain_operations"], 1)
        self.assertEqual(
            response.context["library_transfers"][0].uncertain_operation_count,
            1,
        )
        self.assertContains(response, "Операции требуют сверки")
        self.assertContains(response, "1 · требуется сверка")

        filtered = self.client.get(
            reverse("admin_console_jobs"),
            {"library_attention": "needs_reconciliation"},
        )

        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(len(filtered.context["library_transfers"]), 1)
        self.assertEqual(
            filtered.context["library_transfers"][0].pk,
            transfer.pk,
        )

    def test_library_queue_reports_dispatch_backlog_and_filters_retryable_jobs(self):
        now = timezone.now()
        pending = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY, provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
        )
        retryable = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC, provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED, dispatch_attempts=1,
            dispatch_attempted_at=now - timedelta(minutes=5),
        )
        recently_dispatched = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SOUNDCLOUD, provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED, dispatch_attempts=1,
            dispatch_attempted_at=now - timedelta(seconds=30),
        )
        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin_console_jobs"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["library_transfer_summary"]["awaiting_dispatch"], 2)
        rows = {row.pk: row for row in response.context["library_transfers"]}
        self.assertEqual(rows[pending.pk].dispatch_state, "Ожидает первой отправки")
        self.assertEqual(rows[retryable.pk].dispatch_state, "Ожидает повторной отправки")
        self.assertEqual(rows[recently_dispatched.pk].dispatch_state, "Отправлена, ожидает worker")
        self.assertContains(response, "Ожидают отправки / повтора")
        filtered = self.client.get(reverse("admin_console_jobs"), {"library_attention": "awaiting_dispatch"})
        self.assertEqual({row.pk for row in filtered.context["library_transfers"]}, {pending.pk, retryable.pk})

    def test_library_transfer_queue_paginates_and_preserves_filters(self):
        for index in range(21):
            playlist = LibraryPlaylist.objects.create(
                profile=self.profile,
                title=f"Paged playlist {index:02d}",
                provider=LibraryPlaylist.Provider.VK,
            )
            LibraryTransfer.objects.create(
                profile=self.profile,
                source_playlist=playlist,
                target_provider=LibraryPlaylist.Provider.SPOTIFY,
                provider_playlist_id="",
                status=LibraryTransfer.Status.QUEUED,
            )
        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        filters = {
            "library_status": LibraryTransfer.Status.QUEUED,
            "library_provider": LibraryPlaylist.Provider.SPOTIFY,
            "library_q": "Paged playlist",
        }
        first_page = self.client.get(reverse("admin_console_jobs"), filters)

        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(len(first_page.context["library_transfers"]), 20)
        self.assertEqual(first_page.context["library_page"].paginator.count, 21)
        self.assertTrue(first_page.context["library_page"].has_next())
        self.assertContains(first_page, "Страница 1 из 2 · 21 переносов")
        self.assertContains(first_page, "library_page=2")
        self.assertContains(first_page, "library_status=queued")
        self.assertContains(first_page, "library_provider=spotify")
        self.assertContains(first_page, "library_q=Paged")

        second_page = self.client.get(
            reverse("admin_console_jobs"),
            {**filters, "library_page": "2"},
        )
        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(len(second_page.context["library_transfers"]), 1)
        self.assertTrue(second_page.context["library_page"].has_previous())
        self.assertContains(second_page, "library_page=1")

    def test_library_transfer_detail_exposes_dispatch_attempt_history(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile, source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY, provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED, dispatch_attempts=2,
            dispatch_attempted_at=timezone.now() - timedelta(minutes=3),
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin_console_library_transfer_detail", args=[transfer.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["dispatch_state"], "Ожидает автоматической повторной отправки")
        self.assertEqual(response.context["dispatch_attempts"], 2)
        self.assertContains(response, "попыток: 2")
        self.assertContains(response, "Ожидает автоматической повторной отправки")

    def test_library_queue_reconciliation_filter_excludes_confirmed_operations(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.COMPLETED,
        )
        LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={"stage": "provider_confirmed"},
        )
        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_jobs"),
            {"library_attention": "needs_reconciliation"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["uncertain_operation_count"], 0)
        self.assertEqual(response.context["library_transfers"], [])

    def test_library_queue_detects_stale_in_progress_operations_without_reclassifying_them(self):
        stale_transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
        )
        stale_operation = LibraryTransferOperation.objects.create(
            transfer=stale_transfer,
            operation_key="stale-initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.IN_PROGRESS,
        )
        fresh_transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
        )
        LibraryTransferOperation.objects.create(
            transfer=fresh_transfer,
            operation_key="fresh-initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.IN_PROGRESS,
        )
        confirmed_transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.COMPLETED,
        )
        LibraryTransferOperation.objects.create(
            transfer=confirmed_transfer,
            operation_key="confirmed-initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
        )
        LibraryTransferOperation.objects.filter(pk=stale_operation.pk).update(
            updated_at=timezone.now() - timedelta(minutes=12)
        )
        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(reverse("admin_console_jobs"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stale_operation_count"], 1)
        self.assertEqual(response.context["transfers_with_stale_operations"], 1)
        stale_row = next(
            row for row in response.context["library_transfers"]
            if row.pk == stale_transfer.pk
        )
        self.assertEqual(stale_row.stale_operation_count, 1)
        self.assertEqual(stale_operation.status, LibraryTransferOperation.Status.IN_PROGRESS)

        filtered = self.client.get(
            reverse("admin_console_jobs"),
            {"library_attention": "stale_operations"},
        )

        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(
            [row.pk for row in filtered.context["library_transfers"]],
            [stale_transfer.pk],
        )
        self.assertContains(filtered, "Операции без активности 5+ мин")

    def test_library_queue_filters_by_target_provider_and_ignores_invalid_provider(self):
        spotify_transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.COMPLETED,
        )
        yandex_transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            provider_playlist_id="",
            status=LibraryTransfer.Status.COMPLETED,
        )
        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_jobs"),
            {"library_provider": LibraryPlaylist.Provider.SPOTIFY},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["library_provider"], LibraryPlaylist.Provider.SPOTIFY)
        self.assertEqual(
            [transfer.pk for transfer in response.context["library_transfers"]],
            [spotify_transfer.pk],
        )
        self.assertContains(response, "Все целевые сервисы")

        invalid = self.client.get(
            reverse("admin_console_jobs"),
            {"library_provider": "execute-arbitrary"},
        )

        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(invalid.context["library_provider"], "")
        self.assertCountEqual(
            [transfer.pk for transfer in invalid.context["library_transfers"]],
            [spotify_transfer.pk, yandex_transfer.pk],
        )

    def test_library_queue_recent_failures_use_failure_event_timestamp(self):
        now = timezone.now()
        recent_failure = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.FAILED,
            heartbeat_at=now - timedelta(days=2),
        )
        LibraryTransferEvent.objects.create(
            transfer=recent_failure,
            event_type=LibraryTransferEvent.Type.FAILED,
            from_status=LibraryTransfer.Status.RUNNING,
            to_status=LibraryTransfer.Status.FAILED,
            stage="failed",
        )

        old_failure = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.YANDEX_MUSIC,
            provider_playlist_id="",
            status=LibraryTransfer.Status.FAILED,
            heartbeat_at=now,
        )
        with patch("django.utils.timezone.now", return_value=now - timedelta(days=2)):
            LibraryTransferEvent.objects.create(
                transfer=old_failure,
                event_type=LibraryTransferEvent.Type.FAILED,
                from_status=LibraryTransfer.Status.RUNNING,
                to_status=LibraryTransfer.Status.FAILED,
                stage="failed",
            )

        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(reverse("admin_console_jobs"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["library_transfer_summary"]["failed_24h"], 1)

        filtered = self.client.get(
            reverse("admin_console_jobs"),
            {"library_attention": "failed_24h"},
        )

        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(
            [transfer.pk for transfer in filtered.context["library_transfers"]],
            [recent_failure.pk],
        )

    def test_library_queue_metrics_report_oldest_queued_and_running_activity(self):
        now = timezone.now()
        oldest = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
        )
        newer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
        )
        LibraryTransfer.objects.filter(pk=oldest.pk).update(
            created_at=now - timedelta(hours=2)
        )
        LibraryTransfer.objects.filter(pk=newer.pk).update(
            created_at=now - timedelta(minutes=10)
        )
        running = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            heartbeat_at=now - timedelta(minutes=8),
        )
        self.grant("view_transferjob", TransferJob)
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(reverse("admin_console_jobs"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["oldest_library_queued"].pk, oldest.pk)
        self.assertEqual(response.context["oldest_library_running"].pk, running.pk)
        self.assertNotEqual(response.context["library_oldest_queued_age"], "—")
        self.assertNotEqual(response.context["library_oldest_running_heartbeat_age"], "—")
        self.assertContains(response, "Возраст старейшей очереди")
        self.assertContains(response, "Возраст самого старого heartbeat")

    def test_jobs_attention_filter_limits_results_to_selected_diagnostic_state(self):
        now = timezone.now()
        stale_job = TransferJob.objects.create(
            session_fingerprint="stale-job-fingerprint",
            source_url="https://vk.com/music/playlist/stale",
            status=TransferJob.Status.RUNNING,
            started_at=now - timedelta(minutes=20),
            heartbeat_at=now - timedelta(minutes=10),
        )
        TransferJob.objects.create(
            session_fingerprint="active-job-fingerprint",
            source_url="https://vk.com/music/playlist/active",
            status=TransferJob.Status.RUNNING,
            started_at=now - timedelta(minutes=2),
            heartbeat_at=now - timedelta(minutes=1),
        )
        self.grant("view_transferjob", TransferJob)
        self.client.force_login(self.staff)

        response = self.client.get(reverse("admin_console_jobs"), {"attention": "stale"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual([job.pk for job in response.context["page"].object_list], [stale_job.pk])
        self.assertEqual(response.context["attention"], "stale")

    def test_jobs_attention_filters_cover_dispatch_and_recent_failures(self):
        self.job.delete()
        now = timezone.now()
        eligible = TransferJob.objects.create(
            session_fingerprint="dispatch-eligible-fingerprint",
            source_url="https://vk.com/music/playlist/dispatch-eligible",
            status=TransferJob.Status.QUEUED,
            dispatch_attempted_at=now - timedelta(minutes=3),
            dispatch_attempts=1,
        )
        TransferJob.objects.create(
            session_fingerprint="dispatch-cooldown-fingerprint",
            source_url="https://vk.com/music/playlist/dispatch-cooldown",
            status=TransferJob.Status.QUEUED,
            dispatch_attempted_at=now - timedelta(seconds=30),
            dispatch_attempts=1,
        )
        recent_failure = TransferJob.objects.create(
            session_fingerprint="recent-failure-fingerprint",
            source_url="https://vk.com/music/playlist/recent-failure",
            status=TransferJob.Status.FAILED,
            finished_at=now - timedelta(hours=2),
        )
        TransferJob.objects.create(
            session_fingerprint="old-failure-fingerprint",
            source_url="https://vk.com/music/playlist/old-failure",
            status=TransferJob.Status.FAILED,
            finished_at=now - timedelta(hours=30),
        )
        self.grant("view_transferjob", TransferJob)
        self.client.force_login(self.staff)

        dispatch_response = self.client.get(
            reverse("admin_console_jobs"), {"attention": "awaiting_dispatch"}
        )
        failure_response = self.client.get(
            reverse("admin_console_jobs"), {"attention": "failed_24h"}
        )

        self.assertEqual(
            [job.pk for job in dispatch_response.context["page"].object_list],
            [eligible.pk],
        )
        self.assertEqual(
            [job.pk for job in failure_response.context["page"].object_list],
            [recent_failure.pk],
        )

    def test_invalid_attention_filter_is_ignored(self):
        self.grant("view_transferjob", TransferJob)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_jobs"), {"attention": "execute-arbitrary"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["attention"], "")
        self.assertEqual(response.context["page"].paginator.count, 1)

    def test_job_detail_explains_dispatch_state_without_exposing_private_payloads(self):
        self.grant("view_transferjob", TransferJob)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_job_detail", args=[self.job.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ожидает первой отправки")
        self.assertContains(response, "периодический dispatcher")
        self.assertNotContains(response, "private-session-fingerprint")
        self.assertNotContains(response, "must-not-be-rendered")

    def test_job_error_redacts_credentials_in_list_and_detail(self):
        self.job.status = TransferJob.Status.FAILED
        self.job.error = (
            "Spotify request failed: Authorization: Bearer very-secret-token "
            "access_token=another-secret client_secret:third-secret "
            "https://api.example.test/callback?refresh_token=query-secret"
        )
        self.job.save(update_fields=["status", "error"])
        self.grant("view_transferjob", TransferJob)
        self.client.force_login(self.staff)

        list_response = self.client.get(reverse("admin_console_jobs"))
        detail_response = self.client.get(
            reverse("admin_console_job_detail", args=[self.job.pk])
        )

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(detail_response.status_code, 200)
        for response in (list_response, detail_response):
            self.assertContains(response, "Spotify request failed")
            self.assertContains(response, "[скрыто]")
            self.assertNotContains(response, "very-secret-token")
            self.assertNotContains(response, "another-secret")
            self.assertNotContains(response, "third-secret")
            self.assertNotContains(response, "query-secret")

    def test_job_detail_requires_job_permission(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin_console_job_detail", args=[self.job.pk]))
        self.assertEqual(response.status_code, 403)

    def test_job_detail_does_not_render_checkpoint_or_result_payloads(self):
        self.grant("view_transferjob", TransferJob)
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin_console_job_detail", args=[self.job.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Target playlist")
        self.assertContains(response, "library-owner")
        self.assertNotContains(response, "must-not-be-rendered")
        self.assertNotContains(response, "private-session-fingerprint")


    def test_job_detail_shows_related_integration_timeline_only_to_superuser(self):
        ProviderIntegrationEvent.objects.create(
            provider=ProviderIntegrationEvent.Provider.SPOTIFY,
            operation="oauth_callback",
            category=ProviderIntegrationEvent.Category.AUTH,
            message="Spotify failed access_token=private-event-token",
            status_code=503,
            duration_ms=128,
            transfer_job=self.job,
        )

        self.grant("view_transferjob", TransferJob)
        self.client.force_login(self.staff)
        staff_response = self.client.get(
            reverse("admin_console_job_detail", args=[self.job.pk])
        )
        self.assertEqual(staff_response.status_code, 200)
        self.assertNotContains(staff_response, "Хронология интеграций")
        self.assertNotContains(staff_response, "private-event-token")

        self.client.force_login(self.superuser)
        root_response = self.client.get(
            reverse("admin_console_job_detail", args=[self.job.pk])
        )
        self.assertEqual(root_response.status_code, 200)
        self.assertContains(root_response, "Хронология интеграций")
        self.assertContains(root_response, "oauth_callback")
        self.assertContains(root_response, "503")
        self.assertContains(root_response, "128 мс")
        self.assertContains(root_response, "[скрыто]")
        self.assertNotContains(root_response, "private-event-token")

    def test_job_detail_reports_empty_integration_timeline_for_superuser(self):
        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse("admin_console_job_detail", args=[self.job.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Для этой задачи пока нет событий интеграций.")


    def test_library_transfer_detail_requires_library_permission(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="private-provider-playlist",
            status=LibraryTransfer.Status.REVIEW,
        )
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )
        self.assertEqual(response.status_code, 403)

    def test_library_transfer_detail_shows_item_diagnostics_without_private_payloads(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="private-provider-playlist",
            status=LibraryTransfer.Status.REVIEW,
            stage="review",
            stage_detail="Ожидает проверки совпадений",
            total=2,
            matched=1,
            skipped=0,
            progress=50,
        )
        track = self.playlist.tracks.get()
        LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=track,
            position=1,
            status=LibraryTransferItem.Status.PENDING,
            candidates=[{
                "title": "Private candidate",
                "access_token": "candidate-secret-value",
            }],
            target_external_id="private-target-track-id",
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Private playlist")
        self.assertContains(response, "Track title")
        self.assertContains(response, "Требует сопоставления")
        self.assertContains(response, "Ожидает проверки совпадений")
        self.assertContains(response, 'aria-label="Прогресс переноса 50 процентов"')
        self.assertNotContains(response, "Private candidate")
        self.assertNotContains(response, "candidate-secret-value")
        self.assertNotContains(response, "private-target-track-id")
        self.assertNotContains(response, "private-provider-playlist")
        self.assertNotContains(response, "private-session-fingerprint")

    def test_library_transfer_detail_shows_safe_event_timeline(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="private-provider-playlist",
            status=LibraryTransfer.Status.FAILED,
            stage="failed",
        )
        LibraryTransferEvent.objects.create(
            transfer=transfer,
            event_type=LibraryTransferEvent.Type.FAILED,
            from_status=LibraryTransfer.Status.RUNNING,
            to_status=LibraryTransfer.Status.FAILED,
            stage="failed",
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "События переноса")
        self.assertContains(response, "Ошибка переноса")
        self.assertContains(response, "Ошибка")
        self.assertEqual(response.context["transfer_event_count"], 1)
        self.assertNotContains(response, "private-provider-playlist")
        self.assertNotContains(response, "private-session-fingerprint")

    def test_library_transfer_events_are_immutable(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
        )
        event = LibraryTransferEvent.objects.create(
            transfer=transfer,
            event_type=LibraryTransferEvent.Type.QUEUED,
            to_status=LibraryTransfer.Status.QUEUED,
            stage="queued",
        )

        event.stage = "failed"
        with self.assertRaisesMessage(ValidationError, "Историю переноса нельзя изменять."):
            event.save()
        with self.assertRaisesMessage(ValidationError, "Историю переноса нельзя удалять вручную."):
            event.delete()


    def test_library_transfer_detail_shows_operation_state_without_result_payload(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        item = LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=self.playlist.tracks.get(),
            position=0,
        )
        LibraryTransferOperation.objects.create(
            transfer=transfer,
            item=item,
            operation_key=f"manual-match:{item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={
                "access_token": "must-not-be-rendered",
                "playlist_id": "private-provider-id-9876",
                "stage": "provider_mutation_pending",
            },
            error_message="Провайдер мог применить изменение; требуется сверка.",
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Операции у провайдера")
        self.assertContains(response, "Ручное добавление трека")
        self.assertContains(response, "Требует сверки")
        self.assertContains(response, "Ожидается подтверждение изменения")
        self.assertContains(response, "…9876")
        self.assertNotContains(response, "must-not-be-rendered")
        self.assertNotContains(response, "private-provider-id-9876")

    def test_library_transfer_detail_filters_operations_by_status_and_type(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        item = LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=self.playlist.tracks.get(),
            position=1,
        )
        LibraryTransferOperation.objects.create(
            transfer=transfer,
            item=item,
            operation_key=f"manual-match:{item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"stage": "provider_mutation_pending"},
        )
        LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={"stage": "provider_confirmed"},
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk]),
            {
                "operation_status": LibraryTransferOperation.Status.UNCERTAIN,
                "operation_type": LibraryTransferOperation.Type.MANUAL_MATCH,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["transfer_operation_count"], 2)
        self.assertEqual(response.context["filtered_operation_count"], 1)
        self.assertEqual(len(response.context["transfer_operations"]), 1)
        self.assertEqual(
            response.context["transfer_operations"][0].operation_type,
            LibraryTransferOperation.Type.MANUAL_MATCH,
        )
        self.assertContains(response, "Ручное добавление трека")

    def test_library_transfer_detail_ignores_invalid_operation_filters(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.SUCCEEDED,
            result={"stage": "provider_confirmed_by_read_only_reconciliation"},
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk]),
            {"operation_status": "execute-arbitrary", "operation_type": "unknown"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["operation_status"], "")
        self.assertEqual(response.context["operation_type"], "")
        self.assertEqual(response.context["filtered_operation_count"], 1)
        self.assertEqual(
            response.context["transfer_operations"][0].stage_display,
            "Провайдер подтвердил изменение после сверки",
        )

    def test_library_transfer_detail_marks_only_old_in_progress_operations_as_stale(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        old_in_progress = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="old-in-progress",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.IN_PROGRESS,
        )
        LibraryTransferOperation.objects.filter(pk=old_in_progress.pk).update(
            updated_at=timezone.now() - timedelta(minutes=12)
        )
        old_uncertain = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="old-uncertain",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
        )
        LibraryTransferOperation.objects.filter(pk=old_uncertain.pk).update(
            updated_at=timezone.now() - timedelta(minutes=12)
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )

        self.assertEqual(response.status_code, 200)
        operations = {
            operation.operation_key: operation
            for operation in response.context["transfer_operations"]
        }
        self.assertTrue(operations["old-in-progress"].is_stale)
        self.assertFalse(operations["old-uncertain"].is_stale)
        self.assertContains(response, "Сначала установите, завершился ли внешний запрос.")
        self.assertEqual(operations["old-in-progress"].age_display, "12 мин 00 сек")

    def test_library_transfer_detail_provides_non_mutating_recovery_guidance(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        with_checkpoint = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="uncertain-with-checkpoint",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"playlist_id": "spotify-private-playlist-id"},
        )
        without_checkpoint = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="uncertain-without-checkpoint",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )

        self.assertEqual(response.status_code, 200)
        operations = {
            operation.operation_key: operation
            for operation in response.context["transfer_operations"]
        }
        self.assertIn("Сверьте состав целевого плейлиста", operations["uncertain-with-checkpoint"].recovery_guidance)
        self.assertIn("по времени создания и названию", operations["uncertain-without-checkpoint"].recovery_guidance)
        self.assertIn("автоматический повтор заблокирован", operations["uncertain-with-checkpoint"].recovery_mode_label)
        self.assertIn("контрольного ID", operations["uncertain-without-checkpoint"].recovery_block_reason)
        self.assertEqual(with_checkpoint.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(without_checkpoint.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertContains(response, "Не запускайте повторную публикацию или добавление трека")
        self.assertContains(response, "Режим восстановления:")
        self.assertContains(response, "Внешний запрос мог завершиться на стороне провайдера")
        self.assertNotContains(response, "spotify-private-playlist-id")

    def test_library_operation_reconciliation_is_audited_without_mutating_operation(self):
        from transfer.models import AdminAuditEvent

        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="uncertain-reconciliation",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"playlist_id": "private-provider-playlist-id"},
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.grant("add_adminauditevent", AdminAuditEvent)
        self.client.force_login(self.staff)

        response = self.client.post(
            reverse(
                "admin_console_record_library_operation_reconciliation",
                args=[transfer.pk, operation.pk],
            ),
            {
                "outcome": "confirmed_present",
                "note": "Проверен целевой плейлист в аккаунте провайдера.",
            },
        )

        self.assertRedirects(
            response,
            reverse("admin_console_library_transfer_detail", args=[transfer.pk]),
        )
        operation.refresh_from_db()
        self.assertEqual(operation.status, LibraryTransferOperation.Status.UNCERTAIN)
        self.assertEqual(operation.result["playlist_id"], "private-provider-playlist-id")
        audit = AdminAuditEvent.objects.get(
            action="library.operation_reconciliation_recorded",
            target_id=str(operation.pk),
        )
        self.assertEqual(audit.actor, self.staff)
        self.assertEqual(audit.metadata["outcome"], "confirmed_present")
        self.assertEqual(audit.metadata["operation_type"], LibraryTransferOperation.Type.INITIAL_PUBLISH)
        self.assertEqual(audit.metadata["note"], "Проверен целевой плейлист в аккаунте провайдера.")
        self.assertNotIn("private-provider-playlist-id", str(audit.metadata))

    def test_library_operation_reconciliation_requires_both_permissions(self):
        from transfer.models import AdminAuditEvent

        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="uncertain-no-audit-permission",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.post(
            reverse(
                "admin_console_record_library_operation_reconciliation",
                args=[transfer.pk, operation.pk],
            ),
            {"outcome": "inconclusive", "note": "Проверка выполнена, результат неясен."},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="library.operation_reconciliation_recorded",
        ).exists())

    def test_library_operation_reconciliation_rejects_invalid_or_short_input(self):
        from transfer.models import AdminAuditEvent

        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="uncertain-invalid-reconciliation",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.grant("add_adminauditevent", AdminAuditEvent)
        self.client.force_login(self.staff)
        url = reverse(
            "admin_console_record_library_operation_reconciliation",
            args=[transfer.pk, operation.pk],
        )

        invalid_outcome = self.client.post(
            url,
            {"outcome": "resolved", "note": "Проверка завершена корректно."},
        )
        short_note = self.client.post(
            url,
            {"outcome": "inconclusive", "note": "ок"},
        )

        self.assertEqual(invalid_outcome.status_code, 302)
        self.assertEqual(short_note.status_code, 302)
        self.assertFalse(AdminAuditEvent.objects.filter(
            action="library.operation_reconciliation_recorded",
        ).exists())
        operation.refresh_from_db()
        self.assertEqual(operation.status, LibraryTransferOperation.Status.UNCERTAIN)

    def test_library_transfer_detail_shows_reconciliation_history_only_with_audit_permission(self):
        from transfer.models import AdminAuditEvent

        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="history-operation",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
        )
        AdminAuditEvent.objects.create(
            actor=self.superuser,
            action="library.operation_reconciliation_recorded",
            target_type=LibraryTransferOperation._meta.label,
            target_id=str(operation.pk),
            metadata={
                "outcome": "confirmed_present",
                "note": "Сверен состав целевого плейлиста.",
            },
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        hidden_response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )
        self.assertEqual(hidden_response.status_code, 200)
        self.assertFalse(hidden_response.context["can_view_operation_audit"])
        self.assertNotContains(hidden_response, "Сверен состав целевого плейлиста.")

        self.grant("view_adminauditevent", AdminAuditEvent)
        visible_response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )
        self.assertEqual(visible_response.status_code, 200)
        self.assertTrue(visible_response.context["can_view_operation_audit"])
        operation_context = visible_response.context["transfer_operations"][0]
        self.assertEqual(len(operation_context.reconciliation_records), 1)
        self.assertEqual(
            operation_context.reconciliation_records[0].outcome_label,
            "Изменение найдено у провайдера",
        )
        self.assertEqual(len(operation_context.recovery_timeline), 1)
        self.assertEqual(
            operation_context.recovery_timeline[0]["actor"],
            self.superuser.get_username(),
        )
        self.assertContains(visible_response, "Хронология операции и восстановления")
        self.assertContains(visible_response, "Сверен состав целевого плейлиста.")

    def test_library_transfer_detail_preserves_operation_filters_when_filtering_items(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="uncertain-op",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk]),
            {
                "operation_status": LibraryTransferOperation.Status.UNCERTAIN,
                "operation_type": LibraryTransferOperation.Type.INITIAL_PUBLISH,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="operation_status" value="uncertain"', html=False)
        self.assertContains(response, 'name="operation_type" value="initial_publish"', html=False)


    def test_admin_can_run_read_only_reconciliation_and_audit_result(self):
        from unittest.mock import patch

        from transfer.models import AdminAuditEvent

        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="spotify-playlist-id",
            status=LibraryTransfer.Status.REVIEW,
        )
        item = LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=self.playlist.tracks.get(),
            position=0,
            candidates=[{"id": "spotify-track-id", "url": "https://open.spotify.com/track/spotify-track-id"}],
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            item=item,
            operation_key=f"manual-match:{item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"candidate_id": "spotify-track-id", "playlist_id": "spotify-playlist-id"},
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.grant("add_adminauditevent", AdminAuditEvent)
        self.grant("view_adminauditevent", AdminAuditEvent)
        self.client.force_login(self.staff)

        with patch(
            "transfer.services.library_transfer_reconciliation.reconcile_uncertain_manual_match",
            return_value={
                "outcome": "confirmed_present",
                "message": "Композиция найдена у провайдера.",
            },
        ) as reconcile:
            response = self.client.post(
                reverse(
                    "admin_console_verify_library_operation_reconciliation",
                    args=[transfer.pk, operation.pk],
                )
            )

        self.assertRedirects(
            response,
            reverse("admin_console_library_transfer_detail", args=[transfer.pk]),
        )
        reconcile.assert_called_once_with(operation.pk)
        audit = AdminAuditEvent.objects.get(
            action="library.operation_reconciliation_recorded",
            target_id=str(operation.pk),
        )
        self.assertEqual(audit.metadata["outcome"], "confirmed_present")
        self.assertEqual(
            audit.metadata["verification_method"],
            "read_only_provider_snapshot",
        )

    def test_read_only_reconciliation_rejects_get_without_calling_provider(self):
        from unittest.mock import patch

        from transfer.models import AdminAuditEvent

        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="spotify-playlist-id",
            status=LibraryTransfer.Status.REVIEW,
        )
        item = LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=self.playlist.tracks.get(),
            position=0,
            candidates=[{"id": "spotify-track-id"}],
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            item=item,
            operation_key=f"manual-match:{item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"candidate_id": "spotify-track-id", "playlist_id": "spotify-playlist-id"},
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.grant("add_adminauditevent", AdminAuditEvent)
        self.grant("view_adminauditevent", AdminAuditEvent)
        self.client.force_login(self.staff)

        with patch(
            "transfer.services.library_transfer_reconciliation.reconcile_uncertain_manual_match"
        ) as reconcile:
            response = self.client.get(
                reverse(
                    "admin_console_verify_library_operation_reconciliation",
                    args=[transfer.pk, operation.pk],
                )
            )

        self.assertEqual(response.status_code, 405)
        reconcile.assert_not_called()
        self.assertFalse(
            AdminAuditEvent.objects.filter(
                action="library.operation_reconciliation_recorded",
                target_id=str(operation.pk),
            ).exists()
        )

    def test_admin_read_only_reconciliation_requires_audit_permissions(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="spotify-playlist-id",
            status=LibraryTransfer.Status.REVIEW,
        )
        item = LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=self.playlist.tracks.get(),
            position=0,
            candidates=[{"id": "spotify-track-id"}],
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            item=item,
            operation_key=f"manual-match:{item.pk}",
            operation_type=LibraryTransferOperation.Type.MANUAL_MATCH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"candidate_id": "spotify-track-id", "playlist_id": "spotify-playlist-id"},
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.post(
            reverse(
                "admin_console_verify_library_operation_reconciliation",
                args=[transfer.pk, operation.pk],
            )
        )

        self.assertEqual(response.status_code, 403)

    def test_library_transfer_detail_uses_recent_dispatch_attempt_for_queued_activity(self):
        dispatch_attempted_at = timezone.now() - timedelta(seconds=30)
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.QUEUED,
            dispatch_attempts=1,
            dispatch_attempted_at=dispatch_attempted_at,
        )
        LibraryTransfer.objects.filter(pk=transfer.pk).update(
            created_at=timezone.now() - timedelta(minutes=20),
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["stale"])
        self.assertEqual(response.context["activity_at"], dispatch_attempted_at)
        self.assertEqual(response.context["dispatch_state"], "Отправлена, ожидает подтверждения worker")
        self.assertNotEqual(response.context["activity_age_display"], "—")
        self.assertNotContains(response, "Нет активности 5+ мин")

    def test_library_transfer_detail_reports_age_of_running_activity(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.RUNNING,
            heartbeat_at=timezone.now() - timedelta(minutes=9),
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.context["activity_age_display"], "—")
        self.assertContains(response, "Не было активности")
        self.assertContains(response, "Нет активности 5+ мин")

    def test_library_transfer_detail_filters_items_by_status_and_search(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
            total=2,
        )
        track = self.playlist.tracks.get()
        LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=track,
            position=1,
            status=LibraryTransferItem.Status.PENDING,
        )
        matched_track = LibraryTrack.objects.create(
            playlist=self.playlist,
            title="Another song",
            artist="Other artist",
            external_id="another-track",
            position=2,
        )
        LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=matched_track,
            position=2,
            status=LibraryTransferItem.Status.MATCHED,
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk]),
            {"status": LibraryTransferItem.Status.MATCHED, "q": "Another"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertEqual(
            [item.source_track.title for item in response.context["page"].object_list],
            ["Another song"],
        )
        self.assertEqual(response.context["item_summary"]["pending"], 1)
        self.assertEqual(response.context["item_summary"]["matched"], 1)


    def test_library_transfer_operation_events_are_immutable(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.IN_PROGRESS,
            result={"stage": "intent_recorded"},
        )
        event = LibraryTransferOperationEvent.objects.create(
            operation=operation,
            event_type=LibraryTransferOperationEvent.Type.CREATED,
            to_status=operation.status,
            to_stage="intent_recorded",
        )

        event.to_stage = "tampered"
        with self.assertRaisesMessage(
            ValidationError,
            "Историю внешней операции нельзя изменять.",
        ):
            event.save()
        with self.assertRaisesMessage(
            ValidationError,
            "Историю внешней операции нельзя удалять вручную.",
        ):
            event.delete()

    def test_library_transfer_detail_shows_operation_transition_history(self):
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=self.playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="",
            status=LibraryTransfer.Status.REVIEW,
        )
        operation = LibraryTransferOperation.objects.create(
            transfer=transfer,
            operation_key="initial-publish",
            operation_type=LibraryTransferOperation.Type.INITIAL_PUBLISH,
            status=LibraryTransferOperation.Status.UNCERTAIN,
            result={"stage": "provider_mutation_pending", "secret": "never-render"},
        )
        LibraryTransferOperationEvent.objects.create(
            operation=operation,
            event_type=LibraryTransferOperationEvent.Type.CREATED,
            to_status=LibraryTransferOperation.Status.IN_PROGRESS,
            to_stage="intent_recorded",
        )
        LibraryTransferOperationEvent.objects.create(
            operation=operation,
            event_type=LibraryTransferOperationEvent.Type.STATUS_CHANGED,
            from_status=LibraryTransferOperation.Status.IN_PROGRESS,
            to_status=LibraryTransferOperation.Status.UNCERTAIN,
            from_stage="intent_recorded",
            to_stage="provider_mutation_pending",
        )
        self.grant("view_libraryprofile", LibraryProfile)
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("admin_console_library_transfer_detail", args=[transfer.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Хронология операции и восстановления")
        self.assertContains(response, "Выполняется — Требует сверки")
        self.assertContains(response, "Операция создана")
        self.assertNotContains(response, "never-render")
