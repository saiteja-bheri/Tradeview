import type { AmfiSchemeListResponse, AmfiSchemeMeta, ArchiveProgress, ArchiveStatus, BseInstrumentMeta, CompareResponse, DemergerInput, FactorAnalysis, FactorSource, FactorUpload, MarketsOverview, MoversUniverse, OptimizeRequest, Rolling, PortfolioCash, Timeline, NewsSource, EverythingPreview, EverythingResult, ProjectionResult, WealthInput, WealthItemRow, WealthOverview, NewsFeed, ImportFormats, ImportPreview, StressResult, ActionReview, CacheStatus, OptimizerResult, WatchItem, AssetClass, BenchmarkOption, Bond, BondInput, BseSyncResult, ConnectionsState, CorporateAction, TradeInput, ImportResult, InsightState, Memo, LiveSnapshot, Portfolio, PriceSource, SearchResponse, Settings, SourceId, SyncResult, Trade } from "./types";

declare global {
  interface Window {
    qt?: { engineUrl: string; token: string; platform: string };
  }
}

const BASE = window.qt?.engineUrl ?? import.meta.env.VITE_ENGINE_URL ?? "http://127.0.0.1:8765";
const TOKEN = window.qt?.token ?? "";

/** The engine's error as a sentence: a plain string, or FastAPI's list of
 *  field errors (e.g. "Trade date … is in the future"). */
function errorText(detail: unknown): string | null {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail
      .map((d: { msg?: string; loc?: unknown[] }) => {
        const msg = String(d?.msg ?? "").replace(/^Value error, /, "");
        const field = Array.isArray(d?.loc) ? String(d.loc[d.loc.length - 1] ?? "") : "";
        return msg.startsWith("Trade date") || !field ? msg : `${field.replace(/_/g, " ")}: ${msg}`;
      })
      .join("; ");
  }
  return null;
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (TOKEN) headers.set("X-QT-Token", TOKEN);
  let res: Response;
  try {
    res = await fetch(BASE + path, { ...init, headers });
  } catch {
    throw new Error("Engine is not reachable");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(errorText(body?.detail) ?? `Engine error ${res.status}`);
  }
  return res.json() as Promise<T>;
}

