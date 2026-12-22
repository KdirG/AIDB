'use client'

import { useState } from 'react'
import { Download, BarChart3, FileSpreadsheet, Loader2, History, CalendarClock } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useI18n } from '@/lib/i18n-context'
import * as XLSX from 'xlsx'

interface ActionBarProps {
  data: Record<string, unknown>[]
  sql: string
  onGenerateChart?: () => void
  onViewHistory?: () => void
  onScheduleReport?: (sql: string) => void
}

export function ActionBar({ data, sql, onGenerateChart, onViewHistory, onScheduleReport }: ActionBarProps) {
  const { language } = useI18n()
  const isTr = language === 'tr'
  const [isExporting, setIsExporting] = useState(false)

  const handleExportExcel = async () => {
    if (data.length === 0) return
    
    setIsExporting(true)
    
    try {
      // xlsx kütüphanesi ile güvenli dışa aktarma
      const worksheet = XLSX.utils.json_to_sheet(data);
      const workbook = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(workbook, worksheet, "Sorgu Sonuçları");
      
      XLSX.writeFile(workbook, `AIDB-Export-${Date.now()}.xlsx`);

    } catch (error) {
      console.error('[AIDB] Export error:', error)
    } finally {
      setIsExporting(false)
    }
  }

  const handleGenerateChart = () => {
    if (onGenerateChart) {
      onGenerateChart()
    }
  }

  return (
    <div className="flex items-center gap-2 flex-wrap border-t border-border pt-4">
      {/* Excel Dışa Aktar Butonu */}
      <button
        onClick={handleExportExcel}
        disabled={data.length === 0 || isExporting}
        className={cn(
          'flex items-center gap-2 px-3 py-1.5 text-sm font-medium rounded-lg transition-all',
          'bg-primary/10 text-primary border border-primary/20 hover:bg-primary/15',
          'disabled:opacity-50 disabled:cursor-not-allowed'
        )}
      >
        {isExporting ? (
          <>
            <Loader2 className="w-4 h-4 animate-spin" />
            {isTr ? 'Dışa Aktarılıyor...' : 'Exporting...'}
          </>
        ) : (
          <>
            <FileSpreadsheet className="w-4 h-4" />
            {isTr ? "Excel'e Aktar" : 'Export to Excel'}
          </>
        )}
      </button>

      {/* Grafik Oluştur Butonu */}
      <button
        onClick={handleGenerateChart}
        disabled={data.length === 0}
        className="flex items-center gap-2 px-3 py-1.5 text-sm font-medium text-muted-foreground hover:text-foreground bg-secondary/50 hover:bg-secondary border border-border rounded-lg transition-all disabled:opacity-50 disabled:cursor-not-allowed"
      >
        <BarChart3 className="w-4 h-4" />
        {isTr ? 'Grafik Oluştur' : 'Generate Chart'}
      </button>

      {/* Tablo Geçmişi (Tüm Tablo İçin) */}
      {onViewHistory && (
        <button
          onClick={onViewHistory}
          className="flex items-center gap-2 px-3 py-1.5 text-sm font-bold text-indigo-500 hover:text-indigo-600 bg-indigo-500/10 hover:bg-indigo-500/20 border border-indigo-500/20 rounded-lg transition-all"
        >
          <History className="w-4 h-4" />
          {isTr ? 'Tablo Geçmişini Gör' : 'View Table History'}
        </button>
      )}

      {/* Raporu Zamanla (Yalnızca SELECT/WITH sorguları için) */}
      {onScheduleReport && /^\s*(SELECT|WITH)\b/i.test(sql || '') && (
        <button
          onClick={() => onScheduleReport(sql)}
          className="flex items-center gap-2 px-3 py-1.5 text-sm font-semibold text-emerald-600 dark:text-emerald-400 bg-emerald-500/10 hover:bg-emerald-500/20 border border-emerald-500/25 rounded-lg transition-all"
        >
          <CalendarClock className="w-4 h-4" />
          {isTr ? 'Zamanla' : 'Schedule'}
        </button>
      )}
      
    </div>
  )
}