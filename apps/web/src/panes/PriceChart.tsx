import { ColorType, CrosshairMode, createChart, type IChartApi, type ISeriesApi, type Time } from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { CompareSeriesItem, SearchResult } from "../api/types";
import { num, pct, ticker, tone } from "../format";
import { useStore } from "../state/store";
import { Empty, EyeIcon } from "../ui";

type Bar = { time: string; value: number };

const PRESETS = [
  { label: "1M", days: 31 }, { label: "3M", days: 92 }, { label: "6M", days: 183 },
  { label: "1Y", days: 365 }, { label: "2Y", days: 730 }, { label: "5Y", days: 1826 },
  { label: "10Y", days: 3652 }, { label: "ALL", days: 0 },
];

const OVERLAY_COLORS = ["#38bdf8", "#f59e0b", "#a855f7", "#ec4899", "#22c55e"];

function cssVar(name: string, fallback: string): string {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

function shiftDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - days);
  return d.toISOString().slice(0, 10);
}

function sourceLabel(symbol: string, source?: string): string {
  if (source === "amfi_archive") return "AMFI NAV local archive (backup)";
  if (source === "bse_archive") return "BSE Bhavcopy local archive (backup)";
  if (symbol.toUpperCase().startsWith("MF:")) return "AMFI NAV (mfapi.in / local archive backup)";
  return "Daily closes from Yahoo Finance / local archive backup";
}

/** Interactive daily-close / NAV chart: drag to pan, scroll or pinch to zoom,
 *  hover for exact date and price, and pick any window with presets or FROM/TO dates.
 *  When the Beta MF NAV + Equity Overlay setting is enabled, allows overlaying
 *  mutual fund NAVs alongside equities/indices on the same chart. */
export function PriceChart({ symbol, dataSource = "auto" }: { symbol: string; dataSource?: "auto" | "archive" }) {
  const toggleWatch = useStore((s) => s.toggleWatch);
  const watched = useStore((s) => s.watch.some((w) => w.symbol === symbol && w.watched));
  const betaCompare = useStore((s) => Boolean(s.portfolio?.params?.beta_mf_nav_compare));
  const [bars, setBars] = useState<Bar[] | null>(null);
  const [meta, setMeta] = useState<{ currency: string; saved: boolean; tracked: boolean; source?: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = (fetch: boolean) => {
    setLoading(true);
    setError(null);
    api.prices(symbol, 0, fetch, dataSource)
      .then((r) => {
        setBars(r.bars.map((b) => ({ time: b.date, value: b.close })));
        setMeta({ currency: r.currency, saved: r.saved, tracked: r.tracked, source: r.source });
        if (!r.bars.length && (r.tracked || fetch || dataSource === "archive")) {
          setError(r.warning ?? "No price history for this symbol");
        }
      })
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    setBars(null);
    setMeta(null);
    load(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [symbol, watched, dataSource]);

  if (error) return <Empty title="No chart" hint={error} />;
  if (!bars || !meta) return <Empty title="Loading prices…" />;
  if (!bars.length) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center">
        <div className="text-dim">{ticker(symbol)} is in your history only, so its prices are not saved.</div>
        <div className="flex flex-wrap justify-center gap-2">
          <button onClick={() => load(true)} disabled={loading}
                  className="border border-accent px-3 py-1 text-accent hover:bg-accent hover:text-black disabled:opacity-40">
            {loading ? "LOADING…" : "SHOW CHART (NOT SAVED)"}
          </button>
          <button onClick={() => toggleWatch(symbol)}
                  className="flex items-center gap-1.5 border border-line px-3 py-1 text-dim hover:border-cyan hover:text-cyan">
            <EyeIcon on={false} /> WATCH AND KEEP PRICES
          </button>
        </div>
      </div>
    );
  }
  return (
    <Chart
      key={`${symbol}:${bars.length}:${betaCompare ? "beta" : "std"}`}
      symbol={symbol}
      bars={bars}
      currency={meta.currency}
      saved={meta.saved}
      source={meta.source}
      betaCompare={betaCompare}
    />
  );
}

