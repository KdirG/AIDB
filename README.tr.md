[English](README.md) | [Türkçe](README.tr.md)

<p align="center">
  <img src="aidb-frontend/public/logo.png" alt="AIDB Logo" width="110" />
</p>

# AIDB

AIDB; ilişkisel veritabanlarını doğal dil ile sorgulamak, denetlemek ve kontrollü biçimde güncellemek için geliştirilmiş, kendi sunucunuzda barındırabileceğiniz bir veritabanı çalışma alanıdır. Next.js / Tauri istemcisi, Java Spring Boot orkestratörü ve Python tabanlı çoklu ajan servisini Redis ile Server-Sent Events (SSE) üzerinden bir araya getirir.

Projenin temel amacı; kullanıcıların Türkçe veya İngilizce sorularla veri incelemesini, belge karşılaştırmasını ve çok adımlı veritabanı işlemlerini gerçekleştirmesini sağlarken, büyük dil modellerine üretim tabloları üzerinde denetimsiz yazma yetkisi vermemektir.

---

## Temel Özellikler

- **Beş İlişkisel Veritabanı Diyalekti:** Microsoft SQL Server, PostgreSQL, MySQL, Oracle ve Firebird desteği sunar. Java tarafında diyalekt stratejileri, Python tarafında ise SQLAlchemy sürücüleri kullanılır; eksik Python sürücüleri arayüz üzerinden indirilebilir.
- **Kilitlemesiz DML Önizleme (Dry-Run) ve Tek Tıkla Geri Al (1-Click Undo):** `UPDATE`, `DELETE`, `INSERT` ve çoklu komut paketleri `JSqlParser` ile ayrıştırılır. Açık bir veritabanı transaction'ı bekletmeden salt-okunur `SELECT COUNT(*)` ve diyalekte özgü önizleme sorguları (`TOP`, `FETCH FIRST`, `FIRST`, `LIMIT`) ile etkilenecek satırlar gösterilir. Onaylanan işlemler kısa bir `@Transactional` blok içinde çalışır, eski kayıtlar / üretilen anahtarlar `dml_audit_logs` tablosunda saklanır ve ters Foreign Key sırasıyla tek tıkla geri alınabilir.
- **Hibrit Şema RAG ve Çoklu Ajan Doğrulaması:** Vanna + ChromaDB ile şema bağlamı çıkarılır (25 tablonun altında tam DDL, 25 tablo üzerinde vektör araması + 1-hop FK ilişkileri). AutoGen v0.4+ döngüsü (`SQL_Expert_Agent`, kilitlemesiz `DatabaseExecutorAgent`, `Operation_Analyst_Agent`) ve `sqlglot` AST kapsama denetimi ile üretilen sorgular doğrulanır.
- **Belge Çalışma Alanı ve MCP Entegrasyonu:** Kullanıcılar `.txt`, `.csv`, `.json`, `.xml`, `.md`, `.log`, `.pdf` ve görsel dosyaları Path Traversal korumalı `/api/docs/*` uç noktaları üzerinden `./shared-docs` klasörüne yükleyebilir. ChromaDB destekli MCP yönlendiricisi, `@modelcontextprotocol/server-filesystem` sunucusunu rol bazlı okuma/yazma yetki kontrolüyle çalıştırır.
- **Uyarlanabilir Çok Modlu Belgeden Veritabanına Aktarım (Document-to-DB):** PDF veya görsel belgelerdeki kayıt ve kuralları aktif veritabanı şemasına eşler. `supports_native_vision` desteği olan bulut modellerinde belge doğrudan modele iletilir; yerel metin modellerinde PyMuPDF ve RapidOCR ile düzen korumalı çıkarım yapılır. Kullanıcı, onaylamadan önce çıkarılan alanları arayüzde doğrudan düzeltebilir.
- **İçerik Adresli Anlamsal Önbellek (Semantic Cache):** Hatasız çalışmış `SELECT` sorgu şablonları ChromaDB içindeki ayrı `semantic_cache` koleksiyonunda `db_id`, `dialect`, `user_role`, `file_name` ve dosyanın `SHA-256` özeti ile izole edilerek saklanır. Canlı veritabanı satırları önbelleklenmez; DML sorguları ve filtresiz dosya taramaları önbellek dışı bırakılır.
- **Bulut API Veri Gizliliği Katmanı (PiiPrivacyShield):** Gemini, OpenAI veya Groq gibi harici bir LLM API'si aktifken; T.C. Kimlik No, IBAN, telefon, e-posta ve hassas sütun değerleri dışarı çıkmadan önce yalnızca istek belleğinde maskelenir, yanıt döndüğünde tekrar gerçek değerleriyle değiştirilir (`rehydrate`). Yerel Ollama kullanılırken bu katman devre dışı bırakılır. Eşleşme haritası diske veya loglara yazılmaz.
- **Rol Bazlı Erişim Kontrolü (RBAC) ve AES-256 Şifreleme:** Spring Security + JWT ile `ROLE_ADMIN` ve `ROLE_USER` rolleri ayrılır; kullanıcı bazlı veritabanı erişimi ve `canModify` yazma izni denetlenir. Kayıtlı veritabanı bağlantı adresleri ve LLM API anahtarları `CryptoConverter` ile AES-256 şifreli olarak tutulur.
- **Web ve Masaüstü İstemci:** Next.js web uygulaması veya Tauri masaüstü uygulaması (yerel/uzak sunucu seçicili Thin Client veya All-in-One paket) olarak çalışır; arayüzde Türkçe ve İngilizce dil desteği bulunur.

