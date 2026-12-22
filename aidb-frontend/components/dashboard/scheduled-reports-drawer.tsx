'use client'

import React, { useState, useEffect, useCallback } from 'react'
import { X, CalendarClock, Play, Pause, Trash2, Plus, Loader2, Mail, Webhook, Download, CheckCircle2, AlertCircle, RefreshCw } from 'lucide-react'
import { useI18n } from '@/lib/i18n-context'
import { useToast } from '@/hooks/use-toast'
import { getApiEndpoint } from '@/lib/config'

export interface ScheduledReportItem {
  id: number
  name: string
  ownerUsername: string
  dbId: number
  dbName?: string
  sqlQuery: string
  cronExpression: string
  deliveryType: 'EMAIL' | 'WEBHOOK' | 'BOTH' | string
  recipientEmail?: string
  webhookUrl?: string
  exportFormat: 'XLSX' | 'CSV' | 'JSON' | string
  enabled: boolean
  nextRunAt?: string
  lastRunAt?: string
  lastStatus?: string
  lastRowCount?: number
  lastOutputFile?: string
  lastError?: string
}

interface ScheduledReportsDrawerProps {
  isOpen: boolean
  onClose: () => void
  activeDbId: number | null
  activeDbName?: string
  initialSql?: string
  onDownloadDocument?: (filename: string) => void
  onCountChange?: (count: number) => void
}

const CRON_PRESETS = [
  { labelTr: 'Her Pazartesi 09:00', labelEn: 'Every Monday 09:00', cron: '0 0 9 * * MON' },
  { labelTr: 'Her Gün 09:00', labelEn: 'Every Day 09:00', cron: '0 0 9 * * *' },
  { labelTr: 'Her Saat Başı', labelEn: 'Every Hour', cron: '0 0 * * * *' },
  { labelTr: 'Her Ayın 1. Günü 09:00', labelEn: '1st of Every Month 09:00', cron: '0 0 9 1 * *' },
]

