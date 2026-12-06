import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver


class LibraryProfile(models.Model):
    """A persistent account workspace, with legacy anonymous-session support."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session_fingerprint = models.CharField(max_length=64, unique=True, db_index=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="library_profile",
    )
    display_name = models.CharField(max_length=60, default="Моя музыкальная библиотека")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.display_name


class LibraryPlaylist(models.Model):
    class Provider(models.TextChoices):
        VK = "vk", "ВКонтакте"
        SPOTIFY = "spotify", "Spotify"
        SOUNDCLOUD = "soundcloud", "SoundCloud"
        YANDEX_MUSIC = "yandex_music", "Яндекс Музыка"
        YOUTUBE_MUSIC = "youtube_music", "YouTube Music"
        APPLE_MUSIC = "apple_music", "Apple Music"
        MANUAL = "manual", "Локальная коллекция"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    profile = models.ForeignKey(LibraryProfile, on_delete=models.CASCADE, related_name="playlists")
    title = models.CharField(max_length=120)
    provider = models.CharField(max_length=24, choices=Provider.choices, default=Provider.MANUAL)
    external_url = models.URLField(max_length=2048, blank=True)
    description = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at",)

    def __str__(self):
        return self.title


class LibraryTrack(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    playlist = models.ForeignKey(LibraryPlaylist, on_delete=models.CASCADE, related_name="tracks")
    title = models.CharField(max_length=180)
    artist = models.CharField(max_length=180)
    album = models.CharField(max_length=180, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    cover_url = models.URLField(max_length=2048, blank=True)
    external_id = models.CharField(max_length=200, blank=True)
    external_url = models.URLField(max_length=2048, blank=True)
    source_provider = models.CharField(max_length=24, choices=LibraryPlaylist.Provider.choices, blank=True)
    audio_file = models.FileField(upload_to="user-audio/%Y/%m/", blank=True)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("position", "created_at")

    @property
    def duration_display(self):
        if self.duration_ms is None:
            return "—"
        total_seconds = self.duration_ms // 1000
        minutes, seconds = divmod(total_seconds, 60)
        return f"{minutes}:{seconds:02d}"

    def __str__(self):
        return f"{self.artist} — {self.title}"


class LibraryTransfer(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        RUNNING = "running", "Выполняется"
        REVIEW = "review", "Требует проверки"
        COMPLETED = "completed", "Завершён"
        FAILED = "failed", "Ошибка"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    profile = models.ForeignKey(LibraryProfile, on_delete=models.CASCADE, related_name="transfers")
    source_playlist = models.ForeignKey(LibraryPlaylist, on_delete=models.CASCADE, related_name="transfers")
    target_provider = models.CharField(max_length=24, choices=LibraryPlaylist.Provider.choices)
    target_playlist = models.ForeignKey(
        LibraryPlaylist,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="source_transfers",
    )
    provider_playlist_id = models.CharField(max_length=128)
    target_url = models.URLField(max_length=2048, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.REVIEW, db_index=True)
    stage = models.CharField(max_length=24, default="review")
    stage_detail = models.CharField(max_length=180, blank=True)
    progress = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=500, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    dispatch_attempted_at = models.DateTimeField(null=True, blank=True)
    dispatch_attempts = models.PositiveIntegerField(default=0)
    dispatch_token = models.UUIDField(null=True, blank=True, editable=False)
    total = models.PositiveIntegerField(default=0)
    matched = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.source_playlist.title} — {self.target_provider}"


class ImmutableEventQuerySet(models.QuerySet):
    """Prevent bulk ORM operations from bypassing append-only event models."""

    def update(self, **kwargs):
        raise ValidationError("Историю событий нельзя изменять массовым обновлением.")

    def delete(self):
        raise ValidationError("Историю событий нельзя удалять массово.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Историю событий нельзя изменять массовым обновлением.")


class ImmutableEventManager(models.Manager.from_queryset(ImmutableEventQuerySet)):
    """Manager that preserves append-only semantics for event journals."""


class LibraryTransferEvent(models.Model):
    objects = ImmutableEventManager()

    class Type(models.TextChoices):
        QUEUED = "queued", "Поставлен в очередь"
        DISPATCH_FAILED = "dispatch_failed", "Не удалось отправить в очередь"
        STARTED = "started", "Обработка начата"
        STAGE_CHANGED = "stage_changed", "Этап изменён"
        REVIEW_REQUIRED = "review_required", "Требуется ручная проверка"
        COMPLETED = "completed", "Перенос завершён"
        FAILED = "failed", "Ошибка переноса"
        TRACK_MATCHED = "track_matched", "Трек сопоставлен"
        TRACK_SKIPPED = "track_skipped", "Трек пропущен"

    id = models.BigAutoField(
        auto_created=True,
        primary_key=True,
        serialize=False,
        verbose_name="ID",
    )
    transfer = models.ForeignKey(
        LibraryTransfer,
        on_delete=models.CASCADE,
        related_name="events",
    )
    event_type = models.CharField(max_length=24, choices=Type.choices)
    from_status = models.CharField(max_length=16, blank=True)
    to_status = models.CharField(max_length=16, blank=True)
    stage = models.CharField(max_length=24, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
        indexes = [
            models.Index(fields=("transfer", "created_at"), name="lib_transfer_event_time_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Историю переноса нельзя изменять.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Историю переноса нельзя удалять вручную.")

    @property
    def stage_display(self):
        return {
            "queued": "В очереди",
            "dispatch_failed": "Ошибка отправки в очередь",
            "preparing": "Подготовка",
            "matching": "Сопоставление",
            "uploading": "Загрузка",
            "publishing": "Публикация",
            "review": "Ручная проверка",
            "completed": "Завершён",
            "failed": "Ошибка",
        }.get(self.stage, self.stage or "—")


class LibraryTransferItem(models.Model):
    class Status(models.TextChoices):
        MATCHING = "matching", "Ищем совпадение"
        FOUND = "found", "Совпадение найдено"
        PENDING = "pending", "Требует сопоставления"
        MATCHED = "matched", "Добавлен"
        SKIPPED = "skipped", "Пропущен"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    transfer = models.ForeignKey(LibraryTransfer, on_delete=models.CASCADE, related_name="items")
    source_track = models.ForeignKey(LibraryTrack, on_delete=models.CASCADE, related_name="transfer_items")
    position = models.PositiveIntegerField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    candidates = models.JSONField(default=list, blank=True)
    target_external_id = models.CharField(max_length=200, blank=True)
    target_url = models.URLField(max_length=2048, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("position",)
        constraints = [
            models.UniqueConstraint(
                fields=("transfer", "source_track"),
                name="unique_source_track_per_library_transfer",
            ),
        ]


@receiver(post_delete, sender=LibraryTrack)
def remove_unreferenced_audio_file(sender, instance, **kwargs):
    if instance.audio_file and not sender.objects.filter(audio_file=instance.audio_file.name).exists():
        instance.audio_file.storage.delete(instance.audio_file.name)


class LibraryTransferOperation(models.Model):
    """Durable journal for provider mutations that must never be replayed blindly."""

    class Type(models.TextChoices):
        INITIAL_PUBLISH = "initial_publish", "Первичная публикация плейлиста"
        MANUAL_MATCH = "manual_match", "Ручное добавление трека"

    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "Выполняется"
        SUCCEEDED = "succeeded", "Подтверждено"
        UNCERTAIN = "uncertain", "Требует сверки"

    id = models.BigAutoField(
        auto_created=True,
        primary_key=True,
        serialize=False,
        verbose_name="ID",
    )
    transfer = models.ForeignKey(
        LibraryTransfer,
        on_delete=models.CASCADE,
        related_name="operations",
    )
    item = models.ForeignKey(
        LibraryTransferItem,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="operations",
    )
    operation_key = models.CharField(max_length=64)
    operation_type = models.CharField(max_length=32, choices=Type.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.IN_PROGRESS)
    result = models.JSONField(default=dict, blank=True)
    error_message = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=("transfer", "operation_key"),
                name="unique_library_transfer_operation_key",
            ),
        ]
        indexes = [
            models.Index(
                fields=("transfer", "status"),
                name="lib_xfer_op_status_idx",
            ),
        ]


class LibraryTransferOperationEvent(models.Model):
    objects = ImmutableEventManager()

    """Immutable, non-sensitive history of external-operation state transitions."""

    class Type(models.TextChoices):
        CREATED = "created", "Операция создана"
        STATUS_CHANGED = "status_changed", "Статус изменён"
        STAGE_CHANGED = "stage_changed", "Этап изменён"

    id = models.BigAutoField(
        auto_created=True,
        primary_key=True,
        serialize=False,
        verbose_name="ID",
    )
    operation = models.ForeignKey(
        LibraryTransferOperation,
        on_delete=models.CASCADE,
        related_name="events",
    )
    event_type = models.CharField(max_length=24, choices=Type.choices)
    from_status = models.CharField(max_length=16, blank=True)
    to_status = models.CharField(max_length=16, blank=True)
    from_stage = models.CharField(max_length=48, blank=True)
    to_stage = models.CharField(max_length=48, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
        indexes = [
            models.Index(
                fields=("operation", "created_at"),
                name="lib_xfer_op_event_time_idx",
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Историю внешней операции нельзя изменять.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Историю внешней операции нельзя удалять вручную.")

    @property
    def from_status_display(self):
        return dict(LibraryTransferOperation.Status.choices).get(
            self.from_status, self.from_status or "—"
        )

    @property
    def to_status_display(self):
        return dict(LibraryTransferOperation.Status.choices).get(
            self.to_status, self.to_status or "—"
        )
