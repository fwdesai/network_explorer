import { useMemo } from "react";
import { deriveHighlights, type Highlights } from "../lib/highlights";
import { useStore } from "../store";

export function useHighlights(): Highlights {
  const bundle = useStore((s) => s.bundle);
  const selection = useStore((s) => s.selection);
  const lookup = useStore((s) => s.routeLookup);
  return useMemo(() => deriveHighlights(bundle, selection, lookup), [bundle, selection, lookup]);
}
