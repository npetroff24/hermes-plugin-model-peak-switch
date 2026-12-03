/**
 * model-peak-switch desktop half: one status-bar chip.
 *
 * Plain ESM, SDK surface only. The chip shows only the model the outgoing request actually uses;
 * the hover title carries the rest. It subscribes to an SDK atom (useValue) and polls the Python
 * half's public REST namespace for the phase/effective-model snapshot.
 * The desktop half of a unified package ships opt-in: enable it once in Capabilities → Plugins.
 */
import { atom, host, useValue, STATUSBAR_AREAS } from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'

const data = atom({ text: 'Active: …', title: 'model-peak-switch' })

function Chip({ data: store }) {
  const snap = useValue(store)
  return jsx('button', {
    type: 'button',
    className: 'inline-flex h-full items-center gap-1 bg-transparent px-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
    title: snap.title,
    children: snap.text,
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

    const load = () => {
      ctx.rest('/status').then((s) => {
        if (!s) return
        const shown = host.state.model.get() || s.shown || ''
        const active = s.reason === 'ok' ? (s.active || shown) : shown
        const auto = s.auto === false ? ' · automatic switching is off (/peak on)' : ''
        let text = `Active: ${active}`
        let title = `Requests: ${active}${s.phase === 'peak' ? ' · peak' : ''}${auto}`
        if (s.reason === 'no_windows') {
          title = 'This model has no peak hours — plugin idle' + auto
        } else if (s.reason === 'no_peak_model') {
          text = `⚠ Active: ${shown}`
          title = 'Set peak_model in the plugin settings' + auto
        } else if (s.reason === 'peak_missing') {
          text = `⚠ Active: ${shown}`
          title = `${s.peak || 'The backup model'} is not in the provider catalog — no switching` + auto
        }
        data.set({ text, title })
      }).catch(() => {})
    }
    load()
    ctx.setInterval(load, 15000)
  },
}
