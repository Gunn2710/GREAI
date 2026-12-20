import { createContext, useContext } from 'react'
import type { Me, TierName } from './types'

/** Who is signed in, with their role and tier; null if the server couldn't say.
 * Only for what to show: the server checks every request itself. */
export const AccountContext = createContext<Me | null>(null)

export const useAccount = () => useContext(AccountContext)

export const TIERS: TierName[] = ['free', 'plus', 'complimentary']
export const TIER_LABEL: Record<TierName, string> = { free: 'Free', plus: 'Plus', complimentary: 'Complimentary' }
