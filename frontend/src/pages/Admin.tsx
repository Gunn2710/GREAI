import { ChevronDown, Search } from 'lucide-react'
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { ErrorAlert } from '@/components/Status'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { cn } from '@/lib/utils'
import { TIER_LABEL, TIERS, useAccount, useRefreshAccount } from '../lib/account'
import { api, ApiError } from '../lib/api'
import type { People, Person, TierName } from '../lib/types'

/** Everyone who uses the app: change their tier, or suspend them. Admins only. */
export default function Admin() {
  const [search, setSearch] = useState('')
  const [people, setPeople] = useState<People | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const query = search.trim()

  const load = useCallback(() => {
    let cancelled = false
    api
      .people(query)
      .then((res) => {
        if (cancelled) return
        setPeople(res)
        setError(null)
      })
      .catch((e) => !cancelled && setError(message(e)))
    return () => {
      cancelled = true
    }
  }, [query])

  // Wait for a pause in typing before searching.
  useEffect(() => {
    let cancel = () => {}
    const timer = setTimeout(() => (cancel = load()), query ? 250 : 0)
    return () => {
      clearTimeout(timer)
      cancel()
    }
  }, [load, query])

  const update = (changed: Person) =>
    setPeople((p) => p && { ...p, people: p.people.map((x) => (x.user_id === changed.user_id ? changed : x)) })

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">People</CardTitle>
        <CardDescription>
          Everyone who has signed in. You can see how much AI they use, but not what they write or answer.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            className="h-11 pl-8 sm:h-9"
            placeholder="Search by email or user id"
            aria-label="Search people"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        {error && (
          <div className="flex flex-col items-start gap-3">
            <ErrorAlert>Couldn't load the list: {error}</ErrorAlert>
            <Button variant="outline" onClick={load}>
              Try again
            </Button>
          </div>
        )}
        {people ? (
          people.people.length > 0 ? (
            <>
              <ul className="divide-y rounded-lg border">
                {people.people.map((p) => (
                  <PersonRow
                    key={p.user_id}
                    person={p}
                    open={open === p.user_id}
                    onToggle={() => setOpen(open === p.user_id ? null : p.user_id)}
                    onChange={update}
                  />
                ))}
              </ul>
              <p className="text-xs text-muted-foreground">
                {people.total > people.people.length
                  ? `Showing the ${people.people.length} seen most recently of ${people.total}. Search to find the others.`
                  : `${people.total} ${people.total === 1 ? 'person' : 'people'}`}
              </p>
            </>
          ) : (
            <p className="py-6 text-center text-sm text-muted-foreground">
              {query ? 'No one matches.' : 'No one has signed in yet.'}
            </p>
          )
        ) : (
          !error && (
            <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading people">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-16" />
              ))}
            </div>
          )
        )}
      </CardContent>
    </Card>
  )
}

function PersonRow({
  person,
  open,
  onToggle,
  onChange,
}: {
  person: Person
  open: boolean
  onToggle: () => void
  onChange: (p: Person) => void
}) {
  const ai = person.ai_requests
  return (
    <li>
      <button
        type="button"
        className="flex w-full items-center gap-3 p-4 text-left outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring/50"
        aria-expanded={open}
        onClick={onToggle}
      >
        {/* Phones: badges go under the email, so it has the whole width. */}
        <span className="flex min-w-0 flex-1 flex-col gap-2 sm:flex-row sm:items-center sm:gap-3">
          <span className="flex min-w-0 flex-1 flex-col gap-1">
            <span className="text-sm font-medium break-words">{person.email ?? person.user_id}</span>
            <span className="text-xs text-muted-foreground">
              {person.last_seen ? `Seen ${day(person.last_seen)}` : 'Not seen yet'} · {ai.today} AI{' '}
              {ai.today === 1 ? 'request' : 'requests'} today
            </span>
          </span>
          <span className="flex gap-1">
            {person.asked_at && <Badge>Wants more AI</Badge>}
            {person.role === 'admin' && <Badge variant="outline">Admin</Badge>}
            {person.status === 'suspended' ? (
              <Badge variant="destructive">Suspended</Badge>
            ) : (
              <Badge variant="secondary">{TIER_LABEL[person.tier]}</Badge>
            )}
          </span>
        </span>
        <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform', open && 'rotate-180')} />
      </button>
      {open && <PersonDetails person={person} onChange={onChange} />}
    </li>
  )
}