export function ScheduledReportsDrawer({
  isOpen,
  onClose,
  activeDbId,
  activeDbName,
  initialSql,
  onDownloadDocument,
  onCountChange,
}: ScheduledReportsDrawerProps) {
  const { language } = useI18n()
  const isTr = language === 'tr'
  const { toast } = useToast()

  const [schedules, setSchedules] = useState<ScheduledReportItem[]>([])
  const [smtpConfigured, setSmtpConfigured] = useState(false)
  const [isLoading, setIsLoading] = useState(false)
  const [showCreateForm, setShowCreateForm] = useState(false)
  const [runningId, setRunningId] = useState<number | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)

  // Form state
  const [name, setName] = useState('')
  const [sqlQuery, setSqlQuery] = useState('')
  const [cronExpression, setCronExpression] = useState('0 0 9 * * MON')
  const [deliveryType, setDeliveryType] = useState<'EMAIL' | 'WEBHOOK' | 'BOTH'>('EMAIL')
  const [recipientEmail, setRecipientEmail] = useState('')
  const [webhookUrl, setWebhookUrl] = useState('')
  const [exportFormat, setExportFormat] = useState<'XLSX' | 'CSV' | 'JSON'>('XLSX')

  const loadSchedules = useCallback(async () => {
    const token = localStorage.getItem('token')
    if (!token) return
    setIsLoading(true)
    try {
      const res = await fetch(`${getApiEndpoint()}/api/reports/schedules`, {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (res.ok) {
        const data = await res.json()
        const list = Array.isArray(data.schedules) ? data.schedules : []
        setSchedules(list)
        setSmtpConfigured(Boolean(data.smtpConfigured))
        onCountChange?.(list.filter((s: ScheduledReportItem) => s.enabled).length)
      }
    } catch {
      // ignore when backend offline
    } finally {
      setIsLoading(false)
    }
  }, [onCountChange])

  useEffect(() => {
    if (isOpen) {
      loadSchedules()
      if (initialSql && initialSql.trim()) {
        setSqlQuery(initialSql.trim())
        setShowCreateForm(true)
      }
    }
  }, [isOpen, initialSql, loadSchedules])

  if (!isOpen) return null

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    const token = localStorage.getItem('token')
    if (!token) return
    if (!activeDbId) {
      toast({
        title: isTr ? 'Veritabanı Gerekli' : 'Database Required',
        description: isTr
          ? 'Zamanlanmış rapor oluşturmak için kayıtlı bir veritabanı profili bağlı olmalıdır.'
          : 'A saved database profile must be connected to create a scheduled report.',
        variant: 'destructive',
      })
      return
    }
    setIsSubmitting(true)
    try {
      const res = await fetch(`${getApiEndpoint()}/api/reports/schedules`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          name: name.trim() || (isTr ? 'Otomatik Rapor' : 'Scheduled Report'),
          dbId: activeDbId,
          sqlQuery: sqlQuery.trim(),
          cronExpression: cronExpression.trim(),
          deliveryType,
          recipientEmail: recipientEmail.trim(),
          webhookUrl: webhookUrl.trim(),
          exportFormat,
        }),
      })
      const json = await res.json()
      if (!res.ok) {
        throw new Error(json.error || (isTr ? 'Zamanlama oluşturulamadı.' : 'Failed to create schedule.'))
      }
      toast({
        title: isTr ? 'Rapor Zamanlandı' : 'Report Scheduled',
        description: isTr
          ? `"${json.name}" otomatik çalışma listesine eklendi.`
          : `"${json.name}" has been added to the schedule.`,
      })
      setName('')
      setSqlQuery('')
      setRecipientEmail('')
      setWebhookUrl('')
      setShowCreateForm(false)
      await loadSchedules()
    } catch (err: any) {
      toast({
        title: isTr ? 'Hata' : 'Error',
        description: err.message || 'Error',
        variant: 'destructive',
      })
    } finally {
      setIsSubmitting(false)
    }
  }

  const handleToggle = async (id: number) => {
    const token = localStorage.getItem('token')
    if (!token) return
    try {
      const res = await fetch(`${getApiEndpoint()}/api/reports/schedules/${id}/toggle`, {
        method: 'PUT',
        headers: { Authorization: `Bearer ${token}` },
      })
      if (res.ok) {
        await loadSchedules()
      }
    } catch {}
  }

  const handleRunNow = async (item: ScheduledReportItem) => {
    const token = localStorage.getItem('token')
    if (!token) return
    setRunningId(item.id)
    try {
      const res = await fetch(`${getApiEndpoint()}/api/reports/schedules/${item.id}/run-now`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
      })
      const json = await res.json()
      if (!res.ok || json.status === 'ERROR') {
        throw new Error(json.error || (isTr ? 'Çalıştırma hatası.' : 'Execution failed.'))
      }
      toast({
        title: isTr ? 'Rapor Çalıştırıldı' : 'Report Executed',
        description: isTr
          ? `${json.rowCount ?? 0} satır işlendi (${json.status}). Dosya: ${json.outputFile || '-'}`
          : `Processed ${json.rowCount ?? 0} rows (${json.status}). File: ${json.outputFile || '-'}`,
      })
      await loadSchedules()
    } catch (err: any) {
      toast({
        title: isTr ? 'Çalıştırma Hatası' : 'Run Error',
        description: err.message || 'Error',
        variant: 'destructive',
      })
    } finally {
      setRunningId(null)
    }
  }

  const handleDelete = async (id: number) => {
    const token = localStorage.getItem('token')
    if (!token) return
    try {
      const res = await fetch(`${getApiEndpoint()}/api/reports/schedules/${id}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` },
      })
      if (res.ok) {
        await loadSchedules()
      }
    } catch {}
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40 backdrop-blur-[2px]">
      <div className="w-full max-w-lg h-full bg-card border-l border-border shadow-2xl flex flex-col">
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-border">
          <div className="flex items-center gap-2.5">
            <CalendarClock className="w-5 h-5 text-emerald-500" />
            <div>
              <h2 className="text-sm font-bold text-foreground">
                {isTr ? 'Zamanlanmış Raporlar' : 'Scheduled Reports'}
              </h2>
              <p className="text-[11px] text-muted-foreground">
                {isTr
                  ? 'Deterministik Cron zamanlayıcı + SMTP / Webhook gönderimi'
                  : 'Deterministic Cron scheduler + SMTP / Webhook delivery'}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={loadSchedules}
              className="p-2 rounded-lg text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors"
              title={isTr ? 'Yenile' : 'Refresh'}
            >
              <RefreshCw className={`w-4 h-4 ${isLoading ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={() => setShowCreateForm((v) => !v)}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-primary/15 hover:bg-primary/25 text-primary text-xs font-bold transition-colors"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>{showCreateForm ? (isTr ? 'Listeye Dön' : 'Back to List') : (isTr ? 'Yeni Zamanlama' : 'New Schedule')}</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              className="p-2 rounded-lg text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* SMTP status banner */}
        <div className="px-5 py-2 border-b border-border bg-secondary/30 flex items-center justify-between text-[11px]">
          <span className="text-muted-foreground">
            {isTr ? 'Aktif Veritabanı:' : 'Active Database:'}{' '}
            <strong className="text-foreground">{activeDbName || (isTr ? 'Seçili değil' : 'None')}</strong>
          </span>
          <span className={smtpConfigured ? 'text-emerald-500 font-semibold' : 'text-amber-500 font-semibold'}>
            {smtpConfigured
              ? (isTr ? 'SMTP Aktif' : 'SMTP Active')
              : (isTr ? 'SMTP Ayarlı Değil (Dosya Kaydı Aktif)' : 'SMTP Not Set (File Export Active)')}
          </span>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {showCreateForm ? (
            <form onSubmit={handleCreate} className="space-y-4">
              <div>
                <label className="block text-xs font-semibold text-foreground mb-1">
                  {isTr ? 'Rapor Adı' : 'Report Name'}
                </label>
                <input
                  type="text"
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={isTr ? 'Örn: Haftalık Ciro Raporu' : 'e.g. Weekly Revenue Report'}
                  className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border text-sm text-foreground outline-none focus:border-primary"
                />
              </div>

              <div>
                <label className="block text-xs font-semibold text-foreground mb-1">
                  {isTr ? 'Salt-Okunur SQL Sorgusu (Yalnızca SELECT / WITH)' : 'Read-Only SQL Query (SELECT / WITH only)'}
                </label>
                <textarea
                  required
                  rows={4}
                  value={sqlQuery}
                  onChange={(e) => setSqlQuery(e.target.value)}
                  placeholder="SELECT ..."
                  spellCheck={false}
                  className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border font-mono text-xs text-foreground outline-none focus:border-primary resize-y"
                />
              </div>

              <div>
                <label className="block text-xs font-semibold text-foreground mb-1">
                  {isTr ? 'Çalışma Zamanı (Cron)' : 'Schedule (Spring Cron)'}
                </label>
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {CRON_PRESETS.map((p) => (
                    <button
                      key={p.cron}
                      type="button"
                      onClick={() => setCronExpression(p.cron)}
                      className={`px-2.5 py-1 rounded-lg text-[11px] font-medium border transition-colors ${
                        cronExpression === p.cron
                          ? 'bg-primary/15 border-primary text-primary font-bold'
                          : 'bg-secondary/40 border-border text-muted-foreground hover:text-foreground'
                      }`}
                    >
                      {isTr ? p.labelTr : p.labelEn}
                    </button>
                  ))}
                </div>
                <input
                  type="text"
                  required
                  value={cronExpression}
                  onChange={(e) => setCronExpression(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border font-mono text-xs text-foreground outline-none focus:border-primary"
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-semibold text-foreground mb-1">
                    {isTr ? 'Gönderim Kanalı' : 'Delivery Channel'}
                  </label>
                  <select
                    value={deliveryType}
                    onChange={(e) => setDeliveryType(e.target.value as any)}
                    className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border text-xs text-foreground outline-none focus:border-primary"
                  >
                    <option value="EMAIL">{isTr ? 'E-posta (SMTP)' : 'Email (SMTP)'}</option>
                    <option value="WEBHOOK">Webhook (HTTP POST)</option>
                    <option value="BOTH">{isTr ? 'E-posta + Webhook' : 'Email + Webhook'}</option>
                  </select>
                </div>

                <div>
                  <label className="block text-xs font-semibold text-foreground mb-1">
                    {isTr ? 'Dosya Formatı' : 'Export Format'}
                  </label>
                  <select
                    value={exportFormat}
                    onChange={(e) => setExportFormat(e.target.value as any)}
                    className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border text-xs text-foreground outline-none focus:border-primary"
                  >
                    <option value="XLSX">Excel (.xlsx)</option>
                    <option value="CSV">CSV (.csv)</option>
                    <option value="JSON">JSON (.json)</option>
                  </select>
                </div>
              </div>

              {(deliveryType === 'EMAIL' || deliveryType === 'BOTH') && (
                <div>
                  <label className="block text-xs font-semibold text-foreground mb-1">
                    {isTr ? 'Alıcı E-posta Adresi' : 'Recipient Email'}
                  </label>
                  <input
                    type="email"
                    required
                    value={recipientEmail}
                    onChange={(e) => setRecipientEmail(e.target.value)}
                    placeholder="yonetim@sirket.com"
                    className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border text-sm text-foreground outline-none focus:border-primary"
                  />
                </div>
              )}

              {(deliveryType === 'WEBHOOK' || deliveryType === 'BOTH') && (
                <div>
                  <label className="block text-xs font-semibold text-foreground mb-1">
                    Webhook URL
                  </label>
                  <input
                    type="url"
                    required
                    value={webhookUrl}
                    onChange={(e) => setWebhookUrl(e.target.value)}
                    placeholder="https://hooks.slack.com/services/..."
                    className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border text-sm text-foreground outline-none focus:border-primary"
                  />
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setShowCreateForm(false)}
                  className="px-4 py-2 rounded-xl bg-secondary text-xs font-semibold text-foreground hover:bg-secondary/80 transition-colors"
                >
                  {isTr ? 'Vazgeç' : 'Cancel'}
                </button>
                <button
                  type="submit"
                  disabled={isSubmitting}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-primary text-primary-foreground text-xs font-bold hover:opacity-90 disabled:opacity-50 transition-all"
                >
                  {isSubmitting && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                  <span>{isTr ? 'Zamanlamayı Kaydet' : 'Save Schedule'}</span>
                </button>
              </div>
            </form>
          ) : schedules.length === 0 ? (
            <div className="py-16 text-center space-y-3">
              <CalendarClock className="w-10 h-10 text-muted-foreground/40 mx-auto" />
              <p className="text-sm font-semibold text-foreground">
                {isTr ? 'Henüz zamanlanmış rapor yok' : 'No scheduled reports yet'}
              </p>
              <p className="text-xs text-muted-foreground max-w-xs mx-auto">
                {isTr
                  ? 'Beğendiğiniz bir sorgu sonucundaki "Zamanla" butonunu kullanarak otomatik e-posta veya webhook raporu oluşturabilirsiniz.'
                  : 'Click "Schedule" on any query result to automate recurring email or webhook reports.'}
              </p>
            </div>
          ) : (
            schedules.map((item) => (
              <div
                key={item.id}
                className="rounded-xl border border-border bg-secondary/20 p-4 space-y-2.5"
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-bold text-foreground">{item.name}</span>
                      <span
                        className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
                          item.enabled
                            ? 'bg-emerald-500/15 text-emerald-500'
                            : 'bg-muted text-muted-foreground'
                        }`}
                      >
                        {item.enabled ? (isTr ? 'Aktif' : 'Active') : (isTr ? 'Duraklatıldı' : 'Paused')}
                      </span>
                    </div>
                    <div className="text-[11px] text-muted-foreground mt-0.5 flex flex-wrap items-center gap-2">
                      <span>{item.dbName || `DB #${item.dbId}`}</span>
                      <span className="font-mono">{item.cronExpression}</span>
                      <span>{item.exportFormat}</span>
                    </div>
                  </div>

                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      disabled={runningId === item.id}
                      onClick={() => handleRunNow(item)}
                      className="p-1.5 rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-500 transition-colors disabled:opacity-50"
                      title={isTr ? 'Şimdi Çalıştır' : 'Run Now'}
                    >
                      {runningId === item.id ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <Play className="w-3.5 h-3.5" />
                      )}
                    </button>
                    <button
                      type="button"
                      onClick={() => handleToggle(item.id)}
                      className="p-1.5 rounded-lg bg-secondary hover:bg-secondary/80 text-foreground transition-colors"
                      title={item.enabled ? (isTr ? 'Duraklat' : 'Pause') : (isTr ? 'Devam Et' : 'Resume')}
                    >
                      <Pause className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => handleDelete(item.id)}
                      className="p-1.5 rounded-lg bg-destructive/10 hover:bg-destructive/20 text-destructive transition-colors"
                      title={isTr ? 'Sil' : 'Delete'}
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                  {item.recipientEmail && (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-background border border-border">
                      <Mail className="w-3 h-3 text-primary" />
                      {item.recipientEmail}
                    </span>
                  )}
                  {item.webhookUrl && (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-background border border-border max-w-[240px] truncate">
                      <Webhook className="w-3 h-3 text-indigo-500 shrink-0" />
                      <span className="truncate">{item.webhookUrl}</span>
                    </span>
                  )}
                </div>

                <pre className="p-2 rounded-lg bg-background/80 border border-border text-[10px] font-mono text-muted-foreground overflow-x-auto max-h-20">
                  {item.sqlQuery}
                </pre>

                <div className="flex items-center justify-between text-[11px] pt-1 border-t border-border/60">
                  <div className="flex items-center gap-1.5">
                    {item.lastStatus === 'ERROR' ? (
                      <AlertCircle className="w-3.5 h-3.5 text-destructive" />
                    ) : (
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" />
                    )}
                    <span className="text-muted-foreground">
                      {item.lastStatus || 'SCHEDULED'}
                      {item.lastRowCount != null ? ` (${item.lastRowCount} ${isTr ? 'satır' : 'rows'})` : ''}
                    </span>
                  </div>
                  {item.lastOutputFile && onDownloadDocument && (
                    <button
                      type="button"
                      onClick={() => onDownloadDocument(item.lastOutputFile!)}
                      className="inline-flex items-center gap-1 text-primary hover:underline font-semibold"
                    >
                      <Download className="w-3 h-3" />
                      <span>{isTr ? 'Son Raporu İndir' : 'Download Latest'}</span>
                    </button>
                  )}
                </div>

                {item.lastError && (
                  <p className="text-[11px] text-destructive bg-destructive/10 rounded-lg px-2.5 py-1.5">
                    {item.lastError}
                  </p>
                )}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  )
}
