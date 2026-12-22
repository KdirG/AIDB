'use client'

import { useState, useEffect, useCallback } from 'react'
import { useRouter } from 'next/navigation'
import type { ChatMessage, DmlDryRunResult } from '@/lib/types'
import type { DocumentImportPlan, DocumentImportOperation } from '@/components/dashboard/document-import-card'
import type { HeldQueryItem } from '@/components/dashboard/held-queries-drawer'
import { getApiEndpoint } from '@/lib/config'

interface ActiveDbInfo {
  id: number | null
  dbName: string
  dbType?: string
  connectionUrl?: string
}

interface UseDmlAndHeldOptions {
  language: string
  t: any
  toast: (opts: any) => void
  activeDatabase: ActiveDbInfo | null
  messages: ChatMessage[]
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>
  setIsLoading: React.Dispatch<React.SetStateAction<boolean>>
  loadHistory: () => Promise<void>
  closeActiveEventSource: () => void
  onSubmitPrompt: (prompt: string) => void
}

export function useDmlAndHeld({
  language,
  t,
  toast,
  activeDatabase,
  messages,
  setMessages,
  setIsLoading,
  loadHistory,
  closeActiveEventSource,
  onSubmitPrompt,
}: UseDmlAndHeldOptions) {
  const router = useRouter()
  const [pendingApproval, setPendingApproval] = useState<{ sql: string; id: string; data?: any[]; answer?: string } | null>(null)
  const [pendingDryRun, setPendingDryRun] = useState<DmlDryRunResult | null>(null)
  const [pendingDocImport, setPendingDocImport] = useState<DocumentImportPlan | null>(null)
  const [isDryRunBusy, setIsDryRunBusy] = useState(false)
  const [dryRunError, setDryRunError] = useState<string | null>(null)
  const [undoingAuditId, setUndoingAuditId] = useState<number | null>(null)
  const [isHeldDrawerOpen, setIsHeldDrawerOpen] = useState(false)
  const [heldQueries, setHeldQueries] = useState<HeldQueryItem[]>([])
  const [busyHeldItemId, setBusyHeldItemId] = useState<string | null>(null)
  const [activeHeldItemId, setActiveHeldItemId] = useState<string | null>(null)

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
          await onSubmitPrompt(item.sql);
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


  return {
    pendingApproval,
    setPendingApproval,
    pendingDryRun,
    setPendingDryRun,
    pendingDocImport,
    setPendingDocImport,
    isDryRunBusy,
    dryRunError,
    setDryRunError,
    undoingAuditId,
    isHeldDrawerOpen,
    setIsHeldDrawerOpen,
    heldQueries,
    busyHeldItemId,
    handleRunDryRunOnSql,
    handleConfirmDryRun,
    handleCancelDryRun,
    handleUpdateHeldSql,
    handleRemoveHeldQuery,
    handleClearAllHeldQueries,
    handlePreviewHeldQuery,
    handleExecuteHeldQuery,
    handleConfirmDocImport,
    handleCancelDocImport,
    handleUndoDml,
    handleConfirmAction,
  }
}
