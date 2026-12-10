import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { OccasionIcon, OCCASION_ICON_KEYS } from "./OccasionIcon";

describe("Occasion icon vocabulary", () => {
  it("covers every stable group from the backend plus All", () => {
    const expected = ["all", "christmas", "thanksgiving", "halloween", "valentine",
      "sports", "books", "gaming", "movies", "music", "animals", "crafts", "faith",
      "family", "motivational", "other"];
    expect([...OCCASION_ICON_KEYS].sort()).toEqual(expected.sort());
    for (const key of expected) {
      const markup = renderToStaticMarkup(<OccasionIcon group={key}/>);
      expect(markup).toContain('data-occasion-icon="' + key + '"');
      expect(markup).toContain('aria-hidden="true"');
      expect(markup).toContain('<path d="');
    }
  });
  it("handles the All button and unknown future groups safely", () => {
    expect(renderToStaticMarkup(<OccasionIcon group=""/>)).toContain('data-occasion-icon="all"');
    for (const key of ["new-category", "__proto__", "constructor"]) {
      expect(renderToStaticMarkup(<OccasionIcon group={key}/>)).toContain('data-occasion-icon="other"');
    }
  });
});
