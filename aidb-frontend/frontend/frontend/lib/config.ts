const STORAGE_KEY = 'aidb_server_url';

export const DEFAULT_LOCAL_API_URL = 'http://localhost:8089';
export const DEFAULT_AWS_API_URL = 'http://16.171.13.25:8089';

export function getApiEndpoint(): string {
  if (typeof window !== 'undefined') {
    const saved = localStorage.getItem(STORAGE_KEY)?.trim();
    if (saved) return saved.replace(/\/+$/, '');

    // Uzak bir web sunucusundan açıldıysa (örn. http://16.171.13.25:3000) otomatik aynı host:8089'a bağlan
    const { protocol, hostname } = window.location;
    if (
      (protocol === 'http:' || protocol === 'https:') &&
      hostname &&
      hostname !== 'localhost' &&
      hostname !== '127.0.0.1' &&
      hostname !== 'tauri.localhost'
    ) {
      return `${protocol}//${hostname}:8089`;
    }
  }
  return (process.env.NEXT_PUBLIC_API_URL || DEFAULT_LOCAL_API_URL).replace(/\/+$/, '');
}

export function setApiEndpoint(url: string): string {
  const cleaned = url.trim().replace(/\/+$/, '');
  if (typeof window !== 'undefined') {
    if (cleaned) {
      localStorage.setItem(STORAGE_KEY, cleaned);
    } else {
      localStorage.removeItem(STORAGE_KEY);
    }
  }
  return cleaned || getApiEndpoint();
}

export const API_ENDPOINT = getApiEndpoint();
