[English](README.md) | [Türkçe](README.tr.md)

<p align="center">
  <img src="aidb-frontend/public/logo.png" alt="AIDB Logo" width="110" />
</p>

# AIDB

AIDB is a self-hostable natural language database workspace for querying, auditing, and safely modifying relational databases. It connects a Next.js / Tauri client, a Java Spring Boot orchestrator, and a Python multi-agent worker over Redis and Server-Sent Events (SSE).

The project was built around a practical requirement: letting users ask questions in Turkish or English, inspect data, and even run multi-step updates or document-based imports without giving an LLM direct, unchecked write access to production tables.

---

## Core Capabilities

- **Five Relational Database Dialects:** Supports Microsoft SQL Server, PostgreSQL, MySQL, Oracle, and Firebird via dialect strategies in the orchestrator and SQLAlchemy drivers in the intelligence worker, including on-demand Python driver installation from the UI.
- **Non-Locking DML Dry-Run and 1-Click Undo:** `UPDATE`, `DELETE`, `INSERT`, and multi-statement batches are parsed with `JSqlParser` and previewed using read-only `SELECT COUNT(*)` and dialect-specific preview queries (`TOP`, `FETCH FIRST`, `FIRST`, `LIMIT`) without holding an open transaction. Confirmed changes run inside a short `@Transactional` block, record before-state / generated keys in `dml_audit_logs`, and can be reverted in reverse foreign-key order with one click.
- **Hybrid Schema RAG and Multi-Agent SQL Verification:** Uses Vanna + ChromaDB for schema retrieval (full DDL for smaller schemas; vector search with 1-hop foreign-key expansion above 25 tables) paired with an AutoGen v0.4+ loop (`SQL_Expert_Agent`, non-locking `DatabaseExecutorAgent`, `Operation_Analyst_Agent`) and `sqlglot` AST coverage checks.
- **Document Workspace and MCP Integration:** Users can upload `.txt`, `.csv`, `.json`, `.xml`, `.md`, `.log`, `.pdf`, and image files to a sandboxed `./shared-docs` directory through `/api/docs/*` (with path-traversal protection). A ChromaDB-backed MCP tool router integrates `@modelcontextprotocol/server-filesystem` with role-based read/write policy checks.
- **Adaptive Multimodal Document-to-DB Import:** Extracts structured records and rules from PDFs or images and maps them to the active database schema. Cloud models with `supports_native_vision` inspect files directly; local text models fall back to layout-aware extraction via PyMuPDF and RapidOCR. Users can edit extracted fields inline before confirming execution.
- **Content-Addressable Semantic Cache:** Caches verified `SELECT` SQL templates in a dedicated ChromaDB `semantic_cache` collection isolated by `db_id`, `dialect`, `user_role`, `file_name`, and the attached file's `SHA-256` hash. Live query rows are never cached; DML statements and unfiltered document scans are excluded.
- **LLM Egress Privacy Shield:** When a cloud LLM provider (Gemini, OpenAI, Groq) is active, `PiiPrivacyShield` masks sensitive values (Turkish National ID, IBAN, phone numbers, email addresses, and sensitive columns) in memory before egress and re-hydrates placeholders in the returned text. When running locally via Ollama, the shield is bypassed. Mapping tables are never written to disk or logs.
- **Role-Based Access Control and Encrypted Credentials:** Spring Security + JWT authentication separates `ROLE_ADMIN` and `ROLE_USER`, enforces per-user database assignments and `canModify` permissions, and encrypts stored database URLs and LLM API keys with AES-256 (`CryptoConverter`).
- **Web and Desktop Clients:** Runs as a standard Next.js web app or as a Tauri desktop application (thin client with runtime server switching between local and remote orchestrators, or all-in-one bundle), with full Turkish and English UI localization.

---

## System Architecture

AIDB separates authentication, transaction control, and audit logging (Java) from LLM orchestration, OCR, and vector retrieval (Python). The two backend services communicate asynchronously through Redis queues while the frontend receives live progress and results over SSE.

