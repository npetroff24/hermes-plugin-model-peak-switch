/**
 * model-peak-switch desktop half: one status-bar chip plus a Settings → Plugins page.
 *
 * Plain ESM, SDK surface only. The chip subscribes to an SDK atom (useValue) and polls the
 * Python half's public REST namespace. The settings page lists the provider's models (public
 * catalog, no credentials) and saves the backup slot through the same RPC core uses.
 * The desktop half of a unified package ships opt-in: enable it once in Capabilities → Plugins.
 */
import { useState, useEffect } from 'react'
import { atom, host, useValue, Button, ListRow, STATUSBAR_AREAS, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, Switch } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'

const data = atom({ text: 'Peak: …', title: 'model-peak-switch', auto: true })
const pageState = atom({ models: [], status: null, selected: '', effort: '', error: '', busy: false })
let chipRefresh = () => {}

/** Settings ▸ Plugins deep link for this plugin's own page (hash router, ?tab=plugins). */
const SETTINGS_HASH = '#/settings?tab=plugins&plugin=model-peak-switch:settings'

const LADDER = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra']

function effortsOf(models, id) {
  const row = (models || []).find(m => m.id === id)
  return row && Array.isArray(row.efforts) ? row.efforts : []
}

/** The requested level when the model supports it, else the nearest weaker one, else its floor. */
function nearestWeaker(level, levels) {
  if (!levels.length) return ''
  const want = String(level || '').toLowerCase()
  if (levels.includes(want)) return want
  const at = LADDER.indexOf(want)
  for (let i = at; i >= 0; i -= 1) if (levels.includes(LADDER[i])) return LADDER[i]
  return levels[0]
}

/** "windows of 09.12 (4h)" — the date the cached provider catalog was fetched. */
function windowsNote(s) {
  if (!s || !s.catalog_fetched_at) return ''
  const d = new Date(Number(s.catalog_fetched_at) * 1000)
  const stamp = `${String(d.getUTCDate()).padStart(2, '0')}.${String(d.getUTCMonth() + 1).padStart(2, '0')}`
  const hours = Number(s.catalog_age_hours)
  if (!Number.isFinite(hours)) return `windows of ${stamp}`
  const age = hours < 1 ? '<1h' : `${Math.round(hours)}h`
  return `windows of ${stamp} (${age}${hours > 30 ? ', refresh failed' : ''})`
}

function statusLine(s) {
  if (!s || s.reason === 'unknown') return 'Waiting for the first request'
  if (s.reason === 'no_windows') return 'Inactive — this model has no peak windows'
  if (s.reason === 'catalog_missing') return 'Model catalog is stale or unavailable — press Refresh'
  if (s.reason === 'no_peak_model') return 'No backup model selected'
  if (s.reason === 'peak_missing') return `Backup model ${s.peak || ''} is not in the provider catalog`
  if (s.auto === false) return 'Automatic switching is off'
  return s.phase === 'peak' ? 'Active — peak' : 'Active — no peak now'
}

function inPeakNow(s) {
  const ranges = s.window_ranges
  if (!Array.isArray(ranges) || !ranges.length) return s.phase === 'peak'
  const now = new Date()
  const minute = now.getUTCHours() * 60 + now.getUTCMinutes()
  const weekday = (now.getUTCDay() + 6) % 7 // Window days are 0=Mon
  return ranges.some(w =>
    (w.days == null || w.days.includes(weekday)) &&
    (w.start <= w.end ? (minute >= w.start && minute < w.end)
                      : (minute >= w.start || minute < w.end)))
}

function onChip(ctx, autoOff) {
  try {
    ctx.runAction?.('nav.settings')
  } catch {
    // Older hosts without runAction: fall back to the hash link below.
  }
  window.location.hash = SETTINGS_HASH
  return autoOff
}

function Chip({ data: store, ctx }) {
  const snap = useValue(store)
  const autoOff = Boolean(snap.auto === false)
  return jsxs('span', {
    className: 'inline-flex h-full items-center gap-1.5',
    title: snap.title,
    children: [
      jsx('button', {
        type: 'button',
        className: 'callable inline-flex h-full items-center bg-transparent px-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
        title: snap.title,
        onClick: () => onChip(ctx, autoOff),
        children: snap.text,
      }),
      jsx(Switch, {
        checked: !autoOff,
        onCheckedChange: on => toggleAuto(ctx, on),
        title: autoOff ? 'Automatic switching is off' : 'Automatic switching is on',
        className: 'scale-[0.7]',
      }),
    ],
  })
}

