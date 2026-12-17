import type { ComponentType } from "react";

import { BasicCalculator } from "./BasicCalculator";
import { LoansCalculator } from "./loans/LoansCalculator";

/**
 * Every calculator on the Calculator page, in the order the page lists them. To add one:
 * build its component in this folder and add an entry here. `id` is what the URL's ?tool=
 * holds.
 */
export interface CalculatorDef {
  id: string;
  label: string;
  /** Shown before the label on its tab, as the Overview page's tabs do. */
  icon: string;
  description: string;
  Component: ComponentType;
}

export const CALCULATORS: CalculatorDef[] = [
  {
    id: "basic",
    label: "Calculator",
    icon: "🧮",
    description: "Everyday arithmetic with brackets, percent and memory, with a notepad.",
    Component: BasicCalculator,
  },
  {
    id: "loans",
    label: "Loans",
    icon: "🏦",
    description: "All your loans in one place: EMIs, schedules, staged disbursement, rate changes, prepayments, fees, tax, and a plan to pay them off.",
    Component: LoansCalculator,
  },
];
