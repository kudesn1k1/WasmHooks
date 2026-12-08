# sdk/python

Python SDK WasmHooks (`wasmhooks`): клиент приложения оператора для вызова хука тенанта. Один вызов с дедлайном и значением по умолчанию. SDK сам повторяет запрос, когда это безопасно, и возвращает типизированный исход. Политика отказа живёт в точке вызова: значение по умолчанию передаёт оператор (решение 6 основного спека).

- Владелец: backend, Python (см. `docs/TEAM.md`).
- Потребляет: `api/invoke.openapi.yaml` (публичный Invoke API data plane). В control plane SDK не ходит.
- Зависимость одна: `httpx`. Клиент асинхронный.

## Установка

Публикации в PyPI пока нет (MVP). В монорепо — зависимость по пути, как в `demo-shop/pyproject.toml`:

```toml
[project]
dependencies = ["wasmhooks"]

[tool.uv.sources]
wasmhooks = { path = "../sdk/python" }
```

Снаружи — прямо из репозитория:

```bash
pip install "git+https://github.com/kudesn1k1/WasmHooks.git#subdirectory=sdk/python"
```

## Использование

```python
from wasmhooks import HookClient, Outcome

async with HookClient("http://dataplane:8080", api_key="whk_...") as hooks:
    res = await hooks.invoke(
        "checkout.discount",
        tenant_id="merchant-a",
        payload={"cart_total": 1550.0, "customer": {"id": "c-1", "lifetime_spend": 2400.0}},
        deadline_ms=200,
        default={"discount_percent": 0, "reason": "default"},
        idempotency_key="order-123",  # необязательно: основа ключей эффектов
    )

discount = res.value["discount_percent"]  # результат скрипта при ok, иначе default
if res.fallback:
    log.info("discount by default: %s %s", res.outcome, res.error)
```

`HookClient` держит пул соединений: создайте один на приложение и закройте при остановке (`await hooks.aclose()` или `async with`).

## Публичный API

```python
class HookClient:
    def __init__(
        self,
        base_url: str,  # публичный адрес data plane, например http://dataplane:8080
        api_key: str,  # ключ установки whk_...
        *,
        raise_on_misuse: bool = False,  # True: ошибки оператора (400/401/404/413) — исключение
        retry_base_ms: int = 10,  # база экспоненциального бэкоффа повторов, не меньше 1
        transport: httpx.AsyncBaseTransport | None = None,  # для тестов
    ) -> None: ...

    async def invoke(
        self,
        hook: str,
        *,
        tenant_id: str,
        payload: Mapping[str, Any],
        deadline_ms: int,
        default: T,
        idempotency_key: str | None = None,
    ) -> InvokeResult[T]: ...

    async def aclose(self) -> None: ...


class Outcome(StrEnum):
    OK, NO_HANDLER, TIMEOUT, HANDLER_ERROR, QUOTA_EXCEEDED, UNAVAILABLE  # исходы Invoke
    ERROR  # исхода нет: сеть, дедлайн, ошибка оператора, ответ не по контракту


@dataclass(frozen=True)
class InvokeResult(Generic[T]):
    value: dict[str, Any] | T  # result скрипта при ok, иначе default
    outcome: Outcome
    fallback: bool  # True — вернули default
    error: str | None  # текст ошибки data plane или SDK
    effects: tuple[Effect, ...]  # только при ok
    duration_ms: int | None  # время в data plane по его ответу
    module_hash: str | None  # sha256:<hex>, если скрипт запускался
    attempts: int  # сколько запросов отправлено


@dataclass(frozen=True)
class Effect:
    type: str
    key: str
    payload: Mapping[str, Any]


class HookMisuseError(Exception):  # только при raise_on_misuse=True
    status: int  # 400, 401, 404 или 413
    title: str
    detail: str | None
```

## Поведение

`invoke` не бросает исключений, кроме `HookMisuseError` с `raise_on_misuse=True` и `ValueError` на неверные аргументы до всякого запроса: `deadline_ms < 1` или `payload`, который не сериализуется в JSON (`NaN`, `Decimal`, `datetime`…). Конструктор бросает `ValueError` при `retry_base_ms < 1`. Любой исход, кроме `ok`, даёт `default` и `fallback=True`.

| Что ответил data plane | `outcome` | Повтор |
|---|---|---|
| 200 `ok` | `ok` | — |
| 200 `no_handler`, `timeout`, `handler_error` | как есть | нет |
| 429 `quota_exceeded` | `quota_exceeded` | нет: по контракту немедленный повтор бесполезен |
| 503 `unavailable` | `unavailable` | **да**: скрипт не запускался |
| Соединение не установлено | `error` | **да**: запрос не ушёл |
| Таймаут чтения, обрыв посреди ответа | `error` | нет: скрипт мог отработать и породить эффекты |
| 400, 401, 404, 413 — ошибка оператора | `error`, лог `warning` | нет; с `raise_on_misuse=True` — `HookMisuseError` |
| Другой статус, тело не по контракту, дедлайн истёк | `error` | нет |

**Дедлайн.** `deadline_ms` — бюджет всего вызова вместе с повторами. В каждой попытке data plane получает остаток минус 20 мс на сеть, чтобы его ответ (в том числе `timeout`) успел дойти, а ожидание HTTP обрезано по остатку. Если на новую попытку времени не осталось, SDK возвращает `default` с исходом последней попытки.

**Повторы.** Экспоненциальный бэкофф с full jitter от `retry_base_ms`, пауза не дольше остатка дедлайна. Повторяются только запросы, на которых скрипт точно не запускался, поэтому эффекты не дублируются.

**Tolerant reader.** Незнакомые поля ответа игнорируются. Незнакомое значение `outcome` — ответ не по контракту, то есть `error`.

Логи пишутся в логгер `wasmhooks`.

## Разработка

```bash
cd sdk/python
uv sync
uv run pytest
uv run ruff format . && uv run ruff check . && uv run mypy
```

Тесты подменяют data plane `httpx.MockTransport`. Проверка против настоящего data plane (`tests/test_live.py`) запускается, если заданы `WASMHOOKS_LIVE_URL` и `WASMHOOKS_LIVE_KEY` (ключ установки). Ей нужен хук `sdk.live_test` из `tests/live_hook.json`; CI создаёт его в джобе `e2e`:

```bash
curl -X POST localhost:8000/api/v1/hooks -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" --data @tests/live_hook.json
```