function toggleAuto(ctx, on) {
  const [prev, titlePrev] = [data.get().text, data.get().title]
  const nextAuto = Boolean(on)
  data.set({ ...data.get(), auto: nextAuto, text: nextAuto ? prev : `Peak: off`, title: nextAuto ? titlePrev : 'Automatic switching is off — click for settings' })
  ctx.rest('/toggle', { method: 'POST', body: { auto_switch: nextAuto } })
    .then(() => chipRefresh())
    .catch(() => {
      data.set({ ...data.get(), auto: !nextAuto, text: 'Peak: ?', title: 'Could not change automatic switching — try again' })
      chipRefresh()
    })
}

function SettingsPage({ ctx }) {
  const state = useValue(pageState)
  const [saving, setSaving] = useState('')

  const load = async (refresh) => {
    pageState.set({ ...pageState.get(), error: '', busy: true })
    try {
      const [status, catalog] = await Promise.all([
        ctx.rest('/status'),
        ctx.rest('/models'),
      ])
      let models = catalog && Array.isArray(catalog.models) ? catalog.models : []
      if (refresh || !catalog || !catalog.ready) {
        const fetched = await ctx.rest('/refresh', { method: 'POST' })
        if (fetched && Array.isArray(fetched.models)) models = fetched.models
      }
      pageState.set({ models, status, error: catalog && catalog.ok === false ? catalog.error : '', busy: false })
    } catch (err) {
      pageState.set({ ...pageState.get(), error: String(err && err.message ? err.message : err), busy: false })
    }
  }

  useEffect(() => {
    load(false)
    // Keep the status row live without touching the locally chosen model/effort.
    const timer = setInterval(() => {
      ctx.rest('/status').then(status => {
        if (status) pageState.set({ ...pageState.get(), status })
      }).catch(() => {})
    }, 15000)
    return () => clearInterval(timer)
  }, [])

  const persist = async (patch) => {
    setSaving(Object.keys(patch).join(','))
    try {
      await host.request('plugins.manage', {
        action: 'settings',
        key: 'model-peak-switch',
        values: patch,
      })
      // The agent half writes status.json on its next request, so a status read here can still
      // carry the previous model. Trust the choice we just saved; let the poller refresh status.
      pageState.set({
        ...pageState.get(),
        selected: patch.peak_model !== undefined ? patch.peak_model : pageState.get().selected,
        effort: patch.peak_effort !== undefined ? patch.peak_effort : pageState.get().effort,
        error: '',
      })
      const status = await ctx.rest('/status')
      if (status) pageState.set({ ...pageState.get(), status })
    } catch (err) {
      pageState.set({ ...pageState.get(), error: String(err && err.message ? err.message : err) })
    } finally {
      setSaving('')
    }
  }

  const saveModel = (model) => {
    if (!model) return
    const levels = effortsOf(state.models, model)
    const fallback = state.effort || (state.status && state.status.peak_effort) || 'medium'
    persist({ peak_model: model, peak_effort: levels.length ? nearestWeaker(fallback, levels) : '' })
  }

  const saveEffort = (effort) => {
    if (!effort) return
    persist({ peak_effort: effort })
  }

  const status = state.status
  const shown = status && (status.shown || status.active) ? (status.shown || status.active) : '—'
  const current = state.selected || (status && status.peak ? status.peak : '')
  const ids = state.models.map(m => m.id)
  const options = current && !ids.includes(current) ? [current, ...ids] : ids
  const levels = effortsOf(state.models, current)
  const effortValue = state.effort || (status && status.peak_effort) || ''
  const effortEffective = status && status.peak_effort_effective ? status.peak_effort_effective : ''
  const effortNote = effortValue && levels.length && !levels.includes(effortValue) && effortEffective
    ? `${effortValue} → ${effortEffective}` : ''

  return jsxs('div', {
    className: 'flex flex-col gap-4',
    children: [
      jsx(ListRow, {
        title: 'Main model',
        description: 'The model Hermes is actually using in this chat. The backup applies to its peak windows.',
        action: jsx('span', { className: 'text-(length:--conversation-caption-font-size) text-(--ui-text-secondary)', children: shown }),
      }),
      jsx(ListRow, {
        title: 'Backup model',
        description: 'Used only inside the main model’s peak windows. The list comes from the provider’s public catalog.',
        action: jsxs('div', { className: 'flex items-center gap-2', children: [
          jsxs(Select, {
            value: current,
            onValueChange: saveModel,
            disabled: Boolean(saving),
            children: [
              jsx(SelectTrigger, { className: 'h-8 w-[240px] rounded-md', children: jsx(SelectValue, { placeholder: 'Choose a model' }) }),
              jsx(SelectContent, { children: options.map(id => jsx(SelectItem, {
                value: id,
                children: id + (!ids.includes(id) ? ' (not in catalog)' : ''),
              }, id)) }),
            ],
          }),
          jsx(Button, {
            type: 'button',
            variant: 'secondary',
            size: 'sm',
            disabled: state.busy,
            onClick: () => load(true),
            children: state.busy ? 'Refreshing…' : 'Refresh',
          }),
        ] }),
      }),
      jsx(ListRow, {
        title: 'Reasoning level',
        description: levels.length
          ? 'Used only inside peak windows. The list is what the provider publishes for the chosen backup model.'
          : 'The provider publishes no reasoning levels for this model — nothing to choose.',
        action: jsxs('div', { className: 'flex items-center gap-2', children: [
          jsxs(Select, {
            value: effortValue,
            onValueChange: saveEffort,
            disabled: !levels.length || Boolean(saving),
            children: [
              jsx(SelectTrigger, { className: 'h-8 w-[200px] rounded-md', children: jsx(SelectValue, { placeholder: levels.length ? 'Choose a level' : 'Not available' }) }),
              jsx(SelectContent, { children: levels.map(level => jsx(SelectItem, {
                value: level,
                children: level,
              }, level)) }),
            ],
          }),
          effortNote ? jsx('span', { className: 'text-[length:var(--conversation-caption-font-size)] text-(--ui-text-tertiary)', children: effortNote }) : null,
        ] }),
      }),
      jsx(ListRow, { title: 'Status', description: statusLine(status), action: null }),
      state.error ? jsx('p', { className: 'text-[length:var(--conversation-caption-font-size)] text-(--ui-text-danger)', children: state.error }) : null,
    ],
  })
}

