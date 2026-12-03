import { host, useValue, STATUSBAR_AREAS } from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'
import { useEffect, useState } from 'react'

function PeakChip({ ctx }) {
  const [status, setStatus] = useState(null)
  const shown = useValue(host.state.model)

  useEffect(() => {
    let alive = true
    const load = () => {
      ctx.rest('/status').then((data) => { if (alive) setStatus(data) }).catch(() => {})
    }
    load()
    const stop = ctx.setInterval(load, 15000)
    return () => { alive = false; if (stop) stop() }
  }, [ctx])

  let text = 'peak: …'
  let title = 'model-peak-switch: loading status'
  if (status) {
    if (status.reason === 'no_windows') {
      text = `${shown || status.shown}: no peak`
      title = `${text} — model-peak-switch does nothing`
    } else if (status.reason === 'no_peak_model') {
      text = `${shown || status.shown}: set peak_model`
      title = 'Set the backup model in plugins.model-peak-switch.settings.peak_model'
    } else if (status.reason === 'peak_missing') {
      text = `${shown || status.shown}: peak model missing`
      title = `Backup model ${status.peak || ''} is not in the provider catalog`
    } else {
      text = `${status.phase}: ${shown || status.shown} → ${status.active}`
      title = `Hermes shows ${shown || status.shown}; requests go to ${status.active}${status.auto ? '' : ' (auto off)'}`
    }
  }

  return jsx('button', {
    type: 'button',
    className: 'px-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
    title,
    children: text,
  })
}

export default {
  id: 'model-peak-switch',
  name: 'model-peak-switch',
  register(ctx) {
    ctx.register({
      id: 'status',
      area: STATUSBAR_AREAS.right,
      order: 130,
      render: () => jsx(PeakChip, { ctx }),
    })
  },
}
