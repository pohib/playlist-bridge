from __future__ import annotations

import json

import pytest

from scripts.security.cleanup_lab09_upload import cleanup_upload


def _write_response(path, stored_name):
    path.write_text(json.dumps({"stored_name": stored_name}), encoding="utf-8")


def test_cleanup_removes_only_the_exact_lab09_upload(tmp_path):
    media = tmp_path / "media"
    uploads = media / "lab_uploads"
    uploads.mkdir(parents=True)
    name = "a" * 32 + "_proof.exe.mp3"
    target = uploads / name
    unrelated = uploads / "keep-me.mp3"
    target.write_bytes(b"DAST fixture")
    unrelated.write_bytes(b"unrelated")
    response = tmp_path / "upload.json"
    _write_response(response, f"lab_uploads/{name}")

    assert cleanup_upload(response, media) is True
    assert not target.exists()
    assert unrelated.read_bytes() == b"unrelated"


def test_cleanup_rejects_malformed_or_unexpected_storage_keys(tmp_path):
    media = tmp_path / "media"
    (media / "lab_uploads").mkdir(parents=True)
    response = tmp_path / "upload.json"
    _write_response(response, "../keep-me.mp3")

    assert cleanup_upload(response, media) is False


def test_cleanup_does_not_follow_symlinked_upload_directory(tmp_path):
    media = tmp_path / "media"
    outside = tmp_path / "outside"
    media.mkdir()
    outside.mkdir()
    name = "b" * 32 + "_proof.exe.mp3"
    target = outside / name
    target.write_bytes(b"must remain")
    try:
        (media / "lab_uploads").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")
    response = tmp_path / "upload.json"
    _write_response(response, f"lab_uploads/{name}")

    assert cleanup_upload(response, media) is False
    assert target.read_bytes() == b"must remain"


def test_cleanup_does_not_follow_symlinked_target_file(tmp_path):
    media = tmp_path / "media"
    uploads = media / "lab_uploads"
    uploads.mkdir(parents=True)
    name = "c" * 32 + "_proof.exe.mp3"
    unrelated = uploads / "unrelated.mp3"
    unrelated.write_bytes(b"must remain")
    try:
        (uploads / name).symlink_to(unrelated)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")
    response = tmp_path / "upload.json"
    _write_response(response, f"lab_uploads/{name}")

    assert cleanup_upload(response, media) is False
    assert unrelated.read_bytes() == b"must remain"

def test_cleanup_does_not_follow_symlinked_media_root(tmp_path):
    actual_media = tmp_path / "actual-media"
    uploads = actual_media / "lab_uploads"
    uploads.mkdir(parents=True)
    name = "d" * 32 + "_proof.exe.mp3"
    target = uploads / name
    target.write_bytes(b"must remain")
    media_link = tmp_path / "media"
    try:
        media_link.symlink_to(actual_media, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")
    response = tmp_path / "upload.json"
    _write_response(response, f"lab_uploads/{name}")

    assert cleanup_upload(response, media_link) is False
    assert target.read_bytes() == b"must remain"


def test_cleanup_removes_baseline_mp3_and_double_extension_upload(tmp_path):
    media = tmp_path / "media"
    uploads = media / "lab_uploads"
    uploads.mkdir(parents=True)
    baseline_name = "e" * 32 + "_baseline.mp3"
    probe_name = "f" * 32 + "_proof.exe.mp3"
    baseline = uploads / baseline_name
    probe = uploads / probe_name
    baseline.write_bytes(b"ID3" + b"synthetic baseline")
    probe.write_bytes(b"MZmarker")
    baseline_response = tmp_path / "baseline.json"
    probe_response = tmp_path / "probe.json"
    _write_response(baseline_response, f"lab_uploads/{baseline_name}")
    _write_response(probe_response, f"lab_uploads/{probe_name}")

    assert cleanup_upload(baseline_response, media) is True
    assert cleanup_upload(probe_response, media) is True
    assert not baseline.exists()
    assert not probe.exists()
