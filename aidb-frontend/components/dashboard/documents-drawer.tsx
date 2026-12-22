'use client'

import React, { useRef } from 'react'
import { X, FolderOpen, FileText, Download, Trash2, Upload, Paperclip, Loader2, RefreshCw } from 'lucide-react'
import { useI18n } from '@/lib/i18n-context'
import { cn } from '@/lib/utils'

export interface WorkspaceDocument {
  filename: string
  size: number
  lastModified: string
}

interface DocumentsDrawerProps {
  isOpen: boolean
  onClose: () => void
  documents: WorkspaceDocument[]
  activeDocument: string | null
  isLoading: boolean
  isUploading: boolean
  onRefresh: () => void
  onUploadFile: (file: File) => void
  onSelectActive: (filename: string) => void
  onDownload: (filename: string) => void
  onDelete: (filename: string) => void
}

const ACCEPTED_EXTENSIONS = '.txt,.csv,.json,.xml,.md,.log,.pdf,.png,.jpg,.jpeg'

export function DocumentsDrawer({
  isOpen,
  onClose,
  documents,
  activeDocument,
  isLoading,
  isUploading,
  onRefresh,
  onUploadFile,
  onSelectActive,
  onDownload,
  onDelete,
}: DocumentsDrawerProps) {
  const { language } = useI18n()
  const isTr = language === 'tr'
  const fileInputRef = useRef<HTMLInputElement>(null)

  if (!isOpen) return null

  const formatBytes = (bytes: number) => {
    if (!bytes || bytes <= 0) return '0 B'
    if (bytes < 1024) return `${bytes} B`
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
  }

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

      <div className="relative w-full max-w-md bg-card border-l border-border shadow-2xl h-full flex flex-col animate-in slide-in-from-right duration-200">
        {/* Başlık */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-border">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-primary/10 border border-primary/20 flex items-center justify-center text-primary">
              <FolderOpen className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-foreground">
                {isTr ? 'Belgelerim' : 'My Documents'}
              </h2>
              <p className="text-[11px] text-muted-foreground">
                {isTr
                  ? `${documents.length} belge hazır • Sürükle-bırak veya yükle`
                  : `${documents.length} document(s) ready • Upload or drag & drop`}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={onRefresh}
              disabled={isLoading}
              className="p-2 rounded-lg hover:bg-secondary text-muted-foreground hover:text-foreground transition-colors"
              title={isTr ? 'Listeyi Yenile' : 'Refresh'}
            >
              <RefreshCw className={cn('w-4 h-4', isLoading && 'animate-spin')} />
            </button>
            <button
              type="button"
              onClick={onClose}
              className="p-2 rounded-lg hover:bg-secondary text-muted-foreground hover:text-foreground transition-colors"
              aria-label={isTr ? 'Kapat' : 'Close'}
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Yükleme Alanı */}
        <div className="p-4 border-b border-border/60">
          <input
            ref={fileInputRef}
            type="file"
            accept={ACCEPTED_EXTENSIONS}
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0]
              if (file) onUploadFile(file)
              e.target.value = ''
            }}
          />
          <button
            type="button"
            disabled={isUploading}
            onClick={() => fileInputRef.current?.click()}
            className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl bg-primary text-primary-foreground text-xs font-bold hover:bg-primary/90 transition-all active:scale-[0.99] disabled:opacity-50"
          >
            {isUploading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />}
            {isUploading
              ? (isTr ? 'Yükleniyor...' : 'Uploading...')
              : (isTr ? 'Yeni Belge Yükle (.pdf, .png, .jpg, .csv, .txt, .json, .md)' : 'Upload Document (.pdf, .png, .jpg, .csv, .txt, .json, .md)')}
          </button>
        </div>

        {/* Dosya Listesi */}
        <div className="flex-1 overflow-y-auto p-4 space-y-2 custom-scrollbar">
          {isLoading && documents.length === 0 ? (
            <div className="flex items-center justify-center py-12 text-xs text-muted-foreground gap-2">
              <Loader2 className="w-4 h-4 animate-spin" />
              <span>{isTr ? 'Belgeler yükleniyor...' : 'Loading documents...'}</span>
            </div>
          ) : documents.length === 0 ? (
            <div className="text-center py-12 px-4 rounded-2xl border border-dashed border-border bg-secondary/20">
              <FileText className="w-8 h-8 text-muted-foreground/50 mx-auto mb-2" />
              <p className="text-xs font-medium text-foreground/80">
                {isTr ? 'Henüz yüklü belge yok' : 'No documents uploaded yet'}
              </p>
              <p className="text-[11px] text-muted-foreground mt-1">
                {isTr
                  ? 'Yukarıdan belge yükleyebilir veya sohbet ekranına sürükleyip bırakabilirsiniz.'
                  : 'Upload a file above or drag and drop directly onto the chat area.'}
              </p>
            </div>
          ) : (
            documents.map((doc) => {
              const isActive = activeDocument === doc.filename
              return (
                <div
                  key={doc.filename}
                  className={cn(
                    'flex items-center justify-between gap-2 p-3 rounded-xl border transition-all',
                    isActive
                      ? 'bg-primary/10 border-primary/30'
                      : 'bg-secondary/30 border-border/60 hover:bg-secondary/50'
                  )}
                >
                  <button
                    type="button"
                    onClick={() => {
                      onSelectActive(doc.filename)
                      onClose()
                    }}
                    className="flex items-center gap-2.5 min-w-0 flex-1 text-left"
                    title={isTr ? 'Sohbete ekle' : 'Attach to chat'}
                  >
                    <div className={cn(
                      'w-8 h-8 rounded-lg flex items-center justify-center flex-shrink-0',
                      isActive ? 'bg-primary/20 text-primary' : 'bg-card border border-border text-muted-foreground'
                    )}>
                      <FileText className="w-4 h-4" />
                    </div>
                    <div className="min-w-0">
                      <div className="text-xs font-semibold text-foreground truncate">{doc.filename}</div>
                      <div className="text-[10px] text-muted-foreground">
                        {formatBytes(doc.size)} • {formatDate(doc.lastModified)}
                      </div>
                    </div>
                  </button>

                  <div className="flex items-center gap-1 flex-shrink-0">
                    <button
                      type="button"
                      onClick={() => {
                        onSelectActive(doc.filename)
                        onClose()
                      }}
                      className="p-1.5 rounded-lg hover:bg-primary/15 text-muted-foreground hover:text-primary transition-colors"
                      title={isTr ? 'Sohbette Kullan' : 'Attach to Chat'}
                    >
                      <Paperclip className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => onDownload(doc.filename)}
                      className="p-1.5 rounded-lg hover:bg-secondary text-muted-foreground hover:text-foreground transition-colors"
                      title={isTr ? 'İndir' : 'Download'}
                    >
                      <Download className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => onDelete(doc.filename)}
                      className="p-1.5 rounded-lg hover:bg-destructive/15 text-muted-foreground hover:text-destructive transition-colors"
                      title={isTr ? 'Sil' : 'Delete'}
                    >
                      <Trash2 className="w-3.5 h-3.5" />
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
