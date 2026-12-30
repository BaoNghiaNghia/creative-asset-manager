import type { SmsListingIdea } from "./api";
import { readableTime } from "./api";
import "./SmsListingIdeasStatus.css";

const labels: Record<SmsListingIdea["status"], string> = {
  open: "Listing Ideas",
  discarded: "Discarded",
  deleted: "Deleted",
  unverified: "Chưa xác minh",
  reported: "Listing Ideas · Chờ đối soát",
};

const symbols: Record<SmsListingIdea["status"], string> = {
  open: "✓",
  discarded: "✘",
  deleted: "✘",
  unverified: "?",
  reported: "…",
};

function formatIdeaCode(code: string) {
  return code.replace(/^I(\d+)$/, "I-$1");
}

export function SmsListingIdeasStatus({ ideas }: { ideas?: SmsListingIdea[] }) {
  if (!ideas?.length) return null;
  return <div className="etsy-listing-idea-status-stack" aria-label="SMS Listing Ideas" tabIndex={ideas.length > 1 ? 0 : undefined}>
    {ideas.map(idea => <span key={idea.ideaId}
      className={"etsy-listing-idea-status status-" + idea.status}
      title={[formatIdeaCode(idea.ideaCode), idea.workflow, labels[idea.status],
        idea.observedAt ? "Quan sát: " + readableTime(idea.observedAt) : null,
        idea.status === "reported" ? "Có receipt trước đây, chưa đối soát trạng thái hiện tại" : "Trạng thái báo cáo từ SMS"
      ].filter(Boolean).join(" · ")}
      aria-label={labels[idea.status] + " " + formatIdeaCode(idea.ideaCode)}>
      <span aria-hidden="true">{symbols[idea.status]}</span>{" "}<strong className="etsy-listing-idea-code">{formatIdeaCode(idea.ideaCode)}</strong>
      <img className="etsy-listing-idea-brand" src="/brands/sms-favicon.png" width={12} height={12} alt="" aria-hidden="true" decoding="async" />
    </span>)}
  </div>;
}
