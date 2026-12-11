import type { CSSProperties } from "react";

// Stable API group keys from etsy_spy/groups.py. All glyphs use the same
// 24x24 grid, rounded strokes and softly tinted square container.
const icons: Record<string, {color: string; background: string; path: string}> = {
  all: {color:"#315fa7",background:"#eaf1ff",path:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z"},
  christmas: {color:"#167454",background:"#e7f5ed",path:"M12 2 6 9h3l-5 6h5l-5 4h16l-5-4h5l-5-6h3z M12 19v3"},
  thanksgiving: {color:"#a65a21",background:"#fff0dd",path:"M12 15c-4-1-9-4-9-8 0-3 4-4 6-1-1-4 5-5 6-1 3-3 7 0 5 4-2 3-5 5-8 6z M10 14c-4 1-5 5 0 6 5 2 8-1 6-5l-2-3 2-2 M11 20v2m4-2v2"},
  halloween: {color:"#b85a16",background:"#fff0df",path:"M12 6c-2-2-7-1-9 3-3 6 2 12 6 11 2 1 4 1 6 0 4 1 9-5 6-11-2-4-7-5-9-3z M12 6c0-3 2-4 4-4 M7 13l2-3 2 3z M13 13l2-3 2 3z M8 16q4 4 8 0"},
  valentine: {color:"#bd4169",background:"#fceaf0",path:"M20.8 5.6a5 5 0 0 0-7.1 0L12 7.3l-1.7-1.7a5 5 0 0 0-7.1 7.1L12 21l8.8-8.3a5 5 0 0 0 0-7.1z"},
  sports: {color:"#965c2f",background:"#f9eee3",path:"M4 20C0 10 10 0 20 4c4 10-6 20-16 16Z M8 16l8-8 M10 10l4 4 M12 8l4 4 M8 12l4 4 M4 12l8 8 M12 4l8 8"},
  books: {color:"#4267aa",background:"#eaf0fb",path:"M12 5c-3-2-6-2-10-1v15c4-1 7-1 10 1 3-2 6-2 10-1V4c-4-1-7-1-10 1z M12 5v15 M5 8h4 M5 12h4 M15 8h4 M15 12h4"},
  gaming: {color:"#744cb5",background:"#f1ebfc",path:"M6 7h12c3 0 4 3 4 7s-3 6-6 2l-2-2h-4l-2 2c-3 4-6 2-6-2s1-7 4-7z M5 11h6 M8 8v6 M16 10h.1 M19 13h.1"},
  movies: {color:"#50617b",background:"#edf1f6",path:"M3 9h18v12H3z M3 9l-1-5 18-3 1 5z M7 3l3 5 M13 2l3 5 M10 12l5 3-5 3z"},
  music: {color:"#a34c87",background:"#f8eaf4",path:"M9 18V5l11-2v13 M9 9l11-2 M9 18a3 3 0 1 1-3-3h3 M20 16a3 3 0 1 1-3-3h3"},
  animals: {color:"#087e82",background:"#e4f5f3",path:"M12 13c-3 0-3 3-6 5-2 3 2 5 6 3 4 2 8 0 6-3-3-2-3-5-6-5z M5 11a2 3-25 1 0-2-5 2 3-25 0 0 2 5z M10 8a2 3 0 1 0 0-6 2 3 0 0 0 0 6z M15 8a2 3 0 1 0 0-6 2 3 0 0 0 0 6z M20 11a2 3 25 1 0 2-5 2 3 25 0 0-2 5z"},
  crafts: {color:"#a24a6d",background:"#faeaf2",path:"M6 8a3 3 0 1 0-3-3 3 3 0 0 0 3 3z M6 22a3 3 0 1 0-3-3 3 3 0 0 0 3 3z M8 7l13 14 M8 17 21 3 M12 12h.01"},
  faith: {color:"#99701c",background:"#fcf4dc",path:"M10 3h4v6h6v4h-6v9h-4v-9H4V9h6z"},
  family: {color:"#3375a1",background:"#e8f3fa",path:"M5 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M19 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M12 15a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z M1 20v-4c0-3 2-4 5-4l2 1 M23 20v-4c0-3-2-4-5-4l-2 1 M7 22v-3a5 5 0 0 1 10 0v3"},
  motivational: {color:"#ae7818",background:"#fff5db",path:"m12 2 2.8 6.5 7.2.7-5.5 4.7 1.6 7.1-6.1-3.7-6.1 3.7 1.6-7.1L2 9.2l7.2-.7z"},
  super_bowl: {color:"#965c2f",background:"#f9eee3",path:"M4 20C0 10 10 0 20 4c4 10-6 20-16 16Z M8 16l8-8 M10 10l4 4 M12 8l4 4 M8 12l4 4"},
  lunar_new_year: {color:"#b83936",background:"#fcebea",path:"M5 7q7-6 14 0v10q-7 6-14 0Z M9 4h6 M9 20h6 M12 1v3m0 16v3 M9 8v8m6-8v8"},
  new_year: {color:"#b6811a",background:"#fff5db",path:"M12 2v5m0 10v5M2 12h5m10 0h5M5 5l4 4m6 6 4 4m0-14-4 4m-6 6-4 4 M12 9v6m-3-3h6"},
  st_patricks: {color:"#16805b",background:"#e5f5e9",path:"M12 12c-8 3-12-5-6-7 2-7 10-3 6 7 3-8 11-7 12-1 0 6-8 7-12 1 4 7-3 12-7 8-4-4 0-9 7-8zm0 0 1 10"},
  march_madness: {color:"#b65b20",background:"#fff0e2",path:"M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20z M2 12h20M12 2v20M5 5c8 3 8 11 0 14m14-14c-8 3-8 11 0 14"},
  easter: {color:"#a06bb8",background:"#f4ecfa",path:"M12 2c-4 0-9 9-9 14a9 6 0 0 0 18 0c0-5-5-14-9-14Z M4 13l4-2 4 2 4-2 4 2 M4 17l4 2 4-2 4 2 4-2"},
  earth_day: {color:"#16805b",background:"#e5f5e9",path:"M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20z M2 10h6l2-5 5 2v5l5 2m-9 7-1-6-6-2"},
  cinco_de_mayo: {color:"#b65b20",background:"#fff0e2",path:"M3 15a9 9 0 0 1 18 0v3H3z M3 15h18 M7 11h.1m5-3h.1m5 3h.1"},
  teacher_appreciation: {color:"#b83936",background:"#fcebea",path:"M12 7c-3-4-9-3-10 4-1 7 5 12 10 9 5 3 11-2 10-9-1-7-7-8-10-4Z M12 7V3m0 1q4-4 7-1"},
  mothers_day: {color:"#bd4169",background:"#fceaf0",path:"M12 11c-5-9-13-1-6 4l6 6 6-6c7-5-1-13-6-4z M12 2v3 M5 3l2 3 M19 3l-2 3"},
  graduation: {color:"#315fa7",background:"#eaf1ff",path:"M2 8l10-5 10 5-10 5z M6 10v7q6 5 12 0v-7 M22 8v8"},
  memorial_day: {color:"#50617b",background:"#edf1f6",path:"M5 22V2m0 2q4-3 8 0t8 0v12q-4 3-8 0t-8 0 M8 8h.1m4 0h.1"},
  pride: {color:"#744cb5",background:"#f1ebfc",path:"M2 18a10 10 0 0 1 20 0M6 18a6 6 0 0 1 12 0M10 18a2 2 0 0 1 4 0"},
  fathers_day: {color:"#3375a1",background:"#e8f3fa",path:"M3 8c6 1 6 6 9 6s3-5 9-6c3 7-4 11-9 7-5 4-12 0-9-7Z"},
  juneteenth: {color:"#b83936",background:"#fcebea",path:"M12 3l2.5 6 6.5.5-5 4.5 1.5 6.5L12 17l-5.5 3.5L8 14l-5-4.5L9.5 9z"},
  independence_day: {color:"#315fa7",background:"#eaf1ff",path:"M3 22V2m0 2h18v13H3 M3 9h18M3 13h18 M9 4v5"},
  back_to_school: {color:"#4267aa",background:"#eaf0fb",path:"M8 5V3h8v2 M5 6h14l2 15H3z M7 13h10v5H7z"},
  labor_day: {color:"#50617b",background:"#edf1f6",path:"M3 15h18v5H3z M5 15V11a7 7 0 0 1 14 0v4 M12 4v5"},
  grandparents_day: {color:"#a65a21",background:"#fff0dd",path:"M12 21 4 13a5 5 0 0 1 8-6 5 5 0 0 1 8 6z M5 11h5m4 0h5"},
  breast_cancer_awareness: {color:"#bd4169",background:"#fceaf0",path:"M6 21 17 9c4-6-6-9-10-6-4 3-1 7 3 11l8 7 M9 4c-2 4 2 8 5 11"},
  veterans_day: {color:"#99701c",background:"#fcf4dc",path:"M8 2h8l2 7-6 4-6-4z M12 13a5 5 0 1 0 0 10 5 5 0 1 0 0-10z M10 18h4"},
  hanukkah: {color:"#4267aa",background:"#eaf0fb",path:"M12 3v19 M3 6v5q0 5 9 5t9-5V6 M7 6v3q0 3 5 3t5-3V6 M7 22h10"},
  ramadan_eid: {color:"#16805b",background:"#e5f5e9",path:"M15 2a10 10 0 1 0 7 14A9 9 0 0 1 15 2Z M18 3v6m-3-3h6"},
  diwali: {color:"#b6811a",background:"#fff5db",path:"M2 14h20q-1 7-10 7T2 14Z M12 14c-7-3-2-9 1-12 0 5 5 6 3 9"},
  dia_de_los_muertos: {color:"#a06bb8",background:"#f4ecfa",path:"M12 2a9 9 0 0 0-5 16v4h10v-4a9 9 0 0 0-5-16Z M6 10h4m4 0h4 M11 15h2 M9 19v3m6-3v3"},
  oktoberfest: {color:"#a65a21",background:"#fff0dd",path:"M3 5h14v16H3z M17 8h3q4 0 2 5l-5 3 M7 9v8m5-8v8"},
  summer: {color:"#b6811a",background:"#fff5db",path:"M12 7a5 5 0 1 0 0 10 5 5 0 1 0 0-10z M12 1v3m0 16v3M1 12h3m16 0h3M4 4l2 2m12 12 2 2m0-16-2 2M6 18l-2 2"},
  autumn: {color:"#a65a21",background:"#fff0dd",path:"M4 20C1 8 13 2 21 3c0 10-7 20-17 17Z M4 20 17 7 M10 14l-2-5m6 1 5 2"},
  winter: {color:"#3375a1",background:"#e8f3fa",path:"M12 1v22M2 6l20 12M2 18 22 6M8 4l4 4 4-4m-8 16 4-4 4 4"},
  spring: {color:"#16805b",background:"#e5f5e9",path:"M12 12c-8 0-8-7-2-7 2-7 9-4 8 2 7 2 3 9-3 7-2 7-9 3-7-3m4 1v11"},
  birthday: {color:"#bd4169",background:"#fceaf0",path:"M3 12h18v9H3z M3 16q3 3 6 0t6 0t6 0 M7 12V8m5 4V6m5 6V8"},
  wedding: {color:"#a34c87",background:"#f8eaf4",path:"M9 5a7 7 0 1 0 0 14 7 7 0 1 0 0-14z M15 5a7 7 0 1 0 0 14 7 7 0 1 0 0-14z"},
  anniversary: {color:"#bd4169",background:"#fceaf0",path:"M3 10h18v12H3z M1 6h22v4H1z M12 6v16 M12 6c-6 0-9-5-4-5 3 0 4 5 4 5s1-5 4-5c5 0 2 5-4 5Z"},
  baby: {color:"#3375a1",background:"#e8f3fa",path:"M12 4a9 9 0 1 0 0 18 9 9 0 1 0 0-18z M12 4c-3-4 3-5 4-2M8 12h.1m8 0h.1 M9 16q3 3 6 0"},
  retirement: {color:"#16805b",background:"#e5f5e9",path:"M3 21h18 M12 21V9 M12 9C4 3 1 9 2 13c3-4 6-4 10-4 2-9 10-9 10-3-4-1-7 0-10 3 8-1 10 3 9 7-3-4-6-6-9-7"},
  engagement: {color:"#bd4169",background:"#fceaf0",path:"M7 8 10 3h4l3 5-5 5z M16 11a7 7 0 1 1-8 0"},
  family_reunion: {color:"#3375a1",background:"#e8f3fa",path:"M12 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M5 10a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z M19 10a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z M7 21v-5a5 5 0 0 1 10 0v5 M2 18v-3a4 4 0 0 1 3-4 M22 18v-3a4 4 0 0 0-3-4"},
  memorial: {color:"#64748b",background:"#eef2f6",path:"M9 10h6v11H9z M12 10c-4-3 0-6 0-9 4 5 4 7 0 9z M6 21h12"},
  housewarming: {color:"#16805b",background:"#e5f5e9",path:"M2 11 12 3l10 8 M5 10v11h14V10 M9 21v-6h6v6 M9 9l3 2 3-2"},
  friendship: {color:"#a34c87",background:"#f8eaf4",path:"m2 12 5-6 5 2 5-2 5 6-5 5-3 3-3-2-3-3-3-1z M7 6l5 4-2 3 2 1 3-2 5 3"},
  travel: {color:"#3375a1",background:"#e8f3fa",path:"M21 3 3 11l7 3 3 7 8-18Z M10 14 21 3"},
  golf: {color:"#16805b",background:"#e5f5e9",path:"M10 19V3l10 4-10 4 M7 17c-4 0-5 3-1 4h8c4-1 3-4-1-4 M17 18h.1"},
  outdoor: {color:"#087e82",background:"#e4f5f3",path:"M3 19 9 9l4 6 3-10 6 14H3z M9 9l-2 4 4 0 M16 5l-2 5 4 0"},
  fitness: {color:"#b65b20",background:"#fff0e2",path:"M6 4v16 M18 4v16 M3 8h3v8H3z M18 8h3v8h-3z M6 11h12v2H6z"},
  healthcare: {color:"#087e82",background:"#e4f5f3",path:"M3 7h18v14H3z M8 7V3h8v4 M10 10h4v3h3v3h-3v3h-4v-3H7v-3h3z"},
  first_responders: {color:"#b83936",background:"#fcebea",path:"M12 2 14 9l7-1-4 5 4 5-7-1-2 5-2-5-7 1 4-5-4-5 7 1z M12 8v9 M10 12h4"},
  teachers: {color:"#4267aa",background:"#eaf0fb",path:"M3 4h18v13H3z M7 21h10 M12 17v4 M6 8h7 M6 12h11 M17 8h1"},
  military: {color:"#647a38",background:"#edf3e6",path:"M12 2 21 6v7c0 4-4 7-9 9-5-2-9-5-9-9V6z M12 7l1.5 3 3.5.5-2.5 2.5.6 3.5-3.1-1.6-3.1 1.6.6-3.5L7 10.5l3.5-.5z"},
  professions: {color:"#50617b",background:"#edf1f6",path:"M3 7h18v14H3z M8 7V3h8v4 M3 12l9 3 9-3 M10 13h4v4h-4z"},
  mental_health: {color:"#744cb5",background:"#f1ebfc",path:"M9 21v-4c-4-1-6-4-6-8a9 9 0 0 1 18 0v4h-3v5h-5v3 M12 6c-3-3-7 1 0 6 7-5 3-9 0-6z"},
  awareness: {color:"#a34c87",background:"#f8eaf4",path:"M6 21 17 9c4-6-6-9-10-6-4 3-1 7 3 11l8 7 M9 4c-2 4 2 8 5 11"},
  anime: {color:"#744cb5",background:"#f1ebfc",path:"M3 4h18v16H3z M6 11q6-8 12 0-6 8-12 0z M12 8a3 3 0 1 0 0 6 3 3 0 0 0 0-6z M18 6l1-1"},
  pop_culture: {color:"#a34c87",background:"#f8eaf4",path:"M12 2l2.8 6.5 7.2.7-5.5 4.7 1.6 7.1-6.1-3.7-6.1 3.7 1.6-7.1L2 9.2l7.2-.7z M20 2v3 M18.5 3.5h3"},
  western: {color:"#a65a21",background:"#fff0dd",path:"M5 15 7 6l5 3 5-3 2 9 M2 15c2-3 6-2 10 0 4-2 8-3 10 0-2 6-18 6-20 0z M6 12h12"},
  vehicles: {color:"#50617b",background:"#edf1f6",path:"M3 11 6 5h12l3 6v8H3z M3 11h18 M6 15h2 M16 15h2 M6 19v2 M18 19v2"},
  food_drink: {color:"#a65a21",background:"#fff0dd",path:"M3 7h13v8a5 5 0 0 1-5 5H8a5 5 0 0 1-5-5z M16 8h3a3 3 0 0 1 0 6h-3 M7 2v3 M12 2v3 M2 22h20"},
  gardening: {color:"#16805b",background:"#e5f5e9",path:"M6 14h12l-2 8H8z M12 14V8 M12 9C5 10 3 5 3 2c6 0 9 3 9 7z M12 9c0-5 4-7 9-7 0 5-3 8-9 7z"},
  nature: {color:"#16805b",background:"#e5f5e9",path:"M12 3c-3-3-7 0-5 4-5-1-6 5-2 7-1 4 5 6 7 2 2 4 8 2 7-2 4-2 3-8-2-7 2-4-2-7-5-4Z M12 8a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z M12 18v4"},
  humor: {color:"#ae7818",background:"#fff5db",path:"M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20z M7 9l2-2 2 2 M15 9l2-2 2 2 M6 13h12c-1 6-11 6-12 0z"},
  aesthetic: {color:"#744cb5",background:"#f1ebfc",path:"M3 3h18v18H3z M3 16l6-6 5 5 3-3 4 4 M16 7h.1"},
  // Layered poster/photo artwork for vintage bootleg-style graphics.
  bootleg: {color:"#98572b",background:"#f9eee2",path:"M5 4h13v13H5z M3 7v14h13 M8 8h7 M8 14l3-3 3 3 M16 6h.1 M18 14l3 2-3 3"},
  other: {color:"#64748b",background:"#eef2f6",path:"M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20z M9 8a3 3 0 1 1 5 2c-2 1-2 2-2 3 M12 17h.1"},
};
export const OCCASION_ICON_KEYS = Object.keys(icons);

export function OccasionIcon({group}: {group: string}) {
  const key = group || "all";
  const actual = Object.prototype.hasOwnProperty.call(icons,key) ? key : "other";
  const icon = icons[actual];
  return <span className="etsy-occasion-icon" data-occasion-icon={actual} aria-hidden="true"
    style={{"--occasion-icon-color":icon.color,"--occasion-icon-bg":icon.background} as CSSProperties}>
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.7}
      strokeLinecap="round" strokeLinejoin="round" focusable="false"><path d={icon.path}/></svg>
  </span>;
}
