import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { OccasionIcon, OCCASION_ICON_KEYS } from "./OccasionIcon";

describe("Occasion icon vocabulary", () => {
  it("covers every stable group from the backend plus All", () => {
    const expected = ["aesthetic", "all", "animals", "anime", "anniversary", "autumn", "awareness", "baby", "back_to_school", "birthday", "books", "bootleg", "breast_cancer_awareness", "christmas", "cinco_de_mayo", "crafts", "dia_de_los_muertos", "diwali", "earth_day", "easter", "engagement", "faith", "family", "family_reunion", "fathers_day", "first_responders", "fitness", "food_drink", "friendship", "gaming", "gardening", "golf", "graduation", "grandparents_day", "halloween", "hanukkah", "healthcare", "housewarming", "humor", "independence_day", "juneteenth", "labor_day", "lunar_new_year", "march_madness", "memorial", "memorial_day", "mental_health", "military", "mothers_day", "motivational", "movies", "music", "nature", "new_year", "oktoberfest", "other", "outdoor", "pop_culture", "pride", "professions", "ramadan_eid", "retirement", "sports", "spring", "st_patricks", "summer", "super_bowl", "teacher_appreciation", "teachers", "thanksgiving", "travel", "valentine", "vehicles", "veterans_day", "wedding", "western", "winter"];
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
