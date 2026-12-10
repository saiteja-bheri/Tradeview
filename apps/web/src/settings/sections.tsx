import { useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "../api/client";
import type { AmfiSchemeListItem, ArchiveStatus, CacheStatus, FactorSource, FactorUpload, InsightState } from "../api/types";
import { feedLabel, num, pct } from "../format";
import { HORIZONS as COV_HORIZONS, WINDOWS as COV_WINDOWS } from "../panes/CovariancePane";
import { SourcesPanel } from "../panes/NewsPane";
import { LOOKBACKS } from "../panes/RiskPane";
import { BenchmarkPicker } from "../ribbon/BenchmarkPicker";
import { ConnectionsPanel } from "../ribbon/ConnectionsDialog";
import { useStore } from "../state/store";
import { Seg } from "../ui";

const RELEASES = "https://github.com/saiteja-bheri/Tradeview/releases/latest";

export const CURRENCIES = ["AUTO", "INR", "USD", "EUR", "GBP", "JPY", "AED", "SGD", "AUD", "CAD", "CHF", "HKD"];

const button = "rounded-md border border-line px-3 py-1.5 text-dim hover:border-accent hover:text-ink disabled:opacity-40";
const primary = "rounded-md border border-accent px-3 py-1.5 text-accent hover:bg-accent hover:text-black disabled:opacity-40";

export function Card({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="rounded-lg border border-line bg-panel p-4">
      <h2 className="text-[14px] font-semibold">{title}</h2>
      {hint && <p className="mt-0.5 text-[11.5px] text-dim">{hint}</p>}
      <div className="mt-3 space-y-3">{children}</div>
    </section>
  );
}

function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <div className="grid grid-cols-[180px_1fr] items-center gap-3">
      <div className="text-[11px] tracking-widest text-dim">{label}</div>
      <div>
        {children}
        {hint && <div className="mt-1 text-[11px] text-dim/80">{hint}</div>}
      </div>
    </div>
  );
}

export function RiskSection() {
  const p = useStore((s) => s.portfolio?.params);
  const setParam = useStore((s) => s.setParam);
  const [rf, setRf] = useState("");
  useEffect(() => { if (p) setRf((p.risk_free_rate * 100).toFixed(2)); }, [p?.risk_free_rate]);   // eslint-disable-line react-hooks/exhaustive-deps
  const rfValue = Number(rf);
  const rfOk = rf.trim() !== "" && Number.isFinite(rfValue) && rfValue >= 0 && rfValue <= 20;

  return (
    <Card title="Risk" hint="How beta, alpha, the ratios, VaR and the covariance matrix are measured.">
      <Field label="BENCHMARK"><BenchmarkPicker hideLabel /></Field>
      <Field label="VAR CONFIDENCE">
        <Seg<number> label="VaR confidence" hideLabel value={p?.confidence}
                     options={[{ value: 0.95, label: "95%" }, { value: 0.99, label: "99%" }]}
                     onChange={(v) => setParam({ confidence: v })} />
      </Field>
      <Field label="VAR HORIZON">
        <Seg<number> label="VaR horizon" hideLabel value={p?.horizon_days}
                     options={[1, 2, 3, 5, 10].map((d) => ({ value: d, label: `${d}D` }))}
                     onChange={(v) => setParam({ horizon_days: v })} />
      </Field>
      <Field label="RISK LOOKBACK" hint="History behind beta, alpha, Sharpe, Sortino, drawdown, volatility and VaR.">
        <Seg<number> label="Risk lookback" hideLabel value={p?.lookback_days} options={LOOKBACKS}
                     onChange={(v) => setParam({ lookback_days: v })} />
      </Field>
      <Field label="COVARIANCE HORIZON">
        <Seg<number> label="Covariance horizon" hideLabel value={p?.cov_horizon_days} options={COV_HORIZONS}
                     onChange={(v) => setParam({ cov_horizon_days: v })} />
      </Field>
      <Field label="COVARIANCE WINDOW">
        <Seg<number> label="Covariance window" hideLabel value={p?.cov_lookback_days} options={COV_WINDOWS}
                     onChange={(v) => setParam({ cov_lookback_days: v })} />
      </Field>
      <Field label="RISK-FREE RATE" hint="Annual rate used by Sharpe, Sortino and alpha. 0 to 20%.">
        <form className="flex items-center gap-2"
              onSubmit={(e) => { e.preventDefault(); if (rfOk) setParam({ risk_free_rate: rfValue / 100 }); }}>
          <input value={rf} onChange={(e) => setRf(e.target.value)} inputMode="decimal" aria-label="Risk-free rate in percent"
                 className={`w-24 rounded-md border bg-bg px-2 py-1 text-right font-mono outline-none ${rfOk ? "border-line focus:border-accent" : "border-down"}`} />
          <span className="text-dim">%</span>
          <button type="submit" disabled={!rfOk || (p != null && Math.abs(rfValue / 100 - p.risk_free_rate) < 1e-9)}
                  className={primary}>SAVE</button>
        </form>
      </Field>
    </Card>
  );
}

