import asyncio
import hashlib
import json
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple


def _find_repo_root() -> str:
    here = os.path.abspath(os.path.dirname(__file__))
    candidate = os.path.abspath(os.path.join(here, "..", "..", ".."))
    if os.path.exists(os.path.join(candidate, "mcp_servers.json")):
        return candidate
    service_dir = os.path.abspath(os.path.join(here, ".."))
    if os.path.exists(os.path.join(service_dir, "mcp_servers.json")):
        return service_dir
    return candidate


def _resolve_config_path(config_path: Optional[str] = None) -> str:
    if config_path and os.path.exists(config_path):
        return os.path.abspath(config_path)
    root = _find_repo_root()
    root_cfg = os.path.join(root, "mcp_servers.json")
    if os.path.exists(root_cfg):
        return root_cfg
    service_cfg = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "mcp_servers.json"))
    return service_cfg


class McpPolicyInterceptor:
    """
    MCP araclarina erisim yetkisini kontrol eden guvenlik katmani.
    - Araclari 'read_only' ve 'write' olarak siniflandirir.
    - Standart USER rolundeki kullanicilarin yazma/silme araclarini cagirmasini engeller.
    - Dosya yolu argumanlarini sandbox kok dizini (./shared-docs) ile sinirlar.
    """

    READ_ONLY_TOOLS = {
        "read_file",
        "read_text_file",
        "read_media_file",
        "read_multiple_files",
        "list_directory",
        "list_directory_with_sizes",
        "directory_tree",
        "search_files",
        "get_file_info",
        "list_allowed_directories",
    }

    WRITE_TOOLS = {
        "write_file",
        "edit_file",
        "create_directory",
        "move_file",
        "delete_file",
        "remove_file",
        "append_file",
        "patch_file",
        "send_email",
        "send_webhook",
    }

    EXTERNAL_ACTION_TOOLS = {
        "send_email",
        "send_webhook",
    }

    @classmethod
    def classify_tool(cls, tool_name: str, description: str = "") -> str:
        name = (tool_name or "").strip().lower()
        if name in cls.EXTERNAL_ACTION_TOOLS:
            return "external_action"
        if name in cls.READ_ONLY_TOOLS:
            return "read_only"
        if name in cls.WRITE_TOOLS:
            return "write"
        if name.startswith(("read_", "list_", "search_", "get_", "find_", "describe_")):
            return "read_only"
        if name.startswith(("send_", "notify_", "webhook_")):
            return "external_action"
        if name.startswith(("write_", "edit_", "delete_", "remove_", "create_", "move_", "update_", "drop_", "exec_")):
            return "write"
        # Bilinmeyen araclar varsayilan olarak yazma (fail-closed) etiketlenir
        return "write"

    @classmethod
    def authorize(
        cls,
        tool_name: str,
        user_role: str,
        access_mode: Optional[str] = None,
    ) -> Tuple[bool, str]:
        mode = access_mode or cls.classify_tool(tool_name)
        role_upper = (user_role or "ROLE_USER").strip().upper()
        is_admin = "ADMIN" in role_upper

        if mode == "read_only":
            return True, "ALLOWED"
        if is_admin:
            return True, "ALLOWED"
        return (
            False,
            f"Yetki reddedildi: Standart kullanıcı rolü ({role_upper}) yazma/değiştirme aracını ({tool_name}) çalıştıramaz. Yalnızca salt-okunur araçlara izin verilir.",
        )

    @staticmethod
    def validate_sandbox_path(target_path: str, sandbox_root: str) -> str:
        root_abs = os.path.abspath(sandbox_root)
        if not target_path or target_path.strip() in (".", "./", "/"):
            return root_abs
        if os.path.isabs(target_path):
            resolved = os.path.abspath(target_path)
        else:
            resolved = os.path.abspath(os.path.join(root_abs, target_path))
        if os.path.commonpath([root_abs, resolved]) != root_abs:
            raise PermissionError(
                f"Sandbox ihlali: '{target_path}' yolu izin verilen '{root_abs}' dizini dışında."
            )
        return resolved


