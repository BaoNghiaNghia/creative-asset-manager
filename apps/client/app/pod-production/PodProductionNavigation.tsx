import { useId, useState, type RefObject } from "react";
import podIcon from "../../assets/navigation/pod-production.svg";
import { POD_SECTIONS, podHref, podSectionForPath, type PodSection } from "./navigation";
import podSectionIcon0 from "../../assets/navigation/pod-overview.svg";
import podSectionIcon1 from "../../assets/navigation/pod-orders.svg";
import podSectionIcon2 from "../../assets/navigation/pod-extract.svg";
import podSectionIcon3 from "../../assets/navigation/pod-restore.svg";
import podSectionIcon4 from "../../assets/navigation/pod-upscale.svg";
import podSectionIcon5 from "../../assets/navigation/pod-personalization.svg";
import podSectionIcon6 from "../../assets/navigation/pod-print-ready.svg";
import podSectionIcon7 from "../../assets/navigation/pod-library.svg";
import podSectionIcon8 from "../../assets/navigation/configuration.svg";

const podSectionIcons: Record<PodSection, string> = {
  "overview": podSectionIcon0,
  "orders": podSectionIcon1,
  "extract": podSectionIcon2,
  "restore": podSectionIcon3,
  "upscale": podSectionIcon4,
  "personalization": podSectionIcon5,
  "print-ready": podSectionIcon6,
  "library": podSectionIcon7,
  "configuration": podSectionIcon8,
};

export function PodProductionNavigation({ active, idPrefix, firstLinkRef }: {
  active: boolean; idPrefix?: string; firstLinkRef?: RefObject<HTMLAnchorElement>;
}) {
  // Match every other workspace tree: show all authorized sections on mount.
  const [open, setOpen] = useState(true);
  const uid = useId();
  const id = (idPrefix || uid) + "-pod-production-submenu";
  const current = active && typeof window !== "undefined" ? podSectionForPath(window.location.pathname) : active ? "orders" : null;
  return <div className={"workspace-nav-group" + (active ? " active" : "")}>
    <div className="workspace-nav-group-row">
      <a ref={firstLinkRef} href={podHref("orders")} className={active ? "active" : undefined}>
        <img className="workspace-nav-icon" src={podIcon} alt="" aria-hidden="true" /><span>POD Production</span>
      </a>
      <button type="button" className="workspace-nav-expander" aria-label={(open ? "Collapse" : "Expand") + " POD Production navigation"}
        aria-expanded={open} aria-controls={id} onClick={() => setOpen(v => !v)}>
        <svg className="workspace-nav-expander-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="m5.5 7.5 4.5 4.5 4.5-4.5" /></svg>
      </button>
    </div>
    {open && <div id={id} className="workspace-nav-submenu workspace-nav-rrugc-submenu" aria-label="POD Production sections">
      {POD_SECTIONS.map(section => <a key={section.id} href={podHref(section.id)}
        className={current === section.id ? "active" : undefined} aria-current={current === section.id ? "page" : undefined}>
        <img className="workspace-nav-submenu-icon" src={podSectionIcons[section.id]} alt="" aria-hidden="true" />
        <span>{section.label}</span>
      </a>)}
    </div>}
  </div>;
}
