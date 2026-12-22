'use client'

import dynamic from 'next/dynamic'
import { User, Bot, AlertCircle, Loader2, ShieldAlert, AlertTriangle, RotateCcw, CheckCircle2, Download, CornerDownRight } from 'lucide-react'
import type { ChatMessage } from '@/lib/types'
import { ResultCard } from './result-card'
import { cn } from '@/lib/utils'
import { useI18n } from '@/lib/i18n-context'

const Plot = dynamic<any>(() => import('react-plotly.js'), {
  ssr: false,
  loading: () => (
    <div className="h-64 w-full flex flex-col items-center justify-center bg-secondary/20 rounded-xl border border-dashed border-border/50 animate-pulse">
      <Loader2 className="w-5 h-5 animate-spin text-muted-foreground mb-2" />
      <span className="text-sm text-muted-foreground">Grafik render ediliyor...</span>
    </div>
  ),
})

interface ChatMessageProps {
  message: ChatMessage
  onGenerateChart?: () => void
  onRestoreAction?: (prompt: string) => void
  onUndoDml?: (auditId: number, messageId: string) => void
  undoingAuditId?: number | null
  onDownloadDocument?: (filename: string) => void
  onFollowUpClick?: (prompt: string) => void
  onScheduleReport?: (sql: string) => void
}

