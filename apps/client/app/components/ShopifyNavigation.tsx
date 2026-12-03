import { useEffect, useState, type Ref } from "react";
import gatorIcon from "../../assets/navigation/realistic-review-ugc.svg";
import shopIcon from "../../assets/navigation/shop.svg";
import embrolyIcon from "../../assets/navigation/embroly.svg";
import platformIcon from "../../assets/navigation/shopify.svg";
import "./ShopifyNavigation.css";
import productsIcon from "../../assets/navigation/gatorhats-products.svg";
import reviewsIcon from "../../assets/navigation/gatorhats-reviews.svg";
import videoIcon from "../../assets/navigation/video-generation.svg";
import { rrugcWorkflowHref, RRUGC_WORKFLOW_GROUPS } from "../realistic-review-ugc/workflowRouting";

const SHOPS = ["nowzent", "GatorHats", "Embroly"] as const;
type Shop = typeof SHOPS[number];

function Disclosure({ label, icon, open, onToggle, controls, active = false }: { label: string; icon: string; open: boolean; onToggle: () => void; controls: string; active?: boolean }) {
  return <button type="button" className={"shopify-nav-disclosure" + (active && !open ? " shopify-nav-active-ancestor" : "")}
    aria-label={(open ? "Collapse" : "Expand") + " " + label + " navigation"}
    aria-expanded={open} aria-controls={controls} onClick={onToggle}>
    <img className="workspace-nav-submenu-icon" src={icon} alt="" aria-hidden="true" />
    <span>{label}</span>
    <svg className="workspace-nav-expander-icon" viewBox="0 0 20 20" aria-hidden="true"><path d="m5.5 7.5 4.5 4.5 4.5-4.5" /></svg>
  </button>;
}

/** Existing GatorHats authorization and route IDs remain unchanged. */
export function ShopifyNavigation({ selected, idPrefix = "workspace", firstLinkRef }: {
  selected?: "products" | "reviews"; idPrefix?: string; firstLinkRef?: Ref<HTMLAnchorElement>;
}) {
  const [open, setOpen] = useState(true);
  const [shops, setShops] = useState<Record<Shop, boolean>>({ nowzent: true, GatorHats: true, Embroly: true });
  useEffect(() => { if (selected) { setOpen(true); setShops(v => ({ ...v, GatorHats: true })); } }, [selected]);
  const rootId = idPrefix + "-shopify-submenu";
  return <div className="workspace-nav-group workspace-nav-shopify">
    <Disclosure label="Shopify Assets" icon={platformIcon} active={Boolean(selected)} open={open} controls={rootId} onToggle={() => setOpen(v => !v)} />
    {open && <div id={rootId} className="workspace-nav-submenu shopify-nav-shops" aria-label="Shopify Assets shops">
      {SHOPS.map(shop => {
        const gator = shop === "GatorHats";
        const id = idPrefix + (gator ? "-rrugc-submenu" : "-" + shop.toLowerCase() + "-submenu");
        return <div className="shopify-nav-shop" key={shop}>
          <Disclosure label={shop} icon={gator ? gatorIcon : shop === "Embroly" ? embrolyIcon : shopIcon} active={gator && Boolean(selected)} open={shops[shop]} controls={id}
            onToggle={() => setShops(v => ({ ...v, [shop]: !v[shop] }))} />
          {shops[shop] && <div id={id} className="workspace-nav-submenu shopify-nav-modules" aria-label={shop + " sections"}>
            {gator ? RRUGC_WORKFLOW_GROUPS.map(group => <a key={group.id} href={rrugcWorkflowHref(group.id)}
              ref={group.id === "products" ? firstLinkRef : undefined} aria-label={group.title}
              className={selected === group.id ? "active" : undefined}
              aria-current={selected === group.id ? "location" : undefined} data-rrugc-workflow={group.id}>
              <img className="workspace-nav-submenu-icon" src={group.id === "products" ? productsIcon : reviewsIcon} alt="" aria-hidden="true" />
              <span>{group.id === "products" ? "Products" : "Reviews"}</span>
            </a>) : <div className="shopify-nav-unavailable" aria-disabled="true" title={shop + " Videos is not available yet"}>
              <img className="workspace-nav-submenu-icon" src={videoIcon} alt="" aria-hidden="true" />
              <span>Videos</span><small>Coming soon</small>
            </div>}
          </div>}
        </div>;
      })}
    </div>}
  </div>;
}