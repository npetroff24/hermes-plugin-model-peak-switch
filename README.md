# model-peak-switch

**English** · [Русский](README.ru.md)

Keeps the Hermes **main model** on a cheaper slot while the provider is charging peak
multipliers. When the base model's catalog entry has `cost.multipliers` with a factor `> 1`, the
outgoing request goes to the peak slot; outside those windows it goes back to the base slot.

Install:

```bash
hermes plugins install npetroff24/hermes-plugin-model-peak-switch
```

## How it works

A single `llm_request` middleware rewrites the **already-built request** — `model`, the reasoning
level, and `max_tokens` clamped to the target model's output limit. It **never writes
`config.yaml`** and never touches the agent, the delegate (`delegation.*`), MoA or auxiliary
calls. Nothing else in the payload changes, and the dict Hermes built is not mutated.

Peak windows are not hardcoded: they are read from the provider's own model catalog
(`cost.multipliers`, e.g. `mon..fri 01:00–04:00 & 06:00–10:00 UTC, factor 2`), cached for six
hours. A manual window string is available as an override.

## Read this before using other models

The bar at the bottom of Hermes always shows the **configured** model (e.g. `deepseek-v4.1-flash`)
— that is `agent.model`, and this plugin deliberately does not change it. Only the model in the
outgoing request changes, so the UI is not a live indicator. Proof is in the agent log (once per
10 minutes):

```
model-peak-switch: outgoing request deepseek-v4.1-flash -> opencode-go/hy4-flash
(phase=peak, effort=high; config/UI model stays deepseek-v4.1-flash)
```

`/peak` shows the phase and the next switch; `/peak check` validates both slots against the
catalog.

If you change the main model yourself:

1. Set `base_model` (and `base_provider`) to the new main model, otherwise the plugin keeps
   watching the old one and **does nothing** for your new model.
2. `windows_source: auto` needs `cost.multipliers > 1` on **that** model. Most models have none —
   then there are no windows and nothing switches. Use `windows_source: manual` +
   `manual_windows` if you still want a schedule.
3. `peak_provider` must be the same route as `base_provider` — a cross-provider switch is refused.

The delegate is never rewritten: the middleware checks the model of the *calling agent* and skips
anything that is not `base_model`. Keep the delegate on a distinct model id — if you set it to the
same id as `base_model`, Hermes' public middleware context cannot tell the two agents apart.

## Known constraint

Switching works only **inside one provider and one endpoint**: the HTTP client, credential and
base_url belong to the configured model, so a plugin cannot open a second provider route. If the
configured model is neither slot (the user picked a third model), the plugin leaves it alone.

## Settings

| key | default | meaning |
|---|---|---|
| `peak_provider` / `peak_model` / `peak_effort` | `opencode-go` / `hy4-flash` / `high` | the slot that serves peak windows |
| `base_provider` / `base_model` / `base_effort` | `opencode-go` / `deepseek-v4.1-flash` / empty | the slot outside them; its catalog entry supplies the windows |
| `auto_switch` | `true` | automatic switching on/off |
| `windows_source` | `auto` | `auto` = `cost.multipliers`, `manual` = the string below |
| `manual_windows` | `""` | `mon-fri 01:00-04:00,06:00-10:00 x2` (UTC) |
| `catalog_url` | `""` | override the catalog URL (defaults to the provider's `<base_url>/models`) |
| `language` | `auto` | `auto` follows Hermes' `display.language`; `en` / `ru` force this plugin's output |

Language: the plugin speaks English by default and follows your Hermes UI language — set
`display.language: ru` (or the `language` setting) and `/peak` output, window labels and the help
text switch to Russian. Settings labels in the plug-in hub are English.

Reasoning levels are the eight `/reasoning` levels (`none … ultra`). A level is clamped with
Hermes' own `agent.reasoning_effort.clamp_effort()`: nearest weaker level first, and when nothing
weaker exists except `none` (hy4-flash accepts `none|high`), the only available one. An empty
`base_effort` means "don't touch" — the request keeps the level Hermes built.

## Commands

```
/peak            two-line status: current phase + next switch
/peak all        slots, windows, catalog, last switch
/peak check      validate slots against the catalog: models, levels, limits, route
/peak windows    refresh windows from /models
/peak on|off     toggle automatic switching
```

## Data and network

- One unauthenticated HTTP GET to `<catalog_url or provider base_url>/models` (for opencode-go:
  `https://opencode.ai/zen/go/v1/models`), cached 6 hours in memory and in
  `<hermes home>/plugin-data/<id>/state.json`. **No credentials are read or sent** — the endpoint
  is public and no `Authorization` header is set.
- State kept: the last switch and the catalog cache. Nothing is written outside
  `<hermes home>/plugin-data/<id>/`.
- No subprocesses, no telemetry, no self-updating code.

## Tests

```bash
hermes-agent/venv/Scripts/python.exe -m pytest tests -q --rootdir=tests
```

`tests/test_peak_windows.py` — window math: half-open boundaries, weekends, Friday→Monday,
manual format, JSON round-trip. `tests/test_switch.py` — request rewriting: model, reasoning in
both wire shapes (`extra_body.reasoning.effort` and `reasoning_effort`), `max_tokens` clamping,
no rewrite of an unrelated model or provider, disabled auto mode, the middleware return contract.

## License

MIT — see [LICENSE](LICENSE).