export function ChatMessageBubble({ message, onGenerateChart, onRestoreAction, onUndoDml, undoingAuditId, onDownloadDocument, onFollowUpClick, onScheduleReport }: ChatMessageProps) {
  const { language } = useI18n()
  const isTr = language === 'tr'
  const isUser = message.role === 'user'

  const isUserSystemAction = isUser && (
    message.content.startsWith('[SYSTEM_ARCHIVE]') || 
    message.content.startsWith('[SYSTEM_RESTORE]') ||
    message.content === 'Tüm Tablo Geçmişini Görüntüleme İsteği (System Archive)' ||
    message.content === 'Geçmiş Versiyona Dönüş İsteği (System Restore)'
  );

  if (isUserSystemAction) return null;

  const renderChart = () => {
    if (!message.showChart) return null;
    const chartSource = message.chart || message.chartCode
    if (!chartSource) return null

    try {
      let chartData: any
      if (typeof chartSource === 'string') {
        try { chartData = JSON.parse(chartSource); if (typeof chartData === 'string') chartData = JSON.parse(chartData) } 
        catch { return null }
      } else { chartData = chartSource }

      if (!chartData || !chartData.data) return null

      return (
        <div className="w-full bg-card rounded-xl border border-border shadow-sm overflow-hidden p-5 my-4">
          <Plot
            data={chartData.data.map((trace: any) => ({
              ...trace,
              marker: { ...trace.marker, color: trace.marker?.color || 'var(--primary)' },
              line: { ...trace.line, color: trace.line?.color || 'var(--primary)', width: 2, shape: 'spline' },
              fillcolor: 'var(--glow)',
            }))}
            layout={{
              ...chartData.layout,
              autosize: true,
              paper_bgcolor: 'rgba(0,0,0,0)',
              plot_bgcolor: 'rgba(0,0,0,0)',
              margin: { l: 40, r: 20, t: 20, b: 40 },
              font: { family: 'inherit', size: 12, color: 'var(--muted-foreground)' },
              xaxis: { ...chartData.layout?.xaxis, gridcolor: 'var(--border)', linecolor: 'var(--border)', zeroline: false },
              yaxis: { ...chartData.layout?.yaxis, gridcolor: 'var(--border)', linecolor: 'var(--border)', zeroline: false },
              hovermode: 'x unified',
              showlegend: chartData.data.length > 1,
              legend: { orientation: 'h', y: -0.2, font: { color: 'var(--muted-foreground)' } }
            }}
            useResizeHandler={true}
            style={{ width: '100%', minHeight: '350px' }}
            config={{ displayModeBar: false, responsive: true }}
          />
        </div>
      )
    } catch { return null }
  }

  const isWarningMessage = !isUser && message.content.includes('⚠️');
  const isErrorMessage = !isUser && (
    message.content.toLowerCase().includes('yetki') || 
    message.content.toLowerCase().includes('reddedildi') || 
    message.content.toLowerCase().includes('hata:') ||
    message.content.toLowerCase().includes('error:')
  );

  return (
    <div className={cn('flex gap-4 w-full group animate-in slide-in-from-bottom-2 duration-500 ease-[cubic-bezier(0.23,1,0.32,1)]', isUser ? 'flex-row-reverse' : 'flex-row')}>
      <div className={cn(
          'flex-shrink-0 w-10 h-10 rounded-full flex items-center justify-center mt-1 outline-none shadow-sm border border-border/50', 
          isUser 
            ? 'bg-secondary text-foreground' 
            : isErrorMessage
              ? 'bg-red-500/10 text-red-500 border-red-500/20'
              : isWarningMessage
                ? 'bg-amber-500/10 text-amber-500 border-amber-500/20'
                : 'bg-primary text-primary-foreground'
        )}>
        {isUser ? <User className="w-5 h-5" /> : isErrorMessage ? <ShieldAlert className="w-5 h-5" /> : isWarningMessage ? <AlertTriangle className="w-5 h-5" /> : <Bot className="w-5 h-5" />}
      </div>

      <div className={cn('flex-1 max-w-[85%] space-y-2', isUser ? 'items-end text-right' : 'items-start text-left')}>
        {/* Adlandırma / Saat (Sadece hoverda göster) */}
        <div className={cn("text-[11px] font-medium text-muted-foreground px-1 space-x-2 flex", isUser && "justify-end")}>
           <span className="font-semibold text-foreground/80">{isUser ? (isTr ? 'Siz' : 'You') : 'AIDB Intelligence'}</span>
           <span className="opacity-0 group-hover:opacity-100 transition-opacity">
            {message.timestamp.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
           </span>
        </div>

        <div className={cn(
            'px-5 py-4 rounded-2xl shadow-sm text-[15px] leading-relaxed relative w-fit transition-all duration-300 hover:-translate-y-[2px] cursor-default',
            isUser 
              ? 'bg-secondary/60 ml-auto border border-border border-b-0 border-r-0 rounded-tr-sm text-foreground' 
              : isErrorMessage
                ? 'bg-red-500/10 border border-red-500/20 text-red-700 dark:text-red-400 rounded-tl-sm shadow-[0_0_10px_rgba(239,68,68,0.1)]'
                : isWarningMessage
                  ? 'bg-amber-500/10 border border-amber-500/20 text-amber-700 dark:text-amber-400 rounded-tl-sm shadow-[0_0_10px_rgba(245,158,11,0.1)]'
                  : 'bg-card border border-border rounded-tl-sm text-foreground'
          )}>
          {message.isLoading ? (
            <div className="flex items-center gap-2 text-muted-foreground">
              <Loader2 className="w-4 h-4 animate-spin" />
              <span>{isTr ? 'Veriler analiz ediliyor...' : 'Analyzing data...'}</span>
            </div>
          ) : (
            <>
              {message.isFailover && (
                <div className="flex items-center gap-1.5 text-amber-500 mb-2 text-xs font-bold uppercase tracking-wide">
                  <AlertCircle className="w-3.5 h-3.5" />
                  <span>{isTr ? 'Doğrudan SQL Yürütme Modu' : 'Direct SQL Execution Mode'}</span>
                </div>
              )}
              <div className="whitespace-pre-wrap">
                {message.content.startsWith('[SYSTEM_ARCHIVE]') 
                  ? (isTr ? "Sistem Arşiv Geçmişi (Temporal History) yükleniyor..." : "Loading System Archive (Temporal History)...")
                  : message.content.startsWith('[SYSTEM_RESTORE]')
                    ? (isTr ? "Sistem Geri Yükleme Protokolü (Native Restore) hazırlanıyor..." : "Preparing System Restore Protocol (Native Restore)...")
                    : isUser
                      ? message.content
                      : message.content
                          .replace(/^\s*#{1,6}\s*/gm, '')
                          .replace(/\*\*(.*?)\*\*/g, '$1')
                          .replace(/^\s*[-*_]{3,}\s*$/gm, '')
                          .replace(/\n{3,}/g, '\n\n')
                          .trim()}
              </div>
            </>
          )}
        </div>

        {!message.isLoading && !isUser && (() => {
          const detected = new Set<string>(message.generatedFiles || [])
          const textMatches = (message.content || '').match(/(?:shared-docs[\\/])?([A-Za-z0-9_.-]+\.(?:csv|txt|json|xml|md|log|pdf))/gi) || []
          if (/(?:oluşturuldu|kaydedildi|hazırlandı|yazıldı|created|saved|generated|exported)/i.test(message.content || '')) {
            for (const m of textMatches) {
              const clean = m.replace(/^shared-docs[\\/]/i, '')
              if (clean) detected.add(clean)
            }
          }
          const files = Array.from(detected)
          if (files.length === 0) return null
          return (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {files.map((fname) => (
                <button
                  key={fname}
                  type="button"
                  onClick={() => onDownloadDocument?.(fname)}
                  className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-primary/10 hover:bg-primary/20 border border-primary/25 text-primary text-xs font-bold transition-all active:scale-95"
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>{isTr ? `Raporu İndir (${fname})` : `Download Report (${fname})`}</span>
                </button>
              ))}
            </div>
          )
        })()}

        {!message.isLoading && renderChart()}

        {!message.isLoading && message.dmlAuditId != null && (
          <div className="mt-2 flex items-center gap-2">
            {message.dmlUndone ? (
              <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-emerald-500 text-xs font-semibold">
                <CheckCircle2 className="w-3.5 h-3.5" />
                {isTr ? 'Geri Alındı' : 'Undone'}
              </span>
            ) : (
              <button
                type="button"
                disabled={undoingAuditId === message.dmlAuditId}
                onClick={() => onUndoDml?.(message.dmlAuditId!, message.id)}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-amber-500 text-xs font-bold transition-all active:scale-95 disabled:opacity-50"
              >
                {undoingAuditId === message.dmlAuditId ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <RotateCcw className="w-3.5 h-3.5" />
                )}
                {isTr ? 'Geri Al' : 'Undo'}
              </button>
            )}
          </div>
        )}

        {!message.isLoading && !isUser && message.rewrittenPrompt && (
          <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-secondary/50 border border-border text-[11px] text-muted-foreground max-w-full">
            <CornerDownRight className="w-3 h-3 shrink-0 text-primary" />
            <span className="font-semibold text-foreground/75 shrink-0">
              {isTr ? 'Takip bağlamı:' : 'Follow-up context:'}
            </span>
            <span className="truncate">{message.rewrittenPrompt}</span>
          </div>
        )}

        {!message.isLoading && message.sql && !message.isAwaitingApproval && (
          <div className="mt-4 w-full">
            <ResultCard 
              sql={message.sql} 
              data={message.data || []} 
              executionTime={message.executionTime} 
              totalTime={message.totalTime}
              cacheHit={message.cacheHit}
              rowCount={message.rowCount} 
              onGenerateChart={onGenerateChart}
              onRestoreAction={onRestoreAction}
              onScheduleReport={onScheduleReport}
            />
          </div>
        )}

        {!message.isLoading && !isUser && onFollowUpClick && message.followUpSuggestions && message.followUpSuggestions.length > 0 && (
          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            {message.followUpSuggestions.map((item, idx) => (
              <button
                key={`${message.id}-fu-${idx}`}
                type="button"
                onClick={() => onFollowUpClick(item.prompt)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-secondary/60 hover:bg-secondary border border-border hover:border-primary/40 text-xs font-medium text-foreground/85 hover:text-foreground transition-all active:scale-95"
                title={item.prompt}
              >
                <CornerDownRight className="w-3 h-3 text-primary shrink-0" />
                <span>{item.label}</span>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}