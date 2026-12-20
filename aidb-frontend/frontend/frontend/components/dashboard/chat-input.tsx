'use client'

import React, { useState, useRef, useEffect } from 'react'
import { Send, Loader2, Database, Paperclip, FileText, X, BarChart3, Search } from 'lucide-react'
import { cn } from '@/lib/utils'
import { ModeToggle } from './mode-toggle'
import { useI18n } from '@/lib/i18n-context'

const ACCEPTED_DOC_TYPES = '.txt,.csv,.json,.xml,.md,.log,.pdf,.png,.jpg,.jpeg'

interface ChatInputProps {
  onSubmit: (message: string) => void
  onStop?: () => void
  isLoading: boolean
  mode: 'quick' | 'smart'
  onModeChange: (mode: 'quick' | 'smart') => void
  initialValue?: string
  activeDbName?: string
  topSlot?: React.ReactNode
  activeDocument?: string | null
  isUploadingDocument?: boolean
  onUploadDocument?: (file: File) => void
  onClearDocument?: () => void
}

export function ChatInput({
  onSubmit,
  onStop,
  isLoading,
  mode,
  onModeChange,
  initialValue,
  activeDbName,
  topSlot,
  activeDocument,
  isUploadingDocument = false,
  onUploadDocument,
  onClearDocument,
}: ChatInputProps) {
  const { t, language } = useI18n()
  const isTr = language === 'tr'
  const [input, setInput] = useState('')
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (initialValue) {
      setInput(initialValue)
      textareaRef.current?.focus()
    }
  }, [initialValue])

  useEffect(() => {
    const textarea = textareaRef.current
    if (!textarea) return

    const raf = requestAnimationFrame(() => {
      textarea.style.height = 'auto'
      textarea.style.height = `${Math.min(textarea.scrollHeight, 300)}px`
    })

    return () => cancelAnimationFrame(raf)
  }, [input])

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (isLoading) {
      onStop?.()
      return
    }
    if (!input.trim()) return
    onSubmit(input.trim())
    setInput('')
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSubmit(e)
    }
  }

  return (
    <div className="border-t border-border bg-background p-4 md:p-6 pb-8 shrink-0">
      <form onSubmit={handleSubmit} className="max-w-4xl mx-auto flex flex-col gap-2">
        
        {topSlot ? (
          <div className="flex items-center gap-2 mb-1 px-1">
            {topSlot}
          </div>
        ) : activeDbName ? (
          <div className="flex items-center gap-2 mb-1 px-1">
            <div className="flex items-center gap-1.5 px-2.5 py-1 bg-primary/10 border border-primary/20 rounded-full text-[10px] font-bold text-primary animate-in fade-in slide-in-from-left-2">
              <Database className="w-3 h-3" />
              {t.chat.querying} <span className="text-foreground uppercase">{activeDbName}</span>
            </div>
          </div>
        ) : null}

        {activeDocument && (
          <div className="flex flex-wrap items-center gap-2 px-1 animate-in fade-in slide-in-from-bottom-1">
            <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-primary/10 border border-primary/25 text-xs font-semibold text-primary">
              <FileText className="w-3.5 h-3.5" />
              <span className="max-w-[200px] truncate">{activeDocument}</span>
              <button
                type="button"
                onClick={onClearDocument}
                className="ml-0.5 p-0.5 rounded-full hover:bg-primary/20 text-primary transition-colors"
                title={isTr ? 'Belgeyi kaldır' : 'Remove document'}
              >
                <X className="w-3 h-3" />
              </button>
            </div>

            <button
              type="button"
              disabled={isLoading || !activeDbName}
              onClick={() =>
                onSubmit(
                  isTr
                    ? 'Bu belgeyi veritabanı kayıtlarıyla karşılaştır'
                    : 'Compare this document with database records'
                )
              }
              className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-secondary/70 hover:bg-secondary border border-border text-xs font-medium text-foreground transition-all active:scale-95 disabled:opacity-50"
            >
              <BarChart3 className="w-3.5 h-3.5 text-primary" />
              <span>{isTr ? 'Bu belgeyi veritabanı kayıtlarıyla karşılaştır' : 'Compare this document with database records'}</span>
            </button>

            <button
              type="button"
              disabled={isLoading || !activeDbName}
              onClick={() =>
                onSubmit(
                  isTr
                    ? 'Belgedeki kurallara uymayan kayıtları bul'
                    : 'Find records that violate the rules in this document'
                )
              }
              className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-secondary/70 hover:bg-secondary border border-border text-xs font-medium text-foreground transition-all active:scale-95 disabled:opacity-50"
            >
              <Search className="w-3.5 h-3.5 text-amber-500" />
              <span>{isTr ? 'Belgedeki kurallara uymayan kayıtları bul' : 'Find records that violate the rules in this document'}</span>
            </button>

            <button
              type="button"
              disabled={isLoading || !activeDbName}
              onClick={() =>
                onSubmit(
                  isTr
                    ? 'Bu belgeyi veritabanına aktar'
                    : 'Import this document into database'
                )
              }
              className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-secondary/70 hover:bg-secondary border border-border text-xs font-medium text-foreground transition-all active:scale-95 disabled:opacity-50"
            >
              <Database className="w-3.5 h-3.5 text-primary" />
              <span>{isTr ? 'Bu belgeyi veritabanına aktar' : 'Import this document into database'}</span>
            </button>
          </div>
        )}

        <div className="relative flex items-end shadow-sm bg-secondary/20 rounded-xl border border-border transition-all duration-500 hover:shadow-md focus-within:border-primary focus-within:ring-1 focus-within:ring-primary focus-within:shadow-[0_8px_30px_rgb(5,150,105,0.12)] focus-within:-translate-y-1">
          <input
            ref={fileInputRef}
            type="file"
            accept={ACCEPTED_DOC_TYPES}
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0]
              if (file) onUploadDocument?.(file)
              e.target.value = ''
            }}
          />
          <button
            type="button"
            disabled={isUploadingDocument}
            onClick={() => fileInputRef.current?.click()}
            title={isTr ? 'Belge Ekle' : 'Attach Document'}
            aria-label={isTr ? 'Belge Ekle' : 'Attach Document'}
            className="ml-2 mb-2.5 p-2 rounded-lg text-muted-foreground hover:text-primary hover:bg-primary/10 transition-colors cursor-pointer disabled:opacity-50 flex-shrink-0"
          >
            {isUploadingDocument ? (
              <Loader2 className="w-5 h-5 animate-spin text-primary" />
            ) : (
              <Paperclip className="w-5 h-5" />
            )}
          </button>
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={t.chat.placeholder}
            
            disabled={isLoading || !activeDbName} 
            rows={1}
            autoFocus
            className="flex-1 max-h-[300px] min-h-[56px] w-full px-3 py-4 pr-32 text-[15px] bg-transparent resize-none outline-none placeholder:text-muted-foreground/70 disabled:opacity-50 !ring-0 !border-0 leading-relaxed"
          />
          <div className="absolute right-2 bottom-2 flex items-center gap-2">
            <ModeToggle mode={mode} onModeChange={onModeChange} />
            <button
              type="submit"
              className={cn(
                "p-2 rounded-lg transition-all duration-300 active:scale-[0.85] hover:scale-[1.05] cursor-pointer outline-none focus-visible:ring-2 focus-visible:ring-foreground group",
                isLoading 
                  ? "bg-destructive text-destructive-foreground hover:bg-destructive/90" 
                  : "bg-primary text-primary-foreground hover:bg-primary/90 hover:shadow-[0_0_16px_rgba(16,185,129,0.3)] disabled:bg-secondary disabled:text-muted-foreground disabled:cursor-not-allowed"
              )}
              disabled={(!input.trim() && !isLoading) || (!activeDbName && !isLoading)}
              aria-label={isLoading ? "Durdur" : "Gönder"}
            >
              {isLoading ? (
                <div className="relative flex items-center justify-center">
                  <Loader2 className="w-5 h-5 animate-spin opacity-20" />
                  <div className="absolute w-2 h-2 bg-current rounded-sm" />
                </div>
              ) : (
                <Send className="w-5 h-5 transition-transform duration-300 group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
              )}
            </button>
          </div>
        </div>

        <div className="flex items-center justify-between text-xs text-muted-foreground px-1">
          <span className="opacity-70">
            {activeDbName ? t.chat.naturalLanguage : t.chat.connRequired}
          </span>
          <span className="hidden sm:inline">
            <kbd className="px-1.5 py-0.5 rounded-md bg-secondary border border-border text-foreground font-mono text-[10px]">Enter</kbd> {t.chat.send}
          </span>
        </div>
      </form>
    </div>
  )
}