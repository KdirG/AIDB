'use client'

import { useState } from 'react'
import Image from 'next/image'
import { useRouter } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Loader2, Lock, User, AlertCircle, Globe, Check } from 'lucide-react'
import { useI18n } from '@/lib/i18n-context'
import { API_ENDPOINT } from '@/lib/config'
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
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const router = useRouter()

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault()
    setIsLoading(true)
    setError('')

    try {
      const response = await fetch(`${API_ENDPOINT}/api/v1/auth/login`, {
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
      setError(isTr ? 'Sunucuya bağlanılamadı. Backend kapalı olabilir.' : 'Could not connect to server. Backend may be offline.')
    } finally {
      setIsLoading(false)
    }
  }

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
            {isTr ? 'Veritabanı asistanınıza giriş yapın' : 'Sign in to your database assistant'}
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

            {error && (
              <div className="flex items-center gap-2 p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs font-medium animate-in slide-in-from-top-1">
                <AlertCircle className="w-4 h-4" />
                {error}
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
                  {isTr ? 'Giriş Yapılıyor...' : 'Signing In...'}
                </div>
              ) : (
                isTr ? 'Sisteme Giriş Yap' : 'Sign In'
              )}
            </Button>
          </form>

          <div className="pt-4 border-t border-glass-border">
            <p className="text-center text-[10px] text-muted-foreground uppercase tracking-tighter">
              {isTr ? 'Kadir Göçer © 2026 AIDB Projesi' : 'Kadir Göçer © 2026 AIDB Project'}
            </p>
          </div>
        </div>
      </div>
    </div>
  )
}