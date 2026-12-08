/**
 * model-peak-switch desktop half: one status-bar chip plus a Settings → Plugins page.
 *
 * Plain ESM, SDK surface only. The chip subscribes to an SDK atom (useValue) and polls the
 * Python half's public REST namespace. The settings page lists the provider's models (public
 * catalog, no credentials) and saves the backup slot through the same RPC core uses.
 * The desktop half of a unified package ships opt-in: enable it once in Capabilities → Plugins.
 */
import { useState, useEffect } from 'react'
import { atom, host, useValue, Button, ListRow, STATUSBAR_AREAS, Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'

const data = atom({ text: 'Peak: …', title: 'model-peak-switch' })
const pageState = atom({ models: [], status: null, selected: '', error: '', busy: false })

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

function Chip({ data: store }) {
  const snap = useValue(store)
  return jsx('button', {
    type: 'button',
    className: 'inline-flex h-full items-center gap-1 bg-transparent px-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
    title: snap.title,
    children: snap.text,
  })
}

function SettingsPage({ ctx }) {
  const state = useValue(pageState)
  const [saving, setSaving] = useState('')

  const load = async (refresh) => {
    pageState.set({ ...pageState.get(), error: '', busy: true })
    try {
      const status = await ctx.rest('/status')
      let catalog = await ctx.rest('/models')
      if (refresh || !catalog || !catalog.ready) {
        catalog = await ctx.rest('/refresh', { method: 'POST' })
      }
      const models = catalog && Array.isArray(catalog.models) ? catalog.models : []
      pageState.set({ models, status, error: catalog && catalog.ok === false ? catalog.error : '', busy: false })
    } catch (err) {
      pageState.set({ ...pageState.get(), error: String(err && err.message ? err.message : err), busy: false })
    }
  }

  useEffect(() => { load(false) }, [])

  const save = async (model) => {
    if (!model) return
    setSaving(model)
    try {
      await host.request('plugins.manage', {
        action: 'settings',
        key: 'model-peak-switch',
        values: { peak_model: model },
      })
      const status = await ctx.rest('/status')
      pageState.set({ ...pageState.get(), status, selected: model, error: '' })
    } catch (err) {
      pageState.set({ ...pageState.get(), error: String(err && err.message ? err.message : err) })
    } finally {
      setSaving('')
    }
  }

  const status = state.status
  const shown = status && (status.shown || status.active) ? (status.shown || status.active) : '—'
  const current = state.selected || (status && status.peak ? status.peak : '')
  const ids = state.models.map(m => m.id)
  const options = current && !ids.includes(current) ? [current, ...ids] : ids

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
            onValueChange: save,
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
      render: () => jsx(Chip, { data }),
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
        let text = `Active: ${model}`
        let title = `Requests: ${model}${peakNow ? ' · peak' : ''}`

        if (stale) {
          text = `Last request: ${model || '—'}`
          title = 'No request in this session yet'
        } else if (s.reason === 'catalog_missing') {
          text = '⚠ Catalog expired'
          title = 'No fresh provider catalog. Open Settings → Plugins and press Refresh.'
        } else if (s.reason === 'no_windows') {
          text = 'Peak: inactive'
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
          title = `Requests: ${model}${phase === 'peak' ? ' · peak' : ''}`
        } else {
          text = 'Peak: …'
          title = 'model-peak-switch: waiting for the first request'
        }
        data.set({ text, title })
      }).catch(() => {})
    }
    load()
    ctx.setInterval(load, 15000)
  },
}