```mermaid
flowchart TD
    subgraph Client["Client Layer (aidb-frontend - Next.js / Tauri :3000)"]
        UI["Chat Workspace, Data Table, Charts, TR/EN i18n"]
        Switcher["ConnectionSwitcher and Server Selector"]
        DocsUI["Document Workspace (Upload, Drag-and-Drop, Downloads)"]
        DryRunUI["Preview, Hold Drawer, and 1-Click Undo Controls"]
        ImportUI["Editable Multi-Step Document-to-DB Preview"]
        AdminUI["Admin Panel (Users, DB Access, Multi-LLM Profiles)"]
    end

    subgraph Orchestrator["Orchestrator Layer (aidb-orchestrator - Spring Boot :8089)"]
        Auth["Spring Security + JWT + RBAC"]
        Cmd["Command Layer (SqlQuery, DryRunDml, Connect, Driver)"]
        Strategy["Dialect Strategies (MSSQL, PostgreSQL, MySQL, Oracle, Firebird)"]
        DryRunSvc["DmlDryRunService (JSqlParser, Non-Locking Preview, Atomic Commit, Undo)"]
        DocAPI["Sandboxed Document REST API (/api/docs/*)"]
        SSE["SSE Stream Manager (/api/sse/subscribe)"]
        Crypto["AES-256 Attribute Encryption (CryptoConverter)"]
    end

    subgraph Broker["Messaging and Shared Files"]
        Redis["Redis (:6379) - Request, Response, and Cancel Channels"]
        SharedDocs["Sandboxed Workspace (./shared-docs)"]
    end

    subgraph Intelligence["Intelligence Layer (aidb-intelligence - Python Worker)"]
        Worker["Redis Worker + ThreadPoolExecutor + Cancellation"]
        Translator["Translator (TR <-> EN with Filename Protection)"]
        SemCache["SemanticCacheManager (SHA-256 File-Aware Cache)"]
        MCPRouter["MCP Client + Policy Interceptor + Filesystem MCP"]
        DocToDB["Adaptive Multimodal Router (Vision API / PyMuPDF + RapidOCR)"]
        RuleEngine["RuleExtractor + SchemaGraph + AstCoverageVerifier"]
        VannaRAG["Hybrid Vanna RAG (>25 Table Threshold + 1-Hop FK)"]
        AutoGen["AutoGen v0.4+ Refiner Loop"]
        Privacy["PiiPrivacyShield (Mask & Re-hydrate)"]
    end

    subgraph Storage["Data, Vector, and Model Layer"]
        SysDB["System Database (MSSQL or H2) - Users, Profiles, Audit Logs"]
        Chroma["ChromaDB (vanna_storage: schemas, semantic_cache, mcp_tools)"]
        TargetDB["Target Databases (MSSQL / PostgreSQL / MySQL / Oracle / Firebird)"]
        LocalLLM["Local Ollama (qwen2.5-coder with CPU Fallback)"]
        CloudLLM["Cloud LLM APIs (Gemini / OpenAI / Groq)"]
    end

    Client -- "REST (JWT) & SSE" --> Orchestrator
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
    AutoGen -- "Read-Only / WHERE 1=0 Validation" --> TargetDB
    AutoGen -- "Local Model (Bypass Shield)" --> LocalLLM
    AutoGen -- "Cloud API" --> Privacy <--> CloudLLM
```

### Repository Structure

| Path | Description |
| :--- | :--- |
| `aidb-frontend` | Next.js 16 + React 19 UI, Tailwind CSS, Plotly/Recharts visualizations, Playwright tests, and Tauri 2 desktop wrapper |
| `aidb-orchestrator/aidb-orchestrator` | Java Spring Boot service handling JWT auth, RBAC, AES-256 storage, dialect strategies, SSE, Document API, and DML Dry-Run / Undo |
| `aidb-intelligence/intelligence-service` | Python worker implementing Vanna RAG, AutoGen v0.4+ self-correction, `sqlglot` AST checks, Semantic Cache, MCP client, Document-to-DB, and Privacy Shield |
| `infrastructure` | Windows startup/stop scripts (`start-aidb-*.bat`, `stop-aidb.bat`), unified test runner (`run-tests.ps1`), and sample database schemas (`pagila`, `Chinook_Oracle.sql`) |
| `shared-docs` | Default sandboxed folder accessible to `/api/docs/*` and the Filesystem MCP server |
| `docker-compose.yml` | Multi-container setup for Redis, Orchestrator, Intelligence Worker, and Frontend |
| `.github/workflows/docker-publish.yml` | GitHub Actions matrix workflow publishing service images to GHCR |

