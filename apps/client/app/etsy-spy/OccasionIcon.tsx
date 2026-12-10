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
  other: {color:"#64748b",background:"#eef2f6",path:"M4 12h.1 M12 12h.1 M20 12h.1"},
};
export const OCCASION_ICON_KEYS = Object.keys(icons);

export function OccasionIcon({group}: {group: string}) {
  const key = group || "all";
  const actual = Object.prototype.hasOwnProperty.call(icons,key) ? key : "other";
  const icon = icons[actual];
  return <span className="etsy-occasion-icon" data-occasion-icon={actual} aria-hidden="true"
    style={{"--occasion-icon-color":icon.color,"--occasion-icon-bg":icon.background} as CSSProperties}>
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={actual === "other" ? 3 : 1.7}
      strokeLinecap="round" strokeLinejoin="round" focusable="false"><path d={icon.path}/></svg>
  </span>;
}
