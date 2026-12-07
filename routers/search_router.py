# Search Router для TlibWebApp с поддержкой пагинации и ограничением тяжёлых запросов
# Описание: API endpoint POST /api/search для серверного поиска в базе данных SQLite. Принимает параметры формы поиска,
#           поддерживает все поля: Шифр, ДопШифр, Маршрут, Район, Автор, РайонОбщий, Тип, КатегорияС, КатегорияПо, Год (через ГодС/ГодПо в форме), МесяцС, МесяцПо.
#           Выполняет регистронезависимый поиск с поддержкой кириллицы через пользовательскую функцию LOWER
#           (ё и е не различаются — см. services/database/connection.py).
#           Регистрирует функцию CATEGORY_INDEX для определения индекса категории по сложности в упорядоченном списке.
#           Поиск по категориям находит максимальную категорию похода и проверяет её вхождение в диапазон поиска.
#           Поддерживает пагинацию через параметры limit и offset: при их наличии возвращает страницу данных с метаданными (total, has_more).
#           Без параметров пагинации работает в обратно совместимом режиме (возвращает все результаты).
#           Пустой поиск с шифром повторяется только по шифру: если отчёт ровно один, возвращается он,
#           а остальные поля формы не учитываются (их могли оставить от прошлого поиска).
#           Шифр из одних нулей — незаполненное поле: спиннер number и ссылка ?Шифр=0 не должны
#           обнулять остальные фильтры. 00012 остаётся шифром.
#           Ограничение тяжёлых запросов: запросы без селективных фильтров проверяются через COUNT, при превышении порога
#           ставятся в очередь через HeavyQueryLimiter для ограничения параллельного выполнения.
#           Использует параметризованные запросы для защиты от SQL Injection, логирует каждый этап обработки запроса.
#           Использует StreamingResponse для корректной обработки больших JSON с кириллицей (ensure_ascii=False).
#           SQLite-операции выполняются через asyncio.to_thread() — event loop не блокируется во время запросов к БД.

import asyncio
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect
from pathlib import Path
import logging
import time
import json

# Импорт services
from services.database import build_search_query, build_shifr_query, count_search, execute_search
from services.database.search_limiter import is_light_query
from services.database.query_helpers import describe_search_form
from services.id_utils import make_norm_id

# Импорт конфигурации
from config import (
    DATABASE_PATH,
    HEAVY_QUERY_THRESHOLD,
    FILTER_MIN_LENGTH
)

# Импорт логгеров
from logging_config import app_logger, log_with_data

# Создаем роутер
router = APIRouter(prefix="/api", tags=["search"])


def _without_zero_shifr(form: dict) -> dict:
    """Убирает Шифр, если после обрезки пробелов в нём только нули.

    Одна и та же форма дальше идёт в SQL, оценку тяжести, запасной поиск и лог.
    Категория «0» и шифр с значащими цифрами (00012) не затрагиваются.
    """
    raw = form.get("Шифр")
    if raw is None:
        return form
    text = raw.strip() if isinstance(raw, str) else str(raw).strip()
    if not text or set(text) - set("0"):
        return form
    return {key: value for key, value in form.items() if key != "Шифр"}


def _annotate_hidden(results: list, app_state) -> None:
    """Проставляет строкам results["Скрыт"] = True для отчётов из app.state.hidden_reports.
    Отчёт участвует в поиске как обычно, но фронтенд по этому флагу скрывает файл (карточка-только)."""
    hidden = getattr(app_state, "hidden_reports", None)
    if not hidden:
        return
    for row in results:
        try:
            norm_id = make_norm_id(row.get("Шифр"), row.get("ДопШифр") or "")
        except (ValueError, TypeError):
            continue
        row["Скрыт"] = norm_id in hidden


async def _run_timed(fn, *args):
    """Выполняет fn в потоке и замеряет, сколько вызов ждал свободного потока и сколько шёл сам.
    По time_ms медленный SQL не отличить от поиска, стоящего в очереди пула за рендером PDF
    или сборкой ZIP, — а от этого зависит, нужен ли поиску отдельный пул.

    Returns:
        (result, wait_ms, sql_ms)
    """
    queued = time.perf_counter()

    def timed():
        started = time.perf_counter()
        result = fn(*args)
        return result, started, time.perf_counter()

    result, started, finished = await asyncio.to_thread(timed)
    return result, (started - queued) * 1000, (finished - started) * 1000


# ============================================================================
# ENDPOINT
# ============================================================================