export default {
  id: 'model-peak-switch',
  name: 'model-peak-switch',
  register(ctx) {
    ctx.register({
      id: 'chip',
      area: STATUSBAR_AREAS.right,
      order: 120,
      toggleLabel: 'Peak model',
      render: () => jsx(Chip, { data, ctx }),
    })

    ctx.registerSettingsPage?.({
      id: 'settings',
      title: 'Model Peak Switch',
      icon: 'activity',
      render: () => jsx(SettingsPage, { ctx }),
    })

    const load = () => {
      ctx.rest('/status').then((s) => {
        if (!s) return
        const focused = [
          host.state.focusedStoredSessionId.get(),
          host.state.focusedSessionId.get(),
        ].filter(Boolean)
        const stale = Boolean(s.session_id && focused.length && !focused.includes(s.session_id))
        const autoOff = s.auto === false
        const peakNow = s.reason === 'ok' && !autoOff && inPeakNow(s)
        const phase = peakNow ? 'peak' : 'base'
        const model = peakNow ? (s.peak || s.active || '') : (s.shown || s.active || '')
        const effortNow = peakNow ? (s.peak_effort_effective || s.peak_effort || '') : ''
        const note = windowsNote(s)
        const detail = `${peakNow ? ' · peak' : ''}${effortNow ? ` · effort ${effortNow}` : ''}${note ? ` · ${note}` : ''}`
        let text = `Active: ${model}`
        let title = `Requests: ${model}${detail}`

        if (stale) {
          text = `Last request: ${model || '—'}`
          title = 'No request in this session yet'
        } else if (s.reason === 'catalog_missing') {
          text = '⚠ Catalog expired'
          title = 'No fresh provider catalog. Open Settings → Plugins and press Refresh.'
        } else if (s.reason === 'no_windows') {
          text = 'Peak: none'
          title = 'This model has no peak windows — no switching'
        } else if (s.reason === 'no_peak_model') {
          text = '⚠ Set backup'
          title = 'Choose a backup model in Settings → Plugins'
        } else if (s.reason === 'peak_missing') {
          text = '⚠ Backup missing'
          title = `${s.peak || 'The backup model'} is not in the provider catalog`
        } else if (autoOff) {
          text = 'Peak: off'
          title = `Automatic switching is off — /peak on. Requests stay on ${model}`
        } else if (s.reason === 'ok') {
          text = `Active: ${model}`
          title = `Requests: ${model}${detail}`
        } else {
          text = 'Peak: …'
          title = 'model-peak-switch: waiting for the first request'
        }
        data.set({ text, title, auto: s.auto !== false, phase, peak: s.peak || '', shown: s.shown || '' })
      }).catch(() => {})
    }
    chipRefresh = load
    load()
    ctx.setInterval(load, 15000)
  },
}
