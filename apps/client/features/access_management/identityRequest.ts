// Share a single transport only during overlapping reads in the same document.
// No successful identity, ACL, tenant or error response is persisted.
let pending: Promise<Response> | undefined;
let loggedOutUntil = 0;

export function resetIdentityRequest() {
  pending = undefined;
  loggedOutUntil = 0;
}

export function identityResponse(start: () => Promise<Response>): Promise<Response> {
  // The navigation, sidebar and workspace mount in separate render passes.
  // Suppress only redundant signed-out probes in this short bootstrap window.
  if (Date.now() < loggedOutUntil) return Promise.resolve(new Response(null, {status: 401}));
  if (!pending) {
    const work = start();
    pending = work;
    const finish = (response?: Response) => {
      if (pending !== work) return;
      pending = undefined;
      if (response?.status === 401) loggedOutUntil = Date.now() + 2000;
    };
    void work.then(finish, () => finish());
  }
  return pending.then(response => response.clone());
}

if (typeof window !== "undefined") {
  window.addEventListener("pageshow", event => { if (event.persisted) resetIdentityRequest(); });
  window.addEventListener("focus", resetIdentityRequest);
  window.addEventListener("storage", resetIdentityRequest);
}