export function ConnectionsSection() {
  return (
    <Card title="Connections" hint="Brokers and live price sources. Everything here is read-only: the app can never place an order.">
      <div className="overflow-hidden rounded-md border border-line"><ConnectionsPanel /></div>
    </Card>
  );
}

export function DisplaySection() {
  const p = useStore((s) => s.portfolio?.params);
  const display = useStore((s) => s.portfolio?.display);
  const setParam = useStore((s) => s.setParam);
  const resetAllLayouts = useStore((s) => s.resetAllLayouts);
  const [done, setDone] = useState(false);
  return (
    <Card title="Display" hint="How money is shown and how pages are arranged. Calculations always stay in rupees.">
      <Field label="CURRENCY"
             hint={display?.choice === "AUTO" ? `AUTO is showing ${display.currency}, the currency most of your portfolio is in.` : undefined}>
        <select value={p?.display_currency ?? "INR"} aria-label="Display currency"
                onChange={(e) => setParam({ display_currency: e.target.value })}
                className="rounded-md border border-line bg-bg px-2 py-1 text-ink outline-none focus:border-accent">
          {CURRENCIES.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
      </Field>
      <Field label="PAGE LAYOUTS" hint="Puts every page's panels back where they started.">
        <button className={button} onClick={() => { resetAllLayouts(); setDone(true); }}>
          {done ? "LAYOUTS RESET" : "RESET ALL LAYOUTS"}
        </button>
      </Field>
    </Card>
  );
}

export function AiSection() {
  const [state, setState] = useState<InsightState | null>(null);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { api.insight().then(setState).catch((e) => setError((e as Error).message)); }, []);
  const run = async (fn: () => Promise<InsightState>) => {
    setBusy(true); setError(null);
    try { setState(await fn()); setKey(""); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  return (
    <Card title="AI insight" hint="Google Gemini writes the memo from summary figures only: never your trades, quantities or costs.">
      <Field label="STATUS">
        <span className={state?.configured ? "text-up" : "text-dim"}>
          {state == null ? "…" : state.configured
            ? `Key saved (${state.source === "environment" ? "environment variable" : "system keychain"}) · ${state.model}`
            : "No key saved"}
        </span>
      </Field>
      <Field label="API KEY" hint="Create one at aistudio.google.com/apikey. Stored in the system keychain, never in the ledger.">
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); run(() => api.saveInsightKey(key.trim())); }}>
          <input type="password" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off" spellCheck={false}
                 placeholder={state?.configured ? "Paste a new key to replace it" : "Gemini API key"} aria-label="Gemini API key"
                 className="min-w-0 flex-1 rounded-md border border-line bg-bg px-2 py-1.5 outline-none focus:border-accent" />
          <button type="submit" disabled={busy || key.trim().length < 20} className={primary}>SAVE</button>
          {state?.configured && state.source !== "environment" && (
            <button type="button" disabled={busy} className={button} onClick={() => run(() => api.removeInsightKey())}>REMOVE</button>
          )}
        </form>
      </Field>
      {error && <div role="alert" className="text-down">{error}</div>}
    </Card>
  );
}

export function NewsSection() {
  return (
    <Card title="News" hint="Which free public feeds the News tab downloads from.">
      <div className="overflow-hidden rounded-md border border-line"><SourcesPanel onSaved={() => {}} /></div>
    </Card>
  );
}

