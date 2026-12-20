'use client'

import React from 'react'
import { X, Clock, Play, Eye, Trash2, Database, Loader2, Code2 } from 'lucide-react'
import { useI18n } from '@/lib/i18n-context'
import { cn } from '@/lib/utils'

export interface HeldQueryItem {
  id: string
  requestId: string
  sql: string
  prompt?: string
  dbId?: number | null
  dbName?: string
  dbType?: string
  connectionUrl?: string
  createdAt: string
}

interface HeldQueriesDrawerProps {
  isOpen: boolean
  onClose: () => void
  items: HeldQueryItem[]
  busyItemId: string | null
  onUpdateSql: (id: string, sql: string) => void
  onPreview: (item: HeldQueryItem) => void
  onExecute: (item: HeldQueryItem) => void
  onRemove: (id: string) => void
  onClearAll: () => void
}

export function HeldQueriesDrawer({
  isOpen,
  onClose,
  items,
  busyItemId,
  onUpdateSql,
  onPreview,
  onExecute,
  onRemove,
  onClearAll,
}: HeldQueriesDrawerProps) {
  const { language, t } = useI18n()
  const isTr = language === 'tr'
  const h = t.heldQueries

  if (!isOpen) return null

  const formatDate = (iso: string) => {
    try {
      return new Date(iso).toLocaleString(isTr ? 'tr-TR' : 'en-US', {
        day: '2-digit',
        month: '2-digit',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      })
    } catch {
      return iso
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-background/60 backdrop-blur-sm" onClick={onClose} />

      <div className="relative w-full max-w-lg bg-card border-l border-border shadow-2xl h-full flex flex-col animate-in slide-in-from-right duration-200">
        {/* Başlık */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-border">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-indigo-500/10 border border-indigo-500/25 flex items-center justify-center text-indigo-500">
              <Clock className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-foreground">{h.title}</h2>
              <p className="text-[11px] text-muted-foreground">
                {items.length} {h.subtitleCount}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            {items.length > 0 && (
              <button
                type="button"
                onClick={onClearAll}
                disabled={Boolean(busyItemId)}
                className="px-2.5 py-1.5 rounded-lg text-[11px] font-semibold text-muted-foreground hover:text-destructive hover:bg-destructive/10 transition-colors disabled:opacity-50"
              >
                {h.clearAll}
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              className="p-2 rounded-lg hover:bg-secondary text-muted-foreground hover:text-foreground transition-colors"
              aria-label={h.close}
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Liste */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {items.length === 0 ? (
            <div className="h-full min-h-[260px] flex flex-col items-center justify-center text-center px-6 gap-3">
              <div className="w-12 h-12 rounded-2xl bg-secondary/60 border border-border flex items-center justify-center text-muted-foreground">
                <Clock className="w-6 h-6" />
              </div>
              <div className="space-y-1">
                <p className="text-sm font-semibold text-foreground">{h.emptyTitle}</p>
                <p className="text-xs text-muted-foreground leading-relaxed">{h.emptyDesc}</p>
              </div>
            </div>
          ) : (
            items.map((item) => {
              const isBusy = busyItemId === item.id
              const canPreview = /^\s*(INSERT\s+INTO\b|UPDATE\s+\S+\s+SET\b|DELETE\s+FROM\b)/i.test(item.sql || '')

              return (
                <div
                  key={item.id}
                  className="rounded-xl border border-border bg-secondary/20 p-3.5 space-y-3 transition-all hover:border-indigo-500/30"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="space-y-1 min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        {item.dbName && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-primary/10 border border-primary/20 text-[10px] font-bold text-primary uppercase">
                            <Database className="w-3 h-3" />
                            {item.dbName}
                            {item.dbType ? ` • ${item.dbType.toUpperCase()}` : ''}
                          </span>
                        )}
                        <span className="text-[10px] text-muted-foreground font-mono">
                          {formatDate(item.createdAt)}
                        </span>
                      </div>
                      {item.prompt && (
                        <p className="text-xs text-foreground/90 font-medium line-clamp-2">
                          {item.prompt}
                        </p>
                      )}
                    </div>

                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => onRemove(item.id)}
                      className="p-1.5 rounded-lg text-muted-foreground hover:text-destructive hover:bg-destructive/10 transition-colors shrink-0 disabled:opacity-50"
                      title={h.remove}
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>

                  {/* Düzenlenebilir SQL */}
                  <div className="space-y-1">
                    <div className="flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                      <Code2 className="w-3 h-3" />
                      <span>SQL</span>
                    </div>
                    <textarea
                      value={item.sql}
                      disabled={isBusy}
                      onChange={(e) => onUpdateSql(item.id, e.target.value)}
                      spellCheck={false}
                      className="w-full min-h-[84px] max-h-[200px] p-3 rounded-lg border border-border bg-background font-mono text-[11px] text-emerald-500 dark:text-emerald-400 resize-y outline-none focus:border-primary focus:ring-1 focus:ring-primary/40"
                    />
                  </div>

                  {/* Aksiyonlar */}
                  <div className="flex items-center justify-end gap-2 pt-1">
                    {canPreview && (
                      <button
                        type="button"
                        disabled={Boolean(busyItemId)}
                        onClick={() => onPreview(item)}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-amber-600 dark:text-amber-400 text-[11px] font-bold transition-all active:scale-95 disabled:opacity-50"
                      >
                        <Eye className="w-3.5 h-3.5" />
                        <span>{h.preview}</span>
                      </button>
                    )}

                    <button
                      type="button"
                      disabled={Boolean(busyItemId) || !item.sql.trim()}
                      onClick={() => onExecute(item)}
                      className={cn(
                        'inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-primary hover:bg-primary/90 text-primary-foreground text-[11px] font-bold transition-all active:scale-95 disabled:opacity-50 shadow-sm'
                      )}
                    >
                      {isBusy ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <Play className="w-3.5 h-3.5" />
                      )}
                      <span>{isBusy ? h.running : h.run}</span>
                    </button>
                  </div>
                </div>
              )
            })
          )}
        </div>
      </div>
    </div>
  )
}