---

## Sistem Mimarisi

AIDB; kimlik doğrulama, transaction yönetimi ve denetim kaydı sorumluluklarını Java orkestratöründe, LLM ajan döngüsü, OCR ve vektör aramasını ise Python servisinde toplar. İki arka uç servisi Redis kuyrukları üzerinden asenkron haberleşir; istemci canlı ilerleme ve sonuçları SSE üzerinden alır.

```mermaid
flowchart TD
    subgraph Client["İstemci Katmanı (aidb-frontend - Next.js / Tauri :3000)"]
        UI["Sohbet Alanı, Veri Tablosu, Grafikler, TR/EN Dil Desteği"]
        Switcher["ConnectionSwitcher ve Dinamik Sunucu Seçici"]
        DocsUI["Belgelerim (Yükleme, Sürükle-Bırak, Rapor İndirme)"]
        DryRunUI["Önizle, Bekletilenler Çekmecesi ve Tek Tıkla Geri Al"]
        ImportUI["Düzenlenebilir Çok Adımlı Document-to-DB Önizlemesi"]
        AdminUI["Yönetici Paneli (Kullanıcılar, DB İzinleri, LLM Profilleri)"]
    end

    subgraph Orchestrator["Orkestrasyon Katmanı (aidb-orchestrator - Spring Boot :8089)"]
        Auth["Spring Security + JWT + RBAC"]
        Cmd["Command Katmanı (SqlQuery, DryRunDml, Connect, Driver)"]
        Strategy["Diyalekt Stratejileri (MSSQL, PostgreSQL, MySQL, Oracle, Firebird)"]
        DryRunSvc["DmlDryRunService (JSqlParser, Kilitlemesiz Önizleme, Atomik Onay, Undo)"]
        DocAPI["Sandbox Dosya API (/api/docs/*)"]
        SSE["SSE Akış Yöneticisi (/api/sse/subscribe)"]
        Crypto["AES-256 Şifreleme (CryptoConverter)"]
    end

    subgraph Broker["Mesajlaşma ve Paylaşılan Dosyalar"]
        Redis["Redis (:6379) - İstek, Yanıt ve İptal Kanalları"]
        SharedDocs["Sandbox Klasörü (./shared-docs)"]
    end

    subgraph Intelligence["Yapay Zeka Katmanı (aidb-intelligence - Python Worker)"]
        Worker["Redis Worker + ThreadPoolExecutor + İptal Kontrolü"]
        Translator["Çevirmen (TR <-> EN, Dosya Adı Korumalı)"]
        SemCache["SemanticCacheManager (SHA-256 Dosya Parmak İzli Önbellek)"]
        MCPRouter["MCP İstemcisi + Yetki Denetçisi + Filesystem MCP"]
        DocToDB["Uyarlanabilir Çok Modlu Yönlendirici (Vision API / PyMuPDF + RapidOCR)"]
        RuleEngine["RuleExtractor + SchemaGraph + AstCoverageVerifier"]
        VannaRAG["Hibrit Vanna RAG (>25 Tablo Eşiği + 1-Hop FK)"]
        AutoGen["AutoGen v0.4+ Doğrulama Döngüsü"]
        Privacy["PiiPrivacyShield (Maskeleme ve Geri Yerleştirme)"]
    end

    subgraph Storage["Veri, Vektör ve Model Katmanı"]
        SysDB["Sistem Veritabanı (MSSQL veya H2) - Kullanıcılar, Profiller, Audit Log"]
        Chroma["ChromaDB (vanna_storage: şema, semantic_cache, mcp_tools)"]
        TargetDB["Hedef Veritabanları (MSSQL / PostgreSQL / MySQL / Oracle / Firebird)"]
        LocalLLM["Yerel Ollama (qwen2.5-coder ve CPU Fallback)"]
        CloudLLM["Bulut LLM API'leri (Gemini / OpenAI / Groq)"]
    end

    Client -- "REST (JWT) ve SSE" --> Orchestrator
    Auth --> Crypto --> SysDB
    DocAPI <--> SharedDocs
    Cmd --> DryRunSvc
    DryRunSvc --> Strategy --> TargetDB
    DryRunSvc --> SysDB
    Cmd <--> Redis
    SSE <--> Redis

    Redis <--> Worker
    Worker --> Translator --> SemCache
    SemCache <--> Chroma
    Worker --> MCPRouter
    MCPRouter <--> SharedDocs
    MCPRouter <--> Chroma
    Worker --> DocToDB --> RuleEngine
    Worker --> VannaRAG <--> Chroma
    RuleEngine --> AutoGen
    VannaRAG --> AutoGen
    AutoGen -- "Salt-Okunur / WHERE 1=0 Doğrulama" --> TargetDB
    AutoGen -- "Yerel Model (Kalkan Bypass)" --> LocalLLM
    AutoGen -- "Bulut API" --> Privacy <--> CloudLLM
```

