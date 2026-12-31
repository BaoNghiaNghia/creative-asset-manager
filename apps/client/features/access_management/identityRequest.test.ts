import { afterEach, expect, it, vi } from "vitest";
import { identityResponse, resetIdentityRequest } from "./identityRequest";
import { fetchAccessIdentity, switchActiveTenant } from "./api";

afterEach(() => { resetIdentityRequest(); vi.useRealTimers(); vi.unstubAllGlobals(); });
it("shares one in-flight read, gives separate bodies and rechecks grants on later calls", async () => {
  const api = vi.fn(async () => Response.json({ user_id: "current" }));
  vi.stubGlobal("fetch", api);
  const [a,b] = await Promise.all([identityResponse(api),fetchAccessIdentity()]);
  expect(await a.json()).toEqual(b);
  expect(api).toHaveBeenCalledTimes(1);
  await fetchAccessIdentity();
  expect(api).toHaveBeenCalledTimes(2);
});
it("bounds negative responses and never memoizes 503s", async () => {
  vi.useFakeTimers();
  const api = vi.fn(async () => new Response(null,{status:401}));
  await identityResponse(api);
  expect((await identityResponse(api)).status).toBe(401);
  expect(api).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(2001);
  const busy = vi.fn(async () => new Response(null,{status:503}));
  await identityResponse(busy); await identityResponse(busy);
  expect(busy).toHaveBeenCalledTimes(2);
});
it("does not share across a tenant switch or a scoped transport",async () => {
  await identityResponse(async()=>new Response(null,{status:401}));
  const scoped = vi.fn(async () => Response.json({ user_id: "other" }));
  expect((await fetchAccessIdentity(scoped)).user_id).toBe("other");
  await switchActiveTenant("other",scoped);
  expect((await identityResponse(scoped)).ok).toBe(true);
  expect(scoped).toHaveBeenCalledTimes(3);
});
it("a network failure never pins a rejected promise",async () => {
  await expect(identityResponse(async()=>{throw Error("offline")})).rejects.toThrow("offline");
  expect((await identityResponse(async()=>new Response())).ok).toBe(true);
});
