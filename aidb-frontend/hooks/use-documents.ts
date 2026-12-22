'use client'

import { useState, useCallback } from 'react'
import { useRouter } from 'next/navigation'
import type { WorkspaceDocument } from '@/components/dashboard/documents-drawer'
import { getApiEndpoint } from '@/lib/config'

interface UseDocumentsOptions {
  language: string
  toast: (opts: { title: string; description?: string; variant?: 'default' | 'destructive' }) => void
}

export function useDocuments({ language, toast }: UseDocumentsOptions) {
  const router = useRouter()
  const [documents, setDocuments] = useState<WorkspaceDocument[]>([])
  const [activeDocument, setActiveDocument] = useState<string | null>(null)
  const [isDocsDrawerOpen, setIsDocsDrawerOpen] = useState(false)
  const [isLoadingDocs, setIsLoadingDocs] = useState(false)
  const [isUploadingDoc, setIsUploadingDoc] = useState(false)

  const loadDocuments = useCallback(async () => {
    const token = localStorage.getItem('token')
    if (!token) return
    setIsLoadingDocs(true)
    try {
      const response = await fetch(`${getApiEndpoint()}/api/docs/list`, {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (response.ok) {
        const data = await response.json()
        if (Array.isArray(data)) setDocuments(data)
      }
    } catch {
      // Backend henüz hazır değilse sessiz geç
    } finally {
      setIsLoadingDocs(false)
    }
  }, [])

  const handleUploadDocument = useCallback(async (file: File) => {
    const token = localStorage.getItem('token')
    if (!token) {
      router.push('/login')
      return
    }
    setIsUploadingDoc(true)
    try {
      const formData = new FormData()
      formData.append('file', file)
      const response = await fetch(`${getApiEndpoint()}/api/docs/upload`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body: formData,
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(data.error || (language === 'tr' ? 'Belge yüklenemedi.' : 'Failed to upload document.'))
      }
      const uploadedName = data.filename || file.name
      setActiveDocument(uploadedName)
      loadDocuments()
      toast({
        title: language === 'tr' ? 'Belge Yüklendi' : 'Document Uploaded',
        description:
          language === 'tr'
            ? `${uploadedName} sohbete eklendi.`
            : `${uploadedName} attached to chat.`,
      })
    } catch (err: any) {
      toast({
        title: language === 'tr' ? 'Yükleme Hatası' : 'Upload Error',
        description: err?.message || 'Error',
        variant: 'destructive',
      })
    } finally {
      setIsUploadingDoc(false)
    }
  }, [language, loadDocuments, router, toast])

  const handleDownloadDocument = useCallback(async (filename: string) => {
    const token = localStorage.getItem('token')
    if (!token) {
      router.push('/login')
      return
    }
    try {
      const response = await fetch(`${getApiEndpoint()}/api/docs/download/${encodeURIComponent(filename)}`, {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!response.ok) {
        const errData = await response.json().catch(() => ({}))
        throw new Error(errData.error || (language === 'tr' ? 'Belge indirilemedi.' : 'Failed to download document.'))
      }
      const blob = await response.blob()
      const url = window.URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      window.URL.revokeObjectURL(url)
    } catch (err: any) {
      toast({
        title: language === 'tr' ? 'İndirme Hatası' : 'Download Error',
        description: err?.message || 'Error',
        variant: 'destructive',
      })
    }
  }, [language, router, toast])

  const handleDeleteDocument = useCallback(async (filename: string) => {
    const token = localStorage.getItem('token')
    if (!token) return
    try {
      const response = await fetch(`${getApiEndpoint()}/api/docs/${encodeURIComponent(filename)}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!response.ok) {
        const errData = await response.json().catch(() => ({}))
        throw new Error(errData.error || (language === 'tr' ? 'Belge silinemedi.' : 'Failed to delete document.'))
      }
      if (activeDocument === filename) setActiveDocument(null)
      loadDocuments()
      toast({
        title: language === 'tr' ? 'Belge Silindi' : 'Document Deleted',
        description: filename,
      })
    } catch (err: any) {
      toast({
        title: language === 'tr' ? 'Silme Hatası' : 'Delete Error',
        description: err?.message || 'Error',
        variant: 'destructive',
      })
    }
  }, [activeDocument, language, loadDocuments, toast])

  return {
    documents,
    activeDocument,
    setActiveDocument,
    isDocsDrawerOpen,
    setIsDocsDrawerOpen,
    isLoadingDocs,
    isUploadingDoc,
    loadDocuments,
    handleUploadDocument,
    handleDownloadDocument,
    handleDeleteDocument,
  }
}