### Dizin Yapısı

| Yol | Açıklama |
| :--- | :--- |
| `aidb-frontend` | Next.js 16 + React 19 arayüzü, Tailwind CSS, Plotly/Recharts grafikleri, Playwright testleri ve Tauri 2 masaüstü kabuğu |
| `aidb-orchestrator/aidb-orchestrator` | JWT kimlik doğrulama, RBAC, AES-256 şifreleme, veritabanı diyalekt stratejileri, SSE, Dosya API ve DML Dry-Run / Undo içeren Spring Boot servisi |
| `aidb-intelligence/intelligence-service` | Vanna RAG, AutoGen v0.4+ düzeltme döngüsü, `sqlglot` AST doğrulayıcı, Semantic Cache, MCP istemcisi, Document-to-DB ve Privacy Shield içeren Python worker |
| `infrastructure` | Windows başlatma/durdurma betikleri (`start-aidb-*.bat`, `stop-aidb.bat`), birleşik test koşucusu (`run-tests.ps1`) ve örnek şemalar (`pagila`, `Chinook_Oracle.sql`) |
| `shared-docs` | `/api/docs/*` ve Filesystem MCP sunucusunun erişebildiği varsayılan sandbox klasörü |
| `docker-compose.yml` | Redis, Orchestrator, Intelligence Worker ve Frontend için çoklu konteyner tanımı |
| `.github/workflows/docker-publish.yml` | Servis imajlarını GHCR'ye yayınlayan GitHub Actions iş akışı |

---

## İstek ve Güvenlik Akışı

Aşağıdaki diyagram, bir kullanıcı sorusunun veya belge kaynaklı veritabanı değişikliğinin kimlik doğrulama, önbellek, doğrulama, kilitlemesiz önizleme ve geri alma adımlarından nasıl geçtiğini gösterir.

