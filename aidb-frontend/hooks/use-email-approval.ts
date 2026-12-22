'use client'

import { useState, useCallback } from 'react'
import type { ChatMessage } from '@/lib/types'
import type { PendingEmailApproval } from '@/components/dashboard/email-approval-card'
import { getApiEndpoint } from '@/lib/config'

interface UseEmailApprovalOptions {
  language: string
  toast: (opts: { title: string; description?: string; variant?: 'default' | 'destructive' }) => void
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>
}

export function useEmailApproval({ language, toast, setMessages }: UseEmailApprovalOptions) {
  const [pendingEmailApproval, setPendingEmailApproval] = useState<PendingEmailApproval | null>(null)
  const [isSendingApprovedEmail, setIsSendingApprovedEmail] = useState(false)

  const handleCancelEmail = useCallback(() => {
    if (!pendingEmailApproval) return
    const target = pendingEmailApproval.recipient
    setPendingEmailApproval(null)
    setMessages((prev) => [
      ...prev,
      {
        id: 'email-cancel-' + Date.now(),
        role: 'assistant',
        content:
          language === 'tr'
            ? `${target} adresine e-posta gönderimi iptal edildi.`
            : `Email delivery to ${target} was cancelled.`,
        timestamp: new Date(),
      },
    ])
  }, [language, pendingEmailApproval, setMessages])

  const handleConfirmEmail = useCallback(async (payload: {
    recipient: string
    subject: string
    body: string
    attachmentName?: string
    maskPii: boolean
  }) => {
    const token = localStorage.getItem('token')
    if (!token) return
    setIsSendingApprovedEmail(true)
    try {
      const res = await fetch(`${getApiEndpoint()}/api/reports/schedules/email/confirm-send`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      })
      const json = await res.json()
      if (!res.ok) {
        throw new Error(json.error || (language === 'tr' ? 'E-posta gönderilemedi.' : 'Failed to send email.'))
      }
      setPendingEmailApproval(null)
      const isSent = json.status === 'EMAIL_SENT'
      setMessages((prev) => [
        ...prev,
        {
          id: 'email-sent-' + Date.now(),
          role: 'assistant',
          content: isSent
            ? language === 'tr'
              ? `Rapor e-postası ${json.recipient} adresine başarıyla gönderildi (${json.attachmentName || 'ek yok'}).`
              : `Report email sent successfully to ${json.recipient} (${json.attachmentName || 'no attachment'}).`
            : language === 'tr'
              ? `E-posta onayı alındı, ancak SMTP sunucusu (AIDB_SMTP_HOST) yapılandırılmadığı için gönderilemedi. Dosyayı (${json.attachmentName || '-'}) yukarıdaki indirme butonundan alabilirsiniz.`
              : `Email approved, but SMTP (AIDB_SMTP_HOST) is not configured. You can download the file (${json.attachmentName || '-'}) above.`,
          timestamp: new Date(),
        },
      ])
    } catch (err: any) {
      toast({
        title: language === 'tr' ? 'E-posta Hatası' : 'Email Error',
        description: err.message || 'Error',
        variant: 'destructive',
      })
    } finally {
      setIsSendingApprovedEmail(false)
    }
  }, [language, setMessages, toast])

  return {
    pendingEmailApproval,
    setPendingEmailApproval,
    isSendingApprovedEmail,
    handleCancelEmail,
    handleConfirmEmail,
  }
}