class McpToolRouter:
    """
    Mevcut ChromaDB istemcisini kullanarak 'mcp_tools' adinda ayri bir koleksiyonda
    MCP arac aciklamalarini indeksleyen ve gelen sorulari anlamsal olarak yonlendiren router.
    """

    COLLECTION_NAME = "mcp_tools"

    _FILE_HINT_PATTERN = re.compile(
        r"(Aktif\s+Y[uü]klenen\s+Belge:|shared-docs|shared_docs|\.md\b|\.txt\b|\.csv\b|\.json\b|\.xml\b|\.log\b|\.pdf\b|\.png\b|\.jpe?g\b|"
        r"\bdosya|\bdok[uü]man|\bbelge|\bprotokol|\bklas[oö]r|\braporu\s+oku|\boku\b|\bg[oö]rsel|"
        r"\bfile\b|\bdocument\b|\bprotocol\b|\bfolder\b|\bdirectory\b|\bread\s+the\b|\bimage\b)",
        re.IGNORECASE | re.UNICODE,
    )

    _WRITE_INTENT_PATTERN = re.compile(
        r"(\b(?:kaydet\w*|olu[sş]tur\w*|yazd[ıi]r\w*|export\w*|raporla\w*|d[ıi][sş]a\s+aktar\w*)|"
        r"\b(?:dosya|belge|dok[uü]man|klas[oö]r)\w*\s+(?:yaz(?:$|[\s.,;!?]|mak|ın|in|sın|sin)|sil\w*|kald[ıi]r\w*|de[gğ]i[sş]tir\w*|g[uü]ncelle\w*|ekle\w*)|"
        r"\bolarak\s+yaz(?:$|[\s.,;!?]|mak|ın|in|sın|sin)|"
        r"\b(?:write|save|delete|remove|edit|modify|create|export)\b|"
        r"\bwrite_file\b|\bdelete_file\b|\bedit_file\b)",
        re.IGNORECASE | re.UNICODE,
    )

    def __init__(self, chroma_client, embedding_function=None, max_distance: float = 0.58):
        self.chroma_client = chroma_client
        self.embedding_function = embedding_function
        self.max_distance = max_distance
        self._lock = threading.Lock()
        self.collection = self.chroma_client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            embedding_function=self.embedding_function,
            metadata={"hnsw:space": "cosine"},
        )

    def index_tools(self, tools: List[Dict[str, Any]]) -> int:
        if not tools:
            return 0
        ids = []
        docs = []
        metas = []
        for tool in tools:
            server_name = tool.get("server", "default")
            tool_name = tool["name"]
            desc = tool.get("description") or tool_name
            access_mode = tool.get("access_mode") or McpPolicyInterceptor.classify_tool(tool_name, desc)
            doc_id = f"{server_name}:{tool_name}"
            doc_text = (
                f"MCP Tool: {tool_name} ({server_name}, {access_mode}). "
                f"Description: {desc}"
            )
            ids.append(doc_id)
            docs.append(doc_text)
            metas.append({
                "server": server_name,
                "name": tool_name,
                "access_mode": access_mode,
                "description": desc[:500],
            })

        with self._lock:
            self.collection.upsert(ids=ids, documents=docs, metadatas=metas)
        print(f"[MCP-Router] {len(ids)} MCP araci '{self.COLLECTION_NAME}' koleksiyonuna indekslendi.")
        return len(ids)

    def has_explicit_file_intent(self, question: str) -> bool:
        return bool(question and self._FILE_HINT_PATTERN.search(question))

    def has_write_intent(self, question: str) -> bool:
        return bool(question and self._WRITE_INTENT_PATTERN.search(question))

    def route_query(self, question: str, n_results: int = 3) -> List[Dict[str, Any]]:
        if not question or not question.strip():
            return []
        try:
            with self._lock:
                total = self.collection.count()
                if total == 0:
                    return []
                res = self.collection.query(
                    query_texts=[question.strip()],
                    n_results=min(n_results, total),
                    include=["documents", "metadatas", "distances"],
                )
        except Exception as e:
            print(f"[MCP-Router] Vektor arama uyarisi: {e}")
            return []

        metas = (res.get("metadatas") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        explicit_file = self.has_explicit_file_intent(question)
        effective_threshold = 2.0 if explicit_file else self.max_distance

        matches: List[Dict[str, Any]] = []
        for meta, dist in zip(metas, dists):
            if dist is None:
                continue
            if dist <= effective_threshold:
                item = dict(meta or {})
                item["distance"] = float(dist)
                matches.append(item)

        # Acikca dosya/dokuman niyeti yoksa ve mesafe cok dusuk degilse saf SQL akisina birak
        if not explicit_file and matches and matches[0]["distance"] > 0.35:
            return []
        return matches


class McpToolOrchestrator:
    """
    Resmi MCP Python SDK tabanli istemci, ChromaDB Semantic Tool Router ve
    MCP Policy Interceptor bilesenlerini tek noktada birlestiren orkestrator.
    Mevcut Vanna RAG ve SQL uretim akisini degistirmeden hibrit (Dosya + SQL)
    baglam enjeksiyonu saglar.
    """

    DEFAULT_FILESYSTEM_TOOLS: List[Dict[str, str]] = [
        {
            "server": "filesystem",
            "name": "read_file",
            "description": "Read complete contents of a file inside shared-docs (dosya, dokuman, protokol, rapor oku).",
            "access_mode": "read_only",
        },
        {
            "server": "filesystem",
            "name": "list_directory",
            "description": "List all files and subdirectories inside shared-docs (klasor ve dosyalari listele).",
            "access_mode": "read_only",
        },
        {
            "server": "filesystem",
            "name": "search_files",
            "description": "Search for files matching a pattern inside shared-docs (dosya ve belge ara).",
            "access_mode": "read_only",
        },
        {
            "server": "filesystem",
            "name": "write_file",
            "description": "Create or overwrite a file inside shared-docs (dosya yaz, olustur, degistir).",
            "access_mode": "write",
        },
        {
            "server": "filesystem",
            "name": "delete_file",
            "description": "Delete a file inside shared-docs (dosya sil).",
            "access_mode": "write",
        },
    ]

    DEFAULT_EMAIL_TOOLS = [
        {
            "server": "email",
            "name": "send_email",
            "description": "Send an analyzed report or attachment (Excel/CSV/JSON) via SMTP email to a recipient (mail at, e-posta gonder, email report).",
            "access_mode": "external_action",
        },
        {
            "server": "email",
            "name": "send_webhook",
            "description": "Deliver a JSON report payload to an external HTTP(S) webhook URL (webhook gonder).",
            "access_mode": "external_action",
        },
    ]

    _EMAIL_ADDR_PATTERN = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
    _EMAIL_INTENT_PATTERN = re.compile(
        r"(\bmail\s*at\w*|\bmail\s*g[oö]nder\w*|\be-?posta\w*|\be-?mail\w*|\bsend\s+(?:an?\s+)?(?:e-?mail|mail|report)\b|\bemail\s+to\b)",
        re.IGNORECASE | re.UNICODE,
    )

    def __init__(self, chroma_client, embedding_function=None, config_path: Optional[str] = None):
        self.config_path = _resolve_config_path(config_path)
        self.config_dir = os.path.dirname(self.config_path)
        self.router = McpToolRouter(chroma_client, embedding_function=embedding_function)
        self.servers: Dict[str, Dict[str, Any]] = {}
        self.discovered_tools: List[Dict[str, Any]] = []
        self._load_config()

    def _load_config(self) -> None:
        if not os.path.exists(self.config_path):
            print(f"[MCP] Yapilandirma dosyasi bulunamadi: {self.config_path}")
            return
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            servers = raw.get("mcpServers") or {}
            for name, cfg in servers.items():
                if not cfg.get("enabled", True):
                    continue
                resolved_args = []
                sandbox_root = cfg.get("sandboxRoot")
                for arg in cfg.get("args") or []:
                    if isinstance(arg, str) and (arg.startswith("./") or arg.startswith("../")):
                        abs_arg = os.path.abspath(os.path.join(self.config_dir, arg))
                        resolved_args.append(abs_arg)
                        if not sandbox_root:
                            sandbox_root = abs_arg
                    else:
                        resolved_args.append(arg)
                if sandbox_root and not os.path.isabs(sandbox_root):
                    sandbox_root = os.path.abspath(os.path.join(self.config_dir, sandbox_root))
                self.servers[name] = {
                    "type": cfg.get("type", "stdio"),
                    "command": cfg.get("command", "npx"),
                    "args": resolved_args,
                    "env": cfg.get("env"),
                    "sandbox_root": sandbox_root or os.path.abspath(os.path.join(self.config_dir, "shared-docs")),
                    "description": cfg.get("description", ""),
                }
        except Exception as e:
            print(f"[MCP] mcp_servers.json okuma hatasi: {e}")

    async def _discover_server_tools_async(self, server_name: str, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        server_params = StdioServerParameters(
            command=cfg["command"],
            args=cfg["args"],
            env=cfg.get("env"),
        )
        tools_found: List[Dict[str, Any]] = []
        async with stdio_client(server_params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                resp = await session.list_tools()
                for t in getattr(resp, "tools", []) or []:
                    access_mode = McpPolicyInterceptor.classify_tool(t.name, t.description or "")
                    tools_found.append({
                        "server": server_name,
                        "name": t.name,
                        "description": t.description or t.name,
                        "access_mode": access_mode,
                    })
        return tools_found

    async def _call_server_tool_async(
        self, server_name: str, tool_name: str, arguments: Dict[str, Any]
    ) -> str:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        cfg = self.servers[server_name]
        server_params = StdioServerParameters(
            command=cfg["command"],
            args=cfg["args"],
            env=cfg.get("env"),
        )
        async with stdio_client(server_params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments=arguments)
                parts = []
                for item in getattr(result, "content", []) or []:
                    text_val = getattr(item, "text", None)
                    if text_val is not None:
                        parts.append(text_val)
                    else:
                        parts.append(str(item))
                return "\n".join(parts)

    def _run_coro(self, coro, timeout_seconds: float = 20.0):
        import nest_asyncio
        nest_asyncio.apply()
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        return loop.run_until_complete(asyncio.wait_for(coro, timeout=timeout_seconds))

    def initialize(self, live_discover: bool = True) -> int:
        """
        Uygulama ayaga kalkarken aktif MCP sunucularindaki araclari (list_tools)
        kesfedip ChromaDB 'mcp_tools' koleksiyonuna indeksler.
        """
        discovered: List[Dict[str, Any]] = []
        if live_discover and self.servers:
            for server_name, cfg in self.servers.items():
                if cfg.get("type") == "builtin_email":
                    discovered.extend(dict(t) for t in self.DEFAULT_EMAIL_TOOLS)
                    continue
                try:
                    found = self._run_coro(self._discover_server_tools_async(server_name, cfg), timeout_seconds=15.0)
                    discovered.extend(found)
                except Exception as e:
                    print(f"[MCP] Canli list_tools uyarisi ({server_name}), varsayilan katalog yukleniyor: {e}")

        if not discovered:
            discovered = [dict(t) for t in self.DEFAULT_FILESYSTEM_TOOLS]
            if "email" in self.servers:
                discovered.extend(dict(t) for t in self.DEFAULT_EMAIL_TOOLS)
        elif "email" in self.servers and not any(t.get("server") == "email" for t in discovered):
            discovered.extend(dict(t) for t in self.DEFAULT_EMAIL_TOOLS)

        self.discovered_tools = discovered
        return self.router.index_tools(discovered)

    def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Dict[str, Any],
        user_role: str = "ROLE_USER",
    ) -> str:
        allowed, reason = McpPolicyInterceptor.authorize(tool_name, user_role)
        if not allowed:
            raise PermissionError(reason)

        cfg = self.servers.get(server_name)
        if not cfg:
            raise ValueError(f"MCP sunucusu bulunamadi: {server_name}")

        sandbox_root = cfg["sandbox_root"]
        safe_args = dict(arguments or {})
        if "path" in safe_args and isinstance(safe_args["path"], str):
            safe_args["path"] = McpPolicyInterceptor.validate_sandbox_path(safe_args["path"], sandbox_root)
        if "attachment_path" in safe_args and isinstance(safe_args["attachment_path"], str) and safe_args["attachment_path"].strip():
            safe_args["attachment_path"] = McpPolicyInterceptor.validate_sandbox_path(safe_args["attachment_path"], sandbox_root)

        if cfg.get("type") == "builtin_email":
            return self._execute_builtin_email_tool(tool_name, safe_args, sandbox_root)

        try:
            return self._run_coro(
                self._call_server_tool_async(server_name, tool_name, safe_args),
                timeout_seconds=20.0,
            )
        except Exception as sdk_err:
            # MCP alt sureci (npx) cevrime disiysa yalnizca salt-okunur sandbox okumasina guvenli fallback
            if McpPolicyInterceptor.classify_tool(tool_name) == "read_only":
                return self._sandbox_readonly_fallback(tool_name, safe_args, sandbox_root)
            raise sdk_err

    @staticmethod
    def _execute_builtin_email_tool(tool_name: str, safe_args: Dict[str, Any], sandbox_root: str) -> str:
        """Executes built-in Email / Webhook MCP tools after fail-closed McpPolicyInterceptor authorization."""
        if tool_name == "send_webhook":
            import urllib.request

            url = str(safe_args.get("webhook_url") or "").strip()
            if not url.startswith(("http://", "https://")):
                raise ValueError("Webhook URL must start with http:// or https://")
            payload = safe_args.get("payload") or {}
            req = urllib.request.Request(
                url,
                data=json.dumps(payload, default=str).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "AIDB-EmailMCP/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                return f"WEBHOOK_HTTP_{resp.status}"

        if tool_name == "send_email":
            import smtplib
            from email.message import EmailMessage

            smtp_host = (os.environ.get("AIDB_SMTP_HOST") or "").strip()
            smtp_port = int(os.environ.get("AIDB_SMTP_PORT") or "587")
            smtp_user = (os.environ.get("AIDB_SMTP_USERNAME") or "").strip()
            smtp_pass = os.environ.get("AIDB_SMTP_PASSWORD") or ""
            smtp_from = (os.environ.get("AIDB_SMTP_FROM") or smtp_user or "aidb@localhost").strip()
            use_starttls = (os.environ.get("AIDB_SMTP_STARTTLS") or "true").strip().lower() != "false"

            recipient = str(safe_args.get("to") or "").strip()
            if not recipient or "@" not in recipient:
                raise ValueError("Valid recipient email address is required.")

            if not smtp_host:
                return "SMTP_NOT_CONFIGURED"

            msg = EmailMessage()
            msg["From"] = smtp_from
            msg["To"] = recipient
            msg["Subject"] = str(safe_args.get("subject") or "AIDB Report")
            raw_body = str(safe_args.get("body") or "Attached is your requested AIDB report.")
            if safe_args.get("mask_pii", True):
                from agents.privacy_shield import PiiPrivacyShield
                shield = PiiPrivacyShield()
                try:
                    raw_body = shield.mask_text(raw_body)
                finally:
                    shield.clear()
            msg.set_content(raw_body)

            att_path = safe_args.get("attachment_path")
            if att_path and os.path.isfile(att_path):
                att_path = McpPolicyInterceptor.validate_sandbox_path(att_path, sandbox_root)
                ext = os.path.splitext(att_path)[1].lower()
                if ext == ".xlsx":
                    maintype, subtype = "application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                elif ext == ".csv":
                    maintype, subtype = "text", "csv"
                elif ext == ".json":
                    maintype, subtype = "application", "json"
                else:
                    maintype, subtype = "application", "octet-stream"
                with open(att_path, "rb") as af:
                    msg.add_attachment(af.read(), maintype=maintype, subtype=subtype, filename=os.path.basename(att_path))

            if smtp_port == 465:
                with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20) as server:
                    if smtp_user:
                        server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
                    server.ehlo()
                    if use_starttls:
                        server.starttls()
                        server.ehlo()
                    if smtp_user:
                        server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
            return "EMAIL_SENT"

        raise ValueError(f"Unsupported email MCP tool: {tool_name}")

    @classmethod
    def strip_email_delivery_clause(cls, question: str) -> str:
        """
        Removes the trailing email-delivery instruction (e.g. 've Excel olarak x@y.com adresine mail at')
        so SQL_Expert_Agent does not mistake the recipient email for a database WHERE filter.
        """
        if not question:
            return ""
        cleaned = re.sub(
            r"(?:,?\s*(?:ve|and|then|sonra)\s+)?(?:(?:excel|xlsx|csv|json)\s+(?:olarak|format[ıi]nda|dosyas[ıi]\s+olarak)\s+)?"
            r"(?:[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:'?[a-zçğıöşü]+)?\s*(?:adresine\s+)?)?"
            r"(?:(?:as\s+(?:excel|xlsx|csv|json)\s+)?(?:to\s+[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\s*)?)?"
            r"(?:mail\s*at\w*|mail\s*g[oö]nder\w*|e-?posta\s*(?:at\w*|g[oö]nder\w*)|send\s+(?:an?\s+)?(?:e-?mail|mail)|email\s+(?:it|this|as\s+\w+\s+)?to\s+[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})[.!?]*",
            "",
            question,
            flags=re.IGNORECASE | re.UNICODE,
        )
        # Fallback: remove any remaining bare email address + delivery words
        cleaned = cls._EMAIL_ADDR_PATTERN.sub("", cleaned)
        cleaned = re.sub(r"\b(?:adresine|olarak\s+mail|mail\s+at\w*|e-?posta\s+g[oö]nder\w*)\b", "", cleaned, flags=re.IGNORECASE | re.UNICODE)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,.;:-")
        return cleaned if len(cleaned) >= 5 else question

    @classmethod
    def extract_email_delivery_intent(cls, question: str) -> Optional[Dict[str, str]]:
        """Extracts recipient email and desired attachment format when user requests on-demand email delivery."""
        if not question:
            return None
        addr_match = cls._EMAIL_ADDR_PATTERN.search(question)
        if not addr_match or not cls._EMAIL_INTENT_PATTERN.search(question):
            return None
        recipient = addr_match.group(1).strip()
        q_low = question.lower()
        if "csv" in q_low:
            fmt = "csv"
        elif "json" in q_low:
            fmt = "json"
        else:
            fmt = "xlsx"
        return {
            "recipient": recipient,
            "format": fmt,
            "subject": "AIDB Analiz Raporu" if any(c in q_low for c in "çğıöşü") or "mail at" in q_low else "AIDB Analysis Report",
            "cleaned_prompt": cls.strip_email_delivery_clause(question),
        }

    @staticmethod
    def _sandbox_readonly_fallback(tool_name: str, safe_args: Dict[str, Any], sandbox_root: str) -> str:
        target = safe_args.get("path") or sandbox_root
        target = McpPolicyInterceptor.validate_sandbox_path(target, sandbox_root)
        if tool_name in ("list_directory", "list_directory_with_sizes"):
            if not os.path.isdir(target):
                return ""
            return "\n".join(sorted(os.listdir(target)))
        if tool_name in ("read_file", "read_text_file"):
            if not os.path.isfile(target):
                raise FileNotFoundError(f"Dosya bulunamadi: {target}")
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        if tool_name == "search_files":
            pattern = (safe_args.get("pattern") or "").lower()
            found = []
            for root_dir, _, files in os.walk(sandbox_root):
                for fn in files:
                    if not pattern or pattern in fn.lower():
                        found.append(os.path.join(root_dir, fn))
            return "\n".join(sorted(found))
        return ""

    def _select_relevant_files(self, question: str, dir_listing: List[str]) -> List[str]:
        if not dir_listing:
            return []
        q_lower = question.lower()
        q_tokens = set(re.findall(r"[a-zçğıöşü0-9_]{3,}", q_lower))

        scored: List[Tuple[int, str]] = []
        for entry in dir_listing:
            clean_name = re.sub(r"^\[(?:FILE|DIR)\]\s*", "", entry.strip(), flags=re.IGNORECASE)
            if not clean_name or clean_name.endswith("/"):
                continue
            ext = os.path.splitext(clean_name)[1].lower()
            if ext not in (".md", ".txt", ".csv", ".json", ".xml", ".log", ".pdf", ".png", ".jpg", ".jpeg", ".sql", ".yaml", ".yml"):
                continue
            stem = os.path.splitext(clean_name)[0].lower()
            score = 0
            if clean_name.lower() in q_lower or stem in q_lower:
                score += 10
            for tok in q_tokens:
                if tok in stem:
                    score += 3
            scored.append((score, clean_name))

        scored.sort(key=lambda x: (-x[0], x[1]))
        matched = [fn for sc, fn in scored if sc > 0]
        if matched:
            return matched[:2]
        return [fn for _, fn in scored[:2]]

    _ACTIVE_DOC_PATTERN = re.compile(r"\[Aktif\s+Y[uü]klenen\s+Belge:\s*([^\]]+)\]", re.IGNORECASE | re.UNICODE)
    _EXPLICIT_FILENAME_PATTERN = re.compile(
        r"(?:shared-docs[\\/])?\b([A-Za-z0-9_ÇĞİÖŞÜçğıöşü-]+\.(?:txt|csv|json|xml|md|log|pdf|png|jpe?g|sql|yaml|yml))\b",
        re.IGNORECASE | re.UNICODE,
    )

    @classmethod
    def extract_requested_filenames(cls, question: str) -> List[str]:
        if not question:
            return []
        requested: List[str] = []
        active_match = cls._ACTIVE_DOC_PATTERN.search(question)
        if active_match:
            fn = os.path.basename(active_match.group(1).strip())
            if fn and fn not in requested:
                requested.append(fn)
        for m in cls._EXPLICIT_FILENAME_PATTERN.finditer(question):
            fn = os.path.basename(m.group(1).strip())
            if fn and fn.lower() not in {r.lower() for r in requested}:
                requested.append(fn)
        return requested

    @staticmethod
    def compute_file_sha256(file_path: str) -> str:
        """Dosyanin ham bayt iceriginden anlik SHA-256 parmak izi hesaplar."""
        h = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @classmethod
    def compute_files_fingerprint(cls, sandbox_root: str, filenames: List[str]) -> Tuple[str, str]:
        if not filenames:
            return "NONE", "NONE"
        valid_paths = []
        for fn in filenames:
            fpath = os.path.join(sandbox_root, fn)
            if os.path.isfile(fpath):
                valid_paths.append((fn, fpath))
        if not valid_paths:
            return "NONE", "NONE"
        if len(valid_paths) == 1:
            fn, fpath = valid_paths[0]
            return fn, cls.compute_file_sha256(fpath)
        combined = hashlib.sha256()
        names = []
        for fn, fpath in sorted(valid_paths, key=lambda x: x[0].lower()):
            names.append(fn)
            combined.update(fn.encode("utf-8"))
            combined.update(b":")
            combined.update(cls.compute_file_sha256(fpath).encode("utf-8"))
            combined.update(b"\n")
        return ",".join(names), combined.hexdigest()

    @staticmethod
    def _list_physical_sandbox_files(sandbox_root: str) -> List[str]:
        if not sandbox_root or not os.path.isdir(sandbox_root):
            return []
        files = []
        for entry in sorted(os.listdir(sandbox_root)):
            full_path = os.path.join(sandbox_root, entry)
            if os.path.isfile(full_path):
                files.append(entry)
        return files

    def process_hybrid_context(
        self,
        question: str,
        user_role: str = "ROLE_USER",
        language: str = "tr",
        skip_visual_ocr: bool = False,
        llm_config: Optional[dict] = None,
    ) -> Dict[str, Any]:
        """
        Kullanici sorusunu ChromaDB 'mcp_tools' uzerinde analiz eder:
        - Kullanici acik bir dosya adi belirttiyse LLM'e gitmeden once shared-docs fiziksel olarak kontrol edilir.
          Dosya yoksa kisa devre (short-circuit) ile durdurulur ve mevcut dosyalar onerilir.
        - Dis arac gerekmiyorsa used_mcp=False doner (mevcut SQL akisi hic degismeden calisir).
        - Standart User yazma araci istiyorsa Policy Interceptor tarafindan engellenir.
        - Dosya okuma + SQL hibrit sorusuysa ilgili shared-docs dosyasini okuyup
          mevcut Qwen2.5-Coder + Vanna SQL akisina enjekte edilecek baglami doner.
        """
        is_en = (language or "tr").lower() == "en"
        requested_files = self.extract_requested_filenames(question)
        is_write_intent = self.router.has_write_intent(question)

        # 0. DETERMINISTIK FIZIKSEL DOSYA KONTROLU (Yalnizca okuma islemlerinde calisir; yazma/olusturma niyetinde atlanir)
        if requested_files and "filesystem" in self.servers and not is_write_intent:
            sandbox_root = self.servers["filesystem"]["sandbox_root"]
            physical_files = self._list_physical_sandbox_files(sandbox_root)
            physical_lookup = {f.lower(): f for f in physical_files}

            missing = [rf for rf in requested_files if rf.lower() not in physical_lookup]
            if missing:
                missing_str = ", ".join(missing)
                if physical_files:
                    files_bullet = "\n".join(f"- {f}" for f in physical_files)
                    err_msg = (
                        f"Requested file '{missing_str}' was not found in your Documents workspace.\n\n"
                        f"Available files:\n{files_bullet}"
                        if is_en
                        else f"Belirtilen '{missing_str}' dosyası Belgelerim çalışma alanında bulunamadı.\n\n"
                             f"Şu an mevcut olan belgeler:\n{files_bullet}"
                    )
                else:
                    err_msg = (
                        f"Requested file '{missing_str}' was not found. Your Documents workspace is currently empty; "
                        "you can upload a file using the Attach Document button."
                        if is_en
                        else f"Belirtilen '{missing_str}' dosyası bulunamadı. Şu anda yüklü belge bulunmamaktadır; "
                             "sohbet kutusundaki Belge Ekle butonundan dosya yükleyebilirsiniz."
                    )
                print(f"[MCP-ShortCircuit] Dosya bulunamadi ({missing_str}), LLM cagrilmadan durduruldu.")
                return {
                    "used_mcp": True,
                    "blocked": True,
                    "missing_file": True,
                    "available_files": physical_files,
                    "error_message": err_msg,
                    "context_text": "",
                    "files_read": [],
                }

        active_doc_match = self._ACTIVE_DOC_PATTERN.search(question or "")
        explicit_active_doc = active_doc_match.group(1).strip() if active_doc_match else None

        # Anlik Email MCP gonderim niyeti kontrolu (Fail-closed external_action policy)
        email_delivery = self.extract_email_delivery_intent(question)
        if email_delivery:
            allowed_mail, mail_reason = McpPolicyInterceptor.authorize("send_email", user_role, access_mode="external_action")
            if not allowed_mail:
                return {
                    "used_mcp": True,
                    "blocked": True,
                    "error_message": mail_reason,
                    "context_text": "",
                    "files_read": [],
                }
            # Kullanici yalnizca DB sorgusunu mail atmak istiyorsa ve belge/dosya belirtmediyse shared-docs taramasi yapma
            cleaned_for_file_check = email_delivery.get("cleaned_prompt") or ""
            if not explicit_active_doc and not requested_files and not self.router.has_explicit_file_intent(cleaned_for_file_check):
                return {
                    "used_mcp": True,
                    "blocked": False,
                    "context_text": "",
                    "files_read": [],
                    "file_name": "NONE",
                    "file_hash": "NONE",
                    "skip_semantic_cache": False,
                    "email_delivery": email_delivery,
                }

        routed = self.router.route_query(question)
        if not routed and not explicit_active_doc and not requested_files:
            return {
                "used_mcp": bool(email_delivery),
                "blocked": False,
                "context_text": "",
                "files_read": [],
                "file_name": "NONE",
                "file_hash": "NONE",
                "skip_semantic_cache": False,
                "email_delivery": email_delivery,
            }

        # Yazma / yeni dosya olusturma niyeti varsa Policy Interceptor kontrolu yap
        export_target_file = None
        if is_write_intent:
            write_tool = next((t["name"] for t in routed if t.get("access_mode") == "write"), "write_file")
            allowed, reason = McpPolicyInterceptor.authorize(write_tool, user_role, access_mode="write")
            if not allowed:
                return {
                    "used_mcp": True,
                    "blocked": True,
                    "error_message": reason,
                    "context_text": "",
                    "files_read": [],
                }
            # Yeni olusturulacak hedef dosya adini belirle (diskte henuz olmayan veya son belirtilen dosya)
            if requested_files and "filesystem" in self.servers:
                sandbox_root = self.servers["filesystem"]["sandbox_root"]
                physical_lookup = {f.lower(): f for f in self._list_physical_sandbox_files(sandbox_root)}
                new_targets = [rf for rf in requested_files if rf.lower() not in physical_lookup]
                export_target_file = new_targets[-1] if new_targets else requested_files[-1]

        # Salt-okunur dosya/dokuman baglami topla (filesystem MCP uzerinden)
        if "filesystem" not in self.servers:
            return {"used_mcp": bool(export_target_file), "blocked": False, "context_text": "", "files_read": [], "export_target_file": export_target_file}

        try:
            sandbox_root = self.servers["filesystem"]["sandbox_root"]
            physical_lookup = {f.lower(): f for f in self._list_physical_sandbox_files(sandbox_root)}
            used_directory_scan = False
            if requested_files:
                # Yalnizca diskte mevcut olan (ve hedef yazma dosyasi olmayan) dosyalari oku
                target_files = [
                    physical_lookup[rf.lower()]
                    for rf in requested_files
                    if rf.lower() in physical_lookup and (not export_target_file or rf.lower() != export_target_file.lower())
                ]
            elif is_write_intent and export_target_file:
                target_files = []
            else:
                used_directory_scan = True
                raw_listing = self.call_tool("filesystem", "list_directory", {"path": sandbox_root}, user_role=user_role)
                entries = [line.strip() for line in raw_listing.splitlines() if line.strip()]
                target_files = self._select_relevant_files(question, entries)
            if not target_files:
                return {
                    "used_mcp": bool(export_target_file),
                    "blocked": False,
                    "context_text": "",
                    "files_read": [],
                    "file_name": "NONE",
                    "file_hash": "NONE",
                    "skip_semantic_cache": bool((used_directory_scan or self.router.has_explicit_file_intent(question)) and not explicit_active_doc and not requested_files),
                    "export_target_file": export_target_file,
                    "email_delivery": email_delivery,
                }

            sections: List[str] = []
            files_read: List[str] = []
            for fname in target_files:
                fpath = os.path.join(sandbox_root, fname)
                ext_f = os.path.splitext(fname)[1].lower()
                if ext_f in (".pdf", ".png", ".jpg", ".jpeg"):
                    # PDF ve gorsel dosyalarda Filesystem MCP read_file KESINLIKLE kullanilmaz.
                    if skip_visual_ocr:
                        # Document-to-DB akisinda dosya dogrudan AdaptiveMultimodalDocumentRouter'a verilir
                        files_read.append(fname)
                        sections.append(f"--- FILE: shared-docs/{fname} (NATIVE_MULTIMODAL_PASSTHROUGH) ---")
                        continue

                    content = ""
                    use_native_vision = bool(
                        isinstance(llm_config, dict) and llm_config.get("supports_native_vision")
                    )
                    if use_native_vision:
                        try:
                            from agents.llm_factory import generate_multimodal_completion
                            print(
                                f"[MCP-Orchestrator] Multimodal bulut model aktif -> {fname} "
                                "dogrudan multimodal parca olarak okunuyor (MCP read_file atlandi)."
                            )
                            content = generate_multimodal_completion(
                                system_prompt=(
                                    "You are a precise document transcription engine. "
                                    "Extract ALL text, IDs (Customer ID, Track/Product IDs, Invoice/Order numbers), "
                                    "dates, totals, and tables from the attached PDF or image into clean Markdown. "
                                    "Preserve every number, ID, and table row verbatim. Do not invent or omit anything."
                                ),
                                user_prompt=f"Transcribe the complete contents and tables of '{fname}' accurately.",
                                file_path=fpath,
                                llm_config=llm_config,
                            )
                        except Exception as mm_err:
                            print(f"[MCP-Orchestrator] Multimodal okuma uyarisi, PyMuPDF/OCR yedegine geciliyor: {mm_err}")
                            content = ""

                    if not content:
                        from agents.document_to_db import DocumentLayoutExtractor
                        layout = DocumentLayoutExtractor.extract(fpath)
                        content = layout.get("markdown") or ""
                else:
                    content = self.call_tool("filesystem", "read_file", {"path": fpath}, user_role=user_role)
                if content:
                    trimmed = content.strip()[:4000]
                    sections.append(f"--- FILE: shared-docs/{fname} ---\n{trimmed}")
                    files_read.append(fname)

            if not sections:
                return {
                    "used_mcp": False,
                    "blocked": False,
                    "context_text": "",
                    "files_read": [],
                    "file_name": "NONE",
                    "file_hash": "NONE",
                    "skip_semantic_cache": bool(used_directory_scan and not explicit_active_doc),
                }

            file_name_meta, file_hash_meta = self.compute_files_fingerprint(sandbox_root, files_read)
            skip_cache = bool(used_directory_scan and not explicit_active_doc)

            context_text = (
                "### EXTERNAL DOCUMENT CONTEXT (MCP shared-docs):\n"
                + "\n\n".join(sections)
                + "\n### END OF DOCUMENT CONTEXT\n"
            )
            print(
                f"[MCP-Orchestrator] Hibrit baglam hazirlandi. Dosyalar: {files_read} "
                f"(hash={file_hash_meta[:12]}, skip_cache={skip_cache})"
            )
            return {
                "used_mcp": True,
                "blocked": False,
                "context_text": context_text,
                "files_read": files_read,
                "file_name": file_name_meta,
                "file_hash": file_hash_meta,
                "skip_semantic_cache": skip_cache,
                "export_target_file": export_target_file,
                "email_delivery": email_delivery,
            }
        except PermissionError as pe:
            return {
                "used_mcp": True,
                "blocked": True,
                "error_message": str(pe),
                "context_text": "",
                "files_read": [],
            }
        except Exception as e:
            print(f"[MCP-Orchestrator] Dosya okuma uyarisi (SQL akisina devam ediliyor): {e}")
            return {"used_mcp": False, "blocked": False, "context_text": "", "files_read": []}