```mermaid
sequenceDiagram
    actor User as Kullanıcı (Frontend)
    participant Orch as Java Orchestrator (:8089)
    participant Redis as Redis (:6379)
    participant Py as Python Worker
    participant LLM as Ollama / Bulut LLM
    participant DB as Hedef Veritabanı

    User->>Orch: 1. Soru veya ekli belge + JWT gönderir
    Orch->>Orch: JWT, veritabanı erişimi ve canModify yetkisi doğrulanır
    Orch-->>User: requestId döner ve SSE akışı açılır
    Orch->>Redis: İstek kuyruğa alınır

    Redis->>Py: 2. Worker isteği devralır
    Py->>Py: Dosya SHA-256 özeti + Eksik Dosya Koruması
    Py->>Py: SemanticCache sorgusu (db_id, dialect, role, file_hash)

    alt Önbellek Eşleşmesi (Yalnızca SELECT)
        Py->>DB: Önbellekteki SQL şablonu canlı verilerle çalıştırılır
        Py->>Redis: Güncel satırlar + cache_hit=true
    else Önbellekte Yok veya Belge / DML İşlemi
        Py->>Py: Belge Vision API, OCR veya Filesystem MCP ile okunur
        Py->>Py: Vanna RAG şeması + RuleExtractor FK yolları çıkarılır
        Py->>LLM: SQL veya çoklu DML paketi üretilir (Bulut ise PII maskeli)
        LLM-->>Py: Aday SQL / JSON (Bulut ise geri yerleştirilir)
        Py->>Py: AstCoverageVerifier (sqlglot) + kilitlemesiz doğrulama
        alt SELECT Sorgusu
            Py->>DB: Sorgu çalıştırılır ve SQL şablonu önbelleğe yazılır
            Py->>Redis: Veri seti + özet
        else INSERT / UPDATE / DELETE / BATCH
            Py->>Redis: Onay ve önizleme bekleyen paket döner
        end
    end

    Redis->>Orch: Sonuç iletilir
    Orch-->>User: SSE üzerinden tablo veya Önizleme Kartı gösterilir

    opt Kullanıcı DML / Belge Aktarımını Önizleyip Onaylarsa
        User->>Orch: Önizleme isteği (/api/dml/dry-run veya /document-import/preview)
        Orch->>DB: Kilitlemesiz SELECT COUNT(*) + diyalekt önizleme sorgusu
        Orch-->>User: Etkilenecek satırlar + dryRunToken (UUID)
        User->>Orch: Onayla (/api/dml/confirm/{token})
        Orch->>DB: @Transactional blok içinde atomik çalıştırılır (PK/FK yayılımı)
        Orch->>Orch: Eski değerler / eklenen PK'lar dml_audit_logs tablosuna yazılır
        Orch-->>User: Başarı yanıtı + Tek Tıkla Geri Al için auditId
    end

    opt Kullanıcı Geri Al Düğmesine Tıklarsa
        User->>Orch: POST /api/dml/undo/{auditId}
        Orch->>DB: Güncellemeler eski haline alınır veya eklenen satırlar ters FK sırasıyla silinir
        Orch-->>User: Geri alma onayı
    end
```

### Yapay Zeka Yönlendirme ve Gizlilik Karar Akışı