---

## Request and Safety Flow

The sequence below shows how a user prompt or document-based modification moves through authentication, caching, verification, non-locking preview, and rollback.

```mermaid
sequenceDiagram
    actor User as User (Frontend)
    participant Orch as Java Orchestrator (:8089)
    participant Redis as Redis (:6379)
    participant Py as Python Worker
    participant LLM as Ollama / Cloud LLM
    participant DB as Target Database

    User->>Orch: 1. Submit prompt or attached file + JWT
    Orch->>Orch: Verify JWT, DB access, and canModify role
    Orch-->>User: Return requestId and open SSE stream
    Orch->>Redis: Enqueue request

    Redis->>Py: 2. Worker picks up task
    Py->>Py: Compute file SHA-256 hash + Missing File Guard
    Py->>Py: Query SemanticCache (db_id, dialect, role, file_hash)

    alt Cache Hit (SELECT only)
        Py->>DB: Execute cached SQL template for fresh rows
        Py->>Redis: Return live rows + cache_hit=true
    else Cache Miss or Document / DML Flow
        Py->>Py: Read document via Vision API, OCR, or Filesystem MCP
        Py->>Py: Retrieve Vanna RAG schema + RuleExtractor FK paths
        Py->>LLM: Generate SQL or multi-step DML batch (PII masked if cloud)
        LLM-->>Py: Candidate SQL / JSON (re-hydrated if cloud)
        Py->>Py: AstCoverageVerifier (sqlglot) + non-locking validation
        alt SELECT Query
            Py->>DB: Run query and cache SQL template
            Py->>Redis: Return dataset + summary
        else INSERT / UPDATE / DELETE / BATCH
            Py->>Redis: Return pending confirmation / preview payload
        end
    end

    Redis->>Orch: Forward result
    Orch-->>User: Stream table or Preview Card over SSE

    opt User previews and confirms DML / Document Import
        User->>Orch: Request Dry-Run (/api/dml/dry-run or /document-import/preview)
        Orch->>DB: Non-locking SELECT COUNT(*) + dialect preview query
        Orch-->>User: Affected row preview + dryRunToken (UUID)
        User->>Orch: Confirm (/api/dml/confirm/{token})
        Orch->>DB: Execute atomically in @Transactional block (with PK/FK propagation)
        Orch->>Orch: Store snapshot / inserted PKs in dml_audit_logs
        Orch-->>User: Success response + auditId for 1-Click Undo
    end

    opt User clicks Undo
        User->>Orch: POST /api/dml/undo/{auditId}
        Orch->>DB: Revert updates or delete inserted rows in reverse FK order
        Orch-->>User: Rollback confirmation
    end
```

### AI Routing and Privacy Decision Path

```mermaid
flowchart LR
    Input["Prompt + Optional File"] --> FileCheck{"File Attached?"}

    FileCheck -- "No" --> CacheCheck{"Semantic Cache Hit? (Cosine <= 0.03)"}
    FileCheck -- "PDF / Image" --> VisionCheck{"supports_native_vision?"}
    FileCheck -- "Text / CSV / JSON" --> MCPRead["Filesystem MCP (Sandboxed Read)"]

    VisionCheck -- "True (Gemini / GPT-4o)" --> NativeVision["Direct Multimodal API Input"]
    VisionCheck -- "False (Local Ollama)" --> LocalOCR["PyMuPDF + RapidOCR Extraction"]

    NativeVision --> SectionExtract["Scoped Section Extraction + FK Ordering"]
    LocalOCR --> SectionExtract
    MCPRead --> SectionExtract

    CacheCheck -- "Yes (SELECT)" --> LiveExec["Live DB Execution"]
    CacheCheck -- "No" --> RagAgent["Vanna RAG + AutoGen Loop"]
    SectionExtract --> RagAgent

    RagAgent --> AstGuard["AST Coverage + FK Completeness + PK Deduplication"]
    AstGuard -- "Rejected" --> RagAgent
    AstGuard -- "Passed" --> ProviderCheck{"Active Provider?"}

    ProviderCheck -- "Local Ollama" --> OllamaRun["GPU Options (num_ctx=4096, num_gpu=20) + CPU Fallback"]
    ProviderCheck -- "Cloud API" --> Mask["PiiPrivacyShield Masking"]
    Mask --> CloudRun["Cloud LLM Analysis"] --> Rehydrate["In-Memory Re-hydration"]

    OllamaRun --> Output["Full Unmasked Data Returned to User"]
    Rehydrate --> Output
    LiveExec --> Output
```

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Frontend** | Next.js 16.0.10, React 19, TypeScript 5, Tailwind CSS 4, Radix UI, Lucide Icons, Plotly.js, Recharts, SheetJS (`xlsx`), Tauri 2 |
| **Orchestrator** | Java (Spring Boot 2.1.6), Spring Security, JJWT, Spring Data JPA, Spring Data Redis, `JSqlParser` 4.6, P6Spy, Embedded Redis, JDBC drivers (`mssql-jdbc`, `jtds`, `postgresql`, `mysql-connector-j`, `ojdbc11`, `jaybird`, `h2`) |
| **Intelligence** | Python 3.10+, AutoGen 0.4+ (`autogen-agentchat`, `autogen-ext`), Vanna, ChromaDB, `sqlglot`, `mcp`, PyMuPDF, `rapidocr-onnxruntime`, SQLAlchemy 2, Pandas, Plotly, Redis |
| **Infrastructure** | Docker Compose, Redis 7 Alpine, GitHub Actions + GHCR |

