import { useCallback, useEffect, useState } from 'react'
import { AskForMore } from '@/components/AskForMore'
import { ErrorAlert } from '@/components/Status'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import { Skeleton } from '@/components/ui/skeleton'
import { TIER_LABEL } from '../lib/account'
import { api, ApiError } from '../lib/api'
import { usedUp, useCoach } from '../lib/coach'
import type { Allowance, Plan } from '../lib/types'

/** Your tier, when it ends and the AI requests you have left, for the Settings page. */
export function PlanCard() {
  const [plan, setPlan] = useState<Plan | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    setError(null)
    api
      .plan()
      .then(setPlan)
      .catch((e) => setError(e instanceof ApiError ? e.message : 'Could not reach the server'))
  }, [])

  // Again when the coach, which can be open next to this card, uses or asks for requests.
  const { allowance } = useCoach()
  useEffect(load, [load, allowance?.remaining, allowance?.asking])

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">Plan and AI use</CardTitle>
        <CardDescription>
          Every plan has all the words, questions and progress tracking. They differ in how much AI you can use.
        </CardDescription>
        {plan && (
          <CardAction>
            <Badge variant="secondary">{TIER_LABEL[plan.tier]}</Badge>
          </CardAction>
        )}
      </CardHeader>
      <CardContent>
        {plan ? (
          <div className="flex max-w-md flex-col gap-3">
            <AiLeft ai={plan.ai} />
            {plan.until && (
              <p className="text-sm">
                {TIER_LABEL[plan.tier]} lasts through {longDate(plan.until)}. After that you're on Free.
              </p>
            )}
            <p className="text-xs text-muted-foreground">
              {/* Free is never asked for sentences that need grading. */}
              {plan.tier === 'free'
                ? 'A message to the study coach and a mnemonic each use one request.'
                : 'A message to the study coach, a mnemonic and a graded sentence each use one request.'}
            </p>
          </div>
        ) : error ? (
          <div className="flex flex-col items-start gap-3">
            <ErrorAlert>Couldn't load your plan: {error}</ErrorAlert>
            <Button variant="outline" onClick={load}>
              Try again
            </Button>
          </div>
        ) : (
          <div className="flex max-w-md flex-col gap-3" aria-busy="true" aria-label="Loading your plan">
            <Skeleton className="h-4 w-48" />
            <Skeleton className="h-2 w-full" />
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function AiLeft({ ai }: { ai: Allowance }) {
  if (ai.limit === null || ai.remaining === null) return <p className="text-sm">No limit on AI requests.</p>
  const weekly = ai.period === 'week'
  const left = ai.remaining - ai.extra
  const text = `${left} of ${ai.limit} AI requests left ${weekly ? 'this week' : 'today'}`
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm font-medium">{text}</p>
      <Progress value={(left / ai.limit) * 100} aria-label={text} />
      {ai.extra > 0 && (
        <p className="text-sm">
          Plus {ai.extra} extra, used once those run out. {ai.extra === 1 ? "It doesn't" : "They don't"} expire.
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        {weekly ? 'You get a new set every Monday (midnight UTC).' : 'They reset at midnight UTC.'}
      </p>
      {usedUp(ai) && <AskForMore allowance={ai} />}
    </div>
  )
}

const longDate = (day: string) =>
  new Date(`${day}T00:00:00`).toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' })