```mermaid
flowchart LR
    Input["Soru + Opsiyonel Dosya"] --> FileCheck{"Ekli Dosya Var mı?"}

    FileCheck -- "Hayır" --> CacheCheck{"Semantic Cache Hit? (Cosine <= 0.03)"}
    FileCheck -- "PDF / Görsel" --> VisionCheck{"supports_native_vision?"}
    FileCheck -- "Metin / CSV / JSON" --> MCPRead["Filesystem MCP (Sandbox Okuma)"]

    VisionCheck -- "True (Gemini / GPT-4o)" --> NativeVision["Doğrudan Çok Modlu API Girdisi"]
    VisionCheck -- "False (Yerel Ollama)" --> LocalOCR["PyMuPDF + RapidOCR Çıkarımı"]

    NativeVision --> SectionExtract["Bölüm Bazlı Kural Çıkarımı + FK Sıralama"]
    LocalOCR --> SectionExtract
    MCPRead --> SectionExtract

    CacheCheck -- "Evet (SELECT)" --> LiveExec["Canlı DB Çalıştırma"]
    CacheCheck -- "Hayır" --> RagAgent["Vanna RAG + AutoGen Döngüsü"]
    SectionExtract --> RagAgent

    RagAgent --> AstGuard["AST Kapsama + FK Bütünlüğü + PK Tekilleştirme"]
    AstGuard -- "Reddedildi" --> RagAgent
    AstGuard -- "Geçti" --> ProviderCheck{"Aktif Sağlayıcı?"}

    ProviderCheck -- "Yerel Ollama" --> OllamaRun["GPU Ayarları (num_ctx=4096, num_gpu=20) + CPU Fallback"]
    ProviderCheck -- "Bulut API" --> Mask["PiiPrivacyShield Maskeleme"]
    Mask --> CloudRun["Bulut LLM Analizi"] --> Rehydrate["Bellekte Geri Yerleştirme"]

    OllamaRun --> Output["Kullanıcıya %100 Gerçek Veri Döner"]
    Rehydrate --> Output
    LiveExec --> Output
```

---

## Kullanılan Teknolojiler

| Katman | Teknolojiler |
| :--- | :--- |
| **Frontend** | Next.js 16.0.10, React 19, TypeScript 5, Tailwind CSS 4, Radix UI, Lucide Icons, Plotly.js, Recharts, SheetJS (`xlsx`), Tauri 2 |
| **Orchestrator** | Java (Spring Boot 2.1.6), Spring Security, JJWT, Spring Data JPA, Spring Data Redis, `JSqlParser` 4.6, P6Spy, Embedded Redis, JDBC sürücüleri (`mssql-jdbc`, `jtds`, `postgresql`, `mysql-connector-j`, `ojdbc11`, `jaybird`, `h2`) |
| **Intelligence** | Python 3.10+, AutoGen 0.4+ (`autogen-agentchat`, `autogen-ext`), Vanna, ChromaDB, `sqlglot`, `mcp`, PyMuPDF, `rapidocr-onnxruntime`, SQLAlchemy 2, Pandas, Plotly, Redis |
| **Altyapı** | Docker Compose, Redis 7 Alpine, GitHub Actions + GHCR |

---

## Kurulum

### Gereksinimler

