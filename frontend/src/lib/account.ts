import { createContext, useContext } from 'react'
import type { Me, TierName } from './types'

/** Who is signed in, with their role and tier; null if the server couldn't say.
 * Only for what to show: the server checks every request itself. */
export const AccountContext = createContext<{ me: Me | null; refresh: () => void }>({ me: null, refresh: () => {} })

export const useAccount = () => useContext(AccountContext).me
/** Ask the server again, e.g. after answering someone who asked for more AI. */
export const useRefreshAccount = () => useContext(AccountContext).refresh

export const TIERS: TierName[] = ['free', 'plus', 'complimentary']
export const TIER_LABEL: Record<TierName, string> = { free: 'Free', plus: 'Plus', complimentary: 'Complimentary' }
