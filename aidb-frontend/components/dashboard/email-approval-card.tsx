'use client'

import React, { useState, useEffect } from 'react'
import { Mail, Send, X, Paperclip, ShieldAlert, ShieldCheck, Loader2, Download } from 'lucide-react'
import { useI18n } from '@/lib/i18n-context'

export interface PendingEmailApproval {
  recipient: string
  subject: string
  body: string
  attachmentName?: string
  exportFormat?: string
  rowCount?: number
  piiWarning?: boolean
  piiCount?: number
  piiDetectedTypes?: string[]
  maskPiiDefault?: boolean
}

interface EmailApprovalCardProps {
  draft: PendingEmailApproval
  isSending: boolean
  onConfirm: (payload: {
    recipient: string
    subject: string
    body: string
    attachmentName?: string
    maskPii: boolean
  }) => void
  onCancel: () => void
  onDownloadAttachment?: (filename: string) => void
}

export function EmailApprovalCard({
  draft,
  isSending,
  onConfirm,
  onCancel,
  onDownloadAttachment,
}: EmailApprovalCardProps) {
  const { language } = useI18n()
  const isTr = language === 'tr'

  const [recipient, setRecipient] = useState(draft.recipient || '')
  const [subject, setSubject] = useState(draft.subject || '')
  const [body, setBody] = useState(draft.body || '')
  const [maskPii, setMaskPii] = useState(draft.maskPiiDefault !== false)

  useEffect(() => {
    setRecipient(draft.recipient || '')
    setSubject(draft.subject || '')
    setBody(draft.body || '')
    setMaskPii(draft.maskPiiDefault !== false)
  }, [draft])

  return (
    <div className="my-4 rounded-2xl border-2 border-primary/40 bg-card shadow-lg overflow-hidden animate-in fade-in slide-in-from-bottom-2 duration-300">
      {/* Header */}
      <div className="px-5 py-3.5 bg-primary/10 border-b border-primary/20 flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-xl bg-primary/20 text-primary flex items-center justify-center">
            <Mail className="w-4 h-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="text-xs font-extrabold uppercase tracking-wider text-primary">
                {isTr ? 'E-POSTA ONAY KARTI' : 'EMAIL APPROVAL CARD'}
              </span>
              <span className="px-2 py-0.5 rounded-full bg-amber-500/15 border border-amber-500/30 text-amber-600 dark:text-amber-400 text-[10px] font-bold">
                {isTr ? 'İnsan Onayı Gerekli' : 'Human Approval Required'}
              </span>
            </div>
            <p className="text-[11px] text-muted-foreground">
              {isTr
                ? 'Gönderim öncesi alıcı, konu, içerik özeti ve ekli dosyayı inceleyip düzenleyebilirsiniz.'
                : 'Review and edit recipient, subject, summary, and attachment before sending.'}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={isSending}
            onClick={onCancel}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-secondary hover:bg-secondary/80 text-xs font-bold text-foreground transition-colors disabled:opacity-50"
          >
            <X className="w-3.5 h-3.5" />
            <span>{isTr ? 'İPTAL ET' : 'CANCEL'}</span>
          </button>
          <button
            type="button"
            disabled={isSending || !recipient.trim().includes('@')}
            onClick={() =>
              onConfirm({
                recipient: recipient.trim(),
                subject: subject.trim(),
                body,
                attachmentName: draft.attachmentName,
                maskPii,
              })
            }
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-primary hover:opacity-90 text-primary-foreground text-xs font-bold shadow-sm transition-all disabled:opacity-50"
          >
            {isSending ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
            <span>{isTr ? 'ONAYLA VE GÖNDER' : 'CONFIRM AND SEND'}</span>
          </button>
        </div>
      </div>

      {/* PII Privacy Shield Alert */}
      {draft.piiWarning ? (
        <div className="px-5 py-3 bg-amber-500/10 border-b border-amber-500/25 flex items-start gap-2.5 text-xs text-amber-700 dark:text-amber-400">
          <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5" />
          <div className="space-y-1">
            <p className="font-bold">
              {isTr
                ? `PII Gizlilik Uyarısı: Rapor verisinde hassas bilgi tespit edildi (${(draft.piiDetectedTypes || []).join(', ') || 'PII'}).`
                : `PII Privacy Warning: Sensitive data detected in report (${(draft.piiDetectedTypes || []).join(', ') || 'PII'}).`}
            </p>
            <p className="text-[11px] opacity-90">
              {isTr
                ? 'Kurum dışı bir adrese gönderim yapıyorsanız ekli dosyayı indirip kontrol etmeniz ve maskelemeyi açık tutmanız önerilir.'
                : 'If sending to an external address, inspect the attachment and keep PII masking enabled.'}
            </p>
          </div>
        </div>
      ) : (
        <div className="px-5 py-2 bg-emerald-500/5 border-b border-border flex items-center gap-2 text-[11px] text-emerald-600 dark:text-emerald-400">
          <ShieldCheck className="w-3.5 h-3.5 shrink-0" />
          <span>
            {isTr
              ? 'PII Gizlilik Kalkanı taraması tamamlandı: TCKN/IBAN sızıntısı tespit edilmedi.'
              : 'PII Privacy Shield scan completed: no TCKN/IBAN leaks detected.'}
          </span>
        </div>
      )}

      {/* Editable Fields */}
      <div className="p-5 space-y-3.5">
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div>
            <label className="block text-[11px] font-bold uppercase tracking-wide text-muted-foreground mb-1">
              {isTr ? 'Alıcı' : 'Recipient'}
            </label>
            <input
              type="email"
              value={recipient}
              onChange={(e) => setRecipient(e.target.value)}
              className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border text-sm text-foreground outline-none focus:border-primary"
            />
          </div>
          <div>
            <label className="block text-[11px] font-bold uppercase tracking-wide text-muted-foreground mb-1">
              {isTr ? 'Konu' : 'Subject'}
            </label>
            <input
              type="text"
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border text-sm text-foreground outline-none focus:border-primary"
            />
          </div>
        </div>

        <div>
          <label className="block text-[11px] font-bold uppercase tracking-wide text-muted-foreground mb-1">
            {isTr ? 'İçerik Özeti' : 'Body Summary'}
          </label>
          <textarea
            rows={4}
            value={body}
            onChange={(e) => setBody(e.target.value)}
            className="w-full px-3 py-2 rounded-xl bg-secondary/40 border border-border text-xs font-mono text-foreground outline-none focus:border-primary resize-y"
          />
        </div>

        <div className="flex items-center justify-between flex-wrap gap-3 pt-1">
          {draft.attachmentName ? (
            <div className="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl bg-secondary/60 border border-border text-xs">
              <Paperclip className="w-3.5 h-3.5 text-primary" />
              <span className="font-semibold text-foreground">{draft.attachmentName}</span>
              {draft.rowCount != null && (
                <span className="text-muted-foreground">
                  ({draft.rowCount} {isTr ? 'satır' : 'rows'})
                </span>
              )}
              {onDownloadAttachment && (
                <button
                  type="button"
                  onClick={() => onDownloadAttachment(draft.attachmentName!)}
                  className="ml-1 inline-flex items-center gap-1 text-primary hover:underline font-bold"
                >
                  <Download className="w-3 h-3" />
                  <span>{isTr ? 'İncele' : 'Inspect'}</span>
                </button>
              )}
            </div>
          ) : (
            <div />
          )}

          <label className="inline-flex items-center gap-2 text-xs text-foreground cursor-pointer select-none">
            <input
              type="checkbox"
              checked={maskPii}
              onChange={(e) => setMaskPii(e.target.checked)}
              className="rounded border-border accent-primary"
            />
            <span>
              {isTr
                ? 'Gönderimde hassas verileri (TCKN/IBAN/Telefon) maskele'
                : 'Mask sensitive PII (TCKN/IBAN/Phone) in outgoing text'}
            </span>
          </label>
        </div>
      </div>
    </div>
  )
}
