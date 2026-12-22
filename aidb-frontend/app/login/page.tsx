'use client'

import { useState, useEffect } from 'react'
import Image from 'next/image'
import { useRouter } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Loader2, Lock, User, AlertCircle, Globe, Check, Server, Cloud, Laptop, ChevronDown } from 'lucide-react'
import { useI18n } from '@/lib/i18n-context'
import {
  getApiEndpoint,
  setApiEndpoint,
  DEFAULT_LOCAL_API_URL,
  DEFAULT_AWS_API_URL,
} from '@/lib/config'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'

export default function LoginPage() {
  const { language, setLanguage } = useI18n()
  const isTr = language === 'tr'
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [needsSetup, setNeedsSetup] = useState(false)
  const [serverUrl, setServerUrl] = useState(DEFAULT_LOCAL_API_URL)
  const [showServerConfig, setShowServerConfig] = useState(false)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const router = useRouter()

  const checkSetupStatus = async (endpoint: string) => {
    try {
      const res = await fetch(`${endpoint}/api/v1/auth/setup-status`)
      if (res.ok) {
        const data = await res.json()
        setNeedsSetup(Boolean(data.needsSetup))
      }
    } catch {
      // Backend henüz kapalıysa login ekranında kal
    }
  }

  useEffect(() => {
    const ep = getApiEndpoint()
    setServerUrl(ep)
    checkSetupStatus(ep)
  }, [])

  const handleSelectServer = (url: string) => {
    setServerUrl(url)
    setApiEndpoint(url)
    setError('')
    checkSetupStatus(url)
  }

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault()
    setIsLoading(true)
    setError('')

    const activeEndpoint = setApiEndpoint(serverUrl)

    if (needsSetup) {
      if (password.length < 8) {
        setError(isTr ? 'Şifre en az 8 karakter olmalıdır.' : 'Password must be at least 8 characters.')
        setIsLoading(false)
        return
      }
      if (password !== confirmPassword) {
        setError(isTr ? 'Şifreler eşleşmiyor.' : 'Passwords do not match.')
        setIsLoading(false)
        return
      }
    }

    try {
      const authPath = needsSetup ? '/api/v1/auth/setup' : '/api/v1/auth/login'
      const response = await fetch(`${activeEndpoint}${authPath}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      })

      const data = await response.json()

      if (response.ok) {
        // Token ve kullanıcı bilgilerini sakla
        localStorage.setItem('token', data.token)
        localStorage.setItem('username', data.username)
        localStorage.setItem('role', data.role)
        
        // Dashboard'a yönlendir
        router.push('/')
      } else {
        setError(data.message || (isTr ? 'Giriş yapılamadı. Bilgilerinizi kontrol edin.' : 'Login failed. Please check your credentials.'))
      }
    } catch (err) {
      setError(
        isTr
          ? `Sunucuya bağlanılamadı (${activeEndpoint}). Backend kapalı veya erişilemez olabilir.`
          : `Could not connect to server (${activeEndpoint}). Backend may be offline.`
      )
    } finally {
      setIsLoading(false)
    }
  }

  const isLocal = serverUrl === DEFAULT_LOCAL_API_URL
  const isAws = serverUrl === DEFAULT_AWS_API_URL

  return (
    <div className="min-h-screen w-full flex items-center justify-center bg-background relative overflow-hidden font-sans">
      {/* Dil Seçimi (Sağ Üst) */}
      <div className="fixed top-5 right-5 z-20">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-card/60 backdrop-blur-xl border border-border/50 text-muted-foreground hover:text-foreground hover:border-primary/40 transition-all shadow-sm outline-none"
            >
              <Globe className="w-3.5 h-3.5 text-primary" />
              <span className="text-[11px] font-black uppercase tracking-wider">{language}</span>
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="bg-background/95 backdrop-blur-xl border-border/50 min-w-[120px]">
            <DropdownMenuItem onClick={() => setLanguage('tr')} className="flex items-center justify-between cursor-pointer">
              <span className="text-xs font-bold uppercase tracking-tight">Türkçe</span>
              {language === 'tr' && <Check className="w-3.5 h-3.5 text-primary" />}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => setLanguage('en')} className="flex items-center justify-between cursor-pointer">
              <span className="text-xs font-bold uppercase tracking-tight">English</span>
              {language === 'en' && <Check className="w-3.5 h-3.5 text-primary" />}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {/* Arka plan parlaması (Radial Gradient) */}
      <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[500px] h-[500px] bg-primary/10 rounded-full blur-[120px] pointer-events-none" />

      <div className="w-full max-w-md px-6 z-10 animate-in fade-in zoom-in duration-500">
        <div className="flex flex-col items-center mb-10 text-center">
          <div className="relative w-24 h-24 mb-6 drop-shadow-[0_0_15px_rgba(16,185,129,0.3)]">
            <Image src="/logo.png" alt="AIDB Logo" fill className="object-contain" priority />
          </div>
          <h1 className="text-3xl font-black tracking-tight text-foreground leading-tight">
            AI Assisted <span className="text-primary">Database Manager</span>
          </h1>
          <p className="text-secondary-foreground text-sm mt-2">
            {needsSetup
              ? (isTr ? 'İlk kurulum: Yönetici hesabınızı oluşturun' : 'Initial setup: Create your administrator account')
              : (isTr ? 'Veritabanı asistanınıza giriş yapın' : 'Sign in to your database assistant')}
          </p>
        </div>

        <div className="bg-card/40 backdrop-blur-xl border border-glass-border p-8 rounded-2xl shadow-2xl space-y-6">
          <form onSubmit={handleLogin} className="space-y-4">
            <div className="space-y-2">
              <label className="text-xs font-bold uppercase tracking-widest text-muted-foreground ml-1">
                {isTr ? 'Kullanıcı Adı' : 'Username'}
              </label>
              <div className="relative">
                <User className="absolute left-3 top-2.5 w-4 h-4 text-muted-foreground" />
                <Input 
                  type="text" 
                  placeholder="admin" 
                  className="pl-10 h-11 bg-input/20" 
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  required
                />
              </div>
            </div>

            <div className="space-y-2">
              <label className="text-xs font-bold uppercase tracking-widest text-muted-foreground ml-1">
                {isTr ? 'Şifre' : 'Password'}
              </label>
              <div className="relative">
                <Lock className="absolute left-3 top-2.5 w-4 h-4 text-muted-foreground" />
                <Input 
                  type="password" 
                  placeholder="••••••••" 
                  className="pl-10 h-11 bg-input/20" 
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
              </div>
            </div>

            {needsSetup && (
              <div className="space-y-2">
                <label className="text-xs font-bold uppercase tracking-widest text-muted-foreground ml-1">
                  {isTr ? 'Şifre (Tekrar)' : 'Confirm Password'}
                </label>
                <div className="relative">
                  <Lock className="absolute left-3 top-2.5 w-4 h-4 text-muted-foreground" />
                  <Input
                    type="password"
                    placeholder="••••••••"
                    className="pl-10 h-11 bg-input/20"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    required
                  />
                </div>
              </div>
            )}

            {error && (
              <div className="flex items-center gap-2 p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs font-medium animate-in slide-in-from-top-1">
                <AlertCircle className="w-4 h-4 shrink-0" />
                <span>{error}</span>
              </div>
            )}

            <Button 
              type="submit" 
              className="w-full h-11 font-bold text-sm shadow-[0_0_20px_rgba(16,185,129,0.2)] hover:shadow-[0_0_25px_rgba(16,185,129,0.4)] transition-all"
              disabled={isLoading}
            >
              {isLoading ? (
                <div className="flex items-center gap-2">
                  <Loader2 className="w-4 h-4 animate-spin" />
                  {needsSetup
                    ? (isTr ? 'Hesap Oluşturuluyor...' : 'Creating Admin...')
                    : (isTr ? 'Giriş Yapılıyor...' : 'Signing In...')}
                </div>
              ) : (
                needsSetup
                  ? (isTr ? 'Yönetici Hesabını Oluştur' : 'Create Admin Account')
                  : (isTr ? 'Sisteme Giriş Yap' : 'Sign In')
              )}
            </Button>
          </form>

          {/* Dinamik Sunucu Seçici (Yerel / AWS / Özel) */}
          <div className="pt-3 border-t border-glass-border space-y-2.5">
            <button
              type="button"
              onClick={() => setShowServerConfig(!showServerConfig)}
              className="w-full flex items-center justify-between text-[11px] font-semibold text-muted-foreground hover:text-foreground transition-colors px-1"
            >
              <span className="flex items-center gap-1.5 truncate">
                <Server className="w-3.5 h-3.5 text-primary shrink-0" />
                <span>{isTr ? 'Sunucu:' : 'Server:'}</span>
                <span className="font-mono text-foreground/80 truncate">
                  {isAws ? 'AWS Cloud' : isLocal ? (isTr ? 'Yerel (localhost)' : 'Local (localhost)') : serverUrl}
                </span>
              </span>
              <ChevronDown className={`w-3.5 h-3.5 shrink-0 transition-transform ${showServerConfig ? 'rotate-180' : ''}`} />
            </button>

            {showServerConfig && (
              <div className="space-y-2.5 pt-1 animate-in fade-in slide-in-from-top-1 duration-200">
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => handleSelectServer(DEFAULT_LOCAL_API_URL)}
                    className={`flex items-center justify-center gap-1.5 py-2 px-2.5 rounded-xl border text-xs font-bold transition-all ${
                      isLocal
                        ? 'bg-primary/15 border-primary/50 text-primary'
                        : 'bg-input/20 border-border/50 text-muted-foreground hover:text-foreground'
                    }`}
                  >
                    <Laptop className="w-3.5 h-3.5" />
                    {isTr ? 'Yerel' : 'Local'}
                  </button>
                  <button
                    type="button"
                    onClick={() => handleSelectServer(DEFAULT_AWS_API_URL)}
                    className={`flex items-center justify-center gap-1.5 py-2 px-2.5 rounded-xl border text-xs font-bold transition-all ${
                      isAws
                        ? 'bg-primary/15 border-primary/50 text-primary'
                        : 'bg-input/20 border-border/50 text-muted-foreground hover:text-foreground'
                    }`}
                  >
                    <Cloud className="w-3.5 h-3.5" />
                    AWS Cloud
                  </button>
                </div>
                <Input
                  type="url"
                  value={serverUrl}
                  onChange={(e) => handleSelectServer(e.target.value)}
                  placeholder="http://16.171.13.25:8089"
                  className="h-9 text-xs font-mono bg-input/20"
                />
              </div>
            )}
          </div>

          <div className="pt-2 border-t border-glass-border">
            <p className="text-center text-[10px] text-muted-foreground uppercase tracking-tighter">
              {isTr ? 'Kadir Göçer © 2026 AIDB Projesi' : 'Kadir Göçer © 2026 AIDB Project'}
            </p>
          </div>
        </div>
      </div>
    </div>
  )
}
