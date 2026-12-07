# Сервис сбора операционного статуса для панели администратора.
# Описание: Функции сбора данных о здоровье системы, дисках, динамике пополнения,
#           трафике и событиях безопасности. Вызываются из admin_router.
#           Принимают app_state (Starlette State) вместо Request — сервис свободен от FastAPI.

import os
import re
import shutil
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

from config import (
    BACKUP_DIRECTORY,
    CACHE_DIRECTORY,
    DATABASE_NEW_FILE,
    DATABASE_PATH,
    DATABASE_TABLE_NAME,
    DATA_DIRECTORY,
    DISK_FREE_CRIT_GB,
    DISK_FREE_WARN_GB,
    LOG_DIRECTORY,
    LOG_FILE_CRITICAL,
    MAX_CACHE_SIZE,
    PCLOUD_SYNC_OK_FILENAME,
    PCLOUD_SYNC_STALE_HOURS,
    REINDEX_TRIGGER_PREFIX,
    STATE_DB_WATCHER_TASK,
    STATE_FILE_WATCHER_TASK,
    STATE_STARTED_AT,
    UPLOAD_DIRECTORY,
    UPLOAD_DONE_DIRECTORY,
    UPLOAD_ERROR_DIRECTORY,
    UPLOAD_GO_DIRECTORY,
    UPLOAD_PAUSE_DIRECTORY,
    UPLOAD_PROCESSING_DIRECTORY,
    UPLOAD_STAGING_DIRECTORY,
)
from services.database import open_tlib_db
from services.upload.upload_io import disk_free_level
from logging_config import app_logger, parse_logfmt_fields


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _dir_size_bytes(path: Path, exclude: Path | None = None) -> int:
    """Не относит файлы отдельно смонтированного 10_up к размеру родительского тома."""
    total = 0
    for root, dirs, files in os.walk(path):
        root = Path(root)
        if exclude is not None and root == exclude.parent and exclude.name in dirs:
            dirs.remove(exclude.name)
        for name in files:
            try:
                total += (root / name).stat().st_size
            except OSError:
                pass
    return total


def _device_id(path: Path) -> int | None:
    try:
        return path.stat().st_dev
    except OSError:
        return None


def _find_mountpoint(path: Path) -> str:
    """Возвращает точку монтирования для пути (поднимается по родителям)."""
    p = path.resolve()
    while not os.path.ismount(str(p)):
        parent = p.parent
        if parent == p:
            break
        p = parent
    return str(p)


# Регулярка для извлечения timestamp из строк critical.log
_LOG_TIMESTAMP_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})')


# ---------------------------------------------------------------------------
# Сбор данных
# ---------------------------------------------------------------------------

def collect_pcloud_sync() -> dict | None:
    """
    Статус зеркала data/ в pCloud по файлу-метке (LOG_DIRECTORY/PCLOUD_SYNC_OK_FILENAME).

    Метку обновляет внешняя systemd-служба (ExecStartPost=touch) после каждого
    успешного rclone sync — см. doc/DEPLOY.md. Синхронизация в код
    приложения не встроена, файла может не быть по двум причинам:
      - зеркало не настроено на этом сервере (штатно для развёртывания без pCloud);
      - синхронизация настроена, но ни разу не завершилась успешно.
    В обоих случаях возвращаем None — отличать эти причины не нужно, администратор
    сам знает, настраивал ли он pCloud.
    """
    marker_path = Path(LOG_DIRECTORY) / PCLOUD_SYNC_OK_FILENAME
    try:
        if not marker_path.exists():
            return None
        mtime = datetime.fromtimestamp(marker_path.stat().st_mtime, tz=timezone.utc)
    except Exception as e:
        app_logger.error(f"[admin] Ошибка чтения метки pcloud_sync: {e}")
        return None

    age_seconds = (datetime.now(timezone.utc) - mtime).total_seconds()
    return {
        "last_ok": mtime.isoformat(),
        "age_minutes": max(0, round(age_seconds / 60)),
        "stale": age_seconds > PCLOUD_SYNC_STALE_HOURS * 3600,
    }


