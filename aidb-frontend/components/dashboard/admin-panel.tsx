'use client'
import { useState, useEffect } from 'react'
import { X, ShieldCheck, Database, Plus, CheckCircle2, AlertCircle, HardDrive, KeyRound, UserMinus, ShieldAlert, Cpu, Save } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useI18n } from '@/lib/i18n-context'
import { getApiEndpoint } from '@/lib/config'
import { DbBrandIcon } from './db-icons'

interface AdminPanelProps {
  isOpen: boolean
  onClose: () => void
}

export function AdminPanel({ isOpen, onClose }: AdminPanelProps) {
  const { t, language } = useI18n()
  const isTr = language === 'tr'
  const [users, setUsers] = useState([])
  const [allDbs, setAllDbs] = useState([])
  const [newDb, setNewDb] = useState({ databaseName: '', connectionUrl: '', dbType: 'mssql' })
  const [status, setStatus] = useState({ type: '', msg: '' })
  const [aiProfiles, setAiProfiles] = useState<any[]>([])
  const [aiConfig, setAiConfig] = useState({
    profileName: '',
    provider: 'ollama',
    modelName: 'qwen2.5-coder:latest',
    baseUrl: 'http://localhost:11434',
    apiKey: '',
  })
  const [isSavingAi, setIsSavingAi] = useState(false)

  const AI_PRESETS: Record<string, { label: string; baseUrl: string; models: string[] }> = {
    ollama: {
      label: isTr ? 'Yerel Ollama' : 'Local Ollama',
      baseUrl: 'http://localhost:11434',
      models: ['qwen2.5-coder:latest', 'qwen2.5-coder:3b', 'qwen2.5-coder:7b', 'qwen2.5-coder:14b'],
    },
    gemini: {
      label: 'Google Gemini (OpenAI API)',
      baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai/',
      models: ['gemini-2.5-flash', 'gemini-2.5-pro'],
    },
    openai: {
      label: 'OpenAI',
      baseUrl: 'https://api.openai.com/v1',
      models: ['gpt-4o-mini', 'gpt-4o'],
    },
    groq: {
      label: 'Groq',
      baseUrl: 'https://api.groq.com/openai/v1',
      models: ['llama-3.3-70b-versatile', 'qwen-2.5-coder-32b'],
    },
    custom: {
      label: isTr ? 'Özel OpenAI-Uyumlu API' : 'Custom OpenAI-Compatible API',
      baseUrl: '',
      models: [],
    },
  }
  const [dbFields, setDbFields] = useState({
    host: 'localhost',
    port: '1433',
    dbName: '',
    username: '',
    password: ''
  })

  // Veritabanı tipi değişince portu otomatik güncelle
  useEffect(() => {
    if (newDb.dbType === 'mssql') setDbFields(f => ({...f, port: '1433'}))
    if (newDb.dbType === 'postgresql') setDbFields(f => ({...f, port: '5432'}))
    if (newDb.dbType === 'mysql') setDbFields(f => ({...f, port: '3306'}))
    if (newDb.dbType === 'oracle') setDbFields(f => ({...f, port: '1521'}))
    if (newDb.dbType === 'firebird') setDbFields(f => ({...f, port: '3050'}))
  }, [newDb.dbType])

  const buildJdbcUrl = () => {
    if (newDb.dbType === 'mssql') {
      return `jdbc:sqlserver://${dbFields.host}:${dbFields.port};databaseName=${dbFields.dbName};user=${dbFields.username};password=${dbFields.password};encrypt=true;trustServerCertificate=true;`
    } else if (newDb.dbType === 'mysql') {
      return `jdbc:mysql://${dbFields.host}:${dbFields.port}/${dbFields.dbName}?user=${dbFields.username}&password=${dbFields.password}`
    } else if (newDb.dbType === 'oracle') {
      return `jdbc:oracle:thin:@//${dbFields.host}:${dbFields.port}/${dbFields.dbName}?user=${dbFields.username}&password=${dbFields.password}`
    } else if (newDb.dbType === 'firebird') {
      return `jdbc:firebirdsql://${dbFields.host}:${dbFields.port}/${dbFields.dbName}?user=${dbFields.username}&password=${dbFields.password}`
    } else {
      return `jdbc:postgresql://${dbFields.host}:${dbFields.port}/${dbFields.dbName}?user=${dbFields.username}&password=${dbFields.password}`
    }
  }

  const handleAddDb = async () => {
    const finalDb = {
      ...newDb,
      connectionUrl: buildJdbcUrl()
    }
    const res = await fetchWithAuth(`${getApiEndpoint()}/api/admin/databases`, { method: 'POST', body: JSON.stringify(finalDb) })
    if (res.ok) { 
      setStatus({type:'success', msg: t.admin.successMsg}); 
      loadData(); 
      setNewDb({ databaseName: '', connectionUrl: '', dbType: 'mssql' });
      setDbFields({ host: 'localhost', port: '1433', dbName: '', username: '', password: '' });
    }
  }

  const fetchWithAuth = async (url: string, opts: any = {}) => {
    const token = localStorage.getItem('token')
    return fetch(url, { 
        ...opts, 
        headers: { 
            'Authorization': `Bearer ${token}`, 
            'Content-Type': 'application/json; charset=UTF-8',
            ...opts.headers 
        } 
    })
  }

  const loadData = async () => {
    try {
      const [u, d, aiList] = await Promise.all([
        fetchWithAuth(`${getApiEndpoint()}/api/admin/users`), 
        fetchWithAuth(`${getApiEndpoint()}/api/admin/databases`),
        fetchWithAuth(`${getApiEndpoint()}/api/admin/ai-configs`),
      ])
      if (u.ok && d.ok) { 
        setUsers(await u.json()); 
        setAllDbs(await d.json()); 
      }
      if (aiList.ok) {
        setAiProfiles(await aiList.json());
      }
    } catch (err) {
      console.error("Veri yükleme hatası:", err);
    }
  }

  const handleAddAiProfile = async () => {
    setIsSavingAi(true)
    try {
      const res = await fetchWithAuth(`${getApiEndpoint()}/api/admin/ai-configs`, {
        method: 'POST',
        body: JSON.stringify({
          profileName: aiConfig.profileName,
          provider: aiConfig.provider,
          modelName: aiConfig.modelName,
          baseUrl: aiConfig.baseUrl,
          apiKey: aiConfig.apiKey,
          activate: true,
        }),
      })
      const data = await res.json().catch(() => ({}))
      if (res.ok) {
        setAiConfig({
          profileName: '',
          provider: 'ollama',
          modelName: 'qwen2.5-coder:latest',
          baseUrl: 'http://localhost:11434',
          apiKey: '',
        })
        setStatus({
          type: 'success',
          msg: isTr
            ? `Model profili eklendi ve aktif edildi: ${data.profileName}`
            : `Model profile added and activated: ${data.profileName}`,
        })
        loadData()
      } else {
        setStatus({ type: 'error', msg: data.error || (isTr ? 'Profil eklenemedi.' : 'Failed to add profile.') })
      }
    } finally {
      setIsSavingAi(false)
    }
  }

  const handleActivateAiProfile = async (id: number) => {
    const res = await fetchWithAuth(`${getApiEndpoint()}/api/admin/ai-configs/${id}/activate`, { method: 'POST' })
    if (res.ok) {
      const activated = await res.json()
      setStatus({
        type: 'success',
        msg: isTr ? `Aktif model değiştirildi: ${activated.profileName}` : `Active model switched to: ${activated.profileName}`,
      })
      loadData()
    }
  }

  const handleDeleteAiProfile = async (id: number) => {
    const res = await fetchWithAuth(`${getApiEndpoint()}/api/admin/ai-configs/${id}`, { method: 'DELETE' })
    if (res.ok) {
      setStatus({ type: 'success', msg: isTr ? 'Model profili silindi.' : 'Model profile deleted.' })
      loadData()
    }
  }

  useEffect(() => { if (isOpen) loadData() }, [isOpen])

  const handleAssignDb = async (userId: number, dbId: string) => {
    if (!dbId) return
    const res = await fetchWithAuth(`${getApiEndpoint()}/api/admin/users/${userId}/assign-db/${dbId}`, { method: 'POST' })
    if (res.ok) {
        setStatus({type: 'success', msg: t.admin.accessGranted});
        loadData();
    }
  }

  const handleRevokeDb = async (userId: number, dbId: string) => {
    const res = await fetchWithAuth(`${getApiEndpoint()}/api/admin/users/${userId}/revoke-db/${dbId}`, { method: 'POST' })
    if (res.ok) {
        setStatus({type: 'success', msg: t.admin.accessRevoked});
        loadData();
    }
  }

  const handleDeleteDb = async (dbId: string) => {
    if (!confirm(t.admin.confirmDelete)) return;
    const res = await fetchWithAuth(`${getApiEndpoint()}/api/admin/databases/${dbId}`, { method: 'DELETE' })
    if (res.ok) { 
        setStatus({type:'success', msg: t.admin.deletedMsg}); 
        loadData(); 
    }
  }

  const handleToggleModify = async (userId: number) => {
    const res = await fetchWithAuth(`${getApiEndpoint()}/api/admin/users/${userId}/toggle-modify`, { method: 'POST' })
    if (res.ok) loadData();
  }

  if (!isOpen) return null

  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center p-4 bg-background/90 backdrop-blur-xl text-foreground font-sans antialiased">
      <div className="relative w-full max-w-6xl max-h-[95vh] h-full bg-card border border-border/80 rounded-[2rem] overflow-hidden flex flex-col shadow-[0_0_80px_rgba(0,0,0,0.5)] animate-in fade-in slide-in-from-bottom-12 duration-500 ease-out">
        
        <div className="relative overflow-hidden p-8 border-b border-border/60 bg-gradient-to-br from-card to-background flex justify-between items-center group">
          <div className="absolute top-0 right-0 w-64 h-64 bg-primary/10 rounded-full blur-[100px] -z-10 group-hover:bg-primary/20 transition-colors duration-700"></div>
          <div className="flex items-center gap-4">
            <div className="p-3 bg-primary text-primary-foreground rounded-2xl shadow-lg outline outline-4 outline-primary/20">
              <ShieldCheck className="w-8 h-8" />
            </div>
            <div>
              <h2 className="text-3xl font-black tracking-tight uppercase leading-tight">{t.admin.title}</h2>
              <p className="text-[11px] font-extrabold tracking-normal text-primary uppercase mt-1">{t.admin.activeModule}</p>
            </div>
          </div>
          <button onClick={onClose} className="w-12 h-12 flex items-center justify-center bg-secondary/50 hover:bg-destructive/10 text-muted-foreground hover:text-destructive border border-transparent hover:border-destructive/30 rounded-2xl transition-all group/close">
            <X className="w-6 h-6 group-hover/close:rotate-90 transition-transform duration-300" />
          </button>
        </div>

        <div className="flex-1 overflow-auto p-6 md:p-10 space-y-12 custom-scrollbar">
          
          {status.msg && (
            <div className={cn("p-4 rounded-xl border flex items-center gap-3 animate-in slide-in-from-top-4", status.type === 'success' ? "bg-emerald-500/10 border-emerald-500/40 text-emerald-500" : "bg-primary/10 border-primary/40 text-primary")}>
              <CheckCircle2 className="w-5 h-5 flex-shrink-0" />
              <span className="text-xs font-bold uppercase tracking-widest">{status.msg}</span>
            </div>
          )}

          <section className="space-y-6">
             <div className="flex items-end justify-between gap-4 border-b border-border/80 pb-3">
               <div className="flex items-center gap-3">
                 <Cpu className="w-6 h-6 text-primary" />
                 <h3 className="text-2xl font-black uppercase tracking-tight text-foreground/90">
                   {isTr ? 'Yapay Zeka Model Yönetimi' : 'AI Model Management'}
                 </h3>
               </div>
             </div>

             {/* Kayıtlı AI Profilleri Listesi (Tek Tıkla Geçiş) */}
             {aiProfiles.length > 0 && (
               <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                 {aiProfiles.map((prof: any) => (
                   <div
                     key={prof.id}
                     className={cn(
                       'p-4 rounded-2xl border-2 flex flex-col justify-between gap-3 transition-all',
                       prof.active
                         ? 'bg-primary/5 border-primary shadow-md'
                         : 'bg-card border-border/50 hover:border-primary/40'
                     )}
                   >
                     <div className="flex items-start justify-between gap-2">
                       <div className="min-w-0">
                         <div className="font-black text-sm text-foreground truncate">{prof.profileName}</div>
                         <div className="text-[11px] font-mono text-muted-foreground truncate mt-0.5">
                           {prof.provider} / {prof.modelName}
                         </div>
                       </div>
                       <button
                         type="button"
                         onClick={() => handleDeleteAiProfile(prof.id)}
                         className="w-7 h-7 flex items-center justify-center rounded-lg border border-border/50 text-muted-foreground hover:text-destructive hover:border-destructive/50 transition-colors shrink-0 cursor-pointer"
                         title={isTr ? 'Profili Sil' : 'Delete Profile'}
                       >
                         <X className="w-3.5 h-3.5" />
                       </button>
                     </div>

                     <div className="flex items-center justify-between pt-1">
                       <span className="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-secondary text-muted-foreground">
                         {prof.provider}
                       </span>
                       {prof.active ? (
                         <span className="text-[10px] font-black uppercase tracking-widest px-2.5 py-1 rounded-lg bg-emerald-500/15 text-emerald-500 border border-emerald-500/30">
                           {isTr ? 'Aktif' : 'Active'}
                         </span>
                       ) : (
                         <button
                           type="button"
                           onClick={() => handleActivateAiProfile(prof.id)}
                           className="text-[10px] font-black uppercase tracking-widest px-3 py-1 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 transition-colors cursor-pointer"
                         >
                           {isTr ? 'Aktif Yap' : 'Set Active'}
                         </button>
                       )}
                     </div>
                   </div>
                 ))}
               </div>
             )}

             {/* Yeni API / Model Profili Ekleme Formu */}
             <div className="bg-gradient-to-r from-card to-secondary/30 p-6 md:p-8 rounded-[2rem] border border-border/50 shadow-lg space-y-6">
               <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-5">
                 <div className="space-y-2">
                   <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">
                     {isTr ? 'Profil Adı' : 'Profile Name'}
                   </label>
                   <input
                     value={aiConfig.profileName}
                     onChange={(e) => setAiConfig((prev) => ({ ...prev, profileName: e.target.value }))}
                     placeholder={isTr ? 'Örn: Gemini Flash' : 'e.g. Gemini Flash'}
                     className="w-full h-[52px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none"
                   />
                 </div>

                 <div className="space-y-2">
                   <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">
                     {isTr ? 'Sağlayıcı' : 'Provider'}
                   </label>
                   <select
                     value={aiConfig.provider}
                     onChange={(e) => {
                       const prov = e.target.value
                       const preset = AI_PRESETS[prov]
                       setAiConfig((prev) => ({
                         ...prev,
                         provider: prov,
                         baseUrl: preset?.baseUrl ?? prev.baseUrl,
                         modelName: preset?.models?.[0] || prev.modelName,
                       }))
                     }}
                     className="w-full h-[52px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none cursor-pointer"
                   >
                     {Object.entries(AI_PRESETS).map(([key, info]) => (
                       <option key={key} value={key}>{info.label}</option>
                     ))}
                   </select>
                 </div>

                 <div className="space-y-2">
                   <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">
                     {isTr ? 'Model Adı' : 'Model Name'}
                   </label>
                   <input
                     value={aiConfig.modelName}
                     onChange={(e) => setAiConfig((prev) => ({ ...prev, modelName: e.target.value }))}
                     placeholder="qwen2.5-coder:latest"
                     className="w-full h-[52px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none"
                   />
                 </div>

                 <div className="space-y-2">
                   <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">
                     {isTr ? 'API Endpoint / Base URL' : 'API Endpoint / Base URL'}
                   </label>
                   <input
                     value={aiConfig.baseUrl}
                     onChange={(e) => setAiConfig((prev) => ({ ...prev, baseUrl: e.target.value }))}
                     placeholder="http://localhost:11434"
                     className="w-full h-[52px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none"
                   />
                 </div>
               </div>

               {AI_PRESETS[aiConfig.provider]?.models?.length > 0 && (
                 <div className="flex flex-wrap items-center gap-2">
                   <span className="text-[10px] font-black uppercase tracking-widest text-muted-foreground mr-1">
                     {isTr ? 'Hızlı Seçim:' : 'Quick Select:'}
                   </span>
                   {AI_PRESETS[aiConfig.provider].models.map((m) => (
                     <button
                       key={m}
                       type="button"
                       onClick={() => setAiConfig((prev) => ({ ...prev, modelName: m }))}
                       className={cn(
                         'px-3 py-1.5 rounded-xl text-xs font-bold border transition-all cursor-pointer',
                         aiConfig.modelName === m
                           ? 'bg-primary text-primary-foreground border-primary'
                           : 'bg-background/60 text-muted-foreground border-border hover:border-primary/40'
                       )}
                     >
                       {m}
                     </button>
                   ))}
                 </div>
               )}

               {aiConfig.provider !== 'ollama' && (
                 <div className="space-y-2 pt-2 border-t border-border/40">
                   <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">
                     {isTr ? 'API Anahtarı' : 'API Key'}
                   </label>
                   <input
                     type="password"
                     value={aiConfig.apiKey}
                     onChange={(e) => setAiConfig((prev) => ({ ...prev, apiKey: e.target.value }))}
                     placeholder="sk-... / AIza... / gsk_..."
                     className="w-full h-[52px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none"
                   />
                 </div>
               )}

               <div className="flex justify-end pt-2">
                 <button
                   type="button"
                   onClick={handleAddAiProfile}
                   disabled={isSavingAi}
                   className="px-6 py-3 rounded-2xl bg-primary text-primary-foreground text-xs font-black uppercase tracking-widest flex items-center gap-2 hover:bg-primary/90 disabled:opacity-50 transition-all cursor-pointer shadow-lg shadow-primary/20"
                 >
                   <Plus className="w-4 h-4" />
                   {isSavingAi
                     ? (isTr ? 'Ekleniyor...' : 'Adding...')
                     : (isTr ? 'Profili Ekle ve Aktif Yap' : 'Add & Activate Profile')}
                 </button>
               </div>
             </div>
          </section>

          <section className="space-y-6 pt-8 border-t-2 border-border/50">
             <div className="flex items-end gap-4 border-b border-border/80 pb-3">
               <h3 className="text-2xl font-black uppercase tracking-tight text-foreground/90">{t.admin.integration}</h3>
             </div>

             <div className="bg-gradient-to-r from-card to-secondary/30 p-8 rounded-[2rem] border border-border/50 shadow-lg relative overflow-hidden backdrop-blur-md space-y-8">
                <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
                  <div className="space-y-3">
                    <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">{t.admin.label}</label>
                    <div className="relative group">
                      <input placeholder="Örn: Muhasebe_DB" className="w-full bg-background/50 border-2 border-border/50 p-4 pl-12 rounded-2xl text-sm font-bold focus:border-primary outline-none transition-all" value={newDb.databaseName} onChange={e => setNewDb({...newDb, databaseName: e.target.value})} />
                      <HardDrive className="absolute left-4 top-1/2 -translate-y-1/2 w-5 h-5 text-muted-foreground group-focus-within:text-primary" />
                    </div>
                  </div>

                  <div className="space-y-3">
                    <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">{t.admin.tech}</label>
                    <div className="relative flex items-center">
                      <div className="pointer-events-none absolute left-3.5">
                        <DbBrandIcon type={newDb.dbType} className="w-6 h-6" />
                      </div>
                      <select className="w-full h-[56px] bg-background/50 border-2 border-border/50 pl-12 pr-4 rounded-2xl text-sm font-bold focus:border-primary outline-none cursor-pointer" value={newDb.dbType} onChange={e => setNewDb({...newDb, dbType: e.target.value})}>
                          <option value="mssql">MSSQL (SQL Server)</option>
                          <option value="postgresql">PostgreSQL</option>
                          <option value="mysql">MySQL</option>
                          <option value="oracle">Oracle</option>
                          <option value="firebird">Firebird</option>
                      </select>
                    </div>
                  </div>

                  <div className="space-y-3">
                    <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">{t.admin.target}</label>
                    <input placeholder="Örn: Chinook" className="w-full h-[56px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none" value={dbFields.dbName} onChange={e => setDbFields({...dbFields, dbName: e.target.value})} />
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-4 gap-6 pt-4 border-t border-border/40">
                  <div className="space-y-3 md:col-span-2">
                    <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">{t.admin.host}</label>
                    <input placeholder="localhost veya 192.168..." className="w-full h-[56px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none" value={dbFields.host} onChange={e => setDbFields({...dbFields, host: e.target.value})} />
                  </div>
                  <div className="space-y-3">
                    <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">{t.admin.port}</label>
                    <input placeholder="1433" className="w-full h-[56px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none" value={dbFields.port} onChange={e => setDbFields({...dbFields, port: e.target.value})} />
                  </div>
                  <div className="space-y-3">
                    <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">{t.admin.user}</label>
                    <input placeholder="sa veya postgres" className="w-full h-[56px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none" value={dbFields.username} onChange={e => setDbFields({...dbFields, username: e.target.value})} />
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-6">
                  <div className="space-y-3">
                    <label className="text-[10px] font-black uppercase tracking-widest text-muted-foreground">{t.admin.pass}</label>
                    <input type="password" placeholder="••••••••" className="w-full h-[56px] bg-background/50 border-2 border-border/50 px-4 rounded-2xl text-sm font-bold focus:border-primary outline-none" value={dbFields.password} onChange={e => setDbFields({...dbFields, password: e.target.value})} />
                  </div>
                </div>

                <div className="flex items-end">
                    <button onClick={handleAddDb} className="w-full relative overflow-hidden bg-foreground text-background font-black py-4 rounded-2xl uppercase tracking-widest text-xs transition-all active:scale-[0.98] group shadow-xl">
                      <span className="relative z-10 flex items-center justify-center gap-2"><Plus className="w-4 h-4"/> {t.admin.saveConfig}</span>
                    </button>
                </div>
             </div>

             <div className="pt-6">
               <div className="text-[10px] font-black uppercase text-primary mb-6 flex items-center gap-2">
                 <div className="w-2 h-2 rounded-full bg-primary animate-pulse"></div>
                 {t.admin.activeSources}
               </div>
               
               <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-5">
                 {allDbs.length === 0 && <div className="col-span-full p-8 border-2 border-dashed border-border/50 rounded-3xl text-center text-sm font-bold text-muted-foreground uppercase opacity-50">{t.admin.noSources}</div>}
                 
                 {allDbs.map((db: any) => (
                    <div key={db.id} className="group relative bg-card border-2 p-5 rounded-3xl flex items-center justify-between gap-4 transition-all duration-300 hover:-translate-y-1 overflow-hidden z-10 border-border/40">
                      <div className="flex items-center gap-4">
                        <div className="w-12 h-12 rounded-xl bg-secondary flex items-center justify-center transition-colors group-hover:text-primary">
                          <DbBrandIcon type={db.dbType} className="w-7 h-7" />
                        </div>
                         <div className="flex flex-col">
                           <span className="text-base font-black tracking-tight flex items-center gap-2">
                             {db.dbName}
                           </span>
                           <span className="text-[9px] uppercase tracking-widest font-bold text-muted-foreground bg-secondary/50 px-2 py-0.5 rounded-sm mt-1">{db.dbType}</span>
                         </div>
                      </div>
                      
                      <div className="flex items-center gap-2">
                        <button onClick={() => handleDeleteDb(db.id)} className="w-10 h-10 flex items-center justify-center bg-background border-2 border-border/40 hover:border-destructive/50 hover:text-destructive rounded-xl transition-all">
                          <X className="w-5 h-5" />
                        </button>
                      </div>
                    </div>
                 ))}
               </div>
             </div>
          </section>

          <section className="space-y-6 pt-8 border-t-2 border-border/50">
            <div className="flex items-end gap-4 border-b border-border/80 pb-3">
               <h3 className="text-2xl font-black uppercase tracking-tight text-foreground/90">{t.admin.userAuth}</h3>
             </div>

            <div className="grid gap-6">
              {users.map((user: any) => (
                <div key={user.id} className="group bg-card border-2 border-border/50 hover:border-foreground/20 p-6 md:p-8 rounded-[2.5rem] flex flex-col xl:flex-row xl:items-center justify-between gap-8 transition-all shadow-sm">
                  
                  <div className="space-y-4 flex-1">
                    <div className="flex items-center gap-4">
                      <div className="w-14 h-14 bg-foreground rounded-2xl flex items-center justify-center text-xl font-black shadow-[4px_4px_0_0_#10b981]">
                        <span className="text-background uppercase">{user.username.substring(0,2)}</span>
                      </div>
                      <div>
                        <div className="font-black text-2xl tracking-tight uppercase">{user.username}</div>
                        <div className="text-[10px] font-bold tracking-widest text-muted-foreground uppercase">Sistem No: #00{user.id}</div>
                      </div>
                    </div>
                    
                    <div className="flex flex-wrap gap-2 items-center bg-background/50 p-3 rounded-2xl border border-border/40 inline-flex min-h-[56px] w-full max-w-2xl">
                      {user.allowedDatabases.length === 0 && <span className="text-xs font-bold text-muted-foreground/60 w-full text-center italic uppercase">Yetki Atanmamış</span>}
                      {user.allowedDatabases.map((db: any) => (
                        <div key={db.id} className="group/tag inline-flex items-center bg-secondary border border-border/60 hover:border-primary/40 text-foreground text-xs font-bold py-1.5 pl-3 pr-1.5 rounded-xl transition-colors">
                          <Database className="w-3.5 h-3.5 mr-2 text-primary" /> 
                          {db.dbName}
                          <button onClick={() => handleRevokeDb(user.id, db.id)} className="ml-2 w-6 h-6 flex items-center justify-center bg-background rounded-lg hover:bg-destructive hover:text-white transition-colors">
                             <UserMinus className="w-3 h-3" />
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="flex flex-col sm:flex-row items-stretch xl:items-center gap-3 shrink-0">
                    <button onClick={() => handleToggleModify(user.id)} className={cn(
                        "relative flex items-center justify-between px-6 py-4 rounded-2xl border-2 transition-all active:scale-[0.98] min-w-[180px]",
                        user.canModify ? "bg-primary/10 border-primary text-primary" : "bg-secondary/40 border-border/40 text-muted-foreground"
                      )}
                    >
                      <div className="flex flex-col items-start text-left">
                        <span className="text-[10px] font-black tracking-widest uppercase opacity-70">Erişim</span>
                        <span className="text-sm font-black uppercase">{user.canModify ? 'Tam Yetki' : 'Okuma'}</span>
                      </div>
                      {user.canModify ? <ShieldAlert className="w-6 h-6 ml-4" /> : <ShieldCheck className="w-6 h-6 ml-4 opacity-50" />}
                    </button>

                    <div className="relative h-full">
                      <select 
                        className="w-full h-full min-h-[58px] appearance-none bg-background border-2 border-border/60 hover:border-foreground/30 px-6 pr-12 rounded-2xl text-xs font-black uppercase outline-none cursor-pointer"
                        onChange={(e) => handleAssignDb(user.id, e.target.value)}
                        value=""
                      >
                        <option value="" disabled>{t.admin.assignDb}</option>
                        {allDbs.map((db: any) => (
                          <option key={db.id} value={db.id}>
                            {db.dbName} ({db.dbType})
                          </option>
                        ))}
                      </select>
                      <Plus className="absolute right-5 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground pointer-events-none" />
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </section>

        </div>
      </div>
    </div>
  )
}