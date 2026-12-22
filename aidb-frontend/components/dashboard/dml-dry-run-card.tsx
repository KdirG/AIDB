'use client'

import { ShieldAlert, CheckCircle2, X, ArrowRight, Loader2, Database, Trash2, PencilLine, PlusCircle, Layers } from 'lucide-react'
import type { DmlDryRunResult } from '@/lib/types'
import { useI18n } from '@/lib/i18n-context'
import { cn } from '@/lib/utils'

interface DmlDryRunCardProps {
  dryRun: DmlDryRunResult
  isConfirming: boolean
  onConfirm: (token: string) => void
  onCancel: () => void
}

export function DmlDryRunCard({ dryRun, isConfirming, onConfirm, onCancel }: DmlDryRunCardProps) {
  const { language } = useI18n()
  const isTr = language === 'tr'
  const opUpper = (dryRun.operationType || '').toUpperCase()
  const isDelete = opUpper === 'DELETE'
  const isInsert = opUpper === 'INSERT'
  const isBatch = opUpper === 'BATCH'

  // Tum diff satirlarindaki benzersiz sutunlari topla (coklu tablo batch'inde de tum sutunlar gorunsun)
  const columns: string[] = Array.from(
    new Set(
      (dryRun.diffs || []).flatMap((d: any) =>
        Object.keys(d.after || d.before || {})
      )
    )
  )

  const formatValue = (val: any) => {
    if (val === null || val === undefined) return 'NULL'
    if (typeof val === 'object') return JSON.stringify(val)
    return String(val)
  }

  return (
    <div
      className={cn(
        'bg-card w-full rounded-2xl p-6 relative overflow-hidden shadow-lg mt-6 mb-8 animate-in slide-in-from-bottom-2 border-l-4 ring-1',
        isDelete
          ? 'border-l-destructive ring-destructive/25'
          : isInsert
            ? 'border-l-emerald-500 ring-emerald-500/25'
            : isBatch
              ? 'border-l-primary ring-primary/25'
              : 'border-l-amber-500 ring-amber-500/25'
      )}
    >
      <div className="flex flex-col gap-4">
        {/* Üst Başlık ve Aksiyon Butonları */}
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={cn(
                  'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-bold uppercase tracking-wider',
                  isDelete
                    ? 'bg-destructive/15 text-destructive'
                    : isInsert
                      ? 'bg-emerald-500/15 text-emerald-500'
                      : isBatch
                        ? 'bg-primary/15 text-primary'
                        : 'bg-amber-500/15 text-amber-500'
                )}
              >
                {isDelete ? (
                  <Trash2 className="w-3.5 h-3.5" />
                ) : isInsert ? (
                  <PlusCircle className="w-3.5 h-3.5" />
                ) : isBatch ? (
                  <Layers className="w-3.5 h-3.5" />
                ) : (
                  <PencilLine className="w-3.5 h-3.5" />
                )}
                {isDelete
                  ? (isTr ? 'Silme Önizlemesi' : 'Delete Preview')
                  : isInsert
                    ? (isTr ? 'Ekleme Önizlemesi' : 'Insert Preview')
                    : isBatch
                      ? (isTr ? 'Çoklu İşlem Önizlemesi' : 'Multi-Operation Preview')
                      : (isTr ? 'Güncelleme Önizlemesi' : 'Update Preview')}
              </span>
              <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-emerald-500/10 text-emerald-500 border border-emerald-500/20">
                <Database className="w-3 h-3" />
                {isTr ? 'Güvenli Önizleme' : 'Safe Preview'}
              </span>
              <span className="text-xs font-mono text-muted-foreground">
                {dryRun.tableName} ({dryRun.dbType?.toUpperCase()})
              </span>
            </div>

            <h3 className="text-base font-bold tracking-tight text-foreground flex items-center gap-2">
              <ShieldAlert className={cn('w-4 h-4', isDelete ? 'text-destructive' : 'text-amber-500')} />
              {isTr
                ? `Bu işlem toplam ${dryRun.affectedRowCount} satırı etkileyecek`
                : `This operation will affect ${dryRun.affectedRowCount} row(s)`}
            </h3>
            <p className="text-xs text-muted-foreground">
              {isTr
                ? 'Onayladığınızda değişiklikler uygulanır. Dilerseniz işlemi tek tıkla geri alabilirsiniz.'
                : 'Changes will be applied once confirmed. You can undo the operation anytime with one click.'}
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
              {isTr ? 'İptal Et' : 'Cancel'}
            </button>
            <button
              type="button"
              disabled={isConfirming || dryRun.affectedRowCount === 0}
              onClick={() => onConfirm(dryRun.dryRunToken)}
              className={cn(
                'inline-flex items-center gap-1.5 px-5 py-2.5 rounded-xl font-bold uppercase tracking-wider text-[11px] transition-all shadow-lg active:scale-95 disabled:opacity-50',
                isDelete
                  ? 'bg-destructive text-destructive-foreground hover:bg-destructive/90 shadow-destructive/20'
                  : 'bg-amber-500 text-white hover:bg-amber-600 shadow-amber-500/20'
              )}
            >
              {isConfirming ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <CheckCircle2 className="w-3.5 h-3.5" />
              )}
              {isConfirming
                ? (isTr ? 'Uygulanıyor...' : 'Applying...')
                : (isTr ? 'Onayla ve Uygula' : 'Confirm & Apply')}
            </button>
          </div>
        </div>

        {/* SQL Kodu */}
        <pre className="w-full bg-secondary/40 p-3.5 rounded-xl border border-border font-mono text-xs text-emerald-400 overflow-x-auto">
          {dryRun.originalSql}
        </pre>

        {/* Çoklu İşlem Adım Özeti (BATCH / INSERT) */}
        {dryRun.steps && dryRun.steps.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {dryRun.steps.map((st) => {
              const stType = (st.operationType || '').toUpperCase()
              return (
                <div
                  key={st.stepOrder}
                  className={cn(
                    'inline-flex items-center gap-1.5 px-3 py-1 rounded-lg border text-[11px] font-semibold',
                    stType === 'INSERT'
                      ? 'bg-emerald-500/10 border-emerald-500/25 text-emerald-600 dark:text-emerald-400'
                      : stType === 'DELETE'
                        ? 'bg-destructive/10 border-destructive/25 text-destructive'
                        : 'bg-amber-500/10 border-amber-500/25 text-amber-600 dark:text-amber-400'
                  )}
                >
                  <span className="font-mono font-bold">{st.stepOrder}.</span>
                  <span>{stType}</span>
                  <span className="font-mono">{st.tableName}</span>
                  <span className="opacity-80">
                    ({st.affectedRowCount} {isTr ? 'satır' : 'row(s)'})
                  </span>
                </div>
              )
            })}
          </div>
        )}

        {/* Öncesi / Sonrası Diff Tablosu */}
        {dryRun.diffs && dryRun.diffs.length > 0 && columns.length > 0 ? (
          <div className="space-y-2">
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <span className="font-semibold text-foreground/80">
                {isTr ? 'Değişiklik Önizlemesi' : 'Change Preview'}
              </span>
              {dryRun.previewTruncated && (
                <span>
                  {isTr
                    ? `İlk ${dryRun.diffs.length} / ${dryRun.affectedRowCount} satır gösteriliyor`
                    : `Showing first ${dryRun.diffs.length} of ${dryRun.affectedRowCount} rows`}
                </span>
              )}
            </div>

            <div className="overflow-x-auto rounded-xl border border-border">
              <table className="w-full text-xs text-left border-collapse">
                <thead className="bg-secondary/60 text-muted-foreground uppercase text-[10px] tracking-wider">
                  <tr>
                    <th className="px-3 py-2.5 font-bold border-b border-border">#</th>
                    {columns.map((col) => (
                      <th key={col} className="px-3 py-2.5 font-bold border-b border-border whitespace-nowrap">
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {dryRun.diffs.map((diff: any, idx) => {
                    const rowOp = (diff.operation || dryRun.operationType || '').toUpperCase()
                    const rowIsDel = rowOp === 'DELETE'
                    const rowIsIns = rowOp === 'INSERT'
                    const rowData = rowIsIns ? (diff.after || diff.before) : diff.before
                    return (
                      <tr
                        key={idx}
                        className={cn(
                          'transition-colors',
                          rowIsDel
                            ? 'bg-destructive/5 hover:bg-destructive/10'
                            : rowIsIns
                              ? 'bg-emerald-500/5 hover:bg-emerald-500/10'
                              : 'hover:bg-secondary/30'
                        )}
                      >
                        <td className="px-3 py-2 font-mono text-muted-foreground whitespace-nowrap">
                          {rowIsDel ? (
                            <span className="inline-flex items-center px-1.5 py-0.5 rounded bg-destructive/15 text-destructive font-bold text-[10px]">
                              DEL
                            </span>
                          ) : rowIsIns ? (
                            <span className="inline-flex items-center px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-500 font-bold text-[10px]">
                              INS{diff.table ? ` • ${diff.table}` : ''}
                            </span>
                          ) : (
                            <span>
                              {idx + 1}{diff.table ? ` • ${diff.table}` : ''}
                            </span>
                          )}
                        </td>
                        {columns.map((col) => {
                          const cellVal = rowData?.[col]
                          const change = !rowIsDel && !rowIsIns ? diff.changes?.[col] : null
                          if (change) {
                            return (
                              <td key={col} className="px-3 py-2 whitespace-nowrap font-mono">
                                <div className="inline-flex items-center gap-1.5 bg-amber-500/10 px-2 py-0.5 rounded-md border border-amber-500/20">
                                  <span className="line-through text-destructive/80">{formatValue(change.before)}</span>
                                  <ArrowRight className="w-3 h-3 text-muted-foreground flex-shrink-0" />
                                  <span className="font-bold text-emerald-500">{formatValue(change.after)}</span>
                                </div>
                              </td>
                            )
                          }
                          return (
                            <td
                              key={col}
                              className={cn(
                                'px-3 py-2 whitespace-nowrap font-mono',
                                rowIsDel
                                  ? 'line-through text-destructive/80'
                                  : rowIsIns
                                    ? 'text-emerald-600 dark:text-emerald-400 font-medium'
                                    : 'text-foreground/80'
                              )}
                            >
                              {cellVal === undefined ? '-' : formatValue(cellVal)}
                            </td>
                          )
                        })}
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
        ) : (
          <div className="text-xs text-muted-foreground bg-secondary/30 rounded-xl px-4 py-3 border border-border">
            {isTr
              ? 'Belirtilen WHERE koşuluyla eşleşen satır bulunamadı (0 satır etkilenecek).'
              : 'No rows matched the specified WHERE clause (0 rows affected).'}
          </div>
        )}
      </div>
    </div>
  )
}