def collect_health(app_state) -> dict:
    """Раздел 1: здоровье системы — только индикаторы."""
    result: dict = {}

    # БД доступна
    db_path = Path(DATABASE_PATH)
    db_ok = False
    if db_path.exists():
        try:
            conn = open_tlib_db(row_factory=False)
            conn.execute("SELECT 1")
            conn.close()
            db_ok = True
        except Exception:
            pass
    result["db_accessible"] = db_ok

    # Директория data доступна
    data_path = Path(DATA_DIRECTORY)
    result["data_dir_accessible"] = data_path.exists() and data_path.is_dir()

    # Фоновые задачи
    def _task_running(attr: str) -> bool:
        try:
            task = getattr(app_state, attr, None)
            return task is not None and not task.done()
        except Exception:
            return False

    result["db_watcher_running"] = _task_running(STATE_DB_WATCHER_TASK)
    result["file_watcher_running"] = _task_running(STATE_FILE_WATCHER_TASK)

    # Пауза обработки
    result["processing_paused"] = Path(UPLOAD_PAUSE_DIRECTORY).exists()

    # Зеркало data/ в pCloud (внешняя служба, необязательная фича — не влияет на overall)
    result["pcloud_sync"] = collect_pcloud_sync()

    # Uptime
    started_at = getattr(app_state, STATE_STARTED_AT, None)
    result["started_at"] = started_at
    if started_at:
        try:
            started_dt = datetime.fromisoformat(started_at)
            result["uptime_seconds"] = int((datetime.now(timezone.utc) - started_dt).total_seconds())
        except Exception:
            result["uptime_seconds"] = None
    else:
        result["uptime_seconds"] = None

    # Общий статус
    if not db_ok:
        result["overall"] = "unhealthy"
    elif not result["db_watcher_running"] or not result["file_watcher_running"]:
        result["overall"] = "degraded"
    else:
        result["overall"] = "healthy"

    return result


def collect_disks() -> dict:
    """Раздел 2: состояние дисков с группировкой директорий по физическому диску."""

    # Список отслеживаемых директорий: (метка, путь)
    # data.db — директория, в которой лежит tlib.db
    db_dir = DATABASE_PATH.rsplit("/", 1)[0] if "/" in DATABASE_PATH else "data.db"
    monitored = [
        ("data.db",    db_dir),
        ("data.up",    UPLOAD_DIRECTORY),
        ("data.new",   UPLOAD_DONE_DIRECTORY),
        ("data.old",   BACKUP_DIRECTORY),
        ("data.cache", CACHE_DIRECTORY),
        ("logs",       LOG_DIRECTORY),
        ("data",       DATA_DIRECTORY),
    ]

    by_dev = defaultdict(list)
    for label, raw_path in monitored:
        p = Path(raw_path)
        dev_id = _device_id(p)
        by_dev[dev_id if dev_id is not None else _device_id(p.parent)].append((label, p))

    staging = Path(UPLOAD_STAGING_DIRECTORY)
    upload_dev = _device_id(staging)
    if upload_dev is not None and ("data.up", Path(UPLOAD_DIRECTORY)) not in by_dev[upload_dev]:
        by_dev[upload_dev].append((staging.name, staging))

    disks = []
    for dev_id, dirs in by_dev.items():
        is_upload = upload_dev is not None and dev_id == upload_dev
        # На томе приёма измеряем тот же путь, который проверяет загрузчик.
        sample_path = staging if is_upload else next((p for _, p in dirs if p.exists()), dirs[0][1])

        try:
            usage = shutil.disk_usage(sample_path)
            total_bytes = usage.total
            used_bytes = usage.used
            free_bytes = usage.free
            used_pct = round(used_bytes / total_bytes * 100) if total_bytes else 0
            free_pct = round(free_bytes / total_bytes * 100) if total_bytes else 0
        except Exception:
            total_bytes = used_bytes = free_bytes = 0
            used_pct = 0
            free_pct = 0

        mountpoint = _find_mountpoint(sample_path)

        # Размер каждой директории
        dir_rows = []
        for label, p in dirs:
            exists = p.exists()
            exclude = staging if label == "data.up" and upload_dev is not None and not is_upload else None
            size_bytes = _dir_size_bytes(p, exclude) if exists else 0

            pct = round(size_bytes / total_bytes * 100) if total_bytes else 0
            dir_rows.append({
                "name": label,
                "path": str(p.resolve()),
                "size_mb": round(size_bytes / (1024 * 1024)),
                "size_bytes": size_bytes,
                "pct": pct,
                "exists": exists,
                "cache_limit_mb": round(MAX_CACHE_SIZE / (1024 * 1024)) if label == "data.cache" else None,
            })

        disks.append({
            "mountpoint": mountpoint,
            "is_upload": is_upload,
            "total_gb": round(total_bytes / (1024 ** 3)),
            "used_gb": round(used_bytes / (1024 ** 3)),
            "free_gb": round(free_bytes / (1024 ** 3), 1) if total_bytes else None,
            "free_level": disk_free_level(free_bytes) if total_bytes else None,
            "used_pct": used_pct,
            "free_pct": free_pct,
            "dirs": dir_rows,
        })

    return {
        "disks": disks,
        "free_warn_gb": DISK_FREE_WARN_GB,
        "free_crit_gb": DISK_FREE_CRIT_GB,
    }


