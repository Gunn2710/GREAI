import { SignIn, SignOutButton, UserButton, useAuth, useUser } from '@clerk/react'
import { GraduationCap } from 'lucide-react'
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { AppLoading } from '@/components/Loading'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { AccountContext } from './account'
import { api, ApiError, getDevUser, setDevUser, setTokenProvider, SIGNUPS_PAUSED, SUSPENDED } from './api'
import { clerkEnabled } from './clerk'
import type { Me } from './types'

/** Clerk is on when a publishable key is configured (VITE_CLERK_PUBLISHABLE_KEY in the root .env). */

type Access = 'checking' | 'approved' | 'denied' | 'suspended' | 'paused'

const REFUSED: Record<string, Access> = { [SUSPENDED]: 'suspended', [SIGNUPS_PAUSED]: 'paused' }

/** Asks the server whether this user may use the app, and as what. */
function useAccess(who: string | null | undefined): { state: Access; me: Me | null; refresh: () => void } {
  const [access, setAccess] = useState<{ who: string; state: Access; me: Me | null } | null>(null)

  useEffect(() => {
    if (!who) return
    let cancelled = false
    api
      .me()
      .then((me) => !cancelled && setAccess({ who, state: 'approved', me }))
      .catch((e) => {
        if (cancelled) return
        // Only a refusal blocks the app; other errors surface on the pages.
        const refused = e instanceof ApiError && e.status === 403
        const state = refused ? (REFUSED[e.message] ?? 'denied') : 'approved'
        setAccess({ who, state, me: null })
      })
    return () => {
      cancelled = true
    }
  }, [who])

  const refresh = useCallback(() => {
    api.me().then((me) => setAccess((a) => a && { ...a, me }), () => {})
  }, [])

  return access && access.who === who ? { ...access, refresh } : { state: 'checking', me: null, refresh }
}

/** Shows Clerk's sign-in until there is a session, checks with the API that
 *  the account is approved, then sends every API request with the session
 *  token. Must render inside <ClerkProvider>. */
export function AuthGate({ children }: { children: ReactNode }) {
  const { isLoaded, isSignedIn, userId, getToken } = useAuth()

  if (isSignedIn) {
    // Set during render, not in an effect: children's effects (their first API
    // calls) run before this component's effects would.
    setTokenProvider(() => getToken())
  }

  const { state, me, refresh } = useAccess(isSignedIn ? userId : null)

  if (!isLoaded || (isSignedIn && state === 'checking')) {
    return <AppLoading />
  }
  if (!isSignedIn) {
    return (
      <AuthScreen>
        <p className="text-sm text-muted-foreground">Sign in to keep your progress across devices.</p>
        {/* One box for both: someone new gets an account, if Clerk's access mode lets them. */}
        <SignIn routing="hash" withSignUp />
      </AuthScreen>
    )
  }
  if (state === 'denied') return <NotApproved />
  if (state === 'suspended') return <Suspended action={<SignOut />} />
  if (state === 'paused') {
    return (
      <Refused title="Sign-ups are paused" action={<SignOut />}>
        GRE Prep isn't taking new people right now. Please try again later. If you already use it, sign in with the
        account you used before.
      </Refused>
    )
  }
  return <AccountContext.Provider value={{ me, refresh }}>{children}</AccountContext.Provider>
}

/** The same check without sign-in (dev mode), for the user id picked in Settings. */
export function DevGate({ children }: { children: ReactNode }) {
  const { state, me, refresh } = useAccess(getDevUser())
  if (state === 'checking') return <AppLoading />
  if (state === 'suspended') {
    const switchBack = () => {
      setDevUser('dev-user')
      window.location.assign('/')
    }
    return <Suspended action={<Button onClick={switchBack}>Switch to dev-user</Button>} />
  }
  return <AccountContext.Provider value={{ me, refresh }}>{children}</AccountContext.Provider>
}

function NotApproved() {
  const { user } = useUser()
  return (
    <Refused title="Access not approved" action={<SignOut />}>
      {user?.primaryEmailAddress?.emailAddress ?? 'This account'} isn't on the approved list for this app. Sign in with
      an approved account, or ask the owner for access.
    </Refused>
  )
}

function Suspended({ action }: { action: ReactNode }) {
  return (
    <Refused title="Account suspended" action={action}>
      You can't use the app right now. Your progress is saved. If you think this is a mistake, contact the owner.
    </Refused>
  )
}

function SignOut() {
  return (
    <SignOutButton>
      <Button>Sign out</Button>
    </SignOutButton>
  )
}

function Refused({ title, action, children }: { title: string; action: ReactNode; children: ReactNode }) {
  return (
    <AuthScreen>
      <Card className="w-full max-w-sm text-center">
        <CardHeader>
          <CardTitle className="text-lg">{title}</CardTitle>
          <CardDescription>{children}</CardDescription>
        </CardHeader>
        <CardContent>{action}</CardContent>
      </Card>
    </AuthScreen>
  )
}

function AuthScreen({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-svh flex-col items-center justify-center gap-3 px-4 py-6">
      <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
        <GraduationCap className="size-6" />
        GRE Prep
      </h1>
      {children}
    </div>
  )
}

/** Clerk's account menu (profile, sign out), or nothing in dev mode. */
export function AccountButton() {
  return clerkEnabled ? <UserButton /> : null
}
