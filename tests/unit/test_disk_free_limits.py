# Unit tests: абсолютные пороги свободного места
# Описание: Приём отчёта и срочное письмо смотрят на свободные байты.
#           Высокий процент заполнения при десятках свободных гигабайт ничего не блокирует.
#           Между упредительным и критическим порогом загрузки идут, а дайджест предупреждает.

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from config import DISK_FREE_CRIT_GB, DISK_FREE_WARN_GB
from services.admin import status_service
from services.alerts import digest
from services.upload.upload_io import disk_allows_upload

GB = 1024 ** 3


def _disk(free, total=100 * GB):
    return SimpleNamespace(total=total, used=total - free, free=free)


@pytest.mark.parametrize(("free", "expected"), [
    (80 * GB, "ok"),  # На терабайтном томе занято больше 90%.
    (DISK_FREE_WARN_GB * GB, "ok"),
    (DISK_FREE_WARN_GB * GB - 1, "warning"),
    (DISK_FREE_CRIT_GB * GB, "warning"),
    (DISK_FREE_CRIT_GB * GB - 1, "critical"),
])
def test_shared_volume_boundaries(monkeypatch, tmp_path, free, expected):
    monkeypatch.chdir(tmp_path)
    staging = tmp_path / "data.up" / "10_up"
    staging.mkdir(parents=True)
    monkeypatch.setattr(digest, "UPLOAD_STAGING_DIRECTORY", staging)
    monkeypatch.setattr(digest, "DATA_DIRECTORY", tmp_path)
    monkeypatch.setattr(status_service, "UPLOAD_DIRECTORY", str(staging.parent))
    monkeypatch.setattr(status_service, "UPLOAD_STAGING_DIRECTORY", str(staging))
    monkeypatch.setattr("shutil.disk_usage", lambda path: _disk(free, total=1000 * GB))
    alert = Mock()
    monkeypatch.setattr(digest, "send_admin_alert", alert)

    allowed, info = disk_allows_upload(staging)
    assert allowed == (expected != "critical")
    assert info["reason"] == ("disk_reserve" if not allowed else None)
    admin = status_service.collect_disks()
    assert admin["free_warn_gb"] == DISK_FREE_WARN_GB
    assert admin["free_crit_gb"] == DISK_FREE_CRIT_GB
    disk, = admin["disks"]
    assert disk["is_upload"]
    assert "data.up" in {r["name"] for r in disk["dirs"]}
    assert "10_up" not in {r["name"] for r in disk["dirs"]}
    assert disk["free_level"] == expected

    warnings = list(digest._disk_warnings())
    assert [level for level, _ in warnings] == ([] if expected == "ok" else [expected])
    assert digest._collect_attention_items([]) == [f"- {message}" for _, message in warnings]
    digest._check_disk_and_alert()
    if expected == "critical":
        alert.assert_called_once_with("DISK_LOW", disk_status=warnings[0][1])
        assert "Приём отчётов остановлен" in warnings[0][1]
    else:
        alert.assert_not_called()


@pytest.mark.parametrize(("stage_free", "data_free"), [(12, 3), (3, 12), (3, 2)])
def test_separate_volumes(monkeypatch, stage_free, data_free):
    staging, data = "staging", "library"
    monkeypatch.setattr(digest, "UPLOAD_STAGING_DIRECTORY", staging)
    monkeypatch.setattr(digest, "DATA_DIRECTORY", data)
    # Разные st_dev без монтирования второго тома в тестовой среде.
    monkeypatch.setattr(digest, "Path", lambda path: Mock(stat=lambda: SimpleNamespace(st_dev=path)))
    free = {staging: stage_free, data: data_free}
    monkeypatch.setattr("shutil.disk_usage", lambda path: _disk(free[path] * GB))
    alert = Mock()
    monkeypatch.setattr(digest, "send_admin_alert", alert)

    digest._check_disk_and_alert()
    alert.assert_called_once()
    message = alert.call_args.kwargs["disk_status"]
    assert (staging in message) == (stage_free < DISK_FREE_CRIT_GB)
    assert (data in message) == (data_free < DISK_FREE_CRIT_GB)
    assert ("Приём отчётов остановлен" in message) == (stage_free < DISK_FREE_CRIT_GB)


def test_missing_staging_does_not_hide_low_library_disk(monkeypatch, tmp_path):
    monkeypatch.setattr(digest, "UPLOAD_STAGING_DIRECTORY", tmp_path / "missing")
    monkeypatch.setattr(digest, "DATA_DIRECTORY", tmp_path)
    monkeypatch.setattr("shutil.disk_usage", lambda path: _disk(GB))
    (level, message), = digest._disk_warnings()
    assert level == "critical" and str(tmp_path) in message
    assert "остановлен" not in message


@pytest.mark.parametrize("unavailable", [False, True])
def test_admin_shows_separately_mounted_staging(monkeypatch, tmp_path, unavailable):
    monkeypatch.chdir(tmp_path)
    staging = tmp_path / "data.up" / "10_up"
    staging.mkdir(parents=True)
    (staging / "report").write_bytes(b"report")
    (staging.parent / "queue").write_bytes(b"queue")
    monkeypatch.setattr(status_service, "UPLOAD_DIRECTORY", str(staging.parent))
    monkeypatch.setattr(status_service, "UPLOAD_STAGING_DIRECTORY", str(staging))
    monkeypatch.setattr(status_service, "_device_id", lambda p: 2 if p == staging else 1)

    def usage(path):
        if path == staging and unavailable:
            raise OSError("Том недоступен")
        return _disk(round(3.9 * GB) if path == staging else 80 * GB)

    monkeypatch.setattr("shutil.disk_usage", usage)
    disks = status_service.collect_disks()["disks"]
    assert len(disks) == 2
    upload, = [d for d in disks if d["is_upload"]]
    parent, = [d for d in disks if not d["is_upload"]]
    assert parent["free_level"] == "ok"
    assert upload["free_level"] == (None if unavailable else "critical")
    assert upload["free_gb"] == (None if unavailable else 3.9)
    assert upload["dirs"][0]["size_bytes"] == len(b"report")
    assert next(r["size_bytes"] for r in parent["dirs"] if r["name"] == "data.up") == len(b"queue")
