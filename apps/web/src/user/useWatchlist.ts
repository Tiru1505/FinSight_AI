import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api/client";

const LOCAL_KEY = "finsight-stocks"; // only used when sign-in is turned off

function readLocal(): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(LOCAL_KEY) ?? "[]");
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  } catch { return []; }
}

/** Companies remembered in this browser; the server uses them only in local mode. */
export const localCompanies = () => readLocal().filter((s) => /^(IN|US):/.test(s)).slice(0, 50);

/** The person's own stock list: saved to their account, or in this browser in local mode. */
export function useWatchlist() {
  const [symbols, setSymbols] = useState<string[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const toAccount = useRef(true);

  const load = useCallback(() => {
    setError(null);
    api.watchlist().then((w) => {
      toAccount.current = w.saved_to_account;
      setSymbols(w.saved_to_account ? w.symbols : readLocal());
    }, (e) => setError(e as ApiError));
  }, []);
  useEffect(load, [load]);

  const save = useCallback(async (next: string[]) => {
    if (toAccount.current) await api.saveWatchlist(next);
    else try { localStorage.setItem(LOCAL_KEY, JSON.stringify(next)); } catch { /* private window: keep for this visit */ }
    setSymbols(next);
  }, []);

  return { symbols, error, load, save };
}
