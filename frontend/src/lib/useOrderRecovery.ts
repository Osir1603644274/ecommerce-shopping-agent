import { useCallback, useEffect, useRef, useState } from 'react'
import { isTabOrder, queryTabOrder } from './tabOrder'
import { api, isSessionError } from './api'
import { parseWorkspace } from './workspace'
import type { Checkout } from './workspace'

// Recovery only reads the result for the original confirmation.
export function useOrderRecovery(checkout: Checkout | null | undefined, csrf: string, busy: boolean,
  onCheckout: (value: Checkout) => void, onExpired: () => void) {
  const pending = checkout?.proposal.action === 'create_order' && checkout.pending && !checkout.outcome?.result
  const id = pending ? checkout.proposal.confirmationId : ''
  const [slow, setSlow] = useState(false), [reading, setReading] = useState(false)
  const request = useRef<(() => Promise<void>) | null>(null)
  const attempts = useRef({ id: '', csrf: '', count: 0 })

  useEffect(() => {
    setSlow(false)
    if (!id) return
    const timer = setTimeout(() => setSlow(true), 8000)
    return () => clearTimeout(timer)
  }, [id, csrf])

  useEffect(() => {
    if (attempts.current.id !== id || attempts.current.csrf !== csrf) attempts.current = { id, csrf, count: 0 }
    if (!id || !csrf || busy) return
    let live = true, inFlight = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const controller = new AbortController()
    const read = async (automatic = false) => {
      if (!live || inFlight) return
      clearTimeout(timer)
      inFlight = true
      setReading(true)
      if (automatic) attempts.current.count++
      try {
        const options = { headers: { 'X-CSRF-Token': csrf }, signal: controller.signal, timeoutMs: 5000 }
        const value = isTabOrder(checkout) ? await queryTabOrder(checkout, options) : await api('/transactions/reconcile', {
          ...options, method: 'POST', body: JSON.stringify({ confirmationId: id }),
          observation: { label: '刷新订单状态', trigger: automatic ? 'poll' : 'user', code: 'frontend/src/lib/useOrderRecovery.ts → read' },
        })
        const validated = parseWorkspace({ messages: [], cards: [], selection: null, checkout: value }).checkout!
        if (validated.proposal.confirmationId !== id || validated.proposal.action !== 'create_order') throw new Error('确认编号不一致')
        if (live) {
          // A request lost before reaching Java can still be awaiting. A read
          // must never turn that uncertainty into permission for another POST.
          onCheckout(!validated.pending && !validated.outcome?.result && validated.outcome?.status !== 'rejected'
            ? { ...validated, pending: true } : validated)
        }
      } catch (error) {
        if (live && isSessionError(error)) onExpired()
        // A missing/unavailable result remains unknown; keep recovery available.
      } finally {
        inFlight = false
        if (live) {
          setReading(false)
          if (attempts.current.count < 4) timer = setTimeout(() => { void read(true) }, [0, 2000, 4000, 8000][attempts.current.count])
        }
      }
    }
    const refresh = () => read(false)
    request.current = refresh
    if (attempts.current.count < 4) void read(true)
    return () => {
      live = false
      clearTimeout(timer)
      controller.abort()
      if (request.current === refresh) request.current = null
      setReading(false)
    }
  }, [id, csrf, busy, onCheckout, onExpired])
  const refresh = useCallback(() => request.current?.(), [])
  return { slow: !!id && slow, reading, refresh }
}