export function DataSection() {
  const setImportOpen = useStore((s) => s.setImportOpen);
  const setBondsOpen = useStore((s) => s.setBondsOpen);
  const exportCsv = useStore((s) => s.exportCsv);
  const refreshPrices = useStore((s) => s.refreshPrices);
  const busy = useStore((s) => s.busy);
  const [cache, setCache] = useState<CacheStatus | null>(null);
  const [showSymbols, setShowSymbols] = useState(false);

  const loadCache = () => { api.cache().then(setCache).catch(() => {}); };
  useEffect(() => { loadCache(); }, []);

  const sortedSymbols = cache ? [...cache.symbols].sort((a, b) => a.bars - b.bars) : [];

  return (
    <Card title="Data" hint="Your ledger lives on this computer. Nothing here sends anything to a broker.">
      <Field label="TRADES">
        <div className="flex flex-wrap gap-2">
          <button className={primary} onClick={() => setImportOpen(true)}>IMPORT CSV / EXCEL</button>
          <button className={button} onClick={() => exportCsv()}>EXPORT LEDGER CSV</button>
        </div>
      </Field>
      <Field label="BONDS"><button className={button} onClick={() => setBondsOpen(true)}>ADD OR EDIT BONDS</button></Field>
      <Field label="PRICE CACHE">
        {cache ? (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-dim">
                {num(cache.symbols.length, 0)} symbols · {num(cache.bars, 0)} daily prices · {num(cache.served_from_cache, 0)} requests served locally
              </span>
              <button type="button" className={button} onClick={() => setShowSymbols((v) => !v)}>
                {showSymbols ? "HIDE SYMBOLS" : "INSPECT CACHED SYMBOLS"}
              </button>
              <button
                type="button"
                disabled={busy}
                className={primary}
                onClick={async () => { await refreshPrices(); loadCache(); }}
              >
                {busy ? "REFRESHING…" : "FORCE REFRESH PRICES"}
              </button>
            </div>
            {showSymbols && (
              <div className="max-h-56 overflow-auto rounded border border-line/60 bg-bg/40">
                <table className="w-full border-collapse text-[11px]">
                  <thead className="sticky top-0 bg-panel text-[9.5px] tracking-widest text-dim">
                    <tr className="border-b border-line">
                      <th className="px-2 py-1 text-left">SYMBOL</th>
                      <th className="px-2 py-1 text-right">BARS</th>
                      <th className="px-2 py-1 text-right">FIRST</th>
                      <th className="px-2 py-1 text-right">LAST</th>
                      <th className="px-2 py-1 text-right">STATUS</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sortedSymbols.map((s) => (
                      <tr key={s.symbol} className="border-b border-line/40">
                        <td className="px-2 py-1 font-mono text-cyan">{s.symbol}</td>
                        <td className={`px-2 py-1 text-right font-mono ${s.bars < 30 ? "font-semibold text-amber" : "text-ink"}`}>
                          {num(s.bars, 0)}
                        </td>
                        <td className="px-2 py-1 text-right font-mono text-[10px] text-dim">{s.first}</td>
                        <td className="px-2 py-1 text-right font-mono text-[10px] text-dim">{s.last}</td>
                        <td className="px-2 py-1 text-right text-[10px] text-dim">
                          {s.traded ? "HELD" : s.starred ? "STARRED" : "CACHED"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : <span className="text-dim">…</span>}
      </Field>
    </Card>
  );
}

function fmtBytes(n: number): string {
  if (!n) return "0 B";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function isoYearsAgo(years: number): string {
  const d = new Date();
  d.setFullYear(d.getFullYear() - years);
  return d.toISOString().slice(0, 10);
}

const FACTOR_SOURCES: { value: FactorSource; label: string }[] = [
  { value: "iima", label: "IIM A" },
  { value: "combined", label: "IIM A + MY FILE" },
  { value: "upload", label: "MY FILE" },
];
const FACTOR_FORMAT = "Daily CSV or Excel: Date, MF (or Mkt-RF), SMB, HML, WML (or MOM/UMD), RF — percent or decimal returns";

export function FactorsSection() {
  const savedSource = useStore((s) => (s.portfolio?.params?.factor_source ?? "iima") as FactorSource);
  const setParam = useStore((s) => s.setParam);
  const [upload, setUpload] = useState<FactorUpload | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api.factorUpload().then(setUpload).catch(() => {});
  }, []);

  const onFile = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    setError(null);
    setMsg("Checking the factor file…");
    try {
      const info = await api.uploadFactors(file);
      setUpload(info);
      setMsg(`Loaded ${num(info.rows, 0)} days (${info.units}) · ${info.from} → ${info.to}.${info.warnings.length ? ` ${info.warnings.join(" ")}` : ""}`);
      await setParam({ factor_source: "combined" });
    } catch (e) {
      setMsg(null);
      setError((e as Error).message);
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const removeFile = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.removeFactorUpload();
      setUpload(null);
      setMsg("Removed uploaded factor file; switched back to IIM Ahmedabad data.");
      await setParam({ factor_source: "iima" });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const activeSource: FactorSource = upload ? savedSource : "iima";

  return (
    <Card
      title="Four-Factor Model (Fama-French / Carhart)"
      hint="Manage the factor dataset used in Analytics → FACTORS. Uses IIM Ahmedabad's Indian four-factor data by default, or combine/replace it with your own file."
    >
      <Field label="FACTOR FILE" hint={FACTOR_FORMAT}>
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileRef}
              type="file"
              accept=".csv,.txt,.xlsx,.xls"
              className="hidden"
              aria-label="Four-factor data file"
              onChange={(e) => onFile(e.target.files?.[0])}
            />
            <button type="button" disabled={busy} className={primary} onClick={() => fileRef.current?.click()}>
              {upload ? "REPLACE FACTOR FILE" : "UPLOAD FACTOR FILE"}
            </button>
            {upload && (
              <button type="button" disabled={busy} className={button} onClick={removeFile}>
                REMOVE FILE
              </button>
            )}
          </div>
          {upload ? (
            <div className="rounded border border-line/70 bg-bg/40 px-2.5 py-1.5 text-[11.5px] text-dim">
              <span className="font-mono text-ink">{upload.name}</span> · {num(upload.rows, 0)} days ({upload.units}) · {upload.from} → {upload.to}
            </div>
          ) : (
            <div className="text-[11.5px] text-dim">No custom factor file uploaded. Using IIM Ahmedabad release data.</div>
          )}
          {msg && <div className="text-[11.5px] text-up">{msg}</div>}
          {error && <div role="alert" className="text-[11.5px] text-down">{error}</div>}
        </div>
      </Field>

      <Field
        label="ACTIVE SOURCE"
        hint="Choose whether Analytics → FACTORS uses IIM Ahmedabad only, appends your file for newer dates, or uses your file exclusively."
      >
        <Seg<FactorSource>
          label="Factor data source"
          hideLabel
          value={activeSource}
          options={upload ? FACTOR_SOURCES : [FACTOR_SOURCES[0]]}
          onChange={(v) => setParam({ factor_source: v })}
        />
      </Field>
    </Card>
  );
}

export function BetaSection() {
  const p = useStore((s) => s.portfolio?.params);
  const setParam = useStore((s) => s.setParam);
  const enabled = Boolean(p?.beta_mf_nav_compare);
  return (
    <Card title="Beta features" hint="Experimental features disabled by default. Enable to test on the Chart page.">
      <Field
        label="MF NAV OVERLAY"
        hint="Overlay AMFI Mutual Fund NAVs alongside Equities & Indices on the same chart (% return rebased or raw scale)."
      >
        <label className="inline-flex cursor-pointer items-center gap-2 text-[12px]">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => setParam({ beta_mf_nav_compare: e.target.checked })}
            className="accent-[var(--color-accent)]"
          />
          <span>{enabled ? "Enabled (BETA overlay visible on Chart)" : "Disabled"}</span>
        </label>
      </Field>
    </Card>
  );
}

export function ArchiveSection() {
  const p = useStore((s) => s.portfolio?.params);
  const setParam = useStore((s) => s.setParam);
  const openSymbol = useStore((s) => s.openSymbol);
  const [status, setStatus] = useState<ArchiveStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // AMFI viewer box state
  const [amfiQuery, setAmfiQuery] = useState("");
  const [amfiHouse, setAmfiHouse] = useState("");
  const [amfiType, setAmfiType] = useState("");
  const [amfiRows, setAmfiRows] = useState<AmfiSchemeListItem[]>([]);
  const [amfiTotal, setAmfiTotal] = useState(0);
  const [amfiLoading, setAmfiLoading] = useState(false);
  const [showAmfiBrowser, setShowAmfiBrowser] = useState(false);

  // Deeper backfill (>90 days) controls
  const [bfStart, setBfStart] = useState(() => isoYearsAgo(1));
  const [bfEnd, setBfEnd] = useState(() => new Date().toISOString().slice(0, 10));
  const [bfBse, setBfBse] = useState(true);
  const [bfAmfi, setBfAmfi] = useState(true);
  const [bfSegments, setBfSegments] = useState<string[]>([]);
  const [showAllSegs, setShowAllSegs] = useState(false);

  // Manual file upload
  const [upSource, setUpSource] = useState<"bse" | "amfi">("bse");
  const [upSeg, setUpSeg] = useState("equity");
  const [upDate, setUpDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [upMsg, setUpMsg] = useState<string | null>(null);

  const loadStatus = () => {
    api.archiveStatus()
      .then((s) => {
        setStatus(s);
        setBfSegments((prev) => (prev.length ? prev : s.segments_meta.map((m) => m.id)));
      })
      .catch((e) => setError((e as Error).message));
  };

  useEffect(() => { loadStatus(); }, []);

  useEffect(() => {
    if (!showAmfiBrowser) return;
    let alive = true;
    setAmfiLoading(true);
    const t = setTimeout(() => {
      api.amfiSchemes({ q: amfiQuery.trim(), fund_house: amfiHouse, scheme_type: amfiType, limit: 50 })
        .then((res) => {
          if (!alive) return;
          setAmfiRows(res.items);
          setAmfiTotal(res.total);
        })
        .catch(() => { if (alive) { setAmfiRows([]); setAmfiTotal(0); } })
        .finally(() => { if (alive) setAmfiLoading(false); });
    }, 180);
    return () => { alive = false; clearTimeout(t); };
  }, [showAmfiBrowser, amfiQuery, amfiHouse, amfiType, status?.amfi.total_nav_rows]);

  const downloadAmfiCsv = async (code: string) => {
    try {
      const blob = await api.amfiSchemeCsv(code);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `amfi-${code}-nav.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  useEffect(() => {
    if (!status?.progress.running) return;
    const t = setInterval(loadStatus, 2000);
    return () => clearInterval(t);
  }, [status?.progress.running]);

  const runSync = async (mode: "latest" | "90d") => {
    setBusy(true);
    setError(null);
    try {
      await api.syncArchive({ mode, sources: ["bse", "amfi"], days: 90 });
      loadStatus();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const runBackfill = async () => {
    const sources: ("bse" | "amfi")[] = [];
    if (bfBse) sources.push("bse");
    if (bfAmfi) sources.push("amfi");
    if (!sources.length) {
      setError("Select at least one source (BSE or AMFI)");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.startBackfill({
        start_date: bfStart,
        end_date: bfEnd,
        sources,
        segments: bfBse ? bfSegments : undefined,
        include_amfi_history: bfAmfi,
      });
      loadStatus();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const stopJob = async () => {
    setBusy(true);
    try {
      await api.stopBackfill();
      loadStatus();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const handleUpload = async (file: File | null) => {
    if (!file) return;
    setBusy(true);
    setError(null);
    setUpMsg(null);
    try {
      const res = await api.uploadArchive(file, upSource, upSeg, upSource === "bse" ? upDate : undefined);
      setUpMsg(`Imported ${String(res.rows_inserted ?? 0)} new rows (${String(res.rows_parsed ?? 0)} parsed)`);
      loadStatus();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const toggleSeg = (id: string) => {
    setBfSegments((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const prog = status?.progress;
  const running = Boolean(prog?.running);
  const autoEnabled = p?.archive_auto_sync ?? status?.auto_sync.enabled ?? true;
  const pctDone = prog && prog.items_total > 0 ? Math.min(100, Math.round((prog.items_done / prog.items_total) * 100)) : 0;

  return (
    <Card
      title="Market Data Archive (BSE Bhavcopy & AMFI NAV)"
      hint="Separate backup & backtesting SQLite archive (untouched by ledger resets). Automatically syncs the latest 90 days while running; use Backfill below for deeper history."
    >
      <Field label="ARCHIVE DB">
        {status ? (
          <div className="space-y-0.5 text-[11.5px] text-dim">
            <div className="font-mono text-ink">{status.database} ({fmtBytes(status.size_bytes)})</div>
            <div>
              BSE: {num(status.bse.total_rows, 0)} rows · {num(status.bse.instruments, 0)} scrips/contracts across 10 segments
            </div>
            <div>
              AMFI: {num(status.amfi.total_nav_rows, 0)} NAV rows · {num(status.amfi.schemes, 0)} schemes · {num(status.amfi.amcs, 0)} AMCs
              {status.amfi.first_date ? ` (${status.amfi.first_date}..${status.amfi.last_date})` : ""}
            </div>
          </div>
        ) : <span className="text-dim">Loading archive status…</span>}
      </Field>

      <Field
        label="AUTO-SYNC (90 DAYS)"
        hint="Runs quietly in the background while the app is open, keeping the latest 90 days of all 10 BSE segments & AMFI NAVs up to date."
      >
        <div className="flex flex-wrap items-center gap-3">
          <label className="inline-flex cursor-pointer items-center gap-2 text-[12px]">
            <input
              type="checkbox"
              checked={autoEnabled}
              onChange={(e) => setParam({ archive_auto_sync: e.target.checked })}
              className="accent-[var(--color-accent)]"
            />
            <span>{autoEnabled ? "Enabled (rolling 90 days)" : "Paused"}</span>
          </label>
          <button className={primary} disabled={busy || running} onClick={() => runSync("latest")}>
            SYNC LATEST NOW
          </button>
          <button className={button} disabled={busy || running} onClick={() => runSync("90d")}>
            CATCH UP 90 DAYS
          </button>
        </div>
      </Field>

      {running && prog && (
        <Field label="JOB PROGRESS">
          <div className="space-y-1.5 rounded border border-accent/40 bg-bg/60 p-2.5 text-[11.5px]">
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-accent">{prog.kind?.toUpperCase()} · {pctDone}%</span>
              <span className="text-dim">{prog.items_done}/{prog.items_total} tasks · +{num(prog.rows_inserted, 0)} rows</span>
              <button className="rounded border border-down px-2 py-0.5 text-[10px] text-down hover:bg-down hover:text-black" onClick={stopJob}>
                STOP
              </button>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded bg-line">
              <div className="h-full bg-accent transition-all" style={{ width: `${pctDone}%` }} />
            </div>
            <div className="truncate font-mono text-[10.5px] text-dim">{prog.current_task}</div>
          </div>
        </Field>
      )}

      {status && (
        <Field label="BSE SEGMENTS (10)">
          <div className="grid grid-cols-2 gap-1.5 text-[11px]">
            {status.bse.segments.map((seg) => (
              <div
                key={seg.segment}
                className="flex items-center justify-between gap-2 rounded border border-line/60 bg-bg/40 px-2 py-1"
                title={
                  seg.last_date
                    ? `${seg.label}: ${seg.first_date}..${seg.last_date}${seg.zero_trade_days ? ` · ${seg.zero_trade_days} zero-trade days` : ""}`
                    : `${seg.label}: no rows in current window${seg.zero_trade_days ? ` (${seg.zero_trade_days} zero-trade days)` : ""}`
                }
              >
                <div className="min-w-0">
                  <div className="truncate font-medium text-ink">{seg.label}</div>
                  <div className="truncate font-mono text-[9.5px] text-dim/80">
                    {seg.last_date
                      ? `Latest: ${seg.last_date}`
                      : seg.segment === "debt_clean_price"
                        ? "Discontinued after Jan 2024"
                        : "No recent rows"}
                  </div>
                </div>
                <span className="shrink-0 text-right font-mono text-[10px] text-dim">
                  <div>{num(seg.rows, 0)} ({seg.dates}d)</div>
                  {seg.zero_trade_days ? <div className="text-[9px] text-dim/70">{seg.zero_trade_days} no-trade</div> : null}
                </span>
              </div>
            ))}
          </div>
        </Field>
      )}

      {status && (
        <Field label="AMFI MUTUAL FUNDS">
          <div className="space-y-2">
            <div className="grid grid-cols-2 gap-1.5 text-[11px]">
              {(status.amfi.by_type && status.amfi.by_type.length > 0 ? status.amfi.by_type : [
                { scheme_type: "Open Ended Schemes", schemes: 0, nav_rows: 0, first_date: null, last_date: null },
                { scheme_type: "Close Ended Schemes", schemes: 0, nav_rows: 0, first_date: null, last_date: null },
                { scheme_type: "Interval Fund Schemes", schemes: 0, nav_rows: 0, first_date: null, last_date: null },
              ]).map((t) => {
                const active = showAmfiBrowser && amfiType === t.scheme_type;
                return (
                  <button
                    key={t.scheme_type}
                    type="button"
                    onClick={() => {
                      setShowAmfiBrowser(true);
                      setAmfiType(active ? "" : t.scheme_type);
                    }}
                    className={`flex items-center justify-between rounded border px-2 py-1 text-left transition ${
                      active ? "border-accent bg-accent/15 text-ink" : "border-line/60 bg-bg/40 hover:border-accent/60"
                    }`}
                    title={t.last_date ? `Latest NAV: ${t.last_date}` : undefined}
                  >
                    <span className="truncate font-medium text-ink">{t.scheme_type}</span>
                    <span className="ml-2 shrink-0 font-mono text-[10px] text-dim">
                      {num(t.schemes, 0)} · {num(t.nav_rows, 0)} NAVs
                    </span>
                  </button>
                );
              })}
              <button
                type="button"
                onClick={() => setShowAmfiBrowser((v) => !v)}
                className={`flex items-center justify-between rounded border px-2 py-1 text-left transition ${
                  showAmfiBrowser ? "border-accent bg-accent text-black" : "border-accent/60 bg-bg/40 text-accent hover:bg-accent hover:text-black"
                }`}
              >
                <span className="truncate font-medium">
                  {showAmfiBrowser ? "Hide Updated MF NAVs" : "View Updated MF NAVs"}
                </span>
                <span className="ml-2 shrink-0 font-mono text-[10px]">
                  {num(status.amfi.schemes, 0)} schemes
                </span>
              </button>
            </div>

            {status.amfi.top_categories && status.amfi.top_categories.length > 0 && (
              <div className="grid grid-cols-2 gap-1 text-[10.5px]">
                {status.amfi.top_categories.slice(0, 6).map((c) => (
                  <button
                    key={c.category}
                    type="button"
                    onClick={() => { setShowAmfiBrowser(true); setAmfiQuery(c.category); setAmfiType(""); }}
                    className="flex items-center justify-between rounded border border-line/40 bg-bg/30 px-2 py-0.5 text-left hover:border-accent/50"
                    title={c.category}
                  >
                    <span className="truncate text-dim">{c.category}</span>
                    <span className="ml-2 shrink-0 font-mono text-[10px] text-dim/80">{num(c.schemes, 0)}</span>
                  </button>
                ))}
              </div>
            )}

            {showAmfiBrowser && (
              <div className="space-y-2 rounded border border-line/70 bg-bg/40 p-2.5">
                <div className="flex flex-wrap items-center gap-2 text-[11px]">
                  <input
                    value={amfiQuery}
                    onChange={(e) => setAmfiQuery(e.target.value)}
                    placeholder="Search scheme name, AMFI code or ISIN…"
                    className="min-w-[180px] flex-1 rounded border border-line bg-bg px-2 py-1 text-ink outline-none focus:border-accent"
                  />
                  <select
                    value={amfiHouse}
                    onChange={(e) => setAmfiHouse(e.target.value)}
                    className="max-w-[220px] rounded border border-line bg-bg px-2 py-1 text-ink outline-none focus:border-accent"
                  >
                    <option value="">All Fund Houses ({status.amfi.by_amc?.length ?? 0})</option>
                    {(status.amfi.by_amc ?? []).map((a) => (
                      <option key={a.fund_house} value={a.fund_house}>
                        {a.fund_house} ({a.schemes})
                      </option>
                    ))}
                  </select>
                  {(amfiQuery || amfiHouse || amfiType) && (
                    <button
                      type="button"
                      onClick={() => { setAmfiQuery(""); setAmfiHouse(""); setAmfiType(""); }}
                      className="text-[10.5px] text-dim underline hover:text-ink"
                    >
                      Clear
                    </button>
                  )}
                </div>

                <div className="flex items-center justify-between text-[10.5px] text-dim">
                  <span>
                    {amfiLoading ? "Loading schemes…" : `Showing ${amfiRows.length} of ${num(amfiTotal, 0)} matching schemes`}
                    {amfiType ? ` · ${amfiType}` : ""}
                  </span>
                  {status.amfi.last_date && <span className="font-mono">Latest NAV date: {status.amfi.last_date}</span>}
                </div>

                <div className="max-h-64 overflow-auto rounded border border-line/60">
                  <table className="w-full border-collapse text-[11px]">
                    <thead className="sticky top-0 bg-panel text-[9.5px] tracking-widest text-dim">
                      <tr className="border-b border-line">
                        <th className="px-2 py-1 text-left">CODE</th>
                        <th className="px-2 py-1 text-left">SCHEME</th>
                        <th className="px-2 py-1 text-right">NAV</th>
                        <th className="px-2 py-1 text-right">UPDATED</th>
                        <th className="px-2 py-1 text-right">BARS</th>
                        <th className="px-2 py-1 text-right">ACTION</th>
                      </tr>
                    </thead>
                    <tbody>
                      {amfiRows.length === 0 ? (
                        <tr>
                          <td colSpan={6} className="px-2 py-3 text-center text-dim">
                            {amfiLoading ? "Loading…" : "No archived AMFI schemes match your filter."}
                          </td>
                        </tr>
                      ) : (
                        amfiRows.map((row) => (
                          <tr key={row.scheme_code} className="border-b border-line/40 hover:bg-raise/40">
                            <td className="px-2 py-1 font-mono text-[10.5px] text-cyan">{row.scheme_code}</td>
                            <td className="max-w-[230px] px-2 py-1">
                              <div className="truncate text-ink" title={row.name}>{row.name}</div>
                              <div className="truncate text-[9.5px] text-dim" title={`${row.fund_house} · ${row.category}`}>
                                {row.fund_house}{row.category ? ` · ${row.category}` : ""}
                              </div>
                            </td>
                            <td className="px-2 py-1 text-right font-mono">{row.latest_nav != null ? num(row.latest_nav, 4) : "—"}</td>
                            <td className="px-2 py-1 text-right font-mono text-[10px] text-dim">{row.last_nav_date ?? "—"}</td>
                            <td className="px-2 py-1 text-right font-mono text-[10px] text-dim">{num(row.archived_bars, 0)}</td>
                            <td className="px-2 py-1 text-right">
                              <span className="inline-flex gap-1">
                                <button
                                  type="button"
                                  onClick={() => openSymbol(row.symbol, row.name, "AMFI")}
                                  className="rounded border border-line px-1.5 py-0.5 text-[9.5px] text-accent hover:border-accent"
                                >
                                  CHART
                                </button>
                                <button
                                  type="button"
                                  onClick={() => downloadAmfiCsv(row.scheme_code)}
                                  className="rounded border border-line px-1.5 py-0.5 text-[9.5px] text-dim hover:border-accent hover:text-ink"
                                >
                                  CSV
                                </button>
                              </span>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        </Field>
      )}

      <Field
        label="DEEPER BACKFILL"
        hint="Fetch historical BSE Bhavcopy & AMFI NAVs older than 90 days (resumable, idempotent; existing records are never overwritten)."
      >
        <div className="space-y-2 rounded border border-line/70 bg-bg/40 p-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {[
              { label: "1Y", d: isoYearsAgo(1) },
              { label: "3Y", d: isoYearsAgo(3) },
              { label: "5Y", d: isoYearsAgo(5) },
              { label: "10Y", d: isoYearsAgo(10) },
              { label: "MAX (2006)", d: "2006-04-01" },
            ].map((pr) => (
              <button
                key={pr.label}
                type="button"
                onClick={() => setBfStart(pr.d)}
                className={`rounded border px-2 py-0.5 text-[10.5px] ${bfStart === pr.d ? "border-accent bg-accent text-black" : "border-line text-dim hover:text-ink"}`}
              >
                {pr.label}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
            <label className="flex items-center gap-1 text-dim">FROM
              <input type="date" value={bfStart} max={bfEnd} onChange={(e) => setBfStart(e.target.value)}
                     className="rounded border border-line bg-bg px-1.5 py-0.5 text-ink outline-none focus:border-accent" />
            </label>
            <label className="flex items-center gap-1 text-dim">TO
              <input type="date" value={bfEnd} min={bfStart} onChange={(e) => setBfEnd(e.target.value)}
                     className="rounded border border-line bg-bg px-1.5 py-0.5 text-ink outline-none focus:border-accent" />
            </label>
            <label className="ml-2 inline-flex items-center gap-1.5">
              <input type="checkbox" checked={bfBse} onChange={(e) => setBfBse(e.target.checked)} className="accent-[var(--color-accent)]" />
              <span>BSE Bhavcopy</span>
            </label>
            <label className="inline-flex items-center gap-1.5">
              <input type="checkbox" checked={bfAmfi} onChange={(e) => setBfAmfi(e.target.checked)} className="accent-[var(--color-accent)]" />
              <span>AMFI NAVs</span>
            </label>
          </div>

          {bfBse && status && (
            <div>
              <button type="button" onClick={() => setShowAllSegs((v) => !v)} className="text-[10.5px] text-accent underline">
                {showAllSegs ? "Hide BSE segment filter" : `Choose BSE segments (${bfSegments.length}/10 selected)`}
              </button>
              {showAllSegs && (
                <div className="mt-1.5 grid grid-cols-2 gap-1 text-[11px]">
                  {status.segments_meta.map((m) => (
                    <label key={m.id} className="inline-flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={bfSegments.includes(m.id)}
                        onChange={() => toggleSeg(m.id)}
                        className="accent-[var(--color-accent)]"
                      />
                      <span className="truncate">{m.label}</span>
                    </label>
                  ))}
                </div>
              )}
            </div>
          )}

          <div className="flex items-center gap-2 pt-1">
            <button type="button" className={primary} disabled={busy || running} onClick={runBackfill}>
              START / RESUME BACKFILL
            </button>
            {running && (
              <button type="button" className={button} onClick={stopJob}>STOP</button>
            )}
          </div>
        </div>
      </Field>

      <Field label="MANUAL IMPORT" hint="Import any locally downloaded BSE CSV/ZIP or AMFI NAVAll.txt directly into the archive.">
        <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
          <select value={upSource} onChange={(e) => setUpSource(e.target.value as "bse" | "amfi")}
                  className="rounded border border-line bg-bg px-2 py-1 text-ink outline-none focus:border-accent">
            <option value="bse">BSE Bhavcopy</option>
            <option value="amfi">AMFI NAV Text</option>
          </select>
          {upSource === "bse" && status && (
            <>
              <select value={upSeg} onChange={(e) => setUpSeg(e.target.value)}
                      className="rounded border border-line bg-bg px-2 py-1 text-ink outline-none focus:border-accent">
                {status.segments_meta.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
              </select>
              <input type="date" value={upDate} onChange={(e) => setUpDate(e.target.value)}
                     className="rounded border border-line bg-bg px-1.5 py-1 text-ink outline-none focus:border-accent" />
            </>
          )}
          <label className={`${button} cursor-pointer`}>
            UPLOAD FILE
            <input type="file" className="hidden" accept=".csv,.zip,.txt"
                   onChange={(e) => { handleUpload(e.target.files?.[0] ?? null); e.target.value = ""; }} />
          </label>
        </div>
        {upMsg && <div className="mt-1 text-[11px] text-up">{upMsg}</div>}
      </Field>

      {error && <div role="alert" className="text-[11.5px] text-down">{error}</div>}
    </Card>
  );
}

/** Wipes the app back to a fresh install: ledger, settings, caches and layouts. */
export function ResetCard() {
  const [typed, setTyped] = useState("");
  const [keys, setKeys] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = typed === "RESET";

  const reset = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.resetEverything(keys);
      try {
        Object.keys(localStorage).filter((k) => k.startsWith("qt.")).forEach((k) => localStorage.removeItem(k));
      } catch { /* storage unavailable: layouts just stay */ }
      window.location.reload();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <section className="rounded-lg border border-down/50 bg-panel p-4">
      <h2 className="text-[14px] font-semibold text-down">Reset everything</h2>
      <p className="mt-0.5 text-[11.5px] text-dim">
        Deletes every trade, corporate action, wealth item, bond, watchlist entry, AI memo and setting, the
        price cache and your page layouts, so the app starts as if freshly installed. This cannot be undone:
        export your ledger first if you may want it back.
      </p>
      <div className="mt-3 space-y-2">
        <label className="flex items-center gap-2 text-[11.5px]">
          <input type="checkbox" checked={keys} onChange={(e) => setKeys(e.target.checked)} className="accent-[var(--color-down)]" />
          Also remove saved API keys and broker logins (Upstox, Zerodha, Groww, Gemini)
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="Type RESET" aria-label="Type RESET to confirm"
                 spellCheck={false} autoComplete="off"
                 className="w-36 rounded-md border border-line bg-bg px-2 py-1.5 font-mono outline-none focus:border-down" />
          <button onClick={reset} disabled={!ready || busy}
                  className="rounded-md border border-down px-3 py-1.5 text-down hover:bg-down hover:text-black disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-down">
            {busy ? "RESETTING…" : "RESET EVERYTHING"}
          </button>
        </div>
        {error && <div role="alert" className="text-down">{error}</div>}
      </div>
    </section>
  );
}

export function AboutSection() {
  const status = useStore((s) => s.status);
  const feed = useStore((s) => s.live?.status);
  const rf = useStore((s) => s.portfolio?.params.risk_free_rate);
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => {
    api.health().then((h) => setVersion((h as { version?: string }).version ?? null)).catch(() => {});
  }, []);
  return (
    <Card title="About" hint="Quant Terminal is a read-only analytics terminal.">
      <Field label="ENGINE">{status === "ok" ? `Running${version ? ` · version ${version}` : ""}` : status.toUpperCase()}</Field>
      <Field label="PRICES">{feedLabel(feed)}{feed?.detail ? ` · ${feed.detail}` : ""}</Field>
      <Field label="RISK-FREE RATE">{pct(rf ?? null, 2)}</Field>
      <Field label="TRADING">
        <span>It cannot place, change or cancel orders with any broker. Trades you add are records of trades made elsewhere.</span>
      </Field>
      <Field label="DOWNLOAD" hint="Installers for macOS (Apple silicon) and Windows, to share or to update this app.">
        <a href={RELEASES} target="_blank" rel="noreferrer noopener" className="text-accent underline hover:text-ink">
          Latest release on GitHub
        </a>
      </Field>
    </Card>
  );
}
