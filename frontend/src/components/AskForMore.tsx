import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { api, ApiError } from '../lib/api'
import { useCoach } from '../lib/coach'
import type { Allowance } from '../lib/types'

/** Out of AI requests on Free: ask the admin for more, or see that you already have. */
export function AskForMore({ allowance }: { allowance: Allowance }) {
  const { setAllowance } = useCoach()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function ask() {
    setBusy(true)
    setError(null)
    try {
      setAllowance(await api.askForMore())
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not reach the server')
    } finally {
      setBusy(false)
    }
  }

  if (allowance.asking) {
    return <p className="text-sm text-muted-foreground">You've asked for more. They'll show up here once approved.</p>
  }
  if (!allowance.can_ask) {
    return <p className="text-sm text-muted-foreground">You've already asked this week. You can ask again next week.</p>
  }
  return (
    <div className="flex flex-col items-start gap-2">
      <Button variant="outline" className="h-11 sm:h-9" disabled={busy} onClick={ask}>
        {busy ? 'Asking…' : 'Ask for more'}
      </Button>
      {error && <p className="text-sm text-destructive">{error}</p>}
    </div>
  )
}
