"use client";
import { useEffect, useRef } from "react";
import { createChart, ColorType, type IChartApi, type UTCTimestamp, LineStyle } from "lightweight-charts";
import type { Candle } from "@/lib/api";

type Level = { price: number; color: string; title: string };

export default function PriceChart({
  candles, kind = "candle", height = 380, levels = [], vwap, intraday = false,
}: { candles: Candle[]; kind?: "candle" | "line"; height?: number; levels?: Level[]; vwap?: { time: number; value: number }[]; intraday?: boolean }) {
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);

  useEffect(() => {
    if (!el.current) return;
    const c = createChart(el.current, {
      height,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#8b98ad", fontSize: 11 },
      grid: { vertLines: { color: "#1a2333" }, horzLines: { color: "#1a2333" } },
      rightPriceScale: { borderColor: "#1f2a3d" },
      timeScale: { borderColor: "#1f2a3d", timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
      autoSize: true,
    });
    chart.current = c;
    return () => { c.remove(); chart.current = null; };
  }, [height]);

  useEffect(() => {
    const c = chart.current;
    if (!c || !candles.length) return;
    const series: any[] = [];
    // lightweight-charts renders timestamps as UTC; shift intraday bars so the axis shows IST
    const t = (x: number) => (x + (intraday ? 19800 : 0)) as UTCTimestamp;
    let main: any;
    if (kind === "candle") {
      main = c.addCandlestickSeries({ upColor: "#16c784", downColor: "#ea3943", borderVisible: false,
        wickUpColor: "#16c784", wickDownColor: "#ea3943" });
      main.setData(candles.map((k) => ({ time: t(k.time), open: k.open, high: k.high, low: k.low, close: k.close })));
    } else {
      main = c.addLineSeries({ color: "#4f8cff", lineWidth: 2 });
      main.setData(candles.map((k) => ({ time: t(k.time), value: k.close })));
    }
    series.push(main);
    main.priceScale().applyOptions({ scaleMargins: { top: 0.05, bottom: 0.25 } });
    const vol = c.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol" });
    vol.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    vol.setData(candles.map((k) => ({ time: t(k.time), value: k.volume,
      color: k.close >= k.open ? "rgba(22,199,132,0.35)" : "rgba(234,57,67,0.35)" })));
    series.push(vol);
    if (vwap?.length) {
      const v = c.addLineSeries({ color: "#f5a524", lineWidth: 1, lineStyle: LineStyle.Dashed, title: "VWAP" });
      v.setData(vwap.map((p) => ({ time: t(p.time), value: p.value })));
      series.push(v);
    }
    levels.forEach((l) => main.createPriceLine({ price: l.price, color: l.color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: l.title }));
    c.timeScale().fitContent();
    return () => { series.forEach((s) => { try { c.removeSeries(s); } catch {} }); };
  }, [candles, kind, levels, vwap, intraday]);

  return <div ref={el} style={{ height }} className="w-full" />;
}
