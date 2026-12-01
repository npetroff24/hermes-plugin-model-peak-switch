# model-peak-switch

[English](README.md) · **Русский**

Держит **основную модель** Hermes на дешёвом слоте в пиковые окна провайдера. В окна с
множителем `> 1` (`cost.multipliers` в `<base_url>/models`) запрос уходит на пиковый слот, вне
окон — на базовый.

Механика — middleware `llm_request`: плагин **не пишет в `config.yaml`** и не трогает агента,
он подменяет `model` (и уровень размышлений, и `max_tokens` под лимит целевой модели) в уже
собранном запросе. Делегат (`delegation.*`), MoA и вспомогательные вызовы не затрагиваются.

Установка:

```bash
hermes plugins install npetroff24/hermes-plugin-model-peak-switch
```

## Ограничение, которое надо знать

Смена возможна только **внутри одного провайдера и эндпоинта**: клиент, ключ и base_url
принадлежат сконфигурированной модели, второй провайдер плагин открыть не может. Если в конфиге
стоит третья модель (не из слотов), плагин её не трогает.

## Настройки

| ключ | по умолчанию | смысл |
|---|---|---|
| `peak_provider` / `peak_model` / `peak_effort` | `opencode-go` / `hy4-flash` / `high` | слот, который работает в пик |
| `base_provider` / `base_model` / `base_effort` | `opencode-go` / `deepseek-v4.1-flash` / пусто | слот вне пика; его `/models` даёт окна |
| `auto_switch` | `true` | автопереключение |
| `windows_source` | `auto` | `auto` — из `cost.multipliers`, `manual` — строка ниже |
| `manual_windows` | `""` | `mon-fri 01:00-04:00,06:00-10:00 x2` (UTC) |
| `catalog_url` | `""` | переопределить URL каталога моделей |
| `language` | `auto` | `auto` — как `display.language` в Hermes; `en` / `ru` — жёстко для этого плагина |

Язык: по умолчанию английский и следует языку интерфейса Hermes — поставь `display.language: ru`
(или поле `language`), и вывод `/peak`, названия окон и справка станут русскими. Подписи полей
в настройках плагина — английские.

Уровни размышлений — те же 8, что у `/reasoning` (`none…ultra`). Уровень клампится
`agent.reasoning_effort.clamp_effort()` под то, что модель принимает: сначала ближайший более
слабый; если слабее нет ничего кроме `none` (у `hy4-flash` набор `none|high`) — единственный
доступный. Пустой `base_effort` = «не трогать», запрос идёт с тем уровнем, который собрал Hermes.

## Команды

```
/peak            статус в две строки: фаза + следующее переключение
/peak all        слоты, окна, каталог, последнее переключение
/peak check      проверка слотов по каталогу: модели, уровни, лимиты, маршрут
/peak windows    свежие окна из /models
/peak on|off     автопереключение
```

## Данные и сеть

- Один HTTP GET на `<catalog_url или base_url провайдера>/models` (для opencode-go это
  `https://opencode.ai/zen/go/v1/models`), кэш 6 часов в памяти и в
  `<hermes home>/plugin-data/<id>/state.json`. **Креденшелы не читаются и не отправляются** —
  эндпоинт публичный; `Authorization` не ставится.
- Состояние: только последнее переключение и кэш каталога.
- Ничего не пишется за пределы `<hermes home>/plugin-data/<id>/`.

## Тесты

```
hermes-agent/venv/Scripts/python.exe -m pytest tests -q --rootdir=tests
```

`tests/test_peak_windows.py` — математика окон (границы, выходные, пятница→понедельник,
ручной формат, json-roundtrip). `tests/test_switch.py` — переписывание запроса: модель,
уровень (обе проводные формы: `extra_body.reasoning.effort` и `reasoning_effort`), клампинг
`max_tokens`, отсутствие перезаписи чужой модели/чужого провайдера, выключенный авторежим,
контракт middleware-ответа.
