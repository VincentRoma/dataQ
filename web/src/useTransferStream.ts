import { useEffect, useState } from 'react'
import { api } from './api'
import type { Transfer, TransferEvent } from './types'
import type { LogLine } from './useRunStream'

/** Same contract as useRunStream: snapshot on connect, folded live updates. */
export function useTransferStream(transferId: string | null) {
  const [transfer, setTransfer] = useState<Transfer | null>(null)
  const [log, setLog] = useState<LogLine[]>([])
  const [connected, setConnected] = useState(false)

  useEffect(() => {
    setTransfer(null)
    setLog([])
    if (!transferId) return

    let closed = false
    const source = new EventSource(api.transferEventsUrl(transferId))

    source.onopen = () => setConnected(true)
    source.onerror = () => {
      setConnected(false)
      if (!closed) api.getTransfer(transferId).then(setTransfer).catch(() => undefined)
    }

    source.onmessage = (message) => {
      let event: TransferEvent
      try {
        event = JSON.parse(message.data)
      } catch {
        return
      }

      setTransfer((current) => reduce(current, event))

      const push = (level: string, text: string) =>
        setLog((lines) => [...lines.slice(-300), { ts: event.ts, level, message: text }])

      if (event.type === 'log') push(event.level ?? 'info', event.message ?? '')
      else if (event.type === 'item_started' && event.item) push('info', `▶ ${event.item.domoName || event.item.datasetId}`)
      else if (event.type === 'item_progress' && event.item)
        push('info', `   ${event.item.domoName || event.item.datasetId}: ${event.step}`)
      else if (event.type === 'item_finished' && event.item) {
        const item = event.item
        push(
          item.status === 'completed' ? 'info' : 'error',
          item.status === 'completed'
            ? `✓ ${item.target} — ${(item.loadedRows ?? 0).toLocaleString()} rows`
            : `✕ ${item.target} — ${item.error}`,
        )
      }

      if (event.type === 'transfer_finished') {
        closed = true
        source.close()
        setConnected(false)
      }
    }

    return () => {
      closed = true
      source.close()
      setConnected(false)
    }
  }, [transferId])

  return { transfer, log, connected }
}

function reduce(current: Transfer | null, event: TransferEvent): Transfer | null {
  if (event.type === 'snapshot' || event.type === 'transfer_finished') {
    return event.result ?? current
  }
  if (!current) {
    return event.transfer ? ({ ...(event.transfer as Transfer), items: [] } as Transfer) : null
  }

  const next: Transfer = { ...current, ...(event.transfer ?? {}) }
  if (event.item) {
    next.items = current.items.map((i) => (i.index === event.item!.index ? event.item! : i))
  }
  return next
}
