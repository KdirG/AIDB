'use client'

import React, { useMemo, useState } from 'react'
import { FileText, CheckCircle2, X, Loader2, Database, Trash2, Link2, PlusCircle, PencilLine, Terminal, ChevronDown, ChevronUp, Copy, Check } from 'lucide-react'
import { useI18n } from '@/lib/i18n-context'
import { cn } from '@/lib/utils'

export interface DocumentImportFilter {
  tablo?: string
  sutun?: string
  column?: string
  operator?: string
  deger?: any
  value?: any
}

export interface DocumentImportOperation {
  step_order?: number
  role?: 'parent' | 'child' | 'mutation' | string
  table?: string
  target_table?: string
  action?: 'INSERT' | 'UPDATE' | 'DELETE' | 'MATCH_EXISTING' | string
  operation_type?: 'INSERT' | 'UPDATE' | 'DELETE' | 'MATCH_EXISTING' | string
  description?: string
  affected_count?: number
  pk_column?: string
  pk_auto_generated?: boolean
  match_column?: string
  match_value?: any
  matched_id?: any
  fk_column?: string
  parent_table?: string
  record?: Record<string, any>
  records?: Record<string, any>[]
  set_values?: Record<string, any>
  filters?: DocumentImportFilter[]
}

export interface DocumentImportPlan {
  filename: string
  dialect: string
  summary: string
  operations: DocumentImportOperation[]
  previewSqls?: string[]
  extractedMarkdown?: string
}

interface DocumentImportCardProps {
  plan: DocumentImportPlan
  isConfirming: boolean
  onConfirm: (editedOperations: DocumentImportOperation[]) => void
  onCancel: () => void
}

