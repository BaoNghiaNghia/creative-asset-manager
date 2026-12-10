// @vitest-environment jsdom
import {act} from "react";
import {createRoot} from "react-dom/client";
import {describe,it,expect,vi} from "vitest";
import {gatewayAccountSlots,MuseMonitor,workerSlot} from "./MuseMonitor";

const fetchReport=vi.hoisted(()=>vi.fn());
vi.mock("./api",()=>({spyFetch:fetchReport}));
(globalThis as typeof globalThis & {IS_REACT_ACT_ENVIRONMENT:boolean}).IS_REACT_ACT_ENVIRONMENT=true;

const report={
 bridgeVersion:"1.4.29",asOfUtc:"2026-12-09T00:00:00Z",videoAspectPhase:"vertical_first",
 workers:[],commands:{byStatus:{},expiredClaims:0,missingLeaseExpiry:0},
 jobs:{byStatus:{},expiredClaims:0,missingLeaseExpiry:0},
 queueRecovery:{enabled:true,status:"RECENT",lastSweepAgeSeconds:1,lastSweep:null},
 recentEvents:[],alerts:[],
};

describe("Muse settings account slots",()=>{
 it("always projects exactly four canonical slots, retaining observed states",()=>{
   const slots=gatewayAccountSlots([{accountId:"muse-03",image:"PENDING",video:"PENDING"}]);
   expect(slots.map(s=>s.accountId)).toEqual(["muse-01","muse-02","muse-03","muse-04"]);
   expect(slots[2].image).toBe("PENDING");
   expect(slots[0].video).toBe("UNKNOWN");
   expect(slots[3].video).toBe("UNKNOWN");
 });
 it("does not confuse registered workers and pending credentials with unlinked leases",()=>{
   const account={accountId:"muse-01",image:"NOT_LINKED" as const,video:"NOT_LINKED" as const};
   const pending={accountId:"muse-03",image:"NOT_LINKED" as const,video:"NOT_LINKED" as const};
   const report={workers:[{workerId:"muse-01",status:"HEARTBEAT_RECENT",heartbeatAgeSeconds:51,apiActivityAgeSeconds:3}],
     workerRegistrations:{image:{"muse-image-01":"REGISTERED" as const,"muse-image-03":"CONFIG_ONLY" as const},video:{"muse-01":"REGISTERED" as const,"muse-03":"CONFIG_ONLY" as const}}};
   expect(workerSlot(account,"video",report).status).toBe("Heartbeat OK");
   expect(workerSlot(account,"image",report).status).toBe("Registered");
   expect(workerSlot(pending,"image",report).status).toBe("Pending activation");
   expect(workerSlot(pending,"video",report).status).toBe("Pending activation");
   const mapped={...pending,imageWorkerId:"muse-image-01"};
   expect(workerSlot(account,"image",{...report,gatewayAccounts:[mapped]}).status).toBe("Assigned elsewhere");
   expect(workerSlot(mapped,"image",report).workerId).toBe("muse-image-01");
 });
 it("renders four compact accounts and persists only authorized switch changes",async()=>{
   const mount=document.createElement("div");document.body.appendChild(mount);
   const root=createRoot(mount);
   fetchReport.mockReset();
   let enabled=true;
   let revision=0;
   const snapshot={...report,workers:[{workerId:"muse-01",status:"HEARTBEAT_RECENT",heartbeatAgeSeconds:51,apiActivityAgeSeconds:3}],workerRegistrations:{image:{"muse-image-01":"REGISTERED","muse-image-03":"CONFIG_ONLY"},video:{"muse-01":"REGISTERED","muse-03":"CONFIG_ONLY"}},gatewayAccounts:[
     {accountId:"muse-01",image:"BUSY",video:"WAITING",current:{flow:"image",jobId:"fixture",heartbeatAtUtc:null,saved:5,required:13,errorObserved:false,businessClosed:false}},
     {accountId:"muse-03",image:"PENDING",video:"PENDING"}
   ]};
   fetchReport.mockImplementation(async(path:string, init?:RequestInit)=>{
     if(init?.method==="PUT"){
       expect(path).toBe("/muse-monitor/workers/muse-image-01");
       expect(JSON.parse(String(init.body))).toEqual({enabled:false,expectedRevision:revision});
       enabled=false; revision++;
       return {enabled:{"muse-image-01":enabled,"muse-01":true},revision};
     }
     return {...snapshot,manualControl:{canManage:true,enabled:{"muse-image-01":enabled,"muse-01":true},revision}};
   });
   const prior=Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype,"showModal");
   Object.defineProperty(HTMLDialogElement.prototype,"showModal",{configurable:true,value:function(this:HTMLDialogElement){this.setAttribute("open","");}});
   try{
     await act(async()=>root.render(<MuseMonitor/>));
     expect(fetchReport).not.toHaveBeenCalled();
     expect(mount.textContent).toContain("Muse Settings");
     await act(async()=>mount.querySelector("button")!.click());
     const section=document.querySelector('[aria-label="Muse gateway accounts"]')!;
     expect(section.querySelectorAll("article")).toHaveLength(4);
     expect(section.textContent).toContain("Muse 04");
     expect(section.textContent).toContain("Pending activation");
     expect(section.textContent).toContain("5/13");
     expect(section.textContent).toContain("Online");
     expect(section.textContent).toContain("Config only");
     expect(section.textContent).toContain("Unknown");
     expect(fetchReport).toHaveBeenCalledWith("/muse-monitor",expect.objectContaining({signal:expect.anything()}));
     const switches=section.querySelectorAll<HTMLButtonElement>('[role="switch"]');
     expect(switches).toHaveLength(8);
     const image=section.querySelector<HTMLButtonElement>('[aria-label="muse-image-01 accept new jobs"]')!;
     expect(image.disabled).toBe(false);
     expect(image.getAttribute("aria-checked")).toBe("true");
     expect(section.querySelector<HTMLButtonElement>('[aria-label="muse-image-03 accept new jobs"]')!.disabled).toBe(true);
     await act(async()=>image.click());
     expect(image.getAttribute("aria-checked")).toBe("false");
     expect(section.textContent).toContain("Paused");
     expect(section.querySelector('[aria-label="muse-01 accept new jobs"]')!.getAttribute("aria-checked")).toBe("true");
   }finally{
     await act(async()=>root.unmount());mount.remove();if(prior)Object.defineProperty(HTMLDialogElement.prototype,"showModal",prior);else Reflect.deleteProperty(HTMLDialogElement.prototype,"showModal");
   }
 });
});