function PersonDetails({ person, onChange }: { person: Person; onChange: (p: Person) => void }) {
  const me = useAccount()
  const refreshAccount = useRefreshAccount()
  const [tier, setTier] = useState<TierName>(person.tier)
  const [until, setUntil] = useState(person.tier_until ?? '')
  const [extra, setExtra] = useState('10')
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ai = person.ai_requests
  const unchanged = tier === person.tier && (tier === 'free' || until === (person.tier_until ?? ''))
  const dateId = `until-${person.user_id}`
  const extraId = `extra-${person.user_id}`

  async function run(change: () => Promise<Person>) {
    setBusy(true)
    setError(null)
    setSaved(false)
    try {
      const changed = await change()
      onChange(changed)
      setTier(changed.tier)
      setUntil(changed.tier_until ?? '')
      setSaved(true)
      if (person.asked_at && !changed.asked_at) refreshAccount() // one fewer waiting, in the menu
    } catch (e) {
      setError(message(e))
    } finally {
      setBusy(false)
      setConfirming(false)
    }
  }

  function save(e: FormEvent) {
    e.preventDefault()
    run(() => api.setTier(person.user_id, tier, tier === 'free' ? null : until || null))
  }

  function give(e: FormEvent) {
    e.preventDefault()
    run(() => api.giveExtra(person.user_id, Number(extra)))
  }

  return (
    <div className="flex flex-col gap-5 border-t bg-muted/40 p-4">
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm sm:grid-cols-5">
        <Fact label="Joined">{day(person.joined)}</Fact>
        <Fact label="AI, last 30 days">{ai.last_30_days}</Fact>
        <Fact label="AI, ever">{ai.total}</Fact>
        <Fact label="Extra requests left">{person.extra_requests}</Fact>
        <Fact label="User id">
          <span className="text-xs break-all">{person.user_id}</span>
        </Fact>
      </dl>

      <form className="flex flex-col gap-3" onSubmit={save}>
        <Tabs
          value={tier}
          onValueChange={(v) => {
            setTier(v as TierName)
            setSaved(false)
          }}
        >
          <TabsList
            className="group-data-[orientation=horizontal]/tabs:h-12 sm:group-data-[orientation=horizontal]/tabs:h-9"
            aria-label="Tier"
          >
            {TIERS.map((t) => (
              <TabsTrigger key={t} value={t} className="px-3">
                {TIER_LABEL[t]}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <div className="flex flex-wrap items-end gap-3">
          {tier !== 'free' && (
            <div className="grid gap-2">
              <Label htmlFor={dateId}>
                Last day <span className="font-normal text-muted-foreground">(empty = no end)</span>
              </Label>
              <Input
                id={dateId}
                type="date"
                className="h-11 w-44 sm:h-9"
                min={new Date().toISOString().slice(0, 10)}
                value={until}
                onChange={(e) => {
                  setUntil(e.target.value)
                  setSaved(false)
                }}
              />
            </div>
          )}
          <Button type="submit" className="h-11 sm:h-9" disabled={busy || unchanged}>
            Save tier
          </Button>
        </div>
      </form>

      <form className="flex flex-col gap-3 border-t pt-4" onSubmit={give}>
        {person.asked_at && <p className="text-sm">Asked for more AI requests on {day(person.asked_at)}.</p>}
        <div className="flex flex-wrap items-end gap-3">
          <div className="grid gap-2">
            <Label htmlFor={extraId}>Extra AI requests</Label>
            <Input
              id={extraId}
              type="number"
              className="h-11 w-28 sm:h-9"
              min={1}
              max={500}
              required
              value={extra}
              onChange={(e) => setExtra(e.target.value)}
            />
          </div>
          <Button type="submit" variant="outline" className="h-11 sm:h-9" disabled={busy}>
            Give extra
          </Button>
          {person.asked_at && (
            <Button
              type="button"
              variant="ghost"
              className="h-11 sm:h-9"
              disabled={busy}
              onClick={() => run(() => api.giveExtra(person.user_id, 0))}
            >
              Decline
            </Button>
          )}
        </div>
        <p className="text-xs text-muted-foreground">Used after their plan's own requests run out. They don't expire.</p>
      </form>

      {person.user_id !== me?.user_id && (
        <div className="flex flex-wrap items-center gap-3 border-t pt-4">
          {person.status === 'suspended' ? (
            <Button
              variant="outline"
              className="h-11 sm:h-9"
              disabled={busy}
              onClick={() => run(() => api.setStatus(person.user_id, 'active'))}
            >
              Restore access
            </Button>
          ) : confirming ? (
            <>
              <p className="w-full text-sm">
                They'll lose access right away, including through connected agents. Their progress is kept.
              </p>
              <Button
                variant="destructive"
                className="h-11 sm:h-9"
                disabled={busy}
                onClick={() => run(() => api.setStatus(person.user_id, 'suspended'))}
              >
                Suspend
              </Button>
              <Button variant="outline" className="h-11 sm:h-9" disabled={busy} onClick={() => setConfirming(false)}>
                Cancel
              </Button>
            </>
          ) : (
            <Button
              variant="outline"
              className="h-11 sm:h-9"
              disabled={busy}
              onClick={() => {
                setConfirming(true)
                setSaved(false)
              }}
            >
              Suspend…
            </Button>
          )}
        </div>
      )}
      <div aria-live="polite">
        {error ? <ErrorAlert>{error}</ErrorAlert> : saved && <p className="text-sm text-success">Saved</p>}
      </div>
    </div>
  )
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}

const day = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })

const message = (e: unknown) => (e instanceof ApiError ? e.message : 'Could not reach the server')
