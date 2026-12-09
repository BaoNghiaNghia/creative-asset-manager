// @vitest-environment jsdom
import {act} from "react";
import {createRoot} from "react-dom/client";
import {describe,it,expect,vi} from "vitest";
import {gatewayAccountSlots,MuseMonitor} from "./MuseMonitor";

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
 it("opens the existing authorized read-only monitor and renders four cards",async()=>{
   const mount=document.createElement("div");document.body.appendChild(mount);
   const root=createRoot(mount);
   fetchReport.mockReset();
   fetchReport.mockResolvedValue({...report,gatewayAccounts:[
     {accountId:"muse-01",image:"BUSY",video:"WAITING",current:{flow:"image",jobId:"fixture",heartbeatAtUtc:null,saved:5,required:13,errorObserved:false,businessClosed:false}},
     {accountId:"muse-03",image:"PENDING",video:"PENDING"}
   ]});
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
     expect(section.textContent).toContain("Unknown");
     expect(fetchReport).toHaveBeenCalledWith("/muse-monitor",expect.objectContaining({signal:expect.anything()}));
   }finally{
     await act(async()=>root.unmount());mount.remove();if(prior)Object.defineProperty(HTMLDialogElement.prototype,"showModal",prior);else Reflect.deleteProperty(HTMLDialogElement.prototype,"showModal");
   }
 });
});