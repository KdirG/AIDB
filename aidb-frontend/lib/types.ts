export interface FollowUpSuggestion {
  label: string
  prompt: string
}

/**
 * Chat üzerindeki her bir mesajın yapısı
 */
export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  timestamp: Date
  isLoading?: boolean
  sql?: string
  data?: Record<string, unknown>[]
  // --- KRİTİK EKLENTİLER ---
  chart?: any           // Python'dan gelen Plotly JSON objesi/stringi
  chartCode?: string    // Yedek grafik kodu alanı
  isFailover?: boolean  // Smart -> Quick geçiş bilgisini taşır
  executionTime?: number // Veritabani SQL calisma suresi (ms)
  totalTime?: number     // Uctan uca toplam yanit suresi (ms)
  cacheHit?: boolean     // Semantic cache kullanildi mi?
  rowCount?: number      // Taranan/Dönen satır sayısı
  showChart?: boolean    // Grafik gösterim durumu
  isAwaitingApproval?: boolean // DML/DDL onay bekleme durumu
  dmlAuditId?: number    // 1-Click Undo için DmlAuditLog ID
  dmlOperationType?: string // UPDATE veya DELETE
  dmlTableName?: string
  dmlUndone?: boolean    // Geri alındı mı?
  generatedFiles?: string[] // AI tarafindan shared-docs altinda olusturulan indirilebilir raporlar
  followUpSuggestions?: FollowUpSuggestion[] // Sonuc altinda tiklanabilir takip sorusu onerileri
  rewrittenPrompt?: string // Takip sorusu ise bagimsiz hale getirilmis soru
}

export interface DmlDiffRow {
  before: Record<string, any>
  after: Record<string, any> | null
  changes: Record<string, any>
}

export interface DmlDryRunResult {
  status: string
  dryRunToken: string
  operationType: 'UPDATE' | 'DELETE' | string
  tableName: string
  whereClause: string
  dbType: string
  affectedRowCount: number
  previewLimit: number
  previewTruncated: boolean
  previewQuery: string
  originalSql: string
  diffs: DmlDiffRow[]
  steps?: {
    stepOrder: number
    operationType: string
    tableName: string
    affectedRowCount: number
    sql: string
  }[]
}

/**
 * Java Orchestrator'dan (SSE/API) gelen ham yanıt yapısı
 * Python Worker'daki final_response ile birebir eşleşir.
 */
export interface ApiResponse {
  requestId: string
  status: string
  type: string
  answer: string
  generatedSql: string
  resultData: Record<string, unknown>[]
  chart?: any  
  showChart?: boolean;
  isFailover: boolean
  errorMessage?: string
  executionTime?: number
  totalTime?: number
  cache_hit?: boolean
  followUpSuggestions?: FollowUpSuggestion[]
  rewrittenPrompt?: string
}

/**
 * Sidebar üzerindeki geçmiş sorgu öğeleri
 */
export interface QueryHistoryItem {
  id: string
  requestId: string
  userPrompt: string
  answer: string
  generatedSql: string
  chartData?: any
  createdAt: string | Date
  executionTime?: number
  rowCount?: number
}

/**
 * Üst bardaki (MetricsBar) performans verileri
 */
export interface MetricsData {
  dbConnected: boolean
  queryTime: number | null
  rowsScanned: number
}