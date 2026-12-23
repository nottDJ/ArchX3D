/**
 * ArchX3D — Talking to the engine
 * ===============================
 * `fetch`, for a server on this same computer whose connections can be refused
 * for no fault of its own.
 *
 * Where a VPN or virtual networking has reserved a run of Windows' automatic
 * ports, a new connection that is offered one of them fails at once and never
 * reaches the engine. The engine steps over the run within a fraction of a
 * second (`modules/local_ports.py`), so the same request then works. Without
 * this, opening a project could say "the engine is not answering" about an
 * engine that was perfectly well.
 *
 * A read is simply repeated. A write is never repeated: a failed one may have
 * arrived, and a second would make a second project. Instead a small read goes
 * first, repeated as needed, and the write follows on the connection it opened.
 */

/** Waits between tries, in ms: about two seconds in all before giving up. */
export const RETRY_DELAYS: readonly number[] = [100, 250, 500, 1000];

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

async function repeatedly(url: string, init: RequestInit | undefined, delays: readonly number[]) {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await fetch(url, init);
    } catch (error) {
      // An answer of any kind is not an error here; only "no answer" is.
      if (attempt >= delays.length || init?.signal?.aborted) throw error;
      await wait(delays[attempt]);
    }
  }
}

/** Resolves once the engine behind `url` answers, or when it is given up on. */
export async function engineReady(url: string, delays = RETRY_DELAYS): Promise<void> {
  try {
    await repeatedly(`${new URL(url).origin}/api/health`, { cache: "no-store" }, delays);
  } catch {
    // The request that follows reports it, in its own words.
  }
}

export async function engineFetch(
  url: string,
  init?: RequestInit,
  delays = RETRY_DELAYS,
): Promise<Response> {
  const method = (init?.method ?? "GET").toUpperCase();
  if (method === "GET") return repeatedly(url, init, delays);
  await engineReady(url, delays);
  return fetch(url, init);
}
