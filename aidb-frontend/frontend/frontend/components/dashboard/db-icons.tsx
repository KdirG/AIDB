'use client'

import React from 'react'
import { cn } from '@/lib/utils'

export type SupportedDbType = 'mssql' | 'postgresql' | 'mysql' | 'oracle' | 'firebird'

export interface DbOption {
  value: SupportedDbType
  label: string
  defaultPort: string
}

export const DB_OPTIONS: DbOption[] = [
  { value: 'mssql', label: 'Microsoft SQL Server', defaultPort: '1433' },
  { value: 'postgresql', label: 'PostgreSQL', defaultPort: '5432' },
  { value: 'mysql', label: 'MySQL', defaultPort: '3306' },
  { value: 'oracle', label: 'Oracle', defaultPort: '1521' },
  { value: 'firebird', label: 'Firebird', defaultPort: '3050' },
]

export function DbBrandIcon({ type, className = 'w-5 h-5' }: { type?: string; className?: string }) {
  const key = (type || 'mssql').toLowerCase()

  if (key.includes('postgres')) {
    // PostgreSQL (Mavi stilize fil / DB simgesi)
    return (
      <svg viewBox="0 0 24 24" fill="none" className={cn('shrink-0', className)} aria-hidden="true">
        <rect x="2" y="2" width="20" height="20" rx="6" fill="#336791" fillOpacity="0.14" />
        <path
          d="M15.8 7.6c-1.1-.8-2.6-1-3.9-.6-1.2-.4-2.7-.2-3.7.7-1.4 1.2-1.8 3.3-1.1 5.2.6 1.6 1.9 2.6 3.1 2.7.2 1.2.8 2.1 1.7 2.4.7.2 1.4 0 1.8-.5.2-.3.1-.7-.2-.9-.3-.2-.6-.1-.8.2-.1.1-.3.2-.5.1-.4-.1-.7-.7-.8-1.4.8-.1 1.6-.4 2.3-.9.9 1 2.2 1.1 2.9.3.5-.6.4-1.5-.1-2.1.7-1.4.8-3.8-.7-5.2Z"
          stroke="#336791"
          strokeWidth="1.6"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="10.2" cy="10.5" r="0.9" fill="#336791" />
      </svg>
    )
  }

  if (key.includes('mysql')) {
    // MySQL (Turkuaz & Amber dalga / yunus simgesi)
    return (
      <svg viewBox="0 0 24 24" fill="none" className={cn('shrink-0', className)} aria-hidden="true">
        <rect x="2" y="2" width="20" height="20" rx="6" fill="#00758F" fillOpacity="0.14" />
        <path
          d="M6.5 15.8c1.2-3.6 4.1-7.4 7.7-8.3 1.4-.3 2.7.2 3.3 1.3-.9.2-1.6.8-1.9 1.7 1 .4 1.6 1.2 1.9 2.3-1.4-.2-2.6.2-3.6 1.1-1.2 1-2.1 2.1-3.8 2.6"
          stroke="#00758F"
          strokeWidth="1.7"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <path d="M6.5 17.8h11" stroke="#F29111" strokeWidth="1.7" strokeLinecap="round" />
      </svg>
    )
  }

  if (key.includes('oracle')) {
    // Oracle (İkonik kırmızı elips halka)
    return (
      <svg viewBox="0 0 24 24" fill="none" className={cn('shrink-0', className)} aria-hidden="true">
        <rect x="2" y="2" width="20" height="20" rx="6" fill="#F80000" fillOpacity="0.12" />
        <rect x="5" y="8.5" width="14" height="7" rx="3.5" stroke="#E51919" strokeWidth="2.1" />
      </svg>
    )
  }

  if (key.includes('firebird')) {
    // Firebird (Turuncu-kırmızı alev simgesi)
    return (
      <svg viewBox="0 0 24 24" fill="none" className={cn('shrink-0', className)} aria-hidden="true">
        <rect x="2" y="2" width="20" height="20" rx="6" fill="#EE4B2B" fillOpacity="0.14" />
        <path
          d="M12.3 5.5c.3 2.2-1.2 3.5-2.1 4.6-.9 1.1-1.5 2.1-1.5 3.4 0 2.1 1.6 3.8 3.8 3.8 2.3 0 4-1.8 4-4.2 0-1.9-.9-3.6-2.1-4.8-.1 1-.6 1.7-1.2 2.1.4-1.5.2-3.5-.9-4.9Z"
          fill="#F97316"
          fillOpacity="0.25"
          stroke="#EA580C"
          strokeWidth="1.6"
          strokeLinejoin="round"
        />
        <path
          d="M12.1 17.3c-1.1 0-1.8-.8-1.8-1.8 0-.9.6-1.5 1.3-2.1.6.7 1.3 1.2 1.3 2.2 0 1-.4 1.7-.8 1.7Z"
          fill="#DC2626"
        />
      </svg>
    )
  }

  // Microsoft SQL Server (Varsayılan — Kırmızı/Koyu mavi 4-kare + DB)
  return (
    <svg viewBox="0 0 24 24" fill="none" className={cn('shrink-0', className)} aria-hidden="true">
      <rect x="2" y="2" width="20" height="20" rx="6" fill="#CC2927" fillOpacity="0.13" />
      <rect x="6.5" y="6.5" width="4.8" height="4.8" rx="1" fill="#F25022" />
      <rect x="12.7" y="6.5" width="4.8" height="4.8" rx="1" fill="#7FBA00" />
      <rect x="6.5" y="12.7" width="4.8" height="4.8" rx="1" fill="#00A4EF" />
      <rect x="12.7" y="12.7" width="4.8" height="4.8" rx="1" fill="#FFB900" />
    </svg>
  )
}