def collect_growth() -> dict:
    """Раздел 3: динамика пополнения — объединяет бывшую database + growth."""
    result: dict = {}

    # Подсчёт файлов в data/
    data_dir = Path(DATA_DIRECTORY)
    if data_dir.exists():
        result["fs_json_count"] = sum(1 for p in data_dir.iterdir() if p.suffix.lower() == '.json')
        result["fs_archive_count"] = sum(1 for p in data_dir.iterdir() if p.suffix.lower() in ('.zip', '.pdf'))
    else:
        result["fs_json_count"] = 0
        result["fs_archive_count"] = 0

    # Файлы в очереди (только data.up/20_go/ — реальная точка входа pipeline)
    go_dir = Path(UPLOAD_GO_DIRECTORY)
    queue_count = sum(1 for p in go_dir.iterdir() if p.is_file()) if go_dir.exists() else 0
    result["queue_files"] = queue_count

    error_dir = Path(UPLOAD_ERROR_DIRECTORY)
    result["error_files"] = sum(1 for p in error_dir.iterdir() if p.is_file()) if error_dir.exists() else 0

    processing_dir = Path(UPLOAD_PROCESSING_DIRECTORY)
    result["processing_files"] = (
        sum(1 for p in processing_dir.iterdir() if p.is_file())
        if processing_dir.exists() else 0
    )

    done_dir = Path(UPLOAD_DONE_DIRECTORY)
    result["done_files"] = sum(1 for p in done_dir.iterdir() if p.is_file()) if done_dir.exists() else 0

    # SQL
    now_utc = datetime.now(timezone.utc)
    periods = {
        "added_24h": now_utc - timedelta(hours=24),
        "added_7d":  now_utc - timedelta(days=7),
        "added_30d": now_utc - timedelta(days=30),
    }

    try:
        conn = open_tlib_db()
        cur = conn.cursor()

        for key, since_dt in periods.items():
            cur.execute(
                f"SELECT COUNT(*) FROM {DATABASE_TABLE_NAME} WHERE ДатаВремяЗагрузки > ?",
                (since_dt.isoformat(),)
            )
            row = cur.fetchone()
            result[key] = row[0] if row else 0

        cur.execute(f"SELECT COUNT(*) FROM {DATABASE_TABLE_NAME}")
        result["db_total_count"] = cur.fetchone()[0]

        cur.execute(f"SELECT COUNT(*) FROM {DATABASE_TABLE_NAME} WHERE РазмерАрхива > 0")
        result["db_with_archive_count"] = cur.fetchone()[0]

        cur.execute(f"SELECT SUM(РазмерАрхива) FROM {DATABASE_TABLE_NAME}")
        row = cur.fetchone()
        result["total_archives_size_gb"] = round((row[0] or 0) / (1024 ** 3))

        cur.execute(
            f"SELECT COUNT(*) FROM {DATABASE_TABLE_NAME} WHERE РазмерАрхива = 0 OR РазмерАрхива IS NULL"
        )
        row = cur.fetchone()
        result["no_file_count"] = row[0] if row else 0

        cur.execute(
            f"SELECT Шифр, ДопШифр, Маршрут, Автор, ДатаВремяЗагрузки "
            f"FROM {DATABASE_TABLE_NAME} "
            f"ORDER BY ДатаВремяЗагрузки DESC LIMIT 10"
        )
        result["recent_reports"] = [
            {
                "id": r["Шифр"],
                "dop": r["ДопШифр"],
                "route": r["Маршрут"],
                "author": r["Автор"],
                "uploaded_at": r["ДатаВремяЗагрузки"],
            }
            for r in cur.fetchall()
        ]

        conn.close()
    except Exception as e:
        app_logger.error(f"[admin] Ошибка SQL в growth: {e}")
        for key in ("added_24h", "added_7d", "added_30d", "total_archives_size_gb", "no_file_count",
                    "db_total_count", "db_with_archive_count"):
            result.setdefault(key, None)
        result.setdefault("recent_reports", [])
        result["error"] = str(e)

    return result


