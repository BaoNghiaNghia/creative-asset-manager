import "./EtsyProductTableSkeleton.css";

type Column = { id: string; text: string };
type Props = {
  columns: readonly Column[];
  scope: "eligible" | "picked";
  selectable: boolean;
};

const ROWS = Array.from({ length: 12 }, (_, index) => index);
const CELL_CLASSES: Record<string, string> = {
  pageTitle: "etsy-title",
  design: "etsy-design-cell",
  redesign: "etsy-redesign-cell",
  tiktokListing: "etsy-tiktok-listing-cell",
  listingImage: "etsy-listing-image-cell",
  videoUgc: "etsy-video-ugc-cell",
  keywordSms: "etsy-sms-cell",
  occasion: "etsy-occasion-cell",
  metrics: "etsy-demand-cell",
  observedAt: "etsy-time",
  listingIdeas: "etsy-listing-ideas-cell",
  action: "etsy-action-cell",
};

function Shape({ kind = "line", width }: { kind?: string; width?: string }) {
  return <span className={"etsy-loading-shape is-" + kind}
    style={width ? {width} : undefined} />;
}

function CellContent({ id, index, scope }: { id: string; index: number; scope: Props["scope"] }) {
  const titleWidth = ["88%", "75%", "94%", "81%"][index % 4];
  switch (id) {
    case "pageTitle":
      return <div className="etsy-product-identity">
        <Shape kind="thumb" />
        <div className="etsy-product-copy etsy-loading-lines">
          <Shape width={titleWidth} />
          <Shape width={index % 3 === 0 ? "68%" : "49%"} />
          <Shape kind="small" width="64px" />
          <Shape kind="small" width="74px" />
        </div>
      </div>;
    case "design":
    case "redesign":
      return <Shape kind="thumb" />;
    case "tiktokListing":
      return <div className="etsy-loading-seo">
        {["84%", "66%", "91%"].map(width =>
          <div className="etsy-loading-seo-row" key={width}>
            <Shape width={width} /><Shape kind="small" width="22px" />
          </div>)}
      </div>;
    case "listingImage":
    case "videoUgc":
      return <div className="etsy-loading-media"><Shape kind="thumb" /><div className="etsy-loading-lines">
        <Shape width="80%" /><Shape kind="small" width="55%" />
      </div></div>;
    case "occasion":
      return <div className="etsy-occasion-badges">
        <div className="etsy-occasion-badge-row"><Shape kind="pill" width="74px" /><Shape kind="pill" width="61px" /></div>
        {index % 3 === 1 && <div className="etsy-occasion-badge-row"><Shape kind="pill" width="64px" /><Shape kind="pill" width="72px" /></div>}
      </div>;
    case "trademark":
    case "badge":
      return <Shape kind="pill" width="90px" />;
    case "metrics":
      return <div className="etsy-loading-metrics">
        {[0, 1, 2].map(n => <div key={n}><Shape kind="small" width="58px" /><Shape kind="small" width="22px" /></div>)}
      </div>;
    case "keywordSms":
      return <div className="etsy-loading-lines"><Shape width="92%" /><Shape width="65%" /></div>;
    case "observedAt":
      return <Shape kind="small" width="64px" />;
    case "listingIdeas":
      return <Shape kind="pill" width="70px" />;
    case "action":
      return <div className="etsy-row-actions etsy-loading-actions">
        <Shape kind="button" width={scope === "picked" ? "62px" : "46px"} />
        {scope === "eligible" && <Shape kind="button" width="46px" />}
      </div>;
    default:
      return <Shape width="75%" />;
  }
}

/** Uses the live table's semantic column budget; no fake rows enter selection or polling. */
export function EtsyProductTableSkeleton({ columns, scope, selectable }: Props) {
  return <>
    <span className="etsy-loading-announcement" role="status">
      {scope === "picked" ? "Đang tải sản phẩm Picked…" : "Đang tải Eligible listings…"}
    </span>
    <table aria-hidden="true" data-etsy-layout={scope}
      className={"etsy-data-table is-products etsy-product-skeleton" +
        (selectable ? " is-selectable" : "") + (scope === "picked" ? " is-picked-listings" : "")}>
      <colgroup>
        {selectable && <col className="etsy-col-select" />}
        {columns.map(col => <col key={col.id} className={"etsy-col-" + col.id} />)}
        <col className="etsy-col-action" />
      </colgroup>
      <thead><tr>
        {selectable && <th className="etsy-select-header"><Shape kind="check" /></th>}
        {columns.map(col => <th key={col.id} data-etsy-col={col.id}>
          <span className="etsy-loading-header">{col.text}</span>
        </th>)}
        <th className="etsy-action-header" data-etsy-col="action">Action</th>
      </tr></thead>
      <tbody>{ROWS.map(index => <tr className="etsy-product-row etsy-loading-row" key={index}>
        {selectable && <td className="etsy-select-cell"><Shape kind="check" /></td>}
        {columns.map(col => <td key={col.id} data-etsy-col={col.id} className={CELL_CLASSES[col.id]}>
          <CellContent id={col.id} index={index} scope={scope} />
        </td>)}
        <td className="etsy-action-cell" data-etsy-col="action"><CellContent id="action" index={index} scope={scope} /></td>
      </tr>)}</tbody>
    </table>
  </>;
}
