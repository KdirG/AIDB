'use client'

import { useState, useRef, useEffect, useCallback, useMemo } from 'react'
import { useRouter } from 'next/navigation'
import Image from 'next/image'
import { Sidebar } from './sidebar'
import { ChatInput } from './chat-input'
import { ChatMessageBubble } from './chat-message'
import { AnalyticsPanel } from './analytics-panel'
import { AdminPanel } from './admin-panel' 
import { DevPanel } from './dev-panel'
import { StoragePanel } from './storage-panel'
import { ResultCard } from './result-card'
import { DmlDryRunCard } from './dml-dry-run-card'
import { DocumentImportCard, type DocumentImportPlan, type DocumentImportOperation } from './document-import-card'
import { DocumentsDrawer, type WorkspaceDocument } from './documents-drawer'
import { HeldQueriesDrawer, type HeldQueryItem } from './held-queries-drawer'
import type { ChatMessage, QueryHistoryItem, MetricsData, DmlDryRunResult } from '@/lib/types'
import { useToast } from '@/hooks/use-toast'
import { TrendingUp, Users, PackageSearch, Table2, Link2, FolderOpen, Upload, Clock } from 'lucide-react'
import type { DynamicSuggestion, DatabaseMetadata } from './database-modal'
import { ConnectionSwitcher } from './connection-switcher'
import { useI18n } from '@/lib/i18n-context'
import { cn } from '@/lib/utils'
import { getApiEndpoint } from '@/lib/config'