- **Docker kurulumu için:** Docker ve Docker Compose. Yerel model kullanacaksanız [Ollama](https://ollama.com/) kurup `qwen2.5-coder:latest` gibi bir kod modeli indirmeniz gerekir.
- **Yerel geliştirme için:** JDK 17 (veya JDK 8+), Maven, Python 3.10+, Node.js 20+ ve harici Redis veya orkestratör içindeki gömülü Redis. Tauri masaüstü derlemesi için ek olarak Rust ve (Windows'ta) Visual Studio C++ Build Tools gerekir.

### Seçenek 1: Docker Compose ile Çalıştırma

1. Depoyu klonlayın ve ortam değişkenleri dosyasını oluşturun:

```bash
git clone https://github.com/KdirG/AIDB.git
cd AIDB
cp .env.docker.example .env
```

2. `.env` dosyasında `AIDB_DB_ENCRYPTION_KEY`, `NEXT_PUBLIC_API_URL` ve hazır imaj çekecekseniz `GHCR_OWNER` değerlerini düzenleyin.
3. Servisleri derleyip başlatın:

```bash
docker compose up -d --build
```

Veya GHCR üzerindeki hazır imajları çekerek başlatın:

```bash
docker compose pull
docker compose up -d
```

4. Tarayıcıdan `http://localhost:3000` adresini açın (Java Orchestrator API `http://localhost:8089` portunda çalışır).

> `docker-compose.yml` varsayılan olarak kalıcı dosya tabanlı H2 sistem veritabanı (`orchestrator_data:/data`) kullanır ve bellek tüketimini düşük tutmak için `DISABLE_LOCAL_TRANSLATOR=true` ayarlar. Harici MSSQL veya PostgreSQL kullanmak için `.env` içindeki `SPRING_DATASOURCE_*` değişkenlerini güncelleyebilirsiniz.

### Seçenek 2: Yerel Geliştirme Ortamı

#### Windows Hızlı Başlatma Betikleri

`infrastructure/` klasöründeki yardımcı betikler:

- `infrastructure/start-aidb-web.bat` — Ollama kontrolü, Redis, Java Orchestrator (`:8089`), Python Intelligence Worker ve Next.js arayüzünü (`:3000`) başlatır.
- `infrastructure/start-aidb-desktop.bat` — arka uç servislerini açıp Tauri masaüstü penceresini (`npx tauri dev`) başlatır.
- `infrastructure/stop-aidb.bat` — yerel olarak çalışan AIDB servislerini durdurur.

#### Manuel Başlatma (Platform Bağımsız)

1. **Java Orchestrator (`:8089`):**

```bash
cd aidb-orchestrator/aidb-orchestrator
mvn spring-boot:run -Dspring-boot.run.mainClass=com.example.BasicApplication
```

2. **Python Intelligence Worker:**

```bash
cd aidb-intelligence/intelligence-service
pip install -r requirements.txt
python worker.py
```

3. **Frontend (`:3000`):**

```bash
cd aidb-frontend
npm install
npm run dev
```

### İlk Kurulum (Yönetici Hesabı Oluşturma)

AIDB koda gömülü varsayılan hesap/şifre içermez. Boş bir sistem veritabanıyla ilk açılışta giriş ekranı otomatik olarak **İlk Kurulum** moduna geçer (`POST /api/v1/auth/setup`) ve en az 8 karakterli şifreyle ilk `ROLE_ADMIN` hesabını belirlemenizi ister. İlk yönetici oluşturulduktan sonra kurulum ucu kalıcı olarak kilitlenir (`403 Forbidden`).

---

## Yapılandırma Referansı

### Ortam Değişkenleri

| Değişken | Varsayılan | Açıklama |
| :--- | :--- | :--- |
| `ORCHESTRATOR_PORT` | `8089` | Java orkestratör portu |
| `FRONTEND_PORT` | `3000` | Next.js arayüz portu |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8089` | Tarayıcı veya masaüstü istemcisinin erişeceği orkestratör adresi |
| `AIDB_DB_ENCRYPTION_KEY` | *(zorunlu)* | `CryptoConverter` için AES-256 şifreleme anahtarı |
| `AIDB_JWT_SECRET` | *(zorunlu)* | `JwtUtils` için JWT imzalama anahtarı (en az 32 karakter) |
| `AIDB_ALLOWED_ORIGINS` | `http://localhost:3000,http://localhost:3001,tauri://localhost` | Merkezi CORS izinli kaynak listesi (virgülle ayrılmış) |
| `AIDB_REDIS_EMBEDDED` | `true` (yerel) / `false` (Docker) | Orkestratör içindeki gömülü Redis servisini açar/kapatır |
| `SPRING_REDIS_HOST` / `REDIS_HOST` | `localhost` / `redis` | Java ve Python servislerinin bağlanacağı Redis adresi |
| `SPRING_REDIS_PORT` / `REDIS_PORT` | `6379` | Redis portu |
| `SPRING_DATASOURCE_URL` | MSSQL (`application.properties`) / H2 (Docker) | Kullanıcılar, kayıtlı DB profilleri, LLM ayarları, sorgu geçmişi ve DML denetim kayıtlarını tutan sistem veritabanı |
| `OLLAMA_HOST` | `http://localhost:11434` | Yerel Ollama sunucu adresi |
| `DISABLE_LOCAL_TRANSLATOR` | `true` (Docker) | RAM tasarrufu için yerel Helsinki-NLP çeviri modelinin yüklenmesini atlar |
| `CHROMA_PATH` | `./vanna_storage` / `/app/vanna_storage` | ChromaDB koleksiyonlarının (`schemas`, `semantic_cache`, `mcp_tools`) saklandığı dizin |

### MCP Yapılandırması (`mcp_servers.json`)

Filesystem MCP sunucusu varsayılan olarak yalnızca `./shared-docs` klasörüne erişecek şekilde sınırlıdır:

```json
{
  "mcpServers": {
    "filesystem": {
      "enabled": true,
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "./shared-docs"],
      "sandboxRoot": "./shared-docs",
      "description": "Local filesystem MCP server sandboxed strictly to ./shared-docs"
    }
  }
}
```

### Çoklu LLM Profilleri

LLM sağlayıcıları (yerel Ollama, Gemini, OpenAI, Groq) `.env` dosyasına sabitlenmek yerine Yönetici Panelinden (`ai_model_profiles` tablosu) yönetilir. Yerel Ollama ile bulut API arasında geçiş yapıldığında `PiiPrivacyShield` ve `supports_native_vision` tabanlı belge yönlendirmesi otomatik olarak güncellenir.

---

## Kullanım Örnekleri

- **Doğal Dil ile Raporlama:** `ConnectionSwitcher` üzerinden kayıtlı bir veritabanına bağlanıp `"En çok gelir getiren ilk 10 ülkeyi fatura toplamlarıyla listele"` yazın. AIDB aktif diyalekte uygun SQL üretir, sonucu sayfalanmış tabloda gösterir ve Excel aktarımı veya grafik oluşturma seçenekleri sunar.
- **Güvenli DML Önizleme ve Geri Alma:** `"Rock türündeki parçaların fiyatını %10 artır"` komutu verildiğinde sorgu doğrudan çalıştırılmaz. Açılan onay kartında **Önizle** (kilitlemesiz etkilenen satır farkı), **Beklet** (sonradan çalıştırmak üzere Bekletilenler çekmecesine ekleme) veya **Onayla ve Uygula** seçenekleri sunulur. İşlem sonrası **Geri Al** düğmesiyle eski değerler `dml_audit_logs` üzerinden geri yüklenir.
- **Belge Karşılaştırma (MCP):** Sohbet alanına bir `.csv`, `.txt` veya `.json` dosyası sürükleyip `"Bu dosyadaki değerleri Invoice tablosuyla karşılaştır ve uyuşmayanları listele"` yazın. Worker belgeyi `shared-docs` üzerinden okuyup kısıtları çıkarır, SQL AST ağacında doğrular ve veritabanı farklarını listeler.
- **Belgeden Veritabanına Aktarım:** Bir `.pdf` veya taranmış görsel (örneğin sevk irsaliyesi veya personel kayıt tutanağı) ekleyip veritabanına işlenmesini isteyin. AIDB ana ve detay tabloları Foreign Key sırasıyla çıkarır, alanları düzenleyebileceğiniz önizleme kartını sunar, onay sonrası atomik olarak uygular ve geri alma kaydı oluşturur.

---

## Testlerin Çalıştırılması

Windows ortamında tüm test paketlerini tek seferde çalıştırmak için:

```powershell
.\infrastructure\run-tests.ps1
```

Her katmanı ayrı ayrı çalıştırmak için:

```bash
# 1. Python Intelligence birim testleri
cd aidb-intelligence/intelligence-service
python -m unittest discover -s tests -v

# 2. Java Orchestrator testleri (bellek içi H2 test profili kullanır)
cd aidb-orchestrator/aidb-orchestrator
mvn test --no-transfer-progress

# 3. Frontend TypeScript kontrolü ve Playwright E2E testleri
cd aidb-frontend
npm run typecheck
npm run test:e2e
```

---

## Katkı Sağlama

Projeye katkıda bulunmak için aşağıdaki adımları izleyebilirsiniz:

1. Depoyu fork edin ve `main` dalından özellik veya hata düzeltme dalı oluşturun.
2. Pull request'leri tek bir mantıksal değişiklikle sınırlı tutun.
3. SQL üretimi, AST doğrulaması, DML Dry-Run/Undo veya güvenlik kontrollerini etkileyen değişikliklerde ilgili testleri ekleyin ve PR açmadan önce Python, Java ve TypeScript kontrollerinin geçtiğini doğrulayın.
4. Arayüz metinlerinde, loglarda, yorumlarda, API mesajlarında ve dokümantasyonda Unicode emoji kullanmayın (arayüzde `lucide-react` ikonları ve düz metin tercih edin).
5. Gerçek API anahtarlarını, veritabanı şifrelerini veya derlenmiş ikili dosyaları depoya eklemeyin.