---

## Getting Started

### Prerequisites

- **Docker setup:** Docker and Docker Compose. If using a local LLM, install [Ollama](https://ollama.com/) and pull a coding model such as `qwen2.5-coder:latest`.
- **Local development setup:** JDK 17 (or JDK 8+), Maven, Python 3.10+, Node.js 20+, and either an external Redis instance or the orchestrator's embedded Redis. For Tauri desktop builds, Rust and Visual Studio C++ Build Tools (on Windows) are also required.

### Option 1: Docker Compose

1. Clone the repository and create your environment file:

```bash
git clone https://github.com/KdirG/AIDB.git
cd AIDB
cp .env.docker.example .env
```

2. Edit `.env` to set `AIDB_DB_ENCRYPTION_KEY`, `NEXT_PUBLIC_API_URL`, and optionally `GHCR_OWNER` if pulling prebuilt images from GitHub Container Registry.
3. Build and start all services:

```bash
docker compose up -d --build
```

Or pull published images from GHCR:

```bash
docker compose pull
docker compose up -d
```

4. Open the application at `http://localhost:3000` (orchestrator API runs on `http://localhost:8089`).

> By default, `docker-compose.yml` configures the orchestrator with a persistent file-backed H2 system database (`orchestrator_data:/data`) and sets `DISABLE_LOCAL_TRANSLATOR=true` to keep memory usage low. You can switch `SPRING_DATASOURCE_*` in `.env` to MSSQL or PostgreSQL for external system storage.

### Option 2: Local Development

#### Windows Quick Start Scripts

Helper scripts are located in `infrastructure/`:

- `infrastructure/start-aidb-web.bat` — starts Ollama check, Redis, Java Orchestrator (`:8089`), Python Intelligence Worker, and Next.js Web UI (`:3000`).
- `infrastructure/start-aidb-desktop.bat` — starts backend services and launches the Tauri desktop window (`npx tauri dev`).
- `infrastructure/stop-aidb.bat` — stops running local AIDB services.

#### Manual Startup (Cross-Platform)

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

### Initial Admin Setup (First Run)

AIDB does not ship with hardcoded default passwords. On a fresh database (zero users), opening the login page automatically switches to the **Initial Admin Setup** screen (`POST /api/v1/auth/setup`), where you create your own `ROLE_ADMIN` username and password (minimum 8 characters). Once the first administrator exists, the setup endpoint is permanently locked (`403 Forbidden`).

---

## Configuration Reference

### Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `ORCHESTRATOR_PORT` | `8089` | Port exposed by the Java orchestrator |
| `FRONTEND_PORT` | `3000` | Port exposed by the Next.js frontend |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8089` | Orchestrator URL used by the browser/desktop client |
| `AIDB_DB_ENCRYPTION_KEY` | *(required)* | Secret key used by `CryptoConverter` for AES-256 encryption |
| `AIDB_JWT_SECRET` | *(required)* | Secret key (32+ chars) used by `JwtUtils` to sign JWT tokens |
| `AIDB_ALLOWED_ORIGINS` | `http://localhost:3000,http://localhost:3001,tauri://localhost` | Centralized comma-separated CORS allowlist |
| `AIDB_REDIS_EMBEDDED` | `true` (local) / `false` (Docker) | Toggles the embedded Redis sidecar inside the orchestrator |
| `SPRING_REDIS_HOST` / `REDIS_HOST` | `localhost` / `redis` | Redis hostname for Java and Python services |
| `SPRING_REDIS_PORT` / `REDIS_PORT` | `6379` | Redis port |
| `SPRING_DATASOURCE_URL` | MSSQL (`application.properties`) / H2 (Docker) | System database storing users, saved DB profiles, LLM configs, query history, and DML audit logs |
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama base URL for local LLM execution |
| `DISABLE_LOCAL_TRANSLATOR` | `true` (Docker) | Skips loading the local Helsinki-NLP translation model to reduce RAM usage |
| `CHROMA_PATH` | `./vanna_storage` / `/app/vanna_storage` | Persistent directory for ChromaDB collections (`schemas`, `semantic_cache`, `mcp_tools`) |

### MCP Configuration (`mcp_servers.json`)

The Filesystem MCP server is sandboxed to `./shared-docs` by default:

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

### Multi-LLM Profiles

LLM providers (local Ollama, Gemini, OpenAI, Groq) are configured from the Admin Panel (`ai_model_profiles` table) rather than hardcoded in `.env`. Switching between local Ollama and a cloud API automatically toggles `PiiPrivacyShield` and multimodal vision routing based on the active profile's `supports_native_vision` capability.

---

## Usage Examples

- **Natural Language Reporting:** Connect to a saved database via `ConnectionSwitcher` and ask `"List total invoice revenue by country for the top 10 countries"` or `"En çok gelir getiren ilk 10 ülkeyi listele"`. AIDB generates dialect-appropriate SQL, runs it, renders a paginated table, and offers Excel export and interactive charts.
- **Safe DML Preview and Undo:** Ask `"Increase UnitPrice by 10% for tracks in the Rock genre"`. Instead of executing immediately, AIDB displays a confirmation card where you can click **Preview** (non-locking diff of affected rows), **Hold** (save to the Held Queries drawer for later), or **Confirm and Apply**. After execution, a **1-Click Undo** button restores the previous row values from `dml_audit_logs`.
- **Document Comparison (MCP):** Drag a `.csv`, `.txt`, or `.json` file into the chat input and ask `"Compare this file with the Invoice table and list mismatches"`. The worker reads the file from `shared-docs`, extracts constraints, verifies them against the SQL AST, and returns live database mismatches.
- **Document-to-DB Import:** Attach a `.pdf` or scanned image (such as a delivery note or HR onboarding form) and request a database import. AIDB extracts parent/child operations ordered by foreign keys, presents an inline-editable preview card, executes them atomically upon confirmation, and attaches an undo handle.

---

## Running Tests

Run the full suite on Windows using:

```powershell
.\infrastructure\run-tests.ps1
```

Or run each layer independently:

```bash
# 1. Python Intelligence unit tests
cd aidb-intelligence/intelligence-service
python -m unittest discover -s tests -v

# 2. Java Orchestrator tests (uses H2 in-memory test profile)
cd aidb-orchestrator/aidb-orchestrator
mvn test --no-transfer-progress

# 3. Frontend TypeScript check and Playwright E2E tests
cd aidb-frontend
npm run typecheck
npm run test:e2e
```

---

## Contributing

Contributions are welcome. To keep changes clean and reviewable:

1. Fork the repository and create a feature or bugfix branch from `main`.
2. Keep pull requests focused on one logical change.
3. Add or update unit/integration tests for any change affecting SQL generation, AST verification, DML dry-run/undo, or security checks, and verify that Python, Java, and TypeScript checks pass before opening a PR.
4. Do not use Unicode emojis in UI strings, logs, comments, API responses, or documentation (use plain text and `lucide-react` icons in the frontend).
5. Never commit real API keys, database passwords, or compiled binary artifacts.
