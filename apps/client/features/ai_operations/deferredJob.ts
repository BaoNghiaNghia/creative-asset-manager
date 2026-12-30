// These codes are the existing AI Operations API waiting_reason contract.
type Locale = "en" | "vi";

export function deferredJobLabel(reason: string | null | undefined, locale: Locale): string {
  switch (reason) {
    case "gemini_quota_deferred":
    case "gemini_image_quota_deferred":
      return locale === "vi" ? "Chờ hạn mức Gemini" : "Waiting for Gemini quota";
    case "ai_model_rate_limited":
      return locale === "vi" ? "Chờ giới hạn tốc độ model" : "Waiting for model rate limit";
    case "gemini_model_pool_temporarily_unavailable":
      return locale === "vi" ? "Chờ pool model Gemini" : "Waiting for Gemini model pool";
    case "ai_provider_rate_limited":
      return locale === "vi" ? "Chờ giới hạn nhà cung cấp" : "Waiting for provider rate limit";
    default:
      return locale === "vi" ? "Đang chờ" : "Waiting";
  }
}

export function deferredRetryTime(value: string | null | undefined): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? date.toLocaleString() : null;
}
