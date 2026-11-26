import { useCallback, useEffect, useState } from "react";
import { ApiError } from "./client";

export type AsyncState<T> =
  | { status: "loading" }
  | { status: "error"; error: ApiError }
  | { status: "success"; data: T };

/** Run an abortable request whenever `deps` change; `reload()` re-runs it. */
export function useApi<T>(fn: (signal: AbortSignal) => Promise<T>, deps: unknown[]) {
  const [state, setState] = useState<AsyncState<T>>({ status: "loading" });
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    setState({ status: "loading" });
    fn(ctrl.signal).then(
      (data) => setState({ status: "success", data }),
      (err: unknown) => {
        if ((err as Error).name === "AbortError") return;
        setState({
          status: "error",
          error: err instanceof ApiError ? err : new ApiError(0, "client_error", String(err)),
        });
      },
    );
    return () => ctrl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return [state, reload] as const;
}