function Chart({
  symbol,
  bars,
  currency,
  saved,
  source,
  betaCompare,
}: {
  symbol: string;
  bars: Bar[];
  currency: string;
  saved: boolean;
  source?: string;
  betaCompare: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const first = bars[0].time, last = bars[bars.length - 1].time;
  const [from, setFrom] = useState(shiftDays(last, 365) < first ? first : shiftDays(last, 365));
  const [to, setTo] = useState(last);
  const [preset, setPreset] = useState("1Y");
  const [hover, setHover] = useState<{ time: string; value: number; overlays?: Record<string, number> } | null>(null);

  // Beta MF NAV + Equity Overlay state
  const [overlays, setOverlays] = useState<string[]>([]);
  const [compareData, setCompareData] = useState<CompareSeriesItem[]>([]);
  const [scaleMode, setScaleMode] = useState<"pct" | "raw">("pct");
  const [cmpQuery, setCmpQuery] = useState("");
  const [cmpHits, setCmpHits] = useState<SearchResult[]>([]);
  const [cmpOpen, setCmpOpen] = useState(false);
  const [cmpLoading, setCmpLoading] = useState(false);

  const hasOverlays = betaCompare && overlays.length > 0;

  useEffect(() => {
    if (!betaCompare) {
      setOverlays([]);
      setCompareData([]);
    }
  }, [betaCompare]);

  useEffect(() => {
    const q = cmpQuery.trim();
    if (!betaCompare || !q) {
      setCmpHits([]);
      return;
    }
    const t = setTimeout(() => {
      api.search(q, "ALL")
        .then((r) => setCmpHits(r.results.filter((x) => x.symbol !== symbol && !overlays.includes(x.symbol)).slice(0, 8)))
        .catch(() => setCmpHits([]));
    }, 200);
    return () => clearTimeout(t);
  }, [cmpQuery, betaCompare, symbol, overlays]);

  useEffect(() => {
    if (!hasOverlays) {
      setCompareData([]);
      return;
    }
    let alive = true;
    setCmpLoading(true);
    api.compareSeries([symbol, ...overlays], { normalize: scaleMode, fetch: true })
      .then((res) => { if (alive) setCompareData(res.series); })
      .catch(() => { if (alive) setCompareData([]); })
      .finally(() => { if (alive) setCmpLoading(false); });
    return () => { alive = false; };
  }, [hasOverlays, symbol, overlays, scaleMode]);

  const inView = bars.filter((b) => b.time >= from && b.time <= to);
  const startV = inView[0]?.value, endV = inView[inView.length - 1]?.value;
  const change = startV && endV ? endV / startV - 1 : null;

  useEffect(() => {
    if (!box.current) return;
    const dim = cssVar("--color-dim", "#7b8492"), raise = cssVar("--color-raise", "#1a2027");
    const line = cssVar("--color-line", "#232a33"), bg = cssVar("--color-panel", "#12161b");
    const up = bars[bars.length - 1].value >= bars[0].value;
    const color = cssVar(up ? "--color-up" : "--color-down", up ? "#14d9a5" : "#ff4d6d");

    const chart = createChart(box.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: bg }, textColor: dim, fontSize: 11 },
      grid: { vertLines: { color: line }, horzLines: { color: line } },
      rightPriceScale: { borderColor: line },
      timeScale: { borderColor: line, rightOffset: 2, fixLeftEdge: true, fixRightEdge: true },
      crosshair: { mode: CrosshairMode.Magnet, vertLine: { labelBackgroundColor: raise, color: dim },
                   horzLine: { labelBackgroundColor: raise, color: dim } },
      handleScroll: true,
      handleScale: true,
    });

    const primarySeries: ISeriesApi<"Area"> = chart.addAreaSeries({
      lineColor: color, topColor: `${color}45`, bottomColor: `${color}05`, lineWidth: 2,
      priceLineVisible: false, lastValueVisible: true,
      priceFormat: hasOverlays && scaleMode === "pct"
        ? { type: "custom", formatter: (p: number) => `${p >= 0 ? "+" : ""}${p.toFixed(1)}%` }
        : undefined,
    });

    const primaryData = hasOverlays && compareData.length
      ? (compareData.find((s) => s.symbol === symbol)?.bars.map((b) => ({ time: b.date, value: b.value })) ?? bars)
      : bars;
    primarySeries.setData(primaryData as { time: Time; value: number }[]);

    const overlaySeriesMap = new Map<string, ISeriesApi<"Line">>();
    if (hasOverlays && compareData.length) {
      overlays.forEach((sym, i) => {
        const item = compareData.find((s) => s.symbol === sym);
        if (!item || !item.bars.length) return;
        const ls = chart.addLineSeries({
          color: OVERLAY_COLORS[i % OVERLAY_COLORS.length],
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: true,
          priceFormat: scaleMode === "pct"
            ? { type: "custom", formatter: (p: number) => `${p >= 0 ? "+" : ""}${p.toFixed(1)}%` }
            : undefined,
        });
        ls.setData(item.bars.map((b) => ({ time: b.date as Time, value: b.value })));
        overlaySeriesMap.set(sym, ls);
      });
    }

    if (primaryData.length) {
      const pFirst = primaryData[0].time, pLast = primaryData[primaryData.length - 1].time;
      const lo = from < pFirst ? pFirst : from;
      const hi = to > pLast ? pLast : to;
      if (lo < hi) chart.timeScale().setVisibleRange({ from: lo as Time, to: hi as Time });
    }

    chart.subscribeCrosshairMove((p) => {
      const d = p.time ? (p.seriesData.get(primarySeries) as { value?: number } | undefined) : undefined;
      if (!p.time || d?.value == null) {
        setHover(null);
        return;
      }
      const ovVals: Record<string, number> = {};
      overlaySeriesMap.forEach((ls, sym) => {
        const od = p.seriesData.get(ls) as { value?: number } | undefined;
        if (od?.value != null) ovVals[sym] = od.value;
      });
      setHover({ time: String(p.time), value: d.value, overlays: ovVals });
    });

    chart.timeScale().subscribeVisibleTimeRangeChange((r) => {
      if (!r) return;
      setFrom(String(r.from) < first ? first : String(r.from));
      setTo(String(r.to) > last ? last : String(r.to));
      setPreset("");
    });

    chartRef.current = chart;
    return () => {
      chart.remove();
      chartRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bars, compareData, hasOverlays, scaleMode]);

  const show = (f: string, t: string, label = "") => {
    const lo = f < first ? first : f, hi = t > last ? last : t;
    if (lo >= hi) return;
    chartRef.current?.timeScale().setVisibleRange({ from: lo as Time, to: hi as Time });
    setFrom(lo);
    setTo(hi);
    setPreset(label);
  };

  const addOverlay = (sym: string) => {
    const s = sym.trim().toUpperCase();
    if (!s || s === symbol || overlays.includes(s) || overlays.length >= 5) return;
    setOverlays((prev) => [...prev, s]);
    setCmpQuery("");
    setCmpHits([]);
    setCmpOpen(false);
  };

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-1.5">
        <span className="font-semibold text-cyan">{ticker(symbol)}</span>
        <span className="tabular-nums">
          {hasOverlays && scaleMode === "pct" && hover
            ? `${hover.value >= 0 ? "+" : ""}${hover.value.toFixed(2)}%`
            : num(hover?.value ?? endV)}
        </span>
        {currency && !(hasOverlays && scaleMode === "pct") && <span className="text-[10px] text-dim">{currency}</span>}
        {hover ? <span className="text-[10.5px] text-dim">{hover.time}</span>
          : <span className={`text-[11px] ${tone(change)}`}>{pct(change, 1)} in view</span>}
        <span className="ml-auto flex">
          {PRESETS.map((p) => (
            <button key={p.label}
                    onClick={() => show(p.days ? shiftDays(last, p.days) : first, last, p.label)}
                    className={`-ml-px border px-1.5 py-0.5 text-[10px] first:ml-0 ${preset === p.label ? "relative z-10 border-accent bg-accent text-black" : "border-line text-dim hover:text-ink"}`}>
              {p.label}
            </button>
          ))}
        </span>
      </div>

      {betaCompare && (
        <div className="flex flex-wrap items-center gap-2 border-y border-line/60 bg-bg/40 px-3 py-1.5 text-[10.5px]">
          <span className="rounded border border-amber/60 px-1 py-0.2 text-[9px] tracking-widest text-amber">BETA OVERLAY</span>
          <div className="relative">
            <input
              value={cmpQuery}
              onChange={(e) => { setCmpQuery(e.target.value); setCmpOpen(true); }}
              onFocus={() => setCmpOpen(true)}
              onBlur={() => setTimeout(() => setCmpOpen(false), 150)}
              placeholder="Compare MF NAV or equity (e.g. PPFAS, MF:122639, RELIANCE)"
              className="w-64 border border-line bg-bg px-2 py-0.5 text-[11px] text-ink outline-none focus:border-accent"
            />
            {cmpOpen && cmpHits.length > 0 && (
              <div className="absolute left-0 top-full z-30 mt-1 max-h-56 w-80 overflow-auto border border-accent bg-panel shadow-xl">
                {cmpHits.map((hit) => (
                  <button
                    key={hit.symbol}
                    type="button"
                    onMouseDown={(e) => { e.preventDefault(); addOverlay(hit.symbol); }}
                    className="flex w-full items-center justify-between gap-2 px-2.5 py-1.5 text-left text-[11px] hover:bg-raise"
                  >
                    <span className="min-w-0 flex-1 truncate">{hit.name || ticker(hit.symbol)}</span>
                    <span className="shrink-0 font-mono text-[10px] text-accent">{hit.symbol}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
          {overlays.map((sym, i) => {
            const c = OVERLAY_COLORS[i % OVERLAY_COLORS.length];
            const hv = hover?.overlays?.[sym];
            return (
              <span key={sym} className="inline-flex items-center gap-1.5 rounded border border-line px-1.5 py-0.5 font-mono text-[10.5px]">
                <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: c }} />
                <span>{ticker(sym)}</span>
                {hv != null && (
                  <span className="text-dim">
                    {scaleMode === "pct" ? `${hv >= 0 ? "+" : ""}${hv.toFixed(1)}%` : num(hv)}
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => setOverlays((prev) => prev.filter((x) => x !== sym))}
                  className="text-dim hover:text-down"
                  aria-label={`Remove ${sym}`}
                >
                  ×
                </button>
              </span>
            );
          })}
          {overlays.length > 0 && (
            <span className="ml-auto flex items-center gap-1">
              {cmpLoading && <span className="text-[10px] text-dim">Loading…</span>}
              <button
                type="button"
                onClick={() => setScaleMode("pct")}
                className={`border px-1.5 py-0.5 text-[10px] ${scaleMode === "pct" ? "border-accent bg-accent text-black" : "border-line text-dim"}`}
              >
                % RETURN
              </button>
              <button
                type="button"
                onClick={() => setScaleMode("raw")}
                className={`-ml-px border px-1.5 py-0.5 text-[10px] ${scaleMode === "raw" ? "border-accent bg-accent text-black" : "border-line text-dim"}`}
              >
                RAW
              </button>
            </span>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 px-3 py-1 text-[10px] tracking-widest text-dim">
        <label className="flex items-center gap-1">FROM
          <input type="date" value={from} min={first} max={to} onChange={(e) => show(e.target.value, to)}
                 className="border border-line bg-bg px-1 py-0.5 text-[11px] text-ink outline-none focus:border-accent" />
        </label>
        <label className="flex items-center gap-1">TO
          <input type="date" value={to} min={from} max={last} onChange={(e) => show(from, e.target.value)}
                 className="border border-line bg-bg px-1 py-0.5 text-[11px] text-ink outline-none focus:border-accent" />
        </label>
        <span className="ml-auto normal-case tracking-normal">
          {inView.length} of {bars.length} days · drag to pan, scroll to zoom
        </span>
      </div>
      <div ref={box} className="min-h-[160px] flex-1" />
      <div className="border-t border-line px-3 py-1 text-[10px] text-dim">
        {sourceLabel(symbol, source)} · {saved ? "kept locally" : "shown once, not saved"}
      </div>
    </div>
  );
}
