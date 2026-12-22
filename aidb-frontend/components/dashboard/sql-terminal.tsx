'use client'

import { useState } from 'react'
import { ChevronDown, ChevronUp, Copy, Check, Terminal } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useI18n } from '@/lib/i18n-context'

interface SqlTerminalProps {
  sql: string
}

export function SqlTerminal({ sql }: SqlTerminalProps) {
  const { language } = useI18n()
  const isTr = language === 'tr'
  const [isExpanded, setIsExpanded] = useState(true)
  const [copied, setCopied] = useState(false)

  const handleCopy = async () => {
    await navigator.clipboard.writeText(sql)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  // Tek geçişli (single-pass) güvenli SQL sözdizimi renklendirmesi
  const highlightSql = (code: string) => {
    const escaped = (code || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')

    const tokenRegex = /(--[^\n]*)|('(?:''|[^'])*')|\b(SELECT|FROM|WHERE|SET|VALUES|INTO|JOIN|LEFT|RIGHT|INNER|OUTER|ON|AND|OR|NOT|IN|LIKE|AS|ORDER|BY|GROUP|HAVING|LIMIT|OFFSET|FETCH|FIRST|ROWS|ONLY|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|TABLE|INDEX|WITH|UNION|ALL|DISTINCT|COUNT|SUM|AVG|MIN|MAX|CASE|WHEN|THEN|ELSE|END|NULL|IS|BETWEEN|EXISTS|TOP)\b|\b(\d+(?:\.\d+)?)\b/gi

    return escaped.replace(tokenRegex, (match, comment, str, keyword, num) => {
      if (comment) return `<span class="text-muted-foreground">${comment}</span>`
      if (str) return `<span class="text-amber-400">${str}</span>`
      if (keyword) return `<span class="text-primary font-medium">${keyword}</span>`
      if (num) return `<span class="text-sky-400">${num}</span>`
      return match
    })
  }

  return (
    <div className="rounded-lg border border-border bg-secondary/30 overflow-hidden">
      <button
        onClick={() => setIsExpanded(!isExpanded)}
        className="flex items-center justify-between w-full px-4 py-2 text-sm hover:bg-secondary/50 transition-colors"
      >
        <div className="flex items-center gap-2 text-muted-foreground">
          <Terminal className="w-4 h-4" />
          <span className="font-medium">{isTr ? 'SQL Sorgusu' : 'SQL Query'}</span>
        </div>
        {isExpanded ? (
          <ChevronUp className="w-4 h-4 text-muted-foreground" />
        ) : (
          <ChevronDown className="w-4 h-4 text-muted-foreground" />
        )}
      </button>
      
      <div
        className={cn(
          'overflow-hidden transition-all duration-200',
          isExpanded ? 'max-h-[420px]' : 'max-h-0'
        )}
      >
        <div className="relative">
          <pre className="p-4 pr-12 text-sm font-mono max-h-96 overflow-y-auto overflow-x-auto custom-scrollbar bg-background/50 border-t border-border">
            <code
              dangerouslySetInnerHTML={{ __html: highlightSql(sql) }}
              className="text-foreground"
            />
          </pre>
          <button
            onClick={handleCopy}
            className="absolute top-3 right-3 p-1.5 rounded-md bg-secondary/80 hover:bg-secondary text-muted-foreground hover:text-foreground transition-colors z-10"
            title={isTr ? "SQL'i Kopyala" : 'Copy SQL'}
          >
            {copied ? <Check className="w-4 h-4 text-primary" /> : <Copy className="w-4 h-4" />}
          </button>
        </div>
      </div>
    </div>
  )
}
