/**
 * model-peak-switch desktop half: one status-bar chip.
 * Plain ESM, SDK surface only. Reads host.state.model and polls the Python half's
 * public REST namespace for the phase/effective-model snapshot.
 */
import { atom, host, STATUSBAR_AREAS } from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'

const data = atom({ text: 'peak: …', title: 'model-peak-switch' })

function Chip() {
  return jsx('button', {
    type: 'button',
    className: 'px-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
    title: data.get().title,
    children: data.get().text,
  })
}

export default {
  id: 'model-peak-switch',
  name: 'model-peak-switch',
  register(ctx) {
    ctx.register({
      id: 'chip',
      area: STATUSBAR_AREAS.right,
      order: 1,
      toggleLabel: 'Peak model',
      render: () => jsx(Chip, {}),
    })

    const load = () => {
      ctx.rest('/status').then((s) => {
        if (!s) return
        const shown = host.state.model.get() || s.shown || ''
        let text = 'peak: …'
        let title = 'model-peak-switch: status'
        if (s.reason === 'no_windows') {
          text = `${shown}: no peak`
          title = 'This model has no peak hours — plugin idle'
        } else if (s.reason === 'no_peak_model') {
          text = `${shown}: set peak_model`
          title = 'Set plugins.model-peak-switch.settings.peak_model'
        } else if (s.reason === 'peak_missing') {
          text = `${shown}: peak model missing`
          title = `Backup model ${s.peak || ''} is not in the provider catalog`
        } else {
          text = `${s.phase}: ${shown} -> ${s.active}`
          title = `Hermes shows ${shown}; requests go to ${s.active}`
        }
        data.set({ text, title })
      }).catch(() => {})
    }
    load()
    ctx.setInterval(load, 15000)
  },
}