function json<T>(method: string, path: string, body: unknown): Promise<T> {
  return call<T>(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

export const api = {
  health: () => call<{ status: string }>("/health"),
  settings: () => call<Settings>("/api/settings"),
  saveSettings: (patch: Partial<Settings>) =>
    call<Settings>("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }),
  metrics: (refresh: boolean) => call<Portfolio>(`/api/metrics?refresh=${refresh}`),
  search: (q: string, market = "ALL") =>
    call<SearchResponse>(`/api/search?q=${encodeURIComponent(q)}&market=${market}`),
  trades: () => call<Trade[]>("/api/ledger/trades"),
  benchmarks: (q: string) =>
    call<{ results: BenchmarkOption[]; online: boolean }>(`/api/benchmarks?q=${encodeURIComponent(q)}`),
  recordTrade: (t: TradeInput) =>
    call<Trade>("/api/ledger/trades", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(t),
    }),
  amendTrade: (id: number, t: TradeInput) =>
    call<Trade>(`/api/ledger/trades/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(t),
    }),
  removeTrade: (id: number) => call<{ deleted: number }>(`/api/ledger/trades/${id}`, { method: "DELETE" }),
  exportCsv: async () => {
    const headers = new Headers();
    if (TOKEN) headers.set("X-QT-Token", TOKEN);
    const res = await fetch(`${BASE}/api/ledger/export`, { headers }).catch(() => null);
    if (!res?.ok) throw new Error("Could not export the ledger");
    const d = new Date();
    const stamp = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    return { blob: await res.blob(), name: `quant-terminal-ledger-${stamp}.csv` };
  },
  actions: () => call<CorporateAction[]>("/api/corporate-actions"),
  addAction: (a: { symbol: string; ex_date: string; kind: "split" | "bonus" | "dividend"; value: number }) =>
    json<{ id: number }>("POST", "/api/corporate-actions", a),
  addDemerger: (d: DemergerInput) => json<{ new_symbol: string }>("POST", "/api/corporate-actions/demerger", d),
  removeAction: (id: number) => call<{ deleted: number }>(`/api/corporate-actions/${id}`, { method: "DELETE" }),
  factors: (window: 252 | 756 | 1260, source: FactorSource = "iima") =>
    call<FactorAnalysis>(`/api/factors?window=${window}&source=${source}`),
  factorUpload: () => call<FactorUpload | null>("/api/factors/upload"),
  uploadFactors: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return call<FactorUpload>("/api/factors/upload", { method: "POST", body: form });
  },
  removeFactorUpload: () => call<{ removed: boolean }>("/api/factors/upload", { method: "DELETE" }),
  resetEverything: (credentials: boolean) =>
    json<{ reset: boolean; credentials_removed: boolean }>("POST", "/api/reset", { confirm: "RESET", credentials }),
  refreshMarket: () => call<{ warnings: string[] }>("/api/market/refresh", { method: "POST" }),
  connections: () => call<ConnectionsState>("/api/connections"),
  setPriceSource: (source: PriceSource) => json<ConnectionsState>("PUT", "/api/connections/price-source", { source }),
  saveCredentials: (id: SourceId, values: Record<string, string>) =>
    json<ConnectionsState>("PUT", `/api/connections/${id}/credentials`, { values }),
  removeCredentials: (id: SourceId) =>
    call<ConnectionsState>(`/api/connections/${id}/credentials`, { method: "DELETE" }),
  loginUrl: (id: SourceId) => call<{ url: string }>(`/api/connections/${id}/login-url`),
  openSession: (id: SourceId, value?: string) =>
    json<ConnectionsState>("POST", `/api/connections/${id}/session`, { value: value || null }),
  closeSession: (id: SourceId) => call<ConnectionsState>(`/api/connections/${id}/session`, { method: "DELETE" }),
  sync: (id: SourceId) => call<SyncResult>(`/api/connections/${id}/sync`, { method: "POST" }),
  bonds: () => call<Bond[]>("/api/bonds"),
  saveBond: (id: string, bond: BondInput) => json<Bond>("PUT", `/api/bonds/${encodeURIComponent(id)}`, bond),
  deleteBond: (symbol: string) => call<{ deleted: string }>(`/api/bonds/${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  setAssetClass: (symbol: string, asset_class: AssetClass | "") =>
    json<{ symbol: string; asset_class: AssetClass }>("PUT", `/api/instruments/${encodeURIComponent(symbol)}/asset-class`, { asset_class }),
  bseSync: () => call<BseSyncResult>("/api/corporate-actions/bse-sync", { method: "POST" }),
  reviews: () => call<ActionReview[]>("/api/corporate-actions/review"),
  decideReview: (id: number, decision: "apply" | "skip") =>
    json<{ id: number; review: string }>("POST", `/api/corporate-actions/${id}/review`, { decision }),
  acceptSuggestions: () =>
    call<{ decided: { id: number; decision: string }[]; remaining: number }>(
      "/api/corporate-actions/review/accept-suggestions", { method: "POST" }),
  watchlist: () => call<WatchItem[]>("/api/watchlist"),
  mark: (symbol: string, marks: { starred?: boolean; watched?: boolean }, name?: string) =>
    json<{ watchlist: WatchItem[]; warning: string | null }>("PUT", `/api/watchlist/${encodeURIComponent(symbol)}`, { ...marks, name }),
  history: () => call<WatchItem[]>("/api/history"),
  clearHistory: () => call<WatchItem[]>("/api/history", { method: "DELETE" }),
  forgetVisit: (symbol: string) => call<WatchItem[]>(`/api/history/${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  unwatch: (symbol: string) => call<WatchItem[]>(`/api/watchlist/${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  viewed: (symbol: string, name?: string, exchange?: string) =>
    json<{ symbol: string; tracked: boolean }>("POST", `/api/watchlist/${encodeURIComponent(symbol)}/view`, { name, exchange }),
  cache: () => call<CacheStatus>("/api/cache"),
  marketsOverview: (universe: MoversUniverse, window: 21 | 63 | 252) =>
    call<MarketsOverview>(`/api/markets/overview?universe=${universe}&window=${window}`),
  prices: (symbol: string, days = 0, fetch = false, source: "auto" | "archive" = "auto") =>
    call<{ symbol: string; currency: string; warning: string | null; tracked: boolean; saved: boolean; source?: string;
           bars: { date: string; close: number; adj_close: number }[] }>(
      `/api/prices/${encodeURIComponent(symbol)}?days=${days}&fetch=${fetch}&source=${source}`),
  archiveStatus: () => call<ArchiveStatus>("/api/archive/status"),
  syncArchive: (body: { mode?: "latest" | "90d"; sources?: ("bse" | "amfi")[]; segments?: string[]; include_amfi_history?: boolean; days?: number } = {}) =>
    json<{ started: boolean; reason?: string; progress: ArchiveProgress }>("POST", "/api/archive/sync", body),
  startBackfill: (body: { start_date: string; end_date?: string; sources?: ("bse" | "amfi")[]; segments?: string[]; include_amfi_history?: boolean; force?: boolean }) =>
    json<{ started: boolean; reason?: string; progress: ArchiveProgress }>("POST", "/api/archive/backfill", body),
  stopBackfill: () => call<{ stopping: boolean; progress: ArchiveProgress }>("/api/archive/backfill/stop", { method: "POST" }),
  uploadArchive: (file: File, source: "bse" | "amfi", segment = "equity", tradeDate?: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("source", source);
    form.append("segment", segment);
    if (tradeDate) form.append("trade_date", tradeDate);
    return call<Record<string, unknown>>("/api/archive/upload", { method: "POST", body: form });
  },
  compareSeries: (symbols: string[], opts: { days?: number; start?: string; end?: string; normalize?: "pct" | "base100" | "raw"; fetch?: boolean } = {}) => {
    const q = new URLSearchParams({
      symbols: symbols.join(","),
      days: String(opts.days ?? 0),
      normalize: opts.normalize ?? "pct",
      fetch: String(opts.fetch ?? true),
    });
    if (opts.start) q.set("start", opts.start);
    if (opts.end) q.set("end", opts.end);
    return call<CompareResponse>(`/api/archive/compare?${q}`);
  },
  amfiSchemes: (opts: { q?: string; fund_house?: string; scheme_type?: string; limit?: number; offset?: number } = {}) => {
    const q = new URLSearchParams();
    if (opts.q) q.set("q", opts.q);
    if (opts.fund_house) q.set("fund_house", opts.fund_house);
    if (opts.scheme_type) q.set("scheme_type", opts.scheme_type);
    q.set("limit", String(opts.limit ?? 50));
    q.set("offset", String(opts.offset ?? 0));
    return call<AmfiSchemeListResponse>(`/api/archive/mf?${q}`);
  },
  amfiScheme: (schemeCode: string) =>
    call<{ meta: AmfiSchemeMeta | null; bars: { date: string; close: number }[] }>(
      `/api/archive/mf/${encodeURIComponent(schemeCode)}`),
  amfiSchemeCsv: async (schemeCode: string) => {
    const headers = new Headers();
    if (TOKEN) headers.set("X-QT-Token", TOKEN);
    const res = await fetch(`${BASE}/api/archive/mf/${encodeURIComponent(schemeCode)}?format=csv`, { headers });
    if (!res.ok) throw new Error("Could not download AMFI NAV CSV");
    return res.blob();
  },
  bseArchive: (symbol: string, segment = "equity") =>
    call<{ meta: BseInstrumentMeta | null; bars: { date: string; close: number }[] }>(
      `/api/archive/bse/${encodeURIComponent(symbol)}?segment=${encodeURIComponent(segment)}`),
  pricesCsv: async (symbol: string) => {
    const headers = new Headers();
    if (TOKEN) headers.set("X-QT-Token", TOKEN);
    const res = await fetch(`${BASE}/api/prices/${encodeURIComponent(symbol)}/csv`, { headers });
    if (!res.ok) throw new Error("Nothing cached for this symbol yet");
    return res.blob();
  },
  optimize: (body: OptimizeRequest) => json<OptimizerResult>("POST", "/api/optimizer", body),
  periodReturns: (period: string) =>
    call<{ period: string; benchmark: string; benchmark_name: string; benchmark_return: number | null;
           from: string | null; to: string | null; returns: Record<string, number | null>; live: boolean }>(
      `/api/period-returns?period=${encodeURIComponent(period)}`),
  rolling: (window: number, span?: number) =>
    call<Rolling>(`/api/rolling?window=${window}${span ? `&span=${span}` : ""}`),
  insight: () => call<InsightState>("/api/insight"),
  saveInsightKey: (key: string) =>
    call<InsightState>("/api/insight/key", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    }),
  removeInsightKey: () => call<InsightState>("/api/insight/key", { method: "DELETE" }),
  insightPreview: () => call<Record<string, unknown>>("/api/insight/preview"),
  createMemo: () => call<Memo>("/api/insight/memo", { method: "POST" }),
  memos: () => call<Memo[]>("/api/insight/memos"),
  importCsv: (file: File, columns?: Record<string, string | null>, headerRow?: number, broker?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (columns) form.append("columns", JSON.stringify(columns));
    if (headerRow != null) form.append("header_row", String(headerRow));
    const q = broker ? `?broker=${encodeURIComponent(broker)}` : "";
    return call<ImportResult>(`/api/ledger/import${q}`, { method: "POST", body: form });
  },
  importPreview: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return call<ImportPreview>("/api/ledger/import/preview", { method: "POST", body: form });
  },
  importFormats: () => call<ImportFormats>("/api/ledger/import/formats"),
  everythingPreview: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return call<EverythingPreview>("/api/import/everything/preview", { method: "POST", body: form });
  },
  importEverything: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return call<EverythingResult>("/api/import/everything", { method: "POST", body: form });
  },
  everythingTemplate: async () => {
    const headers = new Headers();
    if (TOKEN) headers.set("X-QT-Token", TOKEN);
    const res = await fetch(`${BASE}/api/import/everything/template`, { headers });
    return res.blob();
  },
  importTemplate: async () => {
    const headers = new Headers();
    if (TOKEN) headers.set("X-QT-Token", TOKEN);
    const res = await fetch(`${BASE}/api/ledger/import/template`, { headers });
    return res.blob();
  },
  news: (opts: { scope?: "all" | "portfolio" | "watchlist"; symbol?: string; force?: boolean } = {}) => {
    const q = new URLSearchParams({ scope: opts.scope ?? "all" });
    if (opts.symbol) q.set("symbol", opts.symbol);
    if (opts.force) q.set("force", "true");
    return call<NewsFeed>(`/api/news?${q}`);
  },
  newsSources: () => call<NewsSource[]>("/api/news/sources"),
  setNewsSources: (enabled: string[]) => json<NewsSource[]>("PUT", "/api/news/sources", { enabled }),
  wealth: () => call<WealthOverview>("/api/wealth"),
  timeline: () => call<Timeline>("/api/timeline"),
  portfolioCash: () => call<PortfolioCash>("/api/portfolio-cash"),
  withdraw: (date: string, amount: number, note: string) =>
    json<PortfolioCash>("POST", "/api/portfolio-cash/withdrawals", { date, amount, note }),
  deleteWithdrawal: (id: number) => call<PortfolioCash>(`/api/portfolio-cash/withdrawals/${id}`, { method: "DELETE" }),
  addWealth: (item: WealthInput) => json<WealthItemRow>("POST", "/api/wealth", item),
  editWealth: (id: number, item: WealthInput) => json<WealthItemRow>("PUT", `/api/wealth/${id}`, item),
  deleteWealth: (id: number) => call<{ deleted: number }>(`/api/wealth/${id}`, { method: "DELETE" }),
  projection: (body: { mode: "continue" | "fresh"; monthly_sip: number; step_up_pct: number; years: number;
                       sip_amount?: number;
                       sip_frequency?: "daily" | "weekly" | "monthly" | "bimonthly" | "quarterly" | "halfyearly" | "yearly";
                       interval: "monthly" | "quarterly" | "yearly"; outlook: "past" | "cautious" | "neutral" | "optimistic";
                       include_wealth: boolean; tax_gains_pct: number; gains_exemption: number;
                       tax_interest_pct: number; renew_deposits: boolean }) =>
    json<ProjectionResult>("POST", "/api/projection", body),
  stress: (body: { shock_pct?: number; horizon_days?: number; simulations?: number; history?: boolean }) =>
    json<StressResult>("POST", "/api/stress", body),
};

/** Opens the live tick stream and reconnects on its own if it drops. Returns a stop function. */
export function openTicks(onSnapshot: (s: LiveSnapshot) => void, onDrop: () => void): () => void {
  let ws: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  const url = `${BASE.replace(/^http/, "ws")}/ws/ticks${TOKEN ? `?token=${encodeURIComponent(TOKEN)}` : ""}`;
  let failures = 0;
  const connect = () => {
    ws = new WebSocket(url);
    ws.onopen = () => { failures = 0; };
    ws.onmessage = (e) => {
      let msg: LiveSnapshot;
      try {
        msg = JSON.parse(e.data) as LiveSnapshot;
      } catch (err) {
        console.warn("live: dropped a malformed frame", err);
        return;
      }
      onSnapshot(msg);
    };
    ws.onclose = (e) => {
      if (stopped) return;
      onDrop();
      if (e.code === 4401) return;          // wrong session token: retrying cannot help
      // 1s, 2s, 4s ... up to 15s, so a stopped engine is not hammered.
      failures += 1;
      timer = setTimeout(connect, Math.min(15000, 500 * 2 ** Math.min(failures, 5)));
    };
  };
  connect();
  return () => {
    stopped = true;
    clearTimeout(timer);
    ws?.close();
  };
}