export function DocumentImportCard({ plan, isConfirming, onConfirm, onCancel }: DocumentImportCardProps) {
  const { t } = useI18n()
  const di = t.documentImport

  const [operations, setOperations] = useState<DocumentImportOperation[]>(() =>
    JSON.parse(JSON.stringify(plan.operations || []))
  )
  const [showSql, setShowSql] = useState(true)
  const [copiedSql, setCopiedSql] = useState(false)

  const livePreviewSql = useMemo(() => {
    const q = (ident: string) => {
      const d = (plan.dialect || '').toLowerCase()
      if (d === 'mssql') return `[${ident}]`
      if (d === 'mysql') return `\`${ident}\``
      return `"${ident}"`
    }
    const lit = (val: any) => {
      if (val === null || val === undefined || val === '') return 'NULL'
      const s = String(val).trim()
      if (/^-?\d+(?:\.\d+)?$/.test(s)) return s
      return `'${s.replace(/'/g, "''")}'`
    }
    const stmts: string[] = []
    for (const op of operations) {
      const tbl = op.table || op.target_table || ''
      const act = (op.action || op.operation_type || 'INSERT').toUpperCase()
      if (!tbl || act === 'MATCH_EXISTING') continue
      const qTbl = q(tbl)
      if (act === 'UPDATE') {
        const setsObj = op.set_values || op.record || {}
        const sets = Object.entries(setsObj).map(([k, v]) => `${q(k)} = ${lit(v)}`).join(', ')
        const wheres = (op.filters || [])
          .filter((f) => (f.sutun || f.column) && (f.deger !== undefined || f.value !== undefined))
          .map((f) => `${q(String(f.sutun || f.column))} ${f.operator || '='} ${lit(f.deger !== undefined ? f.deger : f.value)}`)
          .join(' AND ')
        if (sets && wheres) stmts.push(`UPDATE ${qTbl} SET ${sets} WHERE ${wheres};`)
      } else if (act === 'DELETE') {
        const wheres = (op.filters || [])
          .filter((f) => (f.sutun || f.column) && (f.deger !== undefined || f.value !== undefined))
          .map((f) => `${q(String(f.sutun || f.column))} ${f.operator || '='} ${lit(f.deger !== undefined ? f.deger : f.value)}`)
          .join(' AND ')
        if (wheres) stmts.push(`DELETE FROM ${qTbl} WHERE ${wheres};`)
      } else {
        const rows = op.role === 'parent' && op.record && Object.keys(op.record).length > 0
          ? [op.record]
          : (op.records || [])
        for (const r of rows) {
          const entries = Object.entries(r || {})
          if (entries.length === 0) continue
          const cols = entries.map(([k]) => q(k)).join(', ')
          const vals = entries.map(([, v]) => lit(v)).join(', ')
          stmts.push(`INSERT INTO ${qTbl} (${cols}) VALUES (${vals});`)
        }
      }
    }
    return stmts.length > 0 ? stmts.join('\n') : (plan.previewSqls || []).join(';\n')
  }, [operations, plan.dialect, plan.previewSqls])

  const handleCopySql = () => {
    if (!livePreviewSql) return
    navigator.clipboard.writeText(livePreviewSql)
    setCopiedSql(true)
    setTimeout(() => setCopiedSql(false), 1800)
  }

  const updateParentField = (opIndex: number, key: string, value: string) => {
    setOperations((prev) =>
      prev.map((op, idx) =>
        idx === opIndex
          ? { ...op, record: { ...(op.record || {}), [key]: value } }
          : op
      )
    )
  }

  const updateChildCell = (opIndex: number, rowIndex: number, key: string, value: string) => {
    setOperations((prev) =>
      prev.map((op, idx) => {
        if (idx !== opIndex) return op
        const nextRecords = (op.records || []).map((rec, rIdx) =>
          rIdx === rowIndex ? { ...rec, [key]: value } : rec
        )
        return { ...op, records: nextRecords }
      })
    )
  }

  const updateSetValueField = (opIndex: number, key: string, value: string) => {
    setOperations((prev) =>
      prev.map((op, idx) =>
        idx === opIndex
          ? { ...op, set_values: { ...(op.set_values || {}), [key]: value } }
          : op
      )
    )
  }

  const updateFilterValue = (opIndex: number, filterIndex: number, value: string) => {
    setOperations((prev) =>
      prev.map((op, idx) => {
        if (idx !== opIndex) return op
        const nextFilters = (op.filters || []).map((flt, fIdx) =>
          fIdx === filterIndex ? { ...flt, deger: value, value } : flt
        )
        return { ...op, filters: nextFilters }
      })
    )
  }

  const removeChildRow = (opIndex: number, rowIndex: number) => {
    setOperations((prev) =>
      prev.map((op, idx) => {
        if (idx !== opIndex) return op
        return { ...op, records: (op.records || []).filter((_, rIdx) => rIdx !== rowIndex) }
      })
    )
  }

  return (
    <div className="bg-card w-full rounded-2xl p-6 relative overflow-hidden shadow-lg mt-6 mb-8 animate-in slide-in-from-bottom-2 border-l-4 border-l-primary ring-1 ring-primary/25">
      <div className="flex flex-col gap-5">
        {/* Başlık ve Aksiyonlar */}
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-bold uppercase tracking-wider bg-primary/15 text-primary">
                <FileText className="w-3.5 h-3.5" />
                {di.previewBadge}
              </span>
              <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-amber-500/10 text-amber-500 border border-amber-500/20">
                <PencilLine className="w-3 h-3" />
                {di.editableFields}
              </span>
              <span className="text-xs font-mono text-muted-foreground">
                {plan.filename} ({plan.dialect?.toUpperCase()})
              </span>
            </div>

            <h3 className="text-base font-bold tracking-tight text-foreground">
              {plan.summary || di.defaultSummary}
            </h3>
            <p className="text-xs text-muted-foreground">
              {di.ocrHint}
            </p>
          </div>

          <div className="flex items-center gap-2.5">
            <button
              type="button"
              disabled={isConfirming}
              onClick={onCancel}
              className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-xl bg-secondary text-foreground font-bold uppercase tracking-wider text-[11px] hover:bg-secondary/80 transition-all active:scale-95 disabled:opacity-50"
            >
              <X className="w-3.5 h-3.5" />
              {di.cancel}
            </button>
            <button
              type="button"
              disabled={isConfirming}
              onClick={() => onConfirm(operations)}
              className="inline-flex items-center gap-1.5 px-5 py-2.5 rounded-xl bg-primary text-primary-foreground font-bold uppercase tracking-wider text-[11px] hover:bg-primary/90 transition-all shadow-lg shadow-primary/20 active:scale-95 disabled:opacity-50"
            >
              {isConfirming ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CheckCircle2 className="w-3.5 h-3.5" />}
              {isConfirming ? di.importing : di.confirmAndApply}
            </button>
          </div>
        </div>

        {/* Canlı SQL Önizlemesi (Alan düzenlemelerine göre anlık güncellenir) */}
        {livePreviewSql && (
          <div className="rounded-xl border border-border bg-secondary/30 overflow-hidden">
            <div className="flex items-center justify-between px-3.5 py-2 border-b border-border/60">
              <button
                type="button"
                onClick={() => setShowSql((v) => !v)}
                className="inline-flex items-center gap-2 text-xs font-bold text-foreground/90 hover:text-foreground transition-colors"
              >
                <Terminal className="w-3.5 h-3.5 text-primary" />
                <span>{di.sqlPreviewLabel}</span>
                {showSql ? <ChevronUp className="w-3.5 h-3.5 text-muted-foreground" /> : <ChevronDown className="w-3.5 h-3.5 text-muted-foreground" />}
              </button>
              <button
                type="button"
                onClick={handleCopySql}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-semibold text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors"
              >
                {copiedSql ? <Check className="w-3 h-3 text-emerald-500" /> : <Copy className="w-3 h-3" />}
                <span>{copiedSql ? di.copiedSql : di.copySql}</span>
              </button>
            </div>
            {showSql && (
              <pre className="p-3.5 font-mono text-[11px] text-emerald-600 dark:text-emerald-400 overflow-x-auto leading-relaxed whitespace-pre-wrap">
                {livePreviewSql}
              </pre>
            )}
          </div>
        )}

        {/* Foreign Key Sırasına Göre Düzenlenebilir Çoklu İşlem Adım Kartları */}
        <div className="space-y-4">
          {operations.map((op, opIdx) => {
            const tableName = op.table || op.target_table || ''
            const opType = (op.action || op.operation_type || 'INSERT').toUpperCase()
            const stepNumber = op.step_order ?? opIdx + 1
            const isMatched = opType === 'MATCH_EXISTING'
            const isUpdate = opType === 'UPDATE'
            const isDelete = opType === 'DELETE'
            const isMutation = isUpdate || isDelete
            const hasParentRecord = !isMutation && op.role === 'parent' && op.record && Object.keys(op.record).length > 0
            const parentRecord = op.record || {}
            const childRecords = op.records || []
            const childCols = childRecords.length > 0 ? Object.keys(childRecords[0]) : []
            const insertRowCount = hasParentRecord ? 1 : childRecords.length
            const setValues = op.set_values || (isUpdate ? op.record : {}) || {}
            const filters = op.filters || []

            return (
              <div key={`${tableName}-${opIdx}`} className="rounded-xl border border-border bg-secondary/20 p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Database className="w-4 h-4 text-primary" />
                    <span className="text-xs font-bold text-foreground uppercase tracking-wide">
                      {stepNumber}. {tableName}
                    </span>
                    <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-secondary border border-border text-muted-foreground">
                      {isMutation
                        ? (op.description || (isUpdate ? di.willUpdate : di.willDelete))
                        : hasParentRecord
                          ? di.mainTable
                          : `${di.detailLineItems} (${childRecords.length})`}
                    </span>
                    {isMutation && typeof op.affected_count === 'number' && (
                      <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-600 dark:text-blue-400 border border-blue-500/20">
                        {di.affectedRowsLabel}: {op.affected_count}
                      </span>
                    )}
                  </div>

                  {isMatched ? (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-500/10 text-emerald-500 border border-emerald-500/20">
                      <Link2 className="w-3 h-3" />
                      {`${di.matchedExisting} (ID: ${op.matched_id})`}
                    </span>
                  ) : isDelete ? (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-destructive/10 text-destructive border border-destructive/20">
                      <Trash2 className="w-3 h-3" />
                      {di.willDelete}
                    </span>
                  ) : isUpdate ? (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-blue-500/10 text-blue-600 dark:text-blue-400 border border-blue-500/20">
                      <PencilLine className="w-3 h-3" />
                      {di.willUpdate}
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-amber-500/10 text-amber-500 border border-amber-500/20">
                      <PlusCircle className="w-3 h-3" />
                      {insertRowCount > 0 ? `${insertRowCount} ${di.newRecordToInsert}` : di.newRecordToInsert}
                    </span>
                  )}
                </div>

                {isMutation ? (
                  <div className="space-y-3">
                    {isUpdate && Object.keys(setValues).length > 0 && (
                      <div className="space-y-1.5">
                        <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                          {di.setValuesLabel}
                        </span>
                        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
                          {Object.entries(setValues).map(([col, val]) => (
                            <label key={col} className="flex flex-col gap-1">
                              <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                                {col}
                              </span>
                              <input
                                type="text"
                                value={val === null || val === undefined ? '' : String(val)}
                                onChange={(e) => updateSetValueField(opIdx, col, e.target.value)}
                                className="px-3 py-2 rounded-lg border border-border bg-background text-xs font-mono text-foreground outline-none focus:border-primary focus:ring-1 focus:ring-primary/40 transition-all"
                              />
                            </label>
                          ))}
                        </div>
                      </div>
                    )}
                    {filters.length > 0 && (
                      <div className="space-y-1.5">
                        <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                          {di.whereFiltersLabel}
                        </span>
                        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
                          {filters.map((flt, fIdx) => {
                            const fCol = flt.sutun || flt.column || 'FILTER'
                            const fVal = flt.deger !== undefined ? flt.deger : flt.value
                            return (
                              <label key={`${fCol}-${fIdx}`} className="flex flex-col gap-1">
                                <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                                  {fCol} {flt.operator || '='}
                                </span>
                                <input
                                  type="text"
                                  value={fVal === null || fVal === undefined ? '' : String(fVal)}
                                  onChange={(e) => updateFilterValue(opIdx, fIdx, e.target.value)}
                                  className="px-3 py-2 rounded-lg border border-border bg-background text-xs font-mono text-foreground outline-none focus:border-primary focus:ring-1 focus:ring-primary/40 transition-all"
                                />
                              </label>
                            )
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                ) : hasParentRecord ? (
                  <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
                    {Object.entries(parentRecord).map(([col, val]) => (
                      <label key={col} className="flex flex-col gap-1">
                        <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
                          {col}
                        </span>
                        <input
                          type="text"
                          value={val === null || val === undefined ? '' : String(val)}
                          disabled={isMatched}
                          onChange={(e) => updateParentField(opIdx, col, e.target.value)}
                          className={cn(
                            'px-3 py-2 rounded-lg border border-border bg-background text-xs font-mono text-foreground outline-none focus:border-primary focus:ring-1 focus:ring-primary/40 transition-all',
                            isMatched && 'opacity-70 cursor-not-allowed'
                          )}
                        />
                      </label>
                    ))}
                  </div>
                ) : childRecords.length > 0 ? (
                  <div className="overflow-x-auto rounded-xl border border-border bg-background">
                    <table className="w-full text-xs text-left border-collapse">
                      <thead className="bg-secondary/60 text-muted-foreground uppercase text-[10px] tracking-wider">
                        <tr>
                          <th className="px-2.5 py-2 border-b border-border">#</th>
                          {childCols.map((col) => (
                            <th key={col} className="px-2.5 py-2 border-b border-border whitespace-nowrap">
                              {col}
                            </th>
                          ))}
                          <th className="px-2.5 py-2 border-b border-border text-right">
                            {di.deleteCol}
                          </th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-border/60">
                        {childRecords.map((rec, rIdx) => (
                          <tr key={rIdx} className="hover:bg-secondary/20">
                            <td className="px-2.5 py-1.5 font-mono text-muted-foreground">{rIdx + 1}</td>
                            {childCols.map((col) => (
                              <td key={col} className="px-1.5 py-1.5">
                                <input
                                  type="text"
                                  value={rec[col] === null || rec[col] === undefined ? '' : String(rec[col])}
                                  onChange={(e) => updateChildCell(opIdx, rIdx, col, e.target.value)}
                                  className="w-full min-w-[90px] px-2 py-1 rounded-md border border-border/70 bg-card text-xs font-mono text-foreground outline-none focus:border-primary"
                                />
                              </td>
                            ))}
                            <td className="px-2.5 py-1.5 text-right">
                              <button
                                type="button"
                                onClick={() => removeChildRow(opIdx, rIdx)}
                                className="p-1 rounded-md hover:bg-destructive/15 text-muted-foreground hover:text-destructive transition-colors"
                                title={di.removeRow}
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="text-xs text-muted-foreground">
                    {di.noDetailRows}
                  </p>
                )}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
