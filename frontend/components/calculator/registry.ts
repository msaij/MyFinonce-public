import type { ComponentType } from "react";

import { BasicCalculator } from "./BasicCalculator";
import { EmiCalculator } from "./EmiCalculator";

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
    id: "emi",
    label: "EMI",
    icon: "🏦",
    description: "Monthly instalment, total interest and the full repayment schedule for a home, car or personal loan.",
    Component: EmiCalculator,
  },
];