export function Dashboard() {
  const router = useRouter()
  const { toast } = useToast()
  const { t, language } = useI18n()
  const [isMounted, setIsMounted] = useState(false)
  const [isAuthenticated, setIsAuthenticated] = useState(false)

  const eventSourceRef = useRef<EventSource | null>(null);
  const activeRequestIdRef = useRef<string | null>(null);

  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [queryHistory, setQueryHistory] = useState<QueryHistoryItem[]>([])
  const [selectedQuery, setSelectedQuery] = useState<string>('');
  const [isLoading, setIsLoading] = useState(false);
  const [mode, setMode] = useState<'quick' | 'smart'>('smart');
  
  // Aktif seçili veritabanı state'i
  const [activeDatabase, setActiveDatabase] = useState<{id: number | null, dbName: string, dbType?: string, connectionUrl?: string} | null>(null);
  const [dynamicSuggestions, setDynamicSuggestions] = useState<DynamicSuggestion[]>([]);
  const [profileRefreshKey, setProfileRefreshKey] = useState(0);

  const [pendingApproval, setPendingApproval] = useState<{sql: string, id: string, data?: any[], answer?: string} | null>(null);
  const [pendingDryRun, setPendingDryRun] = useState<DmlDryRunResult | null>(null);
  const [pendingDocImport, setPendingDocImport] = useState<DocumentImportPlan | null>(null);
  const [isDryRunBusy, setIsDryRunBusy] = useState(false);
  const [dryRunError, setDryRunError] = useState<string | null>(null);
  const [undoingAuditId, setUndoingAuditId] = useState<number | null>(null);
  const [isAnalyticsOpen, setIsAnalyticsOpen] = useState(false)
  const [isAdminOpen, setIsAdminOpen] = useState(false) 
  const [isDevOpen, setIsDevOpen] = useState(false) 
  const [isStorageOpen, setIsStorageOpen] = useState(false)
  const [isDocsDrawerOpen, setIsDocsDrawerOpen] = useState(false)
  const [isHeldDrawerOpen, setIsHeldDrawerOpen] = useState(false)
  const [heldQueries, setHeldQueries] = useState<HeldQueryItem[]>([])
  const [busyHeldItemId, setBusyHeldItemId] = useState<string | null>(null)
  const [activeHeldItemId, setActiveHeldItemId] = useState<string | null>(null)
  const [documents, setDocuments] = useState<WorkspaceDocument[]>([])
  const [activeDocument, setActiveDocument] = useState<string | null>(null)
  const [isLoadingDocs, setIsLoadingDocs] = useState(false)
  const [isUploadingDoc, setIsUploadingDoc] = useState(false)
  const [isDraggingFile, setIsDraggingFile] = useState(false)

  const [metrics, setMetrics] = useState<{ dbConnected: boolean }>({
    dbConnected: false,
  })
  const [analytics, setAnalytics] = useState({
    totalRowsScanned: 0,
    totalQueryTime: 0,
    queryCount: 0
  })
  
  const messagesEndRef = useRef<HTMLDivElement>(null)

  const scrollToBottom = useCallback(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [])

  const closeActiveEventSource = useCallback(() => {
    if (eventSourceRef.current) {
      eventSourceRef.current.close()
      eventSourceRef.current = null
    }
    activeRequestIdRef.current = null
  }, [])

  useEffect(() => {
    return () => {
      closeActiveEventSource()
    }
  }, [closeActiveEventSource])

  useEffect(() => { scrollToBottom() }, [messages, scrollToBottom])

  const loadHistory = useCallback(async () => {
    const token = localStorage.getItem('token')
    if (!token) return
    try {
      const response = await fetch(`${getApiEndpoint()}/api/v1/history`, {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (response.ok) {
        const data = await response.json();
        setQueryHistory(data);
      } else if (response.status === 401) {
        router.push('/login')
      }
    } catch (err) {
      console.warn("[AIDB] Geçmiş yükleme hatası (Backend henüz hazır olmayabilir):", err);
    }
  }, [router]);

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
      // ignore if backend not ready
    } finally {
      setIsLoadingDocs(false)
    }
  }, [])

  const handleUploadDocument = useCallback(async (file: File) => {
    const token = localStorage.getItem('token')
    if (!token) { router.push('/login'); return }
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
        description: language === 'tr'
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
    if (!token) { router.push('/login'); return }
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

  useEffect(() => {
    setIsMounted(true)
    const token = localStorage.getItem('token')
    if (!token) {
      router.push('/login')
    } else {
      setIsAuthenticated(true)
      loadHistory()
      loadDocuments()
      
      // Eski oturumlardan kalıcı localStorage'da kalmış olabilecek hayalet DB bilgisini temizle
      localStorage.removeItem('aidb_active_db');
      localStorage.removeItem('aidb_active_db_name');
      localStorage.removeItem('aidb_active_db_url');

      // Sadece mevcut oturum içi yenilemelerde (F5) aktif veritabanı durumunu geri yükle
      const storedDbId = sessionStorage.getItem('aidb_active_db');
      const storedDbName = sessionStorage.getItem('aidb_active_db_name');
      const storedDbType = sessionStorage.getItem('aidb_active_db_type');
      const storedConnUrl = sessionStorage.getItem('aidb_active_db_url');
      const storedSuggestions = sessionStorage.getItem('aidb_active_db_suggestions');
      if (storedDbName) {
        setActiveDatabase({ 
          id: storedDbId ? parseInt(storedDbId) : null, 
          dbName: storedDbName,
          dbType: storedDbType || undefined,
          connectionUrl: storedConnUrl || undefined
        });
        setMetrics(prev => ({ ...prev, dbConnected: true }));
        if (storedSuggestions) {
          try { setDynamicSuggestions(JSON.parse(storedSuggestions)); } catch {}
        }
      }
    }
  }, [router, loadHistory])

  const persistHeldQueries = useCallback((next: HeldQueryItem[]) => {
    setHeldQueries(next);
    try {
      localStorage.setItem('aidb_held_queries', JSON.stringify(next));
    } catch {}
  }, []);

  useEffect(() => {
    try {
      const raw = localStorage.getItem('aidb_held_queries');
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) setHeldQueries(parsed);
      }
    } catch {}
  }, []);

  const handleRunDryRunOnSql = async (
    sqlToPreview: string,
    overrideDb?: { dbId?: number | null; connectionUrl?: string; dbType?: string; heldItemId?: string }
  ) => {
    const token = localStorage.getItem('token');
    if (!token) { router.push('/login'); return; }
    closeActiveEventSource();
    setIsDryRunBusy(true);
    setDryRunError(null);
    if (overrideDb?.heldItemId) {
      setActiveHeldItemId(overrideDb.heldItemId);
    }
    try {
      const response = await fetch(`${getApiEndpoint()}/api/dml/dry-run`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`,
        },
        body: JSON.stringify({
          sql: sqlToPreview,
          dbId: overrideDb?.dbId !== undefined ? overrideDb.dbId : (activeDatabase?.id ?? null),
          connectionUrl: overrideDb?.connectionUrl || activeDatabase?.connectionUrl || sessionStorage.getItem('aidb_active_db_url') || undefined,
          targetDbType: overrideDb?.dbType || activeDatabase?.dbType || sessionStorage.getItem('aidb_active_db_type') || undefined,
          previewLimit: 50,
          language,
        }),
      });
      const rawText = await response.text();
      let data: any = {};
      try { data = rawText ? JSON.parse(rawText) : {}; } catch { data = { error: rawText }; }
      if (!response.ok) {
        const msg = response.status === 404
          ? (language === 'tr' ? 'Backend /api/dml/dry-run bulunamadı. Lütfen Java Orchestrator servisini yeniden başlatın.' : 'Backend /api/dml/dry-run not found. Please restart Java Orchestrator.')
          : (data.error || `Dry-Run başarısız (${response.status})`);
        throw new Error(msg);
      }
      setPendingApproval(null);
      setDryRunError(null);
      setPendingDryRun(data as DmlDryRunResult);
    } catch (err: any) {
      const errMsg = err?.message || (language === 'tr' ? 'Önizleme hazırlanırken hata oluştu.' : 'Failed to prepare preview.');
      setDryRunError(errMsg);
      toast({
        title: language === 'tr' ? 'Önizleme Başarısız' : 'Preview Failed',
        description: errMsg,
        variant: 'destructive',
      });
    } finally {
      setIsDryRunBusy(false);
    }
  };

  const handleConfirmDryRun = async (dryRunToken: string) => {
    const token = localStorage.getItem('token');
    if (!token || !pendingDryRun) return;
    setIsDryRunBusy(true);
    const snapshot = pendingDryRun;
    try {
      const response = await fetch(`${getApiEndpoint()}/api/dml/confirm/${encodeURIComponent(dryRunToken)}`, {
        method: 'POST',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      const data = await response.json();
      if (!response.ok) {
        throw new Error(data.error || `Onay başarısız (${response.status})`);
      }
      setPendingDryRun(null);
      if (activeHeldItemId) {
        persistHeldQueries(heldQueries.filter((h) => h.id !== activeHeldItemId));
        setActiveHeldItemId(null);
      }
      const opUpper = (data.operationType || snapshot.operationType || '').toUpperCase();
      const isDeleteOp = opUpper === 'DELETE';
      const isInsertOp = opUpper === 'INSERT';
      const isBatchOp = opUpper === 'BATCH';
      const affected = data.affectedRowCount ?? 0;
      const friendlyConfirmMsg = language === 'tr'
        ? (isDeleteOp
            ? `${affected} satır başarıyla silindi. İsterseniz işlemi aşağıdan geri alabilirsiniz.`
            : isInsertOp
              ? `${affected} yeni kayıt başarıyla eklendi.`
              : isBatchOp
                ? `Çoklu işlem paketi atomik olarak tamamlandı (${affected} satır etkilendi).`
                : `${affected} satır başarıyla güncellendi. İsterseniz işlemi aşağıdan geri alabilirsiniz.`)
        : (isDeleteOp
            ? `${affected} row(s) deleted successfully. You can undo this change below.`
            : isInsertOp
              ? `${affected} new record(s) inserted successfully.`
              : isBatchOp
                ? `Multi-operation batch applied atomically (${affected} row(s) affected).`
                : `${affected} row(s) updated successfully. You can undo this change below.`);
      const confirmedMsg: ChatMessage = {
        id: 'dml-confirmed-' + Date.now(),
        role: 'assistant',
        content: friendlyConfirmMsg,
        sql: snapshot.originalSql,
        rowCount: affected,
        timestamp: new Date(),
        isLoading: false,
        dmlAuditId: data.auditId,
        dmlOperationType: data.operationType || snapshot.operationType,
        dmlTableName: data.tableName || snapshot.tableName,
        dmlUndone: false,
      };
      setMessages(prev => [...prev.filter(m => !m.isAwaitingApproval), confirmedMsg]);
      toast({
        title: language === 'tr' ? 'İşlem Tamamlandı' : 'Operation Completed',
        description: friendlyConfirmMsg,
      });
      loadHistory();
    } catch (err: any) {
      toast({
        title: language === 'tr' ? 'Onay Hatası' : 'Confirmation Error',
        description: err?.message || 'İşlem onaylanamadı.',
        variant: 'destructive',
      });
    } finally {
      setIsDryRunBusy(false);
    }
  };

  const handleCancelDryRun = () => {
    setPendingDryRun(null);
    setDryRunError(null);
    const cancelMsg = language === 'tr'
      ? 'İşlem kullanıcı tarafından iptal edildi. Veritabanında herhangi bir değişiklik yapılmadı.'
      : 'Operation cancelled by user. No changes were made to the database.';
    setMessages(prev => [
      ...prev.filter(m => !m.isAwaitingApproval),
      {
        id: 'dml-cancelled-' + Date.now(),
        role: 'assistant',
        content: cancelMsg,
        timestamp: new Date(),
        isLoading: false,
      },
    ]);
      toast({
        title: language === 'tr' ? 'İşlem İptal Edildi' : 'Operation Cancelled',
        description: cancelMsg,
      });
  };

  const handleUpdateHeldSql = (id: string, sql: string) => {
    persistHeldQueries(heldQueries.map((item) => (item.id === id ? { ...item, sql } : item)));
  };

  const handleRemoveHeldQuery = (id: string) => {
    persistHeldQueries(heldQueries.filter((item) => item.id !== id));
    toast({
      title: t.heldQueries.removedTitle,
      description: language === 'tr' ? 'Bekletilen sorgu listeden kaldırıldı.' : 'Held query removed from list.',
    });
  };

  const handleClearAllHeldQueries = () => {
    persistHeldQueries([]);
    toast({
      title: t.heldQueries.removedTitle,
      description: language === 'tr' ? 'Tüm bekletilen sorgular temizlendi.' : 'All held queries cleared.',
    });
  };

  const handlePreviewHeldQuery = async (item: HeldQueryItem) => {
    setIsHeldDrawerOpen(false);
    await handleRunDryRunOnSql(item.sql, {
      dbId: item.dbId ?? null,
      connectionUrl: item.connectionUrl,
      dbType: item.dbType,
      heldItemId: item.id,
    });
  };

  const handleExecuteHeldQuery = async (item: HeldQueryItem) => {
    const token = localStorage.getItem('token');
    if (!token) { router.push('/login'); return; }
    setBusyHeldItemId(item.id);
    try {
      const isDmlDryRunSupported = /^\s*(INSERT\s+INTO\b|UPDATE\s+\S+\s+SET\b|DELETE\s+FROM\b)/i.test(item.sql || '');
      if (isDmlDryRunSupported) {
        // 1) Durumsuz Dry-Run token uret (eski SSE oturumundan bagimsiz her zaman calisir)
        const dryRes = await fetch(`${getApiEndpoint()}/api/dml/dry-run`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'Authorization': `Bearer ${token}`,
          },
          body: JSON.stringify({
            sql: item.sql,
            dbId: item.dbId ?? activeDatabase?.id ?? null,
            connectionUrl: item.connectionUrl || activeDatabase?.connectionUrl || sessionStorage.getItem('aidb_active_db_url') || undefined,
            targetDbType: item.dbType || activeDatabase?.dbType || sessionStorage.getItem('aidb_active_db_type') || undefined,
            previewLimit: 50,
            language,
          }),
        });
        const dryData = await dryRes.json().catch(() => ({}));
        if (!dryRes.ok || !dryData.dryRunToken) {
          throw new Error(dryData.error || `Dry-Run başarısız (${dryRes.status})`);
        }
        // 2) Atomik onay + 1-Click Undo kaydi
        const confRes = await fetch(`${getApiEndpoint()}/api/dml/confirm/${encodeURIComponent(dryData.dryRunToken)}`, {
          method: 'POST',
          headers: { 'Authorization': `Bearer ${token}` },
        });
        const confData = await confRes.json().catch(() => ({}));
        if (!confRes.ok) {
          throw new Error(confData.error || `Onay başarısız (${confRes.status})`);
        }

        const affected = confData.affectedRowCount ?? 0;
        const isDeleteOp = (confData.operationType || dryData.operationType || '').toUpperCase() === 'DELETE';
        const okMsg = language === 'tr'
          ? (isDeleteOp
              ? `Bekletilen işlem uygulandı: ${affected} satır silindi. İsterseniz aşağıdan geri alabilirsiniz.`
              : `Bekletilen işlem uygulandı: ${affected} satır güncellendi. İsterseniz aşağıdan geri alabilirsiniz.`)
          : (isDeleteOp
              ? `Held operation applied: ${affected} row(s) deleted. You can undo below.`
              : `Held operation applied: ${affected} row(s) updated. You can undo below.`);

        setMessages(prev => [
          ...prev,
          {
            id: 'held-exec-' + Date.now(),
            role: 'assistant',
            content: okMsg,
            sql: item.sql,
            rowCount: affected,
            timestamp: new Date(),
            isLoading: false,
            dmlAuditId: confData.auditId,
            dmlOperationType: confData.operationType || dryData.operationType,
            dmlTableName: confData.tableName || dryData.tableName,
            dmlUndone: false,
          },
        ]);
        persistHeldQueries(heldQueries.filter((h) => h.id !== item.id));
        setIsHeldDrawerOpen(false);
        toast({
          title: language === 'tr' ? 'İşlem Tamamlandı' : 'Operation Completed',
          description: okMsg,
        });
        loadHistory();
      } else {
        // INSERT / DDL icin once aktif requestId ile dene; suresi dolduysa canli akistan tekrar gonder
        const res = await fetch(`${getApiEndpoint()}/api/v1/query/confirm`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'Authorization': `Bearer ${token}`,
          },
          body: JSON.stringify({ requestId: item.requestId, editedSql: item.sql }),
        });
        if (res.ok) {
          persistHeldQueries(heldQueries.filter((h) => h.id !== item.id));
          setIsHeldDrawerOpen(false);
          toast({
            title: language === 'tr' ? 'İşlem Onaylandı' : 'Operation Approved',
            description: language === 'tr' ? 'Bekletilen sorgu yürütülüyor.' : 'Held query is executing.',
          });
          loadHistory();
        } else {
          persistHeldQueries(heldQueries.filter((h) => h.id !== item.id));
          setIsHeldDrawerOpen(false);
          await handleSubmit(item.sql);
        }
      }
    } catch (err: any) {
      toast({
        title: t.heldQueries.execErrorTitle,
        description: err?.message || (language === 'tr' ? 'Bekletilen sorgu çalıştırılamadı.' : 'Failed to run held query.'),
        variant: 'destructive',
      });
    } finally {
      setBusyHeldItemId(null);
    }
  };

  const handleConfirmDocImport = async (editedOperations: DocumentImportOperation[]) => {
    const token = localStorage.getItem('token');
    if (!token || !pendingDocImport) return;
    setIsDryRunBusy(true);
    const planSnapshot = pendingDocImport;
    try {
      const response = await fetch(`${getApiEndpoint()}/api/dml/document-import/confirm`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`,
        },
        body: JSON.stringify({
          dbId: activeDatabase?.id ?? null,
          connectionUrl: activeDatabase?.connectionUrl || sessionStorage.getItem('aidb_active_db_url') || undefined,
          targetDbType: activeDatabase?.dbType || sessionStorage.getItem('aidb_active_db_type') || undefined,
          filename: planSnapshot.filename,
          operations: editedOperations,
          language,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.error || `${t.documentImport.importFailedStatus} (${response.status})`);
      }
      setPendingDocImport(null);
      const okMsg = data.message || (language === 'tr'
        ? `${data.affectedRowCount ?? 0} kayıt belgeden veritabanına başarıyla aktarıldı.`
        : `${data.affectedRowCount ?? 0} record(s) imported successfully from document.`);
      setMessages(prev => [
        ...prev.filter(m => !m.isAwaitingApproval),
        {
          id: 'doc-import-ok-' + Date.now(),
          role: 'assistant',
          content: okMsg,
          sql: data.executedSql || (planSnapshot.previewSqls || []).join(';\n'),
          rowCount: data.affectedRowCount ?? 0,
          timestamp: new Date(),
          isLoading: false,
          dmlAuditId: data.auditId,
          dmlOperationType: 'DOCUMENT_IMPORT',
          dmlTableName: data.tableName || 'DOCUMENT_IMPORT',
          dmlUndone: false,
        },
      ]);
      toast({
        title: t.documentImport.importCompleted,
        description: okMsg,
      });
      loadHistory();
    } catch (err: any) {
      toast({
        title: t.documentImport.importError,
        description: err?.message || t.documentImport.importFailedDefault,
        variant: 'destructive',
      });
    } finally {
      setIsDryRunBusy(false);
    }
  };

  const handleCancelDocImport = () => {
    setPendingDocImport(null);
    const cancelMsg = t.documentImport.importCancelled;
    setMessages(prev => [
      ...prev.filter(m => !m.isAwaitingApproval),
      {
        id: 'doc-import-cancel-' + Date.now(),
        role: 'assistant',
        content: cancelMsg,
        timestamp: new Date(),
        isLoading: false,
      },
    ]);
    toast({
      title: language === 'tr' ? 'Aktarım İptal Edildi' : 'Import Cancelled',
      description: cancelMsg,
    });
  };

  const handleUndoDml = async (auditId: number, messageId: string) => {
    const token = localStorage.getItem('token');
    if (!token) { router.push('/login'); return; }
    setUndoingAuditId(auditId);
    try {
      const response = await fetch(`${getApiEndpoint()}/api/dml/undo/${auditId}`, {
        method: 'POST',
        headers: { 'Authorization': `Bearer ${token}` },
      });
      const data = await response.json();
      if (!response.ok) {
        throw new Error(data.error || `Undo başarısız (${response.status})`);
      }
      setMessages(prev => [
        ...prev.map(m => (m.id === messageId ? { ...m, dmlUndone: true } : m)),
        {
          id: 'dml-undo-' + Date.now(),
          role: 'assistant',
          content: data.message || (language === 'tr' ? 'Değişiklikler geri alındı.' : 'Changes reverted successfully.'),
          timestamp: new Date(),
          isLoading: false,
        },
      ]);
      toast({
        title: language === 'tr' ? 'İşlem Geri Alındı' : 'Changes Reverted',
        description: data.message,
      });
    } catch (err: any) {
      toast({
        title: language === 'tr' ? 'Geri Alma Hatası' : 'Undo Error',
        description: err?.message || 'Değişiklik geri alınamadı.',
        variant: 'destructive',
      });
    } finally {
      setUndoingAuditId(null);
    }
  };

  const handleConfirmAction = async (action: 'confirm' | 'reject' | 'hold') => {
    if (!pendingApproval) return;

    if (action === 'hold') {
      closeActiveEventSource();
      const lastUserPrompt = [...messages].reverse().find((m) => m.role === 'user')?.content || '';
      const newHeld: HeldQueryItem = {
        id: 'held-' + Date.now(),
        requestId: pendingApproval.id,
        sql: pendingApproval.sql,
        prompt: lastUserPrompt,
        dbId: activeDatabase?.id ?? null,
        dbName: activeDatabase?.dbName || undefined,
        dbType: activeDatabase?.dbType || sessionStorage.getItem('aidb_active_db_type') || undefined,
        connectionUrl: activeDatabase?.connectionUrl || sessionStorage.getItem('aidb_active_db_url') || undefined,
        createdAt: new Date().toISOString(),
      };
      persistHeldQueries([newHeld, ...heldQueries]);
      const holdMsg = t.heldQueries.savedMsg;
      setPendingApproval(null);
      setDryRunError(null);
      setMessages(prev => [
        ...prev.filter(m => !m.isAwaitingApproval),
        {
          id: 'hold-' + Date.now(),
          role: 'assistant',
          content: holdMsg,
          timestamp: new Date(),
          isLoading: false,
        }
      ]);
      toast({
        title: t.heldQueries.savedTitle,
        description: holdMsg,
      });
      return;
    }

    setIsLoading(true);
    const token = localStorage.getItem('token');
    
    try {
      const endpoint = action === 'confirm' ? '/api/v1/query/confirm' : '/api/v1/query/reject';
      const bodyPayload: any = { requestId: pendingApproval.id };
      
      if (action === 'confirm') {
          bodyPayload.editedSql = pendingApproval.sql;
      }

      const response = await fetch(`${getApiEndpoint()}${endpoint}`, {
        method: 'POST',
        headers: { 
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify(bodyPayload),
      });

      if (!response.ok) {
        throw new Error(`İşlem başarısız oldu: ${response.status}`);
      }

      const responseData = await response.json();
      
      toast({
        title: action === 'confirm' ? "İşlem Onaylandı" : "İşlem İptal Edildi",
        description: responseData.message || "Talebiniz başarıyla alındı.",
        className: "bg-emerald-500 border-emerald-600 text-white",
      });

      if (action === 'reject') {
        closeActiveEventSource();
        const rejectMsg = language === 'tr'
          ? 'İşlem kullanıcı tarafından iptal edildi. Veritabanında herhangi bir değişiklik yapılmadı.'
          : 'Operation cancelled by user. No changes were made to the database.';
        setMessages(prev => [
          ...prev.filter(m => !m.isAwaitingApproval),
          {
            id: 'reject-' + Date.now(),
            role: 'assistant',
            content: rejectMsg,
            timestamp: new Date(),
            isLoading: false,
          },
        ]);
      }
      setPendingApproval(null);
    } catch (error) {
      console.error('İşlem hatası:', error);
      toast({
        title: "Hata",
        description: "İşlem sırasında bir sorun oluştu.",
        variant: "destructive"
      });
    } finally {
      setIsLoading(false);
    }
  };

  const handleStop = useCallback(() => {
    const reqIdToCancel = activeRequestIdRef.current;
    activeRequestIdRef.current = null;

    if (eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }

    if (reqIdToCancel) {
      const token = localStorage.getItem('token');
      if (token) {
        fetch(`${getApiEndpoint()}/api/v1/query/cancel/${reqIdToCancel}`, {
          method: 'POST',
          headers: { 'Authorization': `Bearer ${token}` }
        }).catch(err => console.error("[AIDB] İptal isteği hatası:", err));
      }
    }

    setIsLoading(false);
    const cancelText = language === 'tr'
      ? ' Sorgu kullanıcı tarafından iptal edildi.'
      : ' Query was cancelled by user.';
    setMessages(prev => [
      ...prev.filter(m => !m.isLoading),
      {
        id: 'cancelled-' + Date.now(),
        role: 'assistant',
        content: cancelText,
        timestamp: new Date(),
        isLoading: false,
      }
    ]);
    toast({
      title: language === 'tr' ? "İşlem Durduruldu" : "Operation Stopped",
      description: language === 'tr' ? "Sorgu isteği kullanıcı tarafından iptal edildi." : "Query request cancelled by user.",
    });
  }, [language, toast]);

  const latestMessageWithData = useMemo(() => {
    const msgs = [...messages].reverse();
    return msgs.find(m => m.sql);
  }, [messages]);

  const handleSubmit = async (message: string) => {
    if (!message.trim()) return
    const token = localStorage.getItem('token')
    if (!token) { router.push('/login'); return; }

    let currentDbId = activeDatabase?.id;
    let currentDbName = activeDatabase?.dbName;
    
    if (!currentDbId) {
       const storedDb = sessionStorage.getItem('aidb_active_db');
       const storedDbName = sessionStorage.getItem('aidb_active_db_name');
       if (storedDb) {
           currentDbId = parseInt(storedDb);
           currentDbName = storedDbName || "UnknownDB";
       }
    }

    // ✨ Veritabanı seçili mi kontrolü ✨
    const hasDatabaseContext = activeDatabase !== null || !!currentDbId;
    
    if (!hasDatabaseContext && !message.startsWith('[SYSTEM_')) {
        toast({
            title: language === 'tr' ? "Veritabanı Seçilmedi" : "No Database Selected",
            description: language === 'tr' ? "Lütfen önce bir veritabanı seçin." : "Please select a database first.",
            variant: "destructive",
        });
        return;
    }

    closeActiveEventSource();
    const requestId = crypto.randomUUID();
    activeRequestIdRef.current = requestId;
    const startTime = performance.now();

    const userMessage: ChatMessage = { id: requestId, role: 'user', content: message, timestamp: new Date() }
    const loadingId = "loading-" + requestId;
    const loadingMessage: ChatMessage = { id: loadingId, role: 'assistant', content: '', timestamp: new Date(), isLoading: true }

    setMessages(prev => [...prev, userMessage, loadingMessage])
    setIsLoading(true)

    const eventSource = new EventSource(`${getApiEndpoint()}/api/sse/subscribe/${requestId}`);
    eventSourceRef.current = eventSource;

    eventSource.addEventListener("query_result", (event: any) => {
      const resultData = JSON.parse(event.data);
      const endTime = performance.now();
      
      if (resultData.status === "DOCUMENT_IMPORT_PREVIEW") {
        const plan = (Array.isArray(resultData.resultData) && resultData.resultData[0])
          ? (resultData.resultData[0] as DocumentImportPlan)
          : null;
        setMessages(prev => [
          ...prev.filter(m => m.id !== loadingId),
          {
            id: crypto.randomUUID(),
            role: 'assistant',
            content: resultData.answer || (language === 'tr'
              ? 'Belge okundu ve veritabanı şemasıyla eşleştirildi. Aşağıdaki alanları kontrol edip onaylayabilirsiniz.'
              : 'Document extracted and mapped to schema. Review and edit fields below before confirming.'),
            timestamp: new Date(),
            isLoading: false,
            isAwaitingApproval: true,
          }
        ]);
        if (plan) {
          setPendingDocImport(plan);
        }
        closeActiveEventSource();
        setIsLoading(false);
        return;
      }

      if (resultData.status === "AWAITING_APPROVAL") {
        const totalMs = Math.round(endTime - startTime);
        const dbMs = typeof resultData.executionTime === 'number' ? resultData.executionTime : undefined;
        const previewMessage: ChatMessage = {
          id: crypto.randomUUID(),
          role: 'assistant',
          content: resultData.answer || "Simülasyon hazır.",
          sql: resultData.generatedSql,
          data: resultData.resultData || [],
          executionTime: dbMs,
          totalTime: totalMs,
          rowCount: resultData.resultData?.length || 0,
          timestamp: new Date(),
          isLoading: false,
          isAwaitingApproval: true
        };

        setMessages(prev => [...prev.filter(m => m.id !== loadingId), previewMessage]);

        setPendingApproval({ 
          sql: resultData.generatedSql, 
          id: requestId, 
          answer: t.dashboard.confirmDesc || "Lütfen yukarıdaki simülasyon sonucunu inceleyin ve onaylayın."
        });
        
        activeRequestIdRef.current = null;
        setIsLoading(false);
        return;
      }

      if (resultData.type === "EXECUTE_CONFIRMED") {
        const totalMs = Math.round(endTime - startTime);
        const dbMs = typeof resultData.executionTime === 'number' ? resultData.executionTime : undefined;
        const successBubble: ChatMessage = {
          id: crypto.randomUUID(),
          role: 'assistant',
          content: resultData.answer || "İşlem başarıyla tamamlandı.",
          sql: resultData.generatedSql,
          data: resultData.resultData || [],
          executionTime: dbMs,
          totalTime: totalMs,
          rowCount: resultData.resultData?.length || 0,
          timestamp: new Date(),
          isLoading: false
        };
        setMessages(prev => [...prev.filter(m => m.id !== loadingId), successBubble]);
        activeRequestIdRef.current = null;
        setIsLoading(false);
        setPendingApproval(null);
        loadHistory(); 
        eventSource.close();
        return;
      }

      const totalMs = Math.round(endTime - startTime);
      const dbMs = typeof resultData.executionTime === 'number' ? resultData.executionTime : undefined;
      const isCacheHit = Boolean(resultData.cache_hit || resultData.cacheHit);

      const assistantMessage: ChatMessage = {
        id: crypto.randomUUID(),
        role: 'assistant',
        content: resultData.errorMessage || resultData.answer || "İşlem tamamlandı.",
        sql: resultData.generatedSql,
        data: resultData.resultData || [],
        chart: resultData.chart,
        showChart: false,
        executionTime: dbMs,
        totalTime: totalMs,
        cacheHit: isCacheHit,
        generatedFiles: Array.isArray(resultData.generatedFiles) ? resultData.generatedFiles : undefined,
        rowCount: resultData.resultData?.length || 0,
        timestamp: new Date(),
        isLoading: false
      };

      setMessages(prev => [...prev.filter(m => m.id !== loadingId), assistantMessage]);
      setIsLoading(false);
      loadHistory();

      setMetrics(prev => ({
        ...prev,
        dbConnected: true,
      }));

      setAnalytics(prev => ({
        totalRowsScanned: prev.totalRowsScanned + (resultData.resultData?.length || 0),
        totalQueryTime: prev.totalQueryTime + totalMs,
        queryCount: prev.queryCount + 1
      }));
      
      eventSource.close();
      eventSourceRef.current = null;
      activeRequestIdRef.current = null;
    });

    eventSource.onerror = () => {
      const isCurrentActiveRequest = activeRequestIdRef.current === requestId;
      eventSource.close();
      if (eventSourceRef.current === eventSource) {
        eventSourceRef.current = null;
      }
      if (!isCurrentActiveRequest) {
        return;
      }
      activeRequestIdRef.current = null;
      setIsLoading(false);
      setMessages(prev => [
        ...prev.filter(m => m.id !== loadingId), 
        { id: "error-" + Date.now(), role: 'assistant', content: t.dashboard.errorProcessing, timestamp: new Date() }
      ]);
    };

    // ✨ ASIL KRİTİK İSTEK KISMI ✨
    const effectivePrompt =
      activeDocument && !message.startsWith('[SYSTEM_')
        ? `[Aktif Yüklenen Belge: ${activeDocument}]\n${message}`
        : message;

    try {
      const response = await fetch(`${getApiEndpoint()}/api/v1/query`, {
        method: 'POST',
        headers: { 
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({
          requestId: requestId,
          rawPrompt: effectivePrompt,
          needsRefinement: mode === 'smart',
          language: language,
          targetDbName: currentDbName,
          dbId: currentDbId,
          connectionUrl: activeDatabase?.connectionUrl || undefined,
          targetDbType: activeDatabase?.dbType || undefined,
        }),
      });

      // Yetki veya güvenlik hatası kontrolü (400 / 403)
      if (response.status === 403 || response.status === 400) {
        const errJson = await response.json();
        eventSource.close();
        activeRequestIdRef.current = null;
        setIsLoading(false);
        setMessages(prev => [
            ...prev.filter(m => m.id !== loadingId),
            { id: "auth-err-" + Date.now(), role: 'assistant', content: `❌ ${errJson.error || "Bu veritabanına erişim yetkiniz yok!"}`, timestamp: new Date() }
        ]);
        return;
      }

      if (response.ok) {
        const respJson = await response.json();
        if (respJson.status === 'DRY_RUN_READY' && respJson.dryRunToken) {
          eventSource.close();
          eventSourceRef.current = null;
          activeRequestIdRef.current = null;
          setIsLoading(false);
          setMessages(prev => [
            ...prev.filter(m => m.id !== loadingId),
            {
              id: 'dryrun-info-' + Date.now(),
              role: 'assistant',
              content: language === 'tr'
                ? `${respJson.tableName} tablosunda ${respJson.affectedRowCount} satır etkilenecek. Aşağıdaki önizlemeyi inceleyip onaylayabilirsiniz.`
                : `${respJson.affectedRowCount} row(s) in ${respJson.tableName} will be affected. Review the preview below to confirm.`,
              timestamp: new Date(),
              isLoading: false,
            }
          ]);
          setPendingDryRun(respJson as DmlDryRunResult);
          return;
        }
      }
    } catch (error) {
      eventSource.close();
      activeRequestIdRef.current = null;
      setIsLoading(false);
    }
  }

  const handleLogoClick = useCallback(() => { setMessages([]); setSelectedQuery(''); }, [])

  const handleSelectQuery = (item: QueryHistoryItem) => {
    const isPending = item.answer.startsWith("[PENDING]");
    const cleanAnswer = isPending ? item.answer.replace("[PENDING] ", "") : item.answer;

    // ✨ YENİ: Sistem mesajlarını chat kutusuna ve input'a yansıtma ✨
    const isSystemAction = item.userPrompt?.startsWith('[SYSTEM_') || 
                           item.userPrompt?.includes('(System Archive)') || 
                           item.userPrompt?.includes('(System Restore)');

    if (!isSystemAction) {
      const u: ChatMessage = { id: `user-${item.requestId}`, role: 'user', content: item.userPrompt, timestamp: new Date(item.createdAt) };
      const a: ChatMessage = { id: `assistant-${item.requestId}`, role: 'assistant', content: cleanAnswer, sql: item.generatedSql, chart: item.chartData, timestamp: new Date(item.createdAt), isLoading: false };
      setMessages([u, a]);
      setSelectedQuery(item.userPrompt);
    } else {
      setSelectedQuery('');
      setMessages([]);
    }

    if (isPending) {
      setPendingApproval({
        sql: item.generatedSql,
        id: item.requestId, // DB'den geri dönen asıl requestId
        answer: cleanAnswer
      });
    } else {
      setPendingApproval(null);
    }
  };

  const handleDatabaseConnect = useCallback((meta: DatabaseMetadata | null) => {
    setMetrics(prev => ({ ...prev, dbConnected: meta !== null }));
    if (meta) {
      setActiveDatabase({
        id: meta.id,
        dbName: meta.dbName,
        dbType: meta.dbType,
        connectionUrl: meta.connectionUrl || undefined,
      });
      sessionStorage.setItem('aidb_active_db_name', meta.dbName);
      if (meta.dbType) {
        sessionStorage.setItem('aidb_active_db_type', meta.dbType);
      } else {
        sessionStorage.removeItem('aidb_active_db_type');
      }
      if (meta.id) {
        sessionStorage.setItem('aidb_active_db', meta.id.toString());
      } else {
        sessionStorage.removeItem('aidb_active_db');
      }
      if (meta.connectionUrl) {
        sessionStorage.setItem('aidb_active_db_url', meta.connectionUrl);
      } else {
        sessionStorage.removeItem('aidb_active_db_url');
      }
      if (meta.suggestions && meta.suggestions.length > 0) {
        setDynamicSuggestions(meta.suggestions);
        sessionStorage.setItem('aidb_active_db_suggestions', JSON.stringify(meta.suggestions));
      } else {
        setDynamicSuggestions([]);
        sessionStorage.removeItem('aidb_active_db_suggestions');
      }
      setProfileRefreshKey((k) => k + 1);
    } else {
      setActiveDatabase(null);
      setDynamicSuggestions([]);
      sessionStorage.removeItem('aidb_active_db');
      sessionStorage.removeItem('aidb_active_db_name');
      sessionStorage.removeItem('aidb_active_db_type');
      sessionStorage.removeItem('aidb_active_db_url');
      sessionStorage.removeItem('aidb_active_db_suggestions');
    }
  }, []);

  if (!isMounted || !isAuthenticated) return null;

  return (
    <div className="flex h-screen bg-background text-foreground overflow-hidden">
      <Sidebar
        queryHistory={queryHistory}
        onSelectQuery={handleSelectQuery}
        apiEndpoint={getApiEndpoint()}
        onDatabaseConnect={handleDatabaseConnect}
        isDbConnected={metrics.dbConnected}
        onOpenAnalytics={() => setIsAnalyticsOpen(true)}
        onOpenAdmin={() => setIsAdminOpen(true)} 
        onOpenDev={() => setIsDevOpen(true)}
        onOpenStorage={() => setIsStorageOpen(true)}
        onLogoClick={handleLogoClick}
      />

      <div
        className="flex-1 flex flex-col min-w-0 overflow-hidden relative"
        onDragOver={(e) => {
          e.preventDefault()
          if (!isDraggingFile) setIsDraggingFile(true)
        }}
        onDragLeave={(e) => {
          if (e.currentTarget === e.target) setIsDraggingFile(false)
        }}
        onDrop={(e) => {
          e.preventDefault()
          setIsDraggingFile(false)
          const droppedFile = e.dataTransfer.files?.[0]
          if (droppedFile) handleUploadDocument(droppedFile)
        }}
      >
        {isDraggingFile && (
          <div className="absolute inset-0 z-40 bg-background/85 backdrop-blur-sm border-2 border-dashed border-primary m-3 rounded-2xl flex flex-col items-center justify-center gap-3 pointer-events-none">
            <div className="w-14 h-14 rounded-2xl bg-primary/15 border border-primary/30 flex items-center justify-center text-primary">
              <Upload className="w-7 h-7" />
            </div>
            <p className="text-base font-bold text-foreground">
              {language === 'tr' ? 'Belgeyi buraya bırakın' : 'Drop document here'}
            </p>
            <p className="text-xs text-muted-foreground">
              .pdf, .png, .jpg, .jpeg, .csv, .txt, .json, .xml, .md, .log
            </p>
          </div>
        )}
        <div className="flex-1 overflow-y-auto custom-scrollbar bg-dot-pattern">
            <div className="max-w-4xl mx-auto p-6 space-y-6">
              {messages.length === 0 && !isLoading ? (
                <div className="flex flex-col items-center justify-center h-[70vh] text-center relative z-10 max-w-2xl mx-auto">
                  <div className="relative w-24 h-24 mx-auto mb-6 animate-in fade-in zoom-in duration-700">
                    <div className="absolute inset-0 bg-primary/20 blur-[40px] rounded-full pointer-events-none" />
                    <Image src="/logo.png" alt="AIDB Logo" fill priority className="object-contain relative z-10" />
                  </div>
                  
                  <h1 className="text-3xl font-bold tracking-tight mb-2 animate-in fade-in slide-in-from-bottom-3 duration-700">
                    AIDB Intelligence
                  </h1>
                  
                  <p className="text-muted-foreground text-sm mb-10 animate-in fade-in duration-1000 delay-200">
                    {t.dashboard.subtitle}
                  </p>

                  <div className="flex flex-wrap justify-center gap-2 animate-in fade-in slide-in-from-bottom-4 duration-1000 delay-400">
                    {(dynamicSuggestions.length > 0
                      ? dynamicSuggestions.map((item) => ({
                          label: language === 'tr' ? item.labelTr : item.labelEn,
                          icon: item.icon === 'chart' ? TrendingUp : item.icon === 'users' ? Users : item.icon === 'link' ? Link2 : Table2,
                          query: language === 'tr' ? item.promptTr : item.promptEn,
                        }))
                      : [
                          { label: t.dashboard.chips.sales, icon: TrendingUp, query: language === 'tr' ? 'Son 30 gündeki toplam satışları göster' : 'Show total sales in the last 30 days' },
                          { label: t.dashboard.chips.orders, icon: Users, query: language === 'tr' ? 'En çok sipariş veren 5 müşteriyi listele' : 'List top 5 customers with most orders' },
                          { label: t.dashboard.chips.stock, icon: PackageSearch, query: language === 'tr' ? 'Hangi kategorilerde stoklar kritik seviyede?' : 'Which categories have critical stock levels?' }
                        ]
                    ).map((chip) => (
                      <button 
                        key={chip.label}
                        onClick={() => handleSubmit(chip.query)} 
                        className="flex items-center gap-2 px-4 py-2 bg-secondary/40 hover:bg-secondary/60 border border-border/50 rounded-full text-xs font-medium transition-all"
                      >
                        <chip.icon className="w-3.5 h-3.5 opacity-70" />
                        {chip.label}
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                messages.map(message => (
                  <ChatMessageBubble 
                    key={message.id} 
                    message={message} 
                    onGenerateChart={() => {
                      setMessages(prev => prev.map(m => 
                        m.id === message.id ? { ...m, showChart: !m.showChart } : m
                      ))
                    }}
                    onRestoreAction={handleSubmit}
                    onUndoDml={handleUndoDml}
                    undoingAuditId={undoingAuditId}
                    onDownloadDocument={handleDownloadDocument}
                  />
                ))
              )}

              {pendingDryRun && (
                <DmlDryRunCard
                  dryRun={pendingDryRun}
                  isConfirming={isDryRunBusy}
                  onConfirm={handleConfirmDryRun}
                  onCancel={handleCancelDryRun}
                />
              )}

              {pendingDocImport && (
                <DocumentImportCard
                  plan={pendingDocImport}
                  isConfirming={isDryRunBusy}
                  onConfirm={handleConfirmDocImport}
                  onCancel={handleCancelDocImport}
                />
              )}


              {pendingApproval && (
                <div className="bg-card w-full rounded-2xl p-6 relative overflow-hidden ring-1 ring-destructive/20 border-l-4 border-l-destructive shadow-lg mt-6 mb-8 animate-in slide-in-from-bottom-2">
                  <div className="flex flex-col gap-4">
                    <div className="flex items-center justify-between">
                      <div>
                        <h3 className="text-base font-bold tracking-tight text-destructive">{language === 'tr' ? 'Değişiklikleri Onaylıyor musunuz?' : 'Do you approve the changes?'}</h3>
                        <p className="text-xs text-muted-foreground mt-1">{language === 'tr' ? 'Gerekirse SQL kodunu aşağıdan düzenleyebilir ve ardından onaylayabilirsiniz.' : 'You can edit the SQL code below if needed, and then approve it.'}</p>
                      </div>
                      <div className="flex gap-3">
                        <button onClick={() => handleConfirmAction('reject')} className="px-6 py-2.5 rounded-xl bg-secondary text-foreground font-black uppercase tracking-widest text-[10px] hover:bg-secondary/80 transition-all active:scale-95">
                          {language === 'tr' ? 'İptal Et' : 'Cancel'}
                        </button>
                        <button onClick={() => handleConfirmAction('hold')} className="px-6 py-2.5 rounded-xl bg-indigo-500/20 text-indigo-400 font-black uppercase tracking-widest text-[10px] hover:bg-indigo-500/30 transition-all active:scale-95 border border-indigo-500/30">
                          {language === 'tr' ? 'Beklet' : 'Hold'}
                        </button>
                        {/^\s*(INSERT\s+INTO\b|UPDATE\s+\S+\s+SET\b|DELETE\s+FROM\b)/i.test(pendingApproval.sql || '') && (
                          <button
                            disabled={isDryRunBusy}
                            onClick={() => handleRunDryRunOnSql(pendingApproval.sql)}
                            className="px-5 py-2.5 rounded-xl bg-amber-500/20 text-amber-500 font-black uppercase tracking-widest text-[10px] hover:bg-amber-500/30 transition-all active:scale-95 border border-amber-500/30 disabled:opacity-50"
                          >
                            {isDryRunBusy
                              ? (language === 'tr' ? 'Önizleniyor...' : 'Previewing...')
                              : (language === 'tr' ? 'Önizle' : 'Preview')}
                          </button>
                        )}
                        <button onClick={() => handleConfirmAction('confirm')} className="px-6 py-2.5 rounded-xl bg-destructive text-destructive-foreground font-black uppercase tracking-widest text-[10px] hover:bg-destructive/90 transition-all shadow-lg shadow-destructive/20 active:scale-95">
                          {language === 'tr' ? 'Onayla ve Uygula' : 'Approve & Apply'}
                        </button>
                      </div>
                    </div>
                    
                    {/* EDİTLENEBİLİR SQL ALANI */}
                    <textarea
                      className="w-full bg-secondary/40 p-4 rounded-xl border border-border font-mono text-[11px] text-emerald-400 opacity-90 resize-y min-h-[100px] outline-none focus:ring-1 focus:ring-emerald-500/50 transition-all"
                      value={pendingApproval.sql}
                      onChange={(e) => setPendingApproval({...pendingApproval, sql: e.target.value})}
                      spellCheck={false}
                    />
                    {dryRunError && (
                      <div className="rounded-xl bg-destructive/10 border border-destructive/30 px-4 py-2.5 text-xs text-destructive font-medium">
                        {dryRunError}
                      </div>
                    )}
                  </div>
                </div>
              )}

              <div ref={messagesEndRef} />
            </div>
        </div>
        
        <ChatInput 
          onSubmit={handleSubmit} 
          onStop={handleStop}
          isLoading={isLoading} 
          mode={mode} 
          onModeChange={setMode} 
          initialValue={selectedQuery}
          activeDbName={activeDatabase?.dbName || ""}
          activeDocument={activeDocument}
          isUploadingDocument={isUploadingDoc}
          onUploadDocument={handleUploadDocument}
          onClearDocument={() => setActiveDocument(null)}
          topSlot={
            <div className="flex items-center gap-2 flex-wrap">
              <ConnectionSwitcher
                apiEndpoint={getApiEndpoint()}
                activeDatabase={activeDatabase}
                onSwitchSuccess={handleDatabaseConnect}
                refreshTrigger={profileRefreshKey}
                openDirection="up"
              />
              <button
                type="button"
                onClick={() => {
                  loadDocuments()
                  setIsDocsDrawerOpen(true)
                }}
                className="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl border border-border bg-secondary/50 hover:bg-secondary text-xs font-bold text-foreground transition-all cursor-pointer shadow-sm"
              >
                <FolderOpen className="w-3.5 h-3.5 text-primary" />
                <span>{language === 'tr' ? 'Belgelerim' : 'My Documents'}</span>
                {documents.length > 0 && (
                  <span className="px-1.5 py-0.5 rounded-full bg-primary/15 text-primary text-[10px] font-bold">
                    {documents.length}
                  </span>
                )}
              </button>
              <button
                type="button"
                onClick={() => setIsHeldDrawerOpen(true)}
                className="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl border border-border bg-secondary/50 hover:bg-secondary text-xs font-bold text-foreground transition-all cursor-pointer shadow-sm"
              >
                <Clock className="w-3.5 h-3.5 text-indigo-500" />
                <span>{t.heldQueries.buttonLabel}</span>
                {heldQueries.length > 0 && (
                  <span className="px-1.5 py-0.5 rounded-full bg-indigo-500/15 text-indigo-500 text-[10px] font-bold">
                    {heldQueries.length}
                  </span>
                )}
              </button>
            </div>
          }
        />
      </div>

      <DocumentsDrawer
        isOpen={isDocsDrawerOpen}
        onClose={() => setIsDocsDrawerOpen(false)}
        documents={documents}
        activeDocument={activeDocument}
        isLoading={isLoadingDocs}
        isUploading={isUploadingDoc}
        onRefresh={loadDocuments}
        onUploadFile={handleUploadDocument}
        onSelectActive={(fname) => setActiveDocument(fname)}
        onDownload={handleDownloadDocument}
        onDelete={handleDeleteDocument}
      />

      <HeldQueriesDrawer
        isOpen={isHeldDrawerOpen}
        onClose={() => setIsHeldDrawerOpen(false)}
        items={heldQueries}
        busyItemId={busyHeldItemId}
        onUpdateSql={handleUpdateHeldSql}
        onPreview={handlePreviewHeldQuery}
        onExecute={handleExecuteHeldQuery}
        onRemove={handleRemoveHeldQuery}
        onClearAll={handleClearAllHeldQueries}
      />

      <AnalyticsPanel 
        isOpen={isAnalyticsOpen} 
        onClose={() => setIsAnalyticsOpen(false)} 
        queryHistory={queryHistory} 
        totalQueries={analytics.queryCount || queryHistory.length} 
        avgQueryTime={analytics.queryCount > 0 ? Math.round(analytics.totalQueryTime / analytics.queryCount) : 0}
        totalRowsScanned={analytics.totalRowsScanned}
      />

      <AdminPanel 
        isOpen={isAdminOpen} 
        onClose={() => {
          setIsAdminOpen(false);
          setProfileRefreshKey((k) => k + 1);
        }} 
      />

      <DevPanel
        isOpen={isDevOpen}
        onClose={() => setIsDevOpen(false)}
        apiEndpoint={getApiEndpoint()}
      />

      <StoragePanel
        isOpen={isStorageOpen}
        onClose={() => setIsStorageOpen(false)}
        apiEndpoint={getApiEndpoint()}
        activeDbName={activeDatabase?.dbName || null}
        activeDbId={activeDatabase?.id || null}
        connectionUrl={activeDatabase?.connectionUrl || null}
      />
    </div>
  )
}