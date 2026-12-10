import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { OccasionIcon, OCCASION_ICON_KEYS } from "./OccasionIcon";

describe("Occasion icon vocabulary", () => {
  it("covers every stable group from the backend plus All", () => {
    const expected = ["all", "christmas", "thanksgiving", "halloween", "valentine",
      "sports", "books", "gaming", "movies", "music", "animals", "crafts", "faith",
      "family", "motivational", "other",
      "super_bowl", "lunar_new_year", "new_year", "st_patricks", "march_madness",
      "easter", "earth_day", "cinco_de_mayo", "teacher_appreciation", "mothers_day",
      "graduation", "memorial_day", "pride", "fathers_day", "juneteenth", "independence_day",
      "back_to_school", "labor_day", "grandparents_day", "breast_cancer_awareness",
      "veterans_day", "hanukkah", "ramadan_eid", "diwali", "dia_de_los_muertos",
      "oktoberfest", "summer", "autumn", "winter", "spring", "birthday", "wedding",
      "anniversary", "baby", "retirement"];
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
