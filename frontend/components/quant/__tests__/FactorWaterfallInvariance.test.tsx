import { describe, it, expect } from "vitest";
import {
  buildFactorWaterfallFigure,
  FactorWaterfallChart,
} from "../FactorWaterfallChart";

describe("FactorWaterfallChart contract and invariance", () => {
  it("handles completely empty inputs with default values safely", () => {
    const fig = buildFactorWaterfallFigure({});
    expect(fig.data).toBeDefined();
    expect(fig.data.length).toBe(1);

    const trace = fig.data[0] as any;
    expect(trace.type).toBe("waterfall");
    expect(trace.orientation).toBe("v");
    expect(trace.x).toEqual(["Manager Alpha", "Net Return"]);
    expect(trace.y).toEqual([0.0, 0.0]);
    expect(trace.measure).toEqual(["relative", "total"]);
  });

  it("preserves strict mathematical identity: Net Return == Alpha + sum(Factors) - TER", () => {
    const alpha = 3.4567;
    const factors = {
      market: 11.2345,
      size: 2.8765,
      value: -1.9876,
      momentum: 4.1234,
    };
    const ter = 0.85;

    // Net return = 3.4567 + 11.2345 + 2.8765 - 1.9876 + 4.1234 - 0.85 = 18.8535%
    const fig = buildFactorWaterfallFigure({
      alphaAnnPct: alpha,
      factorContributions: factors,
      feeDragPct: ter,
    });

    const trace = fig.data[0] as any;
    const yVals = trace.y;
    expect(yVals[0]).toBe(3.4567);
    expect(yVals[yVals.length - 2]).toBe(-0.85); // TER Fee Drag must be negative
    expect(yVals[yVals.length - 1]).toBe(18.8535); // Net Return
  });

  it("guarantees feeDragPct is always rendered as negative drag even if positive or negative passed", () => {
    const figPos = buildFactorWaterfallFigure({
      alphaAnnPct: 2.0,
      feeDragPct: 0.95,
    });
    const figNeg = buildFactorWaterfallFigure({
      alphaAnnPct: 2.0,
      feeDragPct: -0.95,
    });

    const tracePos = figPos.data[0] as any;
    const traceNeg = figNeg.data[0] as any;

    const terIdxPos = tracePos.x.indexOf("TER Fee Drag");
    const terIdxNeg = traceNeg.x.indexOf("TER Fee Drag");

    expect(tracePos.y[terIdxPos]).toBe(-0.95);
    expect(traceNeg.y[terIdxNeg]).toBe(-0.95);
  });

  it("enforces measure sequence: exactly all 'relative' until the final 'total'", () => {
    const fig = buildFactorWaterfallFigure({
      alphaAnnPct: 1.0,
      factorContributions: { market: 8.0, size: 2.0, value: 1.0, momentum: -1.0, quality: 0.5 },
      feeDragPct: 0.5,
    });

    const trace = fig.data[0] as any;
    const measures: string[] = trace.measure;
    expect(measures[measures.length - 1]).toBe("total");
    expect(measures.slice(0, -1).every((m) => m === "relative")).toBe(true);
    expect(measures.length).toBe(trace.x.length);
  });

  it("formats text array with appropriate +/- sign prefixes matching values", () => {
    const fig = buildFactorWaterfallFigure({
      alphaAnnPct: 2.5,
      factorContributions: { market: 10.0, value: -3.0 },
      feeDragPct: 0.75,
    });

    const trace = fig.data[0] as any;
    expect(trace.text).toEqual([
      "+2.50%",
      "+10.00%",
      "-3.00%",
      "-0.75%",
      "8.75%", // Total does not prefix with '+'
    ]);
  });
});