@router.post("/search")
async def search_database(request: Request):
    """
    API для поиска в базе данных.
    Принимает параметры поиска и возвращает результаты.

    Ограничение тяжёлых запросов:
    - Запросы с селективными фильтрами (Шифр, ДопШифр, Автор и т.д.) считаются лёгкими
    - Запросы без фильтров проверяются через COUNT
    - Если COUNT > HEAVY_QUERY_THRESHOLD — запрос ставится в очередь лимитера

    SQLite-операции выполняются в asyncio.to_thread() — event loop остаётся
    свободным для обслуживания других запросов во время работы с БД.
    """
    client_ip = request.client.host if request.client else "unknown"
    start_time = time.time()
    is_heavy_query = False
    limiter = request.app.state.heavy_query_limiter

    try:
        # Получаем данные формы
        form_data = await request.form()
        # Приём тела запроса: при медленной сети клиента здесь уходят секунды, а SQL — миллисекунды
        form_ms = round((time.time() - start_time) * 1000, 2)
        form_dict = _without_zero_shifr(dict(form_data))

        log_with_data(logging.INFO, "Поиск",
                     endpoint="/api/search",
                     fields=len(form_dict),
                     form_ms=form_ms,
                     ip=client_ip)

        # Проверяем наличие БД
        db_path = Path(DATABASE_PATH)
        if not db_path.exists():
            log_with_data(logging.ERROR, "БД не найдена",
                         path=str(db_path))
            return {
                "success": False,
                "error": "База данных не найдена"
            }

        db_path_str = str(db_path)
        kategoria_list = request.app.state.kategoria_unified_list

        # Строим SQL запрос (pure Python, на event loop)
        query, params = build_search_query(
            form_dict,
            kategoria_list=kategoria_list
        )

        # Парсим пагинацию до thread-вызовов (pure Python, на event loop)
        limit: int | None = None
        offset: int = 0
        limit_raw = form_dict.get('limit')
        if limit_raw:
            try:
                limit = int(limit_raw)
                offset = int(form_dict.get('offset') or 0)
            except ValueError:
                limit = None
                offset = 0

        # Определение тяжести запроса
        # Шаг 1: Эвристика — проверяем наличие селективных фильтров
        known_total: int | None = None
        wait_ms = sql_ms = 0.0
        if not is_light_query(form_dict, FILTER_MIN_LENGTH):
            # Шаг 2: COUNT для точного определения тяжести — в потоке
            total_count, wait_ms, sql_ms = await _run_timed(
                count_search, db_path_str, kategoria_list, query, params
            )
            known_total = total_count

            if total_count > HEAVY_QUERY_THRESHOLD:
                is_heavy_query = True
                log_with_data(logging.INFO, "Heavy query detected",
                             count=total_count,
                             threshold=HEAVY_QUERY_THRESHOLD,
                             ip=client_ip)
                # Ждём слот в очереди тяжёлых запросов
                await limiter.acquire()

        try:
            # Основной запрос — в потоке
            (results, total_count), wait, sql = await _run_timed(
                execute_search,
                db_path_str, kategoria_list, query, params,
                limit, offset, known_total
            )
            wait_ms += wait
            sql_ms += sql

            # Пустая выдача — в лог то, что было заполнено: по строке запрос повторяется на копии
            # базы и находится причина нуля. Строка выдачи с результатами не меняется, кроме
            # отчёта, найденного по шифру (by_shifr): поиск по всей форме тогда тоже был пуст
            log_fields = {}
            if offset == 0 and not results:
                log_fields["filled"] = describe_search_form(form_dict)

                # Шифр, по которому есть ровно один отчёт, важнее остальных полей: показываем
                # этот отчёт. Полная выдача — часть выдачи по шифру, поэтому проверять нужно,
                # только когда она пуста
                shifr_query = build_shifr_query(form_dict)
                if shifr_query:
                    (shifr_results, _), wait, sql = await _run_timed(
                        execute_search,
                        db_path_str, kategoria_list, *shifr_query,
                        None, 0, None
                    )
                    wait_ms += wait
                    sql_ms += sql
                    if len(shifr_results) == 1:
                        results, total_count = shifr_results, 1
                        log_fields["by_shifr"] = True

            wait_ms = round(wait_ms, 2)
            sql_ms = round(sql_ms, 2)

            _annotate_hidden(results, request.app.state)

            time_ms = round((time.time() - start_time) * 1000, 2)

            if limit is not None:
                # Режим пагинации
                log_with_data(logging.INFO, "Поиск завершен (страница)",
                             results=len(results),
                             total=total_count,
                             offset=offset,
                             heavy=is_heavy_query,
                             time_ms=time_ms,
                             wait_ms=wait_ms,
                             sql_ms=sql_ms,
                             **log_fields)

                response_data = {
                    "success": True,
                    "data": results,
                    "count": len(results),
                    "total": total_count,
                    "offset": offset,
                    "limit": limit,
                    "has_more": (offset + len(results)) < total_count
                }
            else:
                # Режим без пагинации (обратная совместимость)
                log_with_data(logging.INFO, "Поиск завершен",
                             results=len(results),
                             heavy=is_heavy_query,
                             time_ms=time_ms,
                             wait_ms=wait_ms,
                             sql_ms=sql_ms,
                             **log_fields)

                response_data = {
                    "success": True,
                    "data": results,
                    "count": len(results)
                }

            # Отчёт найден запасным поиском по шифру: фронтенд пишет над карточкой, что остальные
            # условия формы не учитывались. В обычной выдаче поля нет
            if log_fields.get("by_shifr"):
                response_data["by_shifr"] = True

            async def json_generator():
                yield json.dumps(response_data, ensure_ascii=False).encode('utf-8')

            return StreamingResponse(
                json_generator(),
                media_type="application/json"
            )

        finally:
            # Освобождаем слот лимитера если был захвачен
            if is_heavy_query:
                await limiter.release()

    except ClientDisconnect:
        # Клиент закрыл соединение, пока сервер принимал тело запроса (медленная сеть,
        # уход со страницы). Это не ошибка приложения: одна INFO-строка без traceback,
        # чтобы не засорять critical.log и не отправлять администратора искать сбой.
        if is_heavy_query:
            await limiter.release()
        log_with_data(logging.INFO, "Поиск прерван: клиент закрыл соединение",
                     endpoint="/api/search",
                     ip=client_ip,
                     time_ms=round((time.time() - start_time) * 1000, 2))
        return {
            "success": False,
            "error": "Соединение закрыто клиентом"
        }

    except Exception as e:
        # Освобождаем слот при ошибке если был захвачен
        if is_heavy_query:
            await limiter.release()

        log_with_data(logging.ERROR, "Ошибка поиска",
                     endpoint="/api/search",
                     ip=client_ip,
                     error_type=type(e).__name__,
                     error=str(e))
        app_logger.error(f"Traceback: {str(e)}", exc_info=True)

        return {
            "success": False,
            "error": "Ошибка выполнения поиска"
        }