def collect_traffic(app_state) -> dict:
    """Раздел 5: статистика посещений — читает из StatsCollector."""
    collector = getattr(app_state, "stats_collector", None)
    if collector is None:
        return {}
    try:
        return collector.query()
    except Exception as e:
        app_logger.error(f"[admin] Ошибка сбора traffic stats: {e}")
        return {}


def collect_security() -> dict:
    """Раздел 4: события безопасности за последние 24 часа."""
    log_path = Path(LOG_DIRECTORY) / LOG_FILE_CRITICAL
    if not log_path.exists():
        return {"total_events": 0, "by_type": {}, "top_ips": []}

    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    type_counts: Counter = Counter()
    ip_counts: Counter = Counter()
    total = 0

    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if "category=SECURITY" not in line:
                    continue
                ts_match = _LOG_TIMESTAMP_RE.match(line)
                if not ts_match:
                    continue
                try:
                    ts = datetime.strptime(ts_match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                if ts < cutoff:
                    continue

                kv = parse_logfmt_fields(line)
                event_type = kv.get("event_type", "UNKNOWN")
                ip = kv.get("ip", "")
                threat_level = kv.get("threat_level", "")

                type_counts[event_type] += 1
                total += 1

                if threat_level in ("HIGH", "MEDIUM") and ip and ip != "SYSTEM":
                    ip_counts[ip] += 1

    except Exception as e:
        app_logger.error(f"[admin] Ошибка парсинга critical.log: {e}")
        return {"total_events": 0, "by_type": {}, "top_ips": [], "error": str(e)}

    return {
        "total_events": total,
        "by_type": dict(type_counts),
        "top_ips": [{"ip": ip, "count": cnt} for ip, cnt in ip_counts.most_common(5)],
    }


def _newest_reindex_trigger(directory: Path) -> Path | None:
    """Самый новый файл reindex.* в каталоге. .err не учитывается: он пишется в момент сбоя."""
    if not directory.is_dir():
        return None
    newest: Path | None = None
    newest_mtime = -1.0
    for f in directory.iterdir():
        if not f.is_file() or f.suffix.lower() == ".err":
            continue
        if f.stem.lower() != REINDEX_TRIGGER_PREFIX:
            continue
        mtime = f.stat().st_mtime
        if mtime >= newest_mtime:
            newest = f
            newest_mtime = mtime
    return newest


def _reindex_started_at(trigger: Path) -> str:
    """Время запуска — mtime триггера: touch при создании, shutil.move его сохраняет."""
    return datetime.fromtimestamp(trigger.stat().st_mtime, tz=timezone.utc).isoformat()


def collect_reindex() -> dict:
    """
    Состояние реиндексации по расположению триггера reindex.*.

    Очередь и обработка важнее итога. Итог — самый новый триггер из 40_error и data.new.
    Для data.new «done» только если живая tlib.db собрана не раньше запуска:
    файл базы меняется только заменой целиком.
    """
    queued = _newest_reindex_trigger(Path(UPLOAD_GO_DIRECTORY))
    if queued is not None:
        return {"status": "queued", "started_at": _reindex_started_at(queued)}

    processing = _newest_reindex_trigger(Path(UPLOAD_PROCESSING_DIRECTORY))
    if processing is not None:
        return {"status": "processing", "started_at": _reindex_started_at(processing)}

    error_trigger = _newest_reindex_trigger(Path(UPLOAD_ERROR_DIRECTORY))
    done_trigger = _newest_reindex_trigger(Path(UPLOAD_DONE_DIRECTORY))
    error_mtime = error_trigger.stat().st_mtime if error_trigger is not None else -1.0
    done_mtime = done_trigger.stat().st_mtime if done_trigger is not None else -1.0

    if error_trigger is None and done_trigger is None:
        return {"status": "none", "started_at": None}

    if error_trigger is not None and error_mtime >= done_mtime:
        return {"status": "error", "started_at": _reindex_started_at(error_trigger)}

    started_at = _reindex_started_at(done_trigger)
    pending_db = Path(DATABASE_PATH).parent / DATABASE_NEW_FILE
    if pending_db.is_file():
        return {"status": "processing", "started_at": started_at}

    live_db = Path(DATABASE_PATH)
    if not live_db.is_file() or live_db.stat().st_mtime < done_mtime:
        return {"status": "error", "started_at": started_at}

    return {"status": "done", "started_at": started_at}


def collect_status(app_state) -> dict:
    """Полный статус системы для /api/admin/status."""
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "health":   collect_health(app_state),
        "security": collect_security(),
        "disks":    collect_disks(),
        "growth":   collect_growth(),
        "traffic":  collect_traffic(app_state),
        "reindex":  collect_reindex(),
    }
