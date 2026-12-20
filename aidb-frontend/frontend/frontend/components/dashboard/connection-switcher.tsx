'use client'

import React, { useState, useEffect, useCallback, useRef } from 'react'
import { ChevronDown, Check, Loader2, Database, RefreshCw } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useI18n } from '@/lib/i18n-context'
import { useToast } from '@/hooks/use-toast'
import { DbBrandIcon } from './db-icons'
import type { DatabaseMetadata } from './database-modal'

interface SavedDbProfile {
  id: number
  dbName: string
  dbType: string
  connectionUrl?: string
}

interface ConnectionSwitcherProps {
  apiEndpoint: string
  activeDatabase: { id: number | null; dbName: string; dbType?: string; connectionUrl?: string } | null
  onSwitchSuccess: (meta: DatabaseMetadata) => void
  refreshTrigger?: number
  openDirection?: 'down' | 'up'
}

export function ConnectionSwitcher({
  apiEndpoint,
  activeDatabase,
  onSwitchSuccess,
  refreshTrigger = 0,
  openDirection = 'down',
}: ConnectionSwitcherProps) {
  const { language } = useI18n()
  const isTr = language === 'tr'
  const { toast } = useToast()

  const [profiles, setProfiles] = useState<SavedDbProfile[]>([])
  const [isOpen, setIsOpen] = useState(false)
  const [switchingId, setSwitchingId] = useState<number | null>(null)
  const containerRef = useRef<HTMLDivElement>(null)

  const loadProfiles = useCallback(async () => {
    const token = localStorage.getItem('token')
    if (!token) return
    const role = (localStorage.getItem('role') || 'USER').toUpperCase()
    const isAdmin = role.includes('ADMIN')
    const endpoint = isAdmin ? `${apiEndpoint}/api/admin/databases` : `${apiEndpoint}/api/v1/databases/me`
    try {
      const res = await fetch(endpoint, {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (res.ok) {
        const data = await res.json()
        if (Array.isArray(data)) {
          setProfiles(data)
        }
      }
    } catch {
      // Backend henüz kapalıysa sessiz geç
    }
  }, [apiEndpoint])

  useEffect(() => {
    loadProfiles()
  }, [loadProfiles, refreshTrigger])

  // Dışarı tıklandığında menüyü kapat
  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setIsOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [])

  const handleSelectProfile = async (profile: SavedDbProfile) => {
    if (switchingId !== null) return
    const token = localStorage.getItem('token')
    if (!token) return

    setSwitchingId(profile.id)
    setIsOpen(false)

    const requestId = crypto.randomUUID()
    const es = new EventSource(`${apiEndpoint}/api/sse/subscribe/${requestId}`)
    const timer = setTimeout(() => {
      es.close()
      setSwitchingId(null)
      toast({
        title: isTr ? 'Bağlantı Zaman Aşımı' : 'Connection Timeout',
        description: isTr ? `${profile.dbName} yanıt vermedi.` : `${profile.dbName} did not respond.`,
        variant: 'destructive',
      })
    }, 30000)

    es.addEventListener('query_result', (ev: any) => {
      clearTimeout(timer)
      try {
        const parsed = JSON.parse(ev.data)
        if (parsed.status === 'SUCCESS') {
          const suggestions = Array.isArray(parsed.resultData) ? parsed.resultData : []
          onSwitchSuccess({
            id: profile.id,
            dbName: profile.dbName,
            dbType: profile.dbType,
            connectionUrl: profile.connectionUrl,
            suggestions,
          })
          toast({
            title: isTr ? 'Veritabanı Değiştirildi' : 'Database Switched',
            description: isTr
              ? `${profile.dbName} (${profile.dbType.toUpperCase()}) bağlantısı aktif.`
              : `Connected to ${profile.dbName} (${profile.dbType.toUpperCase()}).`,
          })
        } else {
          toast({
            title: isTr ? 'Bağlantı Hatası' : 'Connection Error',
            description: parsed.errorMessage || (isTr ? 'Bağlantı başarısız.' : 'Connection failed.'),
            variant: 'destructive',
          })
        }
      } catch {
        // ignore
      } finally {
        es.close()
        setSwitchingId(null)
      }
    })

    es.onerror = () => {
      clearTimeout(timer)
      es.close()
      setSwitchingId(null)
      toast({
        title: isTr ? 'Bağlantı Hatası' : 'Connection Error',
        description: isTr
          ? `${profile.dbName} için sunucu yanıt akışı (SSE) kesildi.`
          : `Server event stream (SSE) interrupted for ${profile.dbName}.`,
        variant: 'destructive',
      })
    }

    try {
      const res = await fetch(`${apiEndpoint}/api/v1/connect`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ requestId, dbId: profile.id, type: 'CONNECT', language }),
      })

      if (!res.ok) {
        clearTimeout(timer)
        es.close()
        const errData = await res.json().catch(() => ({}))
        throw new Error(errData.error || (isTr ? 'Bağlantı başlatılamadı.' : 'Failed to initiate connection.'))
      }
    } catch (err: any) {
      clearTimeout(timer)
      es.close()
      setSwitchingId(null)
      toast({
        title: isTr ? 'Bağlantı Hatası' : 'Connection Error',
        description: err?.message || 'Error',
        variant: 'destructive',
      })
    }
  }

  return (
    <div ref={containerRef} className="relative flex items-center gap-2">
      <button
        type="button"
        onClick={() => {
          if (!isOpen) loadProfiles()
          setIsOpen((v) => !v)
        }}
        disabled={switchingId !== null}
        className={cn(
          'flex items-center gap-2 px-3 py-1.5 rounded-xl border text-xs font-bold transition-all cursor-pointer shadow-sm',
          activeDatabase
            ? 'bg-card/80 border-primary/30 text-foreground hover:border-primary/60'
            : 'bg-secondary/50 border-border text-muted-foreground hover:text-foreground hover:border-primary/40'
        )}
      >
        {switchingId !== null ? (
          <Loader2 className="w-4 h-4 animate-spin text-primary" />
        ) : activeDatabase ? (
          <DbBrandIcon type={activeDatabase.dbType || 'mssql'} className="w-4 h-4" />
        ) : (
          <Database className="w-3.5 h-3.5 text-muted-foreground" />
        )}
        <span className="max-w-[180px] truncate">
          {switchingId !== null
            ? (isTr ? 'Bağlanılıyor...' : 'Connecting...')
            : activeDatabase
              ? activeDatabase.dbName
              : (isTr ? 'Hızlı Profil Seç' : 'Quick Switch DB')}
        </span>
        {activeDatabase?.dbType && switchingId === null && (
          <span className="text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-primary/10 text-primary">
            {activeDatabase.dbType}
          </span>
        )}
        <ChevronDown className={cn('w-3.5 h-3.5 text-muted-foreground transition-transform', isOpen && 'rotate-180')} />
      </button>

      {isOpen && (
        <div
          className={cn(
            'absolute left-0 w-72 z-50 rounded-2xl bg-card border border-border shadow-2xl py-2 animate-in fade-in zoom-in-95 duration-150',
            openDirection === 'up' ? 'bottom-full mb-2' : 'top-full mt-2'
          )}
        >
          <div className="flex items-center justify-between px-3.5 pb-2 mb-1 border-b border-border/60">
            <span className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">
              {isTr ? 'Kayıtlı Veritabanı Profilleri' : 'Saved Database Profiles'}
            </span>
            <button
              type="button"
              onClick={loadProfiles}
              className="p-1 rounded-lg hover:bg-secondary text-muted-foreground hover:text-foreground transition-colors"
              title={isTr ? 'Listeyi Yenile' : 'Refresh List'}
            >
              <RefreshCw className="w-3 h-3" />
            </button>
          </div>

          {profiles.length === 0 ? (
            <div className="px-4 py-5 text-center text-xs text-muted-foreground">
              {isTr
                ? 'Kayıtlı profil bulunamadı. Yeni bağlantı kurarken "Profil olarak kaydet" seçeneğini işaretleyebilirsiniz.'
                : 'No saved profiles yet. Enable "Save as profile" when connecting to a database.'}
            </div>
          ) : (
            <div className="max-h-64 overflow-y-auto custom-scrollbar">
              {profiles.map((p) => {
                const isActive = activeDatabase?.id === p.id || activeDatabase?.dbName === p.dbName
                return (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => handleSelectProfile(p)}
                    className={cn(
                      'w-full flex items-center justify-between px-3.5 py-2.5 text-left transition-colors cursor-pointer',
                      isActive ? 'bg-primary/10 text-primary' : 'text-foreground hover:bg-secondary/70'
                    )}
                  >
                    <span className="flex items-center gap-2.5 min-w-0">
                      <DbBrandIcon type={p.dbType} className="w-5 h-5" />
                      <span className="flex flex-col min-w-0">
                        <span className="text-xs font-bold truncate">{p.dbName}</span>
                        <span className="text-[10px] uppercase tracking-wider text-muted-foreground font-semibold">
                          {p.dbType}
                        </span>
                      </span>
                    </span>
                    {isActive && <Check className="w-4 h-4 text-primary shrink-0" />}
                  </button>
                )
              })}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
