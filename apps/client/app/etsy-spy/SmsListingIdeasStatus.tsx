import type { SmsListingIdea } from "./api";
import { readableTime } from "./api";
import "./SmsListingIdeasStatus.css";

const labels: Record<SmsListingIdea["status"], string> = {
  open: "✓ Listing Ideas",
  discarded: "Discarded",
  deleted: "Deleted",
  unverified: "Chưa xác minh",
  reported: "Listing Ideas · Chờ đối soát",
};

export function SmsListingIdeasStatus({ ideas }: { ideas?: SmsListingIdea[] }) {
  if (!ideas?.length) return null;
  return <div className="etsy-listing-idea-status-stack" aria-label="SMS Listing Ideas">
    {ideas.map(idea => <span key={idea.ideaId}
      className={"etsy-listing-idea-status status-" + idea.status}
      title={[idea.ideaCode, idea.workflow, labels[idea.status],
        idea.observedAt ? "Quan sát: " + readableTime(idea.observedAt) : null,
        idea.status === "reported" ? "Có receipt trước đây, chưa đối soát trạng thái hiện tại" : "Trạng thái báo cáo từ SMS"
      ].filter(Boolean).join(" · ")}>
      {labels[idea.status]} <small>{idea.ideaCode}</small>
    </span>)}
  </div>;
}